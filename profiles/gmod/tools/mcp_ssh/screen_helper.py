"""
Screen session interaction helpers.

Provides tools to send commands to and read output from GNU Screen
sessions running srcds on remote servers.

Common srcds screen conventions:
  - test server:  ``screen -S gmod``  (fixed name)
  - prod server:  dynamically named, e.g. ``<pid>.tty1.<host>``
  - hotreload daemon: ``screen -S hotreload``
"""

from __future__ import annotations

import re
import logging

from .session_manager import SessionManager

logger = logging.getLogger(__name__)

_HARDCOPY_TMP = "/tmp/mcp-screen-dump.txt"


def screen_list(session_mgr: SessionManager, session_id: str) -> list[dict]:
    """List active screen sessions on the remote host.

    Returns list of ``{"name": str, "pid": str, "status": str}``.
    """
    result = session_mgr.exec(
        session_id,
        "screen -ls 2>&1 || echo 'NO_SCREEN'",
    )
    stdout = result.get("stdout", "")
    if "NO_SCREEN" in stdout or "No Sockets found" in stdout:
        return []

    sessions: list[dict] = []
    # Parse lines like: "\t2755407.gmod\t(07/05/2026 01:16:24 PM)\t(Detached)"
    # screen -ls emits two paren groups (date + status); we want the last one.
    for line in stdout.splitlines():
        m = re.match(r"^\s*(\d+)\.(\S+)\s+.*\(([A-Za-z]+)\)\s*$", line)
        if m:
            sessions.append({
                "pid": m.group(1),
                "name": m.group(2),
                "status": m.group(3).lower(),
            })
    return sessions


def screen_send(
    session_mgr: SessionManager,
    session_id: str,
    command: str,
    screen_name: str = "gmod",
) -> dict:
    """Inject a keystroke into a remote screen session.

    Uses ``screen -S <name> -p 0 -X stuff "<cmd>\\n"``.

    Returns ``{"sent": str, "screen": str}``.
    """
    escaped = command.replace('"', '\\"')
    payload = f'screen -S {screen_name} -p 0 -X stuff "{escaped}\\n"'
    session_mgr.exec(session_id, payload, timeout=10)
    logger.info("Sent to screen %s: %s", screen_name, command)
    return {"sent": command, "screen": screen_name}


def screen_buffer(
    session_mgr: SessionManager,
    session_id: str,
    screen_name: str = "gmod",
    max_lines: int = 200,
) -> dict:
    """Read the visible content of a remote screen session.

    Uses ``screen -X hardcopy`` to dump the current buffer to a temp
    file, then ``tail`` to read it.

    Returns ``{"buffer": str, "lines": int, "screen": str}``.
    """
    # Step 1: write hardcopy
    dump_cmd = (
        f'screen -S {screen_name} -p 0 -X hardcopy {_HARDCOPY_TMP}'
    )
    session_mgr.exec(session_id, dump_cmd, timeout=10)

    # Step 2: read the dump (tail from the end)
    read_cmd = f"tail -n {max_lines} {_HARDCOPY_TMP} 2>/dev/null || echo '[EMPTY]'"
    result = session_mgr.exec(session_id, read_cmd, timeout=10)
    content = result.get("stdout", "")
    lines = len(content.splitlines())

    return {"buffer": content, "lines": lines, "screen": screen_name}
