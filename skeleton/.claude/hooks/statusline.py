#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Trellis StatusLine — project-level status display for Claude Code.

Reads Claude Code session JSON from stdin + Trellis task data from filesystem.
Outputs 1-2 lines:
  With active task:  [P1] Task title (status)  +  info line
  Without task:      info line only
Info line: model · ctx% · branch · duration · developer · tasks · rate limits
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import hashlib
import sys
import time
from pathlib import Path

# Fix: Windows Python defaults to GBK encoding, which corrupts UTF-8
# characters like the middle dot (·). Wrap stdout/stderr with UTF-8.
if sys.platform == "win32":
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, PermissionError, OSError):
        return ""


def _read_json(path: Path) -> dict:
    text = _read_text(path)
    if not text:
        return {}
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return {}


def _find_trellis_dir() -> Path | None:
    """Walk up from cwd to find .trellis/ directory."""
    current = Path.cwd()
    for parent in [current, *current.parents]:
        candidate = parent / ".trellis"
        if candidate.is_dir():
            return candidate
    return None


def _get_current_task(trellis_dir: Path, cc_data: dict) -> str | None:
    """Resolve the active task via the session pointer and format the task line.

    Source of truth: common.active_task (same as task.py / hooks), keyed by the
    stdin session_id. Degradation chain:
      session            -> "[P1] title (status)"            (current format)
      session-fallback   -> same line + yellow " src=fallback"
      stale pointer      -> task dir name + red " degraded"
      none / any error   -> None (no task line; info line still renders)
    """
    try:
        scripts_dir = trellis_dir / "scripts"
        if str(scripts_dir) not in sys.path:
            sys.path.insert(0, str(scripts_dir))
        from common.active_task import (  # type: ignore[import-not-found]
            resolve_active_task,
            resolve_task_ref,
        )

        active = resolve_active_task(trellis_dir.parent, cc_data, "claude")
        if active.source_type not in ("session", "session-fallback") or not active.task_path:
            return None

        if active.stale:
            task_name = Path(active.task_path).name
            return f"{task_name} \033[31mdegraded\033[0m"

        task_dir = resolve_task_ref(active.task_path, trellis_dir.parent)
        if task_dir is None:
            return None
        task_data = _read_json(task_dir / "task.json")
        if not task_data:
            return None

        title = task_data.get("title") or task_data.get("name") or "unknown"
        status = task_data.get("status", "unknown")
        priority = task_data.get("priority", "P2")
        line = f"\033[36m[{priority}]\033[0m {title} \033[33m({status})\033[0m"
        if active.source_type == "session-fallback":
            line += " \033[33msrc=fallback\033[0m"
        return line
    except Exception:
        return None


def _count_active_tasks(trellis_dir: Path) -> int:
    """Count non-archived task directories with valid task.json."""
    tasks_dir = trellis_dir / "tasks"
    if not tasks_dir.is_dir():
        return 0
    count = 0
    for d in tasks_dir.iterdir():
        if d.is_dir() and d.name != "archive" and (d / "task.json").is_file():
            count += 1
    return count


def _get_developer(trellis_dir: Path) -> str:
    content = _read_text(trellis_dir / ".developer")
    if not content:
        return "unknown"
    for line in content.splitlines():
        if line.startswith("name="):
            return line[5:].strip()
    return content.splitlines()[0].strip() or "unknown"


