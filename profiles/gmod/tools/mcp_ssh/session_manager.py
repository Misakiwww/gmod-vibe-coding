"""
SSH session management via paramiko.

Uses paramiko's SSHClient to establish persistent SSH connections.
Subsequent commands reuse the same client (and underlying Transport),
avoiding repeated TCP handshakes and authentication.

This is the paramiko-based replacement for the previous OpenSSH
ControlMaster backend. ControlMaster is architecturally unsupported
on Windows OpenSSH 8.6p1 (no unix domain socket support; GitHub
PowerShell/Win32-OpenSSH#405) and unreliable with Git SSH 9.7p1
(reuse hangs after connect). paramiko 5.0.0 is verified working on
this host (2026-07-05).

Public API is unchanged from the ControlMaster version; callers
(screen_helper / console_reader / file_transfer / tools.py) require
no edits.
"""

from __future__ import annotations

import os
import time
import uuid
import logging
from typing import TYPE_CHECKING

try:
    import paramiko
except ImportError as _exc:  # pragma: no cover - explicit install hint
    raise ImportError(
        "paramiko is required for SSH session management. "
        "Install it with: pip install paramiko"
    ) from _exc

if TYPE_CHECKING:
    from .command_filter import CommandFilter
    from .path_validator import PathValidator

logger = logging.getLogger(__name__)


class SessionInfo:
    """Info about a single persistent SSH session.

    Note: ``socket_path`` is retained for backward-compatible
    ``to_dict()`` shape but is now a placeholder string
    (``paramiko://<alias>``) since paramiko does not expose a control
    socket file. Callers that previously used this field for SCP
    ControlPath (file_transfer.py) are out of scope for the paramiko
    rewrite (see prd non-goals: screen_helper / console_reader /
    file_transfer are not modified).
    """

    __slots__ = (
        "session_id", "alias", "socket_path",
        "created_at", "last_used",
    )

    def __init__(self, session_id: str, alias: str, socket_path: str):
        self.session_id = session_id
        self.alias = alias
        self.socket_path = socket_path
        self.created_at = time.time()
        self.last_used = time.time()

    def to_dict(self):
        return {
            "session_id": self.session_id,
            "alias": self.alias,
            "socket_path": self.socket_path,
            "created_at": self.created_at,
            "last_used": self.last_used,
        }


class SessionError(Exception):
    """Raised on SSH session errors."""
    pass


