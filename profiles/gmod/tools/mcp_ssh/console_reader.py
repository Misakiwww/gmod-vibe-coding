"""
srcds console.log incremental reader.

Reads the server's console.log file from a tracked byte offset so
callers can tail the log without re-reading the whole file each time.

Default console.log paths are generic placeholders (real paths depend on your
deployment). Override per-call via the ``console_path`` arg, or pre-populate
``_CONSOLE_PATHS`` from your policy/CLI at startup. See ``tools/server-sync/
policy.yaml`` for how server roots are configured.
"""

from __future__ import annotations

import logging
from .session_manager import SessionManager

logger = logging.getLogger(__name__)

# Default console.log paths per alias. Generic placeholders — override via
# console_path arg or populate from policy at startup. Real test/prod roots
# vary per deployment (see server-sync policy.yaml RemoteTargets.*.Root).
_CONSOLE_PATHS: dict[str, str] = {
    "testserver": "/data/my-test-server/garrysmod/console.log",
    "prodserver": "/data/my-prod-server/garrysmod/console.log",
}

# Per-session offset tracking: session_id -> byte_offset
_offsets: dict[str, int] = {}


def _resolve_path(alias: str, custom_path: str | None) -> str:
    if custom_path:
        return custom_path
    return _CONSOLE_PATHS.get(alias, "console.log")


def console_read(
    session_mgr: SessionManager,
    session_id: str,
    offset: int | None = None,
    max_bytes: int = 65536,
    alias: str | None = None,
    console_path: str | None = None,
) -> dict:
    """Read new content from srcds console.log.

    Args:
        session_mgr: Session manager.
        session_id: Active SSH session ID.
        offset: Byte offset to start reading from.  If ``None``, use
            the last tracked offset for this session (or 0 if unknown).
        max_bytes: Maximum bytes to read (clamped to 256 KiB).
        alias: Server alias (used to resolve default log path).
        console_path: Explicit path to console.log (bypasses alias
            lookup).

    Returns:
        ``{"content": str, "offset": int, "new_offset": int,
          "truncated": bool}``
    """
    if alias is None:
        # Try to infer alias from the session manager
        sessions = session_mgr.list_sessions()
        for s in sessions:
            if s["session_id"] == session_id:
                alias = s.get("alias", "testserver")
                break
        if alias is None:
            alias = "testserver"

    path = _resolve_path(alias, console_path)
    max_bytes = min(max_bytes, 262144)  # 256 KiB cap

    # Validate custom remote paths against the session manager's path validator
    if console_path and session_mgr.path_validator and session_mgr.path_validator.has_remote_rules:
        allowed, reason = session_mgr.path_validator.check_remote(console_path)
        if not allowed:
            raise ValueError(f"Console path denied: {reason}")

    # Determine starting offset
    if offset is None:
        offset = _offsets.get(session_id, 0)

    # Read from offset
    cmd = (
        f"dd if={path} bs=1 skip={offset} count={max_bytes} 2>/dev/null; "
        f"echo '[MCP-MARKER]'; stat -c %s {path} 2>/dev/null || echo '0'"
    )
    result = session_mgr.exec(session_id, cmd, timeout=15)

    stdout = result.get("stdout", "")
    marker = "[MCP-MARKER]"
    if marker in stdout:
        parts = stdout.split(marker, 1)
        content = parts[0]
        try:
            file_size = int(parts[1].strip())
        except (ValueError, IndexError):
            file_size = offset + len(content.encode("utf-8"))
    else:
        content = stdout
        file_size = offset + len(content.encode("utf-8"))

    truncated = len(content.encode("utf-8")) >= max_bytes
    new_offset = file_size

    # Persist offset for next call
    _offsets[session_id] = new_offset

    return {
        "content": content,
        "offset": offset,
        "new_offset": new_offset,
        "truncated": truncated,
    }


def console_reset(session_id: str):
    """Reset the tracked offset for *session_id* back to 0."""
    _offsets.pop(session_id, None)


def console_seek(session_id: str, offset: int):
    """Manually set the tracked offset for *session_id*."""
    _offsets[session_id] = max(0, offset)