def _get_git_branch() -> str:
    try:
        result = subprocess.run(
            ["git", "branch", "--show-current"],
            capture_output=True, text=True, timeout=3,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""


def _format_ctx_size(size: int) -> str:
    if size >= 1_000_000:
        return f"{size // 1_000_000}M"
    if size >= 1_000:
        return f"{size // 1_000}K"
    return str(size)


def _format_duration(ms: int) -> str:
    secs = ms // 1000
    hours, remainder = divmod(secs, 3600)
    mins = remainder // 60
    if hours > 0:
        return f"{hours}h{mins}m"
    return f"{mins}m"


def _get_glm_quota(cc_data: dict, timeout: float = 4.0) -> str:
    """Append GLM Coding Plan quota (compact style) via the glm-quota-line CLI.

    glm-quota-line keeps its own TTL cache (2-5 min, per REFRESH_BANDS) in
    %LOCALAPPDATA%/glm-quota-line, so the frequent status-line refreshes here
    read a local JSON file rather than hitting the network each time. The CC
    session JSON is forwarded on stdin the same way Claude Code itself does,
    so model/session scoping stays correct. Returns "" (segment hidden) on any
    failure so the rest of the status line still renders.
    """
    exe = shutil.which("glm-quota-line")
    if not exe:
        return ""
    try:
        if sys.platform == "win32":
            # npm's .cmd shim must go through cmd.exe
            proc = subprocess.run(
                f'"{exe}" --style compact',
                input=json.dumps(cc_data),
                capture_output=True, text=True, timeout=timeout, shell=True,
            )
        else:
            proc = subprocess.run(
                [exe, "--style", "compact"],
                input=json.dumps(cc_data),
                capture_output=True, text=True, timeout=timeout,
            )
        out = proc.stdout.strip()
        return out.splitlines()[0] if out else ""
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return ""


def _cache_ctx_session(cc_data: dict) -> None:
    """Persist context-window fill to a per-session cache file.

    The compact-reminder hook (UserPromptSubmit, inject-workflow-state.py)
    cannot read cc_data — ``context_window`` is StatusLine-only stdin data.
    This bridges it: the reminder hook reads this cache to key its /compact
    nudge on real ctx tokens (used_percentage × context_window_size) instead
    of a byte-growth proxy. Per-session file (md5 of session_id) avoids
    cross-session collision. Fail-safe — never breaks statusline.
    """
    try:
        sid = (
            cc_data.get("session_id")
            or cc_data.get("sessionId")
            or cc_data.get("sessionID")
        )
        if not sid or not isinstance(sid, str):
            return
        cw = cc_data.get("context_window", {}) or {}
        pct = int(cw.get("used_percentage") or 0)
        size = int(cw.get("context_window_size") or 0)
        used = round(pct * size / 100)
        h = hashlib.md5(sid.encode("utf-8")).hexdigest()[:12]
        cache_dir = Path.home() / ".claude" / "cache" / "ctx"
        cache_dir.mkdir(parents=True, exist_ok=True)
        payload = {"ctx_pct": pct, "ctx_size": size, "used_tokens": used, "ts": time.time()}
        (cache_dir / f"ctx-{h}.json").write_text(json.dumps(payload), encoding="utf-8")
    except Exception:
        pass


def main() -> None:
    # Read Claude Code session JSON from stdin
    try:
        cc_data = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, ValueError):
        cc_data = {}

    trellis_dir = _find_trellis_dir()
    SEP = " \033[90m·\033[0m "

    # --- Trellis data ---
    task_line = _get_current_task(trellis_dir, cc_data) if trellis_dir else None
    dev = _get_developer(trellis_dir) if trellis_dir else ""
    task_count = _count_active_tasks(trellis_dir) if trellis_dir else 0

    # --- CC session data ---
    model = cc_data.get("model", {}).get("display_name", "?")
    ctx_pct = int(cc_data.get("context_window", {}).get("used_percentage") or 0)
    ctx_size = _format_ctx_size(cc_data.get("context_window", {}).get("context_window_size") or 0)
    _cache_ctx_session(cc_data)  # bridge ctx fill → compact-reminder hook (UserPromptSubmit)
    duration = _format_duration(cc_data.get("cost", {}).get("total_duration_ms") or 0)
    branch = _get_git_branch()

    # Avoid "Opus 4.6 (1M context) (1M)"
    if re.search(r"\d+[KMG]\b", model, re.IGNORECASE):
        model_label = model
    else:
        model_label = f"{model} ({ctx_size})"

    # Context % with color
    if ctx_pct >= 90:
        ctx_color = "\033[31m"
    elif ctx_pct >= 70:
        ctx_color = "\033[33m"
    else:
        ctx_color = "\033[32m"

    # Build info line: model · ctx · branch · duration · dev · tasks [· rate limits]
    parts = [
        model_label,
        f"ctx {ctx_color}{ctx_pct}%\033[0m",
    ]
    if branch:
        parts.append(f"\033[35m{branch}\033[0m")
    parts.append(duration)
    if dev:
        parts.append(f"\033[32m{dev}\033[0m")
    if task_count:
        parts.append(f"{task_count} task(s)")

    five_hr = cc_data.get("rate_limits", {}).get("five_hour", {}).get("used_percentage")
    if five_hr is not None:
        parts.append(f"5h {int(five_hr)}%")
    seven_day = cc_data.get("rate_limits", {}).get("seven_day", {}).get("used_percentage")
    if seven_day is not None:
        parts.append(f"7d {int(seven_day)}%")

    # GLM Coding Plan quota (5h / week / MCP) — already ANSI-colored by the CLI
    glm_segment = _get_glm_quota(cc_data)
    if glm_segment:
        parts.append(glm_segment)

    info_line = SEP.join(parts)

    # Output: task line (only if active) + info line
    if task_line:
        print(task_line)
    print(info_line)


if __name__ == "__main__":
    main()