class SessionManager:
    """Manages persistent SSH sessions via paramiko.

    Typical workflow::

        mgr = SessionManager()
        sid = mgr.connect("testserver")
        result = mgr.exec(sid, "ls -la /data")
        mgr.disconnect(sid)

    Multiple session IDs may map to the same alias; the underlying
    paramiko ``SSHClient`` is shared (reference-counted) and is only
    closed when the last session referencing it disconnects.
    """

    def __init__(
        self,
        control_dir: str | None = None,
        command_filter: CommandFilter | None = None,
        path_validator: PathValidator | None = None,
    ):
        # ``control_dir`` is retained for backward compatibility with
        # the ControlMaster backend; paramiko does not use it.
        self.control_dir = control_dir
        self._sessions: dict[str, SessionInfo] = {}
        # alias -> {"client": SSHClient, "refcount": int}
        self._alias_clients: dict[str, dict] = {}
        self.command_filter = command_filter
        self.path_validator = path_validator
        # Lazily-parsed SSH config (re-read on first use; cheap).
        self._ssh_config: paramiko.SSHConfig | None = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def connect(self, alias: str, timeout: int = 30) -> str:
        """Open a persistent SSH connection to *alias*.

        If an active paramiko client for this alias already exists,
        reuse it (and bump its reference count). Returns a unique
        session ID.
        """
        session_id = str(uuid.uuid4())
        socket_path = f"paramiko://{alias}"

        client = self._alias_clients.get(alias)
        if client is not None and self._client_active(client["client"]):
            client["refcount"] += 1
            logger.info(
                "Reusing paramiko client for %s (refcount=%d)",
                alias, client["refcount"],
            )
        else:
            if client is not None:
                # Stale entry — drop it before creating a fresh one.
                logger.info("Discarding dead paramiko client for %s", alias)
                self._safe_close(client["client"])
                del self._alias_clients[alias]
            new_client = self._establish_client(alias, timeout)
            self._alias_clients[alias] = {"client": new_client, "refcount": 1}
            logger.info("Opened new paramiko client to %s", alias)

        info = SessionInfo(session_id, alias, socket_path)
        self._sessions[session_id] = info
        logger.info(
            "Session %s established to %s",
            session_id, alias,
        )
        return session_id

    def disconnect(self, session_id: str) -> dict:
        """Close a session.

        Decrements the reference count on the underlying paramiko
        client for the session's alias; the client is only closed when
        the count reaches zero.
        """
        info = self._resolve(session_id)
        alias = info.alias
        del self._sessions[session_id]

        entry = self._alias_clients.get(alias)
        if entry is not None:
            entry["refcount"] -= 1
            if entry["refcount"] <= 0:
                logger.info(
                    "Closing paramiko client to %s (last reference gone)",
                    alias,
                )
                self._safe_close(entry["client"])
                del self._alias_clients[alias]
            else:
                logger.info(
                    "Paramiko client to %s still in use (refcount=%d)",
                    alias, entry["refcount"],
                )

        return {"status": "disconnected", "session_id": session_id}

    def exec(
        self,
        session_id: str,
        command: str,
        timeout: int = 60,
    ) -> dict:
        """Execute a remote command through an established session.

        Returns ``{"stdout": str, "stderr": str, "exit_code": int}``.
        """
        info = self._resolve(session_id)
        info.last_used = time.time()
        alias = info.alias

        entry = self._alias_clients.get(alias)
        if entry is None or not self._client_active(entry["client"]):
            raise SessionError(
                f"Session {session_id} paramiko client is dead; reconnect first"
            )

        client: paramiko.SSHClient = entry["client"]

        # Command security filter
        if self.command_filter and self.command_filter.has_rules:
            allowed, reason = self.command_filter.check(command, context_hint="ssh_exec")
            if not allowed:
                raise SessionError(f"Command blocked by security filter: {reason}")

        logger.debug("exec on %s: %s", alias, command[:120])

        try:
            stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
        except Exception as exc:
            raise SessionError(
                f"Failed to execute command on {alias}: {exc}"
            )

        try:
            out_bytes = stdout.read()
            err_bytes = stderr.read()
            exit_code = stdout.channel.recv_exit_status()
        except Exception as exc:
            raise SessionError(
                f"Failed to read command output on {alias}: {exc}"
            )

        return {
            "stdout": out_bytes.decode(errors="replace"),
            "stderr": err_bytes.decode(errors="replace"),
            "exit_code": exit_code,
        }

    def list_sessions(self) -> list[dict]:
        """Return metadata for all tracked sessions."""
        return [s.to_dict() for s in self._sessions.values()]

    def disconnect_all(self):
        """Tear down every tracked session."""
        for sid in list(self._sessions):
            try:
                self.disconnect(sid)
            except Exception:
                logger.exception("Ignoring error during disconnect_all")
        # Defensive: close any straggler clients without sessions.
        for alias, entry in list(self._alias_clients.items()):
            logger.warning("Force-closing orphaned paramiko client for %s", alias)
            self._safe_close(entry["client"])
            del self._alias_clients[alias]
        self._sessions.clear()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _resolve(self, session_id: str) -> SessionInfo:
        if session_id not in self._sessions:
            raise SessionError(f"Session not found: {session_id}")
        return self._sessions[session_id]

    @staticmethod
    def _client_active(client: paramiko.SSHClient) -> bool:
        """Return True if the client has an active transport."""
        transport = client.get_transport()
        return transport is not None and transport.is_active()

    @staticmethod
    def _safe_close(client: paramiko.SSHClient):
        """Close a paramiko client, swallowing cleanup errors."""
        try:
            client.close()
        except Exception:
            logger.exception("Ignoring error while closing paramiko client")

    def _load_ssh_config(self) -> paramiko.SSHConfig:
        """Parse ~/.ssh/config once and cache it."""
        if self._ssh_config is None:
            config = paramiko.SSHConfig()
            path = os.path.expanduser("~/.ssh/config")
            try:
                with open(path, encoding="utf-8") as fh:
                    config.parse(fh)
            except FileNotFoundError:
                logger.warning("No ~/.ssh/config found at %s", path)
            self._ssh_config = config
        return self._ssh_config

    def _establish_client(self, alias: str, timeout: int) -> paramiko.SSHClient:
        """Create a new paramiko SSHClient connected to *alias*.

        Hostname / port / user / identity file are resolved from
        ~/.ssh/config (verified pattern, 2026-07-05).
        """
        host = self._load_ssh_config().lookup(alias)
        hostname = host.get("hostname", alias)
        port = int(host.get("port", 22))
        username = host.get("user")
        identity = host.get("identityfile")
        key_filename = None
        if identity:
            # paramiko SSHConfig returns identityfile as a list.
            first = identity[0] if isinstance(identity, list) else identity
            key_filename = os.path.expanduser(first)

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        logger.info(
            "Connecting paramiko client to %s (%s:%s as %s)",
            alias, hostname, port, username,
        )
        try:
            client.connect(
                hostname,
                port=port,
                username=username,
                key_filename=key_filename,
                timeout=timeout,
            )
        except Exception as exc:
            raise SessionError(
                f"Failed to establish paramiko connection to {alias}: {exc}"
            )
        return client
