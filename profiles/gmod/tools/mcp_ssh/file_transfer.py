"""
File transfer via SCP over ControlMaster.

Reuses the existing persistent SSH session's control socket so that
file transfers benefit from the already-established connection:

  scp -o ControlPath=<socket> <local> <alias>:<remote>   # upload
  scp -o ControlPath=<socket> <alias>:<remote> <local>   # download

No additional authentication is required.
"""

from __future__ import annotations

import os
import sys
import logging
import subprocess

from .session_manager import SessionManager, SessionError

logger = logging.getLogger(__name__)


def _validate_paths(
    session_mgr: SessionManager,
    local_path: str,
    remote_path: str,
    operation: str,
):
    """Check paths against the session manager's path validator."""
    pv = session_mgr.path_validator
    if not pv:
        return

    if pv.has_local_rules:
        allowed, reason = pv.check_local(local_path)
        if not allowed:
            raise SessionError(f"{operation} local path denied: {reason}")

    if pv.has_remote_rules:
        allowed, reason = pv.check_remote(remote_path)
        if not allowed:
            raise SessionError(f"{operation} remote path denied: {reason}")


def _find_scp() -> str:
    """Locate the scp binary (next to ssh)."""
    if sys.platform == "win32":
        for candidate in ("scp.exe", "scp"):
            path = os.path.join(
                os.environ.get("SystemRoot", "C:\\Windows"),
                "System32", "OpenSSH", candidate,
            )
            if os.path.isfile(path):
                return path
    return "scp"


_SCP_BIN = _find_scp()


def _resolve_session(
    session_mgr: SessionManager,
    session_id: str,
) -> tuple[str, str]:
    """Resolve session_id to ``(alias, socket_path)``.

    Raises SessionError if the session doesn't exist or the socket is dead.
    """
    sessions = {s["session_id"]: s for s in session_mgr.list_sessions()}
    info = sessions.get(session_id)
    if not info:
        raise SessionError(f"Session not found: {session_id}")

    socket_path = info.get("socket_path", "")
    alias = info.get("alias", "")

    if not socket_path or not os.path.exists(
        socket_path.replace("/", "\\") if sys.platform == "win32" else socket_path
    ):
        raise SessionError(
            f"Session {session_id} control socket is dead; reconnect first"
        )

    return alias, socket_path


def upload_file(
    session_mgr: SessionManager,
    session_id: str,
    local_path: str,
    remote_path: str,
    timeout: int = 120,
    recursive: bool = False,
) -> dict:
    """Upload a local file/directory to the remote server.

    Args:
        session_mgr: Session manager.
        session_id: Active SSH session ID.
        local_path: Path to the local file or directory.
        remote_path: Destination path on the remote server.
        timeout: Operation timeout in seconds.
        recursive: If True and local_path is a directory, use ``-r``.

    Returns:
        ``{"status": str, "local_path": str, "remote_path": str}``
    """
    alias, socket_path = _resolve_session(session_mgr, session_id)

    # Validate paths
    _validate_paths(session_mgr, local_path, remote_path, "upload")

    cmd = [
        _SCP_BIN,
        "-o", f"ControlPath={socket_path}",
    ]
    if recursive:
        cmd.append("-r")
    cmd.extend([local_path, f"{alias}:{remote_path}"])

    logger.info("Uploading %s → %s:%s", local_path, alias, remote_path)
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise SessionError(
            f"Upload timed out after {timeout}s: {local_path}"
        )

    if result.returncode != 0:
        msg = result.stderr.strip() or result.stdout.strip() or f"scp exited with code {result.returncode}"
        raise SessionError(f"Upload failed: {msg}")

    return {
        "status": "uploaded",
        "local_path": local_path,
        "remote_path": remote_path,
    }


def download_file(
    session_mgr: SessionManager,
    session_id: str,
    remote_path: str,
    local_path: str,
    timeout: int = 120,
    recursive: bool = False,
) -> dict:
    """Download a remote file/directory to the local machine.

    Args:
        session_mgr: Session manager.
        session_id: Active SSH session ID.
        remote_path: Path on the remote server to download.
        local_path: Local destination path.
        timeout: Operation timeout in seconds.
        recursive: If True and remote_path is a directory, use ``-r``.

    Returns:
        ``{"status": str, "local_path": str, "remote_path": str}``
    """
    alias, socket_path = _resolve_session(session_mgr, session_id)

    # Validate paths
    _validate_paths(session_mgr, local_path, remote_path, "download")

    cmd = [
        _SCP_BIN,
        "-o", f"ControlPath={socket_path}",
    ]
    if recursive:
        cmd.append("-r")
    cmd.extend([f"{alias}:{remote_path}", local_path])

    logger.info("Downloading %s:%s → %s", alias, remote_path, local_path)
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        raise SessionError(
            f"Download timed out after {timeout}s: {remote_path}"
        )

    if result.returncode != 0:
        msg = result.stderr.strip() or result.stdout.strip() or f"scp exited with code {result.returncode}"
        raise SessionError(f"Download failed: {msg}")

    return {
        "status": "downloaded",
        "local_path": local_path,
        "remote_path": remote_path,
    }
