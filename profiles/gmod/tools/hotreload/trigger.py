#!/usr/bin/env python3
"""Map-change trigger abstraction (generic, gamemode-agnostic).

A ``MapChangeTrigger`` knows two things:
  1. how to *trigger* a map change (``trigger(ctx)``);
  2. how to *wait* until the new code is live (``wait_release(ctx, timeout_s)``).

The orchestrator picks an implementation via :func:`make_trigger` based on
``policy['Hotreload']['trigger']`` (default ``daemon``). All trigger parameters
(prefix, markers, flag subdir, changelevel command) are sourced from
``policy['Hotreload']['shim']`` / the chosen strategy — never hardcoded to a
specific gamemode's shim.

Supported strategies (see ``policy.yaml.example`` ``Hotreload`` section):
  - ``daemon`` (default): reuse ST4 ``stage.py`` + ``apply_daemon.py``
    (push shadow + local rsync shadow→live + wait ``done.txt``). The orchestrator
    delegates to those scripts; this trigger's ``wait_release`` polls the remote
    ``done.txt`` / ``HOLD_TIMEOUT`` state file.
  - ``shim``: inject ``shim.changenow_cmd`` into the srcds console + wait for
    ``[shim.prefix] shim.ok_marker`` / ``shim.fail_marker`` console signals
    (works any project whose gamemode ships a hotreload shim addon).
  - ``rcon``: RCON ``changelevel <map>`` + wait for the map name to change.
  - ``manual``: print a hint; the operator changes the map by hand.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


# ---------------------------------------------------------------------------
# Shared context object
# ---------------------------------------------------------------------------


@dataclass
class TriggerCtx:
    """Per-deploy trigger context (orchestrator-owned, trigger-read-only).

    Carries the pieces a trigger needs: SSH session handle, screen name,
    console baseline, and project-root / target for subprocess invocations.
    """

    # mcp_ssh session handle (optional — manual/daemon-without-ssh may not need)
    session_mgr: Any = None
    session_id: str | None = None
    screen_name: str = "gmod"
    # console.log baseline offset (byte) the orchestrator captured in preflight
    console_offset: int = 0
    # repo root (tools/ parent) — for invoking stage.py / apply_daemon.py
    project_root: str = ""
    target: str = "test"
    # populated by shim/rcon triggers when they resolve the current map name
    current_map: str | None = None
    # generic scratch (triggers may stash loop state, e.g. last pending path)
    extra: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class MapChangeTrigger(Protocol):
    """Abstract map-change trigger.

    Implementations expose two operations:

    - ``trigger(ctx)``: perform whatever causes the map to change
      (inject a console command, call changelevel over RCON, or nothing for
      manual).
    - ``wait_release(ctx, timeout_s) -> bool``: block until the new code is
      live (``True``) or the timeout elapses (``False``). Returning ``False``
      is treated as a hot-reload failure by the orchestrator.
    """

    name: str

    def trigger(self, ctx: TriggerCtx) -> None:  # pragma: no cover - protocol
        ...

    def wait_release(self, ctx: TriggerCtx, timeout_s: float) -> bool:  # pragma: no cover
        ...


# ---------------------------------------------------------------------------
# DaemonTrigger (default) — reuse ST4 stage.py + apply_daemon.py
# ---------------------------------------------------------------------------


class DaemonTrigger:
    """Default trigger: rely on the ST4 shadow + apply_daemon pipeline.

    The actual staging (``stage.py``) and shadow→live rsync (``apply_daemon.py``)
    are invoked by the orchestrator's ``hotreload_stage`` step; this trigger's
    job is only to:

    - ``trigger``: write ``data/hotreload/ready.txt`` via SSH (srcds is expected
      to already be mid-map-change; if not, the daemon still merges on next
      natural changelevel). When no SSH session is available this is a no-op
      (caller is expected to have triggered the map change out-of-band).
    - ``wait_release``: poll ``<flag_dir>/done.txt`` and ``<flag_dir>/HOLD_TIMEOUT``
      over SSH. ``done.txt`` present → released; ``HOLD_TIMEOUT`` present → fail.

    ``flag_dir`` is resolved relative to the remote live root; default
    ``data/hotreload`` (kept generic; policy may override via
    ``Hotreload.shim.flag_subdir`` but daemon path is conventionally fixed).
    """

    name = "daemon"

    def __init__(self, policy: dict[str, Any], flag_subdir: str = "data/hotreload") -> None:
        self._policy = policy
        self._flag_subdir = flag_subdir.strip("/")

    def _flag_remote_root(self, ctx: TriggerCtx) -> str:
        """Resolve ``<remote_root>/<flag_subdir>`` best-effort via policy."""
        # RemoteTargets.<target>.Root is the live garrysmod dir on the server.
        target = ctx.target or self._policy.get("DefaultRemoteTarget", "test")
        tgt = (self._policy.get("RemoteTargets") or {}).get(target, {})
        root = (tgt.get("Root") or "").rstrip("/")
        if not root:
            root = "/data/garrysmod"  # fallback; orchestrator warnings cover misconfig
        return f"{root}/{self._flag_subdir}"

    def trigger(self, ctx: TriggerCtx) -> None:
        """Signal srcds / the daemon that a map change is in flight.

        For the daemon strategy the map change itself is driven by the srcds
        schedule (or an operator). Here we only ensure the flag dir exists so
        the daemon can write ready/done. No-op if there is no SSH session.
        """
        if ctx.session_mgr is None or ctx.session_id is None:
            return
        flag_dir = self._flag_remote_root(ctx)
        try:
            ctx.session_mgr.exec(
                ctx.session_id,
                f"mkdir -p '{flag_dir}' 2>/dev/null || true",
                timeout=15,
            )
        except Exception:  # noqa: BLE001 — best-effort; daemon is robust to missing dir
            pass

    def wait_release(self, ctx: TriggerCtx, timeout_s: float) -> bool:
        """Poll for ``done.txt`` (success) or ``HOLD_TIMEOUT`` (fail) over SSH.

        If there is no SSH session (e.g. the orchestrator is running stage+daemon
        locally on the server), return ``True`` immediately — the daemon writes
        ``done.txt`` atomically and srcds consumes it without orchestrator polling.
        """
        if ctx.session_mgr is None or ctx.session_id is None:
            return True
        flag_dir = self._flag_remote_root(ctx)
        deadline = time.monotonic() + timeout_s
        poll = 2.0
        while time.monotonic() < deadline:
            try:
                res = ctx.session_mgr.exec(
                    ctx.session_id,
                    f"test -f '{flag_dir}/done.txt' && echo DONE"
                    f" || (test -f '{flag_dir}/HOLD_TIMEOUT' && echo HOLD || echo WAIT)",
                    timeout=15,
                )
                out = (res.get("stdout") or "").strip().splitlines()
                if "DONE" in out:
                    return True
                if "HOLD" in out:
                    return False
            except Exception:  # noqa: BLE001 — transient SSH; retry until deadline
                pass
            time.sleep(poll)
        return False


# ---------------------------------------------------------------------------
# ShimTrigger — generic hotreload-shim addon (e.g. changeNow-based)
# ---------------------------------------------------------------------------


# default Lua-error signature (shared across triggers that read console)
_LUA_ERROR_RE = re.compile(r"Lua Error|ERROR:\s*sv_|lua/errors|attempt to index")


class ShimTrigger:
    """Trigger for servers running a hotreload shim addon in their gamemode.

    The shim is expected to:
      - intercept a Lua changelevel command (``shim.changenow_cmd``, default
        ``lua_run changeNow(engine.ActiveGamemode(), game.GetMap())``);
      - log ``[<prefix>] <ok_marker>`` on success;
      - log ``[<prefix>] <fail_marker>`` on explicit abort (e.g. HOLD_TIMEOUT).

    ``prefix`` / ``ok_marker`` / ``fail_marker`` / ``changenow_cmd`` come from
    ``policy['Hotreload']['shim']`` — all generic names, not tied to a specific
    project's shim.
    """

    name = "shim"

    def __init__(
        self,
        policy: dict[str, Any],
        *,
        prefix: str = "[hotreload]",
        ok_marker: str = "sync done",
        fail_marker: str = "HOLD_TIMEOUT",
        changenow_cmd: str = "lua_run changeNow(engine.ActiveGamemode(), game.GetMap())",
    ) -> None:
        self._policy = policy
        self._prefix = prefix
        self._ok_marker = ok_marker
        self._fail_marker = fail_marker
        self._changenow_cmd = changenow_cmd

    # full marker strings used for case-insensitive console matching
    @property
    def _ok_full(self) -> str:
        return f"{self._prefix} {self._ok_marker}".strip()

    @property
    def _fail_full(self) -> str:
        return f"{self._prefix} {self._fail_marker}".strip()

    def trigger(self, ctx: TriggerCtx) -> None:
        if ctx.session_mgr is None or ctx.session_id is None:
            raise RuntimeError("shim trigger requires an active SSH/screen session")
        # imported lazily so the module is import-safe without mcp_ssh on path
        from mcp_ssh.screen_helper import screen_send  # type: ignore[import-not-found]

        screen_send(
            ctx.session_mgr, ctx.session_id, self._changenow_cmd,
            screen_name=ctx.screen_name,
        )

    def wait_release(self, ctx: TriggerCtx, timeout_s: float) -> bool:
        if ctx.session_mgr is None or ctx.session_id is None:
            raise RuntimeError("shim trigger requires an active SSH/screen session")
        from mcp_ssh.console_reader import console_read  # type: ignore[import-not-found]

        deadline = time.monotonic() + timeout_s
        baseline = ctx.console_offset
        ok_lower = self._ok_full.lower()
        fail_lower = self._fail_full.lower()
        while time.monotonic() < deadline:
            time.sleep(2.0)
            cr = console_read(ctx.session_mgr, ctx.session_id, offset=baseline)
            content = cr.get("content", "")
            baseline = cr.get("new_offset", baseline)
            if not content:
                continue
            saw_fail = False
            saw_ok = False
            for ln in content.splitlines():
                stripped = ln.strip()
                if not stripped:
                    continue
                low = stripped.lower()
                if fail_lower in low:
                    saw_fail = True
                    break
                if ok_lower in low:
                    saw_ok = True
                if _LUA_ERROR_RE.search(stripped):
                    # treat Lua errors as release-failure (same as orchestrator did)
                    saw_fail = True
                    break
            if saw_ok and not saw_fail:
                ctx.console_offset = baseline
                return True
            if saw_fail:
                ctx.console_offset = baseline
                return False
        ctx.console_offset = baseline
        return False


# ---------------------------------------------------------------------------
# RconTrigger — changelevel + wait for map name change
# ---------------------------------------------------------------------------


class RconTrigger:
    """Trigger via RCON ``changelevel <map>`` and wait for the map to change.

    This trigger does not depend on a shim addon; it simply asks srcds to
    changelevel to the current map (forcing a reload) and polls the map name
    until it reports the same map (i.e. the change completed) or the timeout
    elapses.

    ``rcon_cmd`` defaults to ``changelevel <current_map>``; override via
    ``policy['Hotreload']['rcon']['changelevel_cmd']``.
    """

    name = "rcon"

    def __init__(
        self,
        policy: dict[str, Any],
        *,
        changelevel_cmd: str | None = None,
        poll_seconds: float = 2.0,
    ) -> None:
        self._policy = policy
        self._changelevel_cmd = changelevel_cmd
        self._poll = poll_seconds

    def _map_name(self, ctx: TriggerCtx) -> str | None:
        if ctx.session_mgr is None or ctx.session_id is None:
            return None
        try:
            from mcp_ssh.screen_helper import screen_buffer  # type: ignore[import-not-found]
        except Exception:  # noqa: BLE001
            return None
        try:
            buf = screen_buffer(ctx.session_mgr, ctx.session_id, screen_name=ctx.screen_name)
            text = buf.get("buffer", "")
        except Exception:  # noqa: BLE001
            return None
        # srcds status line: "map     : <name>"
        m = re.search(r"^\s*map\s*:\s*(\S+)", text, re.MULTILINE | re.IGNORECASE)
        return m.group(1) if m else None

    def trigger(self, ctx: TriggerCtx) -> None:
        if ctx.session_mgr is None or ctx.session_id is None:
            raise RuntimeError("rcon trigger requires an active SSH/screen session")
        from mcp_ssh.screen_helper import screen_send  # type: ignore[import-not-found]

        current = ctx.current_map or self._map_name(ctx) or ""
        ctx.current_map = current or None
        cmd = self._changelevel_cmd or (f"changelevel {current}" if current else "changelevel")
        screen_send(ctx.session_mgr, ctx.session_id, cmd, screen_name=ctx.screen_name)

    def wait_release(self, ctx: TriggerCtx, timeout_s: float) -> bool:
        """Wait until the map name is back to the pre-trigger map (reload done).

        After ``changelevel <map>`` srcds unloads + reloads the same map; the
        poll returns once the status line again reports that map name. If we
        never knew the pre-trigger map, fall back to a fixed poll window.
        """
        target_map = ctx.current_map
        if not target_map:
            # no baseline map: just wait the full timeout, assume the operator
            # knows what they are doing (best-effort)
            time.sleep(min(timeout_s, 10.0))
            return True
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            time.sleep(self._poll)
            current = self._map_name(ctx)
            if current and current.lower() == target_map.lower():
                return True
        return False


# ---------------------------------------------------------------------------
# ManualTrigger — operator changes the map by hand
# ---------------------------------------------------------------------------


class ManualTrigger:
    """No-op trigger: prints a hint, the operator changes the map manually.

    ``wait_release`` returns ``True`` immediately (there is nothing to wait on
    from the orchestrator's side; the operator controls timing).
    """

    name = "manual"

    def __init__(self, policy: dict[str, Any] | None = None) -> None:
        self._policy = policy or {}

    def trigger(self, ctx: TriggerCtx) -> None:
        hint = (
            "[hotreload] manual trigger: change the map on the server now "
            "(e.g. `changelevel <map>` in srcds console or rcon). The staged "
            "shadow will be merged into live by apply_daemon during the "
            "map-change window."
        )
        print(hint)

    def wait_release(self, ctx: TriggerCtx, timeout_s: float) -> bool:
        # Nothing to poll — operator-driven. Report released.
        return True


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def make_trigger(policy: dict[str, Any]) -> MapChangeTrigger:
    """Pick a ``MapChangeTrigger`` per ``policy['Hotreload']['trigger']``.

    Defaults to :class:`DaemonTrigger` when ``Hotreload`` is absent or
    ``trigger`` is unset, matching the ST4 baseline (stage + apply_daemon
    are installed by this profile).

    ``policy['Hotreload']`` shape (see policy.yaml.example):

        Hotreload:
          trigger: daemon   # daemon | shim | rcon | manual
          shim:             # used only when trigger=shim
            prefix: "[hotreload]"
            ok_marker: "sync done"
            fail_marker: "HOLD_TIMEOUT"
            flag_subdir: "data/hotreload"
            changenow_cmd: "lua_run changeNow(engine.ActiveGamemode(), game.GetMap())"
          rcon:             # used only when trigger=rcon
            changelevel_cmd: null   # null → derive from current map
            poll_seconds: 2.0
    """
    hot = policy.get("Hotreload") or {}
    kind = str(hot.get("trigger") or "daemon").strip().lower()
    shim_cfg = hot.get("shim") or {}

    if kind == "daemon":
        flag_subdir = str(shim_cfg.get("flag_subdir") or "data/hotreload")
        return DaemonTrigger(policy, flag_subdir=flag_subdir)

    if kind == "shim":
        return ShimTrigger(
            policy,
            prefix=str(shim_cfg.get("prefix") or "[hotreload]"),
            ok_marker=str(shim_cfg.get("ok_marker") or "sync done"),
            fail_marker=str(shim_cfg.get("fail_marker") or "HOLD_TIMEOUT"),
            changenow_cmd=str(
                shim_cfg.get("changenow_cmd")
                or "lua_run changeNow(engine.ActiveGamemode(), game.GetMap())"
            ),
        )

    if kind == "rcon":
        rcon_cfg = hot.get("rcon") or {}
        cmd = rcon_cfg.get("changelevel_cmd")
        return RconTrigger(
            policy,
            changelevel_cmd=str(cmd) if cmd else None,
            poll_seconds=float(rcon_cfg.get("poll_seconds") or 2.0),
        )

    if kind == "manual":
        return ManualTrigger(policy)

    raise ValueError(
        f"Unknown Hotreload.trigger='{kind}' (expected: daemon|shim|rcon|manual)"
    )
