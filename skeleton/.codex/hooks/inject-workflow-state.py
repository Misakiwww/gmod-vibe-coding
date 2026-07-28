#!/usr/bin/env python3
"""Trellis per-turn breadcrumb hook (UserPromptSubmit / BeforeAgent equivalent).

Runs on every user prompt. Resolves the active task through Trellis'
session-aware active task resolver and emits a short <workflow-state>
block reminding the main AI what task is active and its expected flow.

The emitted ``hookEventName`` field is platform-aware: most hosts expect
``UserPromptSubmit`` (Claude Code naming, also accepted by Cursor / Qoder /
CodeBuddy / Droid / Codex / Copilot wiring), but Gemini CLI 0.40.x renamed
its per-turn event to ``BeforeAgent`` and its schema validator rejects the
legacy name. ``_detect_platform`` picks the right value at runtime.
Breadcrumb text is pulled exclusively from workflow.md
[workflow-state:STATUS] tag blocks — workflow.md is the single source of
truth. There are no fallback dicts in this script: when workflow.md is
missing or a tag is absent, the breadcrumb degrades to a generic
"Refer to workflow.md for current step." line so users see (and fix)
the broken state instead of the hook silently masking it.

Shared across all hook-capable platforms (Claude, Cursor, Codex, Qoder,
CodeBuddy, Droid, Gemini, Copilot, Kiro). Kiro wires this via the CLI
custom agent's ``hooks.userPromptSubmit`` and the IDE ``.kiro.hook``
``promptSubmit`` event; its output branch emits a plain-text breadcrumb
(Kiro adds hook stdout directly to the conversation context). Written to
each platform's hooks directory via writeSharedHooks() at init time.

Silent exit 0 cases (no output):
  - No .trellis/ directory found (not a Trellis project)
  - task.json malformed or missing status
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

# Force UTF-8 on stdin/stdout/stderr on Windows. Default codepage there is
# cp936 / cp1252 / etc. — non-ASCII content (Chinese task names, prd snippets)
# both in stdin (hook payload from host CLI) and stdout (our emitted blocks)
# raises UnicodeDecodeError / UnicodeEncodeError. Equivalent to `python -X utf8`
# but applied per-stream so we don't depend on host CLI's command wiring.
if sys.platform.startswith("win"):
    import io as _io
    for _stream_name in ("stdin", "stdout", "stderr"):
        _stream = getattr(sys, _stream_name, None)
        if _stream is None:
            continue
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
            except Exception:
                pass
        elif hasattr(_stream, "detach"):
            try:
                setattr(sys, _stream_name, _io.TextIOWrapper(_stream.detach(), encoding="utf-8", errors="replace"))
            except Exception:
                pass
from typing import Optional


# Bootstrap notice for Codex while the session has no active task. Codex does not
# get the full SessionStart overview; this short reminder points the main session
# at the start skill once and leaves the per-turn state block compact.
CODEX_NO_TASK_BOOTSTRAP_NOTICE = """<trellis-bootstrap>
If you have not already loaded Trellis context this session, read the `trellis-start` skill once.
</trellis-bootstrap>"""


# ---------------------------------------------------------------------------
# CWD-robust Trellis root discovery (fixes hook-path-robustness for this hook)
# ---------------------------------------------------------------------------

def find_trellis_root(start: Path) -> Optional[Path]:
    """Walk up from start to find directory containing .trellis/.

    Handles CWD drift: subdirectory launches, monorepo packages, etc.
    Returns None if no .trellis/ found (silent no-op).
    """
    cur = start.resolve()
    while cur != cur.parent:
        if (cur / ".trellis").is_dir():
            return cur
        cur = cur.parent
    return None


# ---------------------------------------------------------------------------
# Active task discovery
# ---------------------------------------------------------------------------

def _detect_platform(input_data: dict) -> str | None:
    if isinstance(input_data.get("cursor_version"), str):
        return "cursor"
    env_map = {
        "CLAUDE_PROJECT_DIR": "claude",
        "CURSOR_PROJECT_DIR": "cursor",
        "CODEBUDDY_PROJECT_DIR": "codebuddy",
        "FACTORY_PROJECT_DIR": "droid",
        "GEMINI_PROJECT_DIR": "gemini",
        "QODER_PROJECT_DIR": "qoder",
        "KIRO_PROJECT_DIR": "kiro",
        "COPILOT_PROJECT_DIR": "copilot",
    }
    for env_name, platform in env_map.items():
        if os.environ.get(env_name):
            return platform
    script_parts = set(Path(sys.argv[0]).parts)
    if ".claude" in script_parts:
        return "claude"
    if ".cursor" in script_parts:
        return "cursor"
    if ".codex" in script_parts:
        return "codex"
    if ".gemini" in script_parts:
        return "gemini"
    if ".qoder" in script_parts:
        return "qoder"
    if ".codebuddy" in script_parts:
        return "codebuddy"
    if ".factory" in script_parts:
        return "droid"
    if ".kiro" in script_parts:
        return "kiro"
    return None


def _resolve_active_task(root: Path, input_data: dict):
    scripts_dir = root / ".trellis" / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    from common.active_task import resolve_active_task  # type: ignore[import-not-found]

    return resolve_active_task(root, input_data, platform=_detect_platform(input_data))


def get_active_task(root: Path, input_data: dict) -> Optional[tuple[str, str, str, str]]:
    """Return (task_id, status, phase, source) from the current active task.

    ``phase`` is the optional task.json sub-state field (design C-C1):
    "implementing" / "finishing"; missing or non-string → "" (legacy behavior).
    """
    active = _resolve_active_task(root, input_data)
    if not active.task_path:
        return None

    task_dir = Path(active.task_path)
    if not task_dir.is_absolute():
        task_dir = root / task_dir
    if active.stale:
        return task_dir.name, f"stale_{active.source_type}", "", active.source

    task_json = task_dir / "task.json"
    if not task_json.is_file():
        return None
    try:
        data = json.loads(task_json.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None

    task_id = data.get("id") or task_dir.name
    status = data.get("status", "")
    if not isinstance(status, str) or not status:
        return None
    phase = data.get("phase", "")
    if not isinstance(phase, str):
        phase = ""
    return task_id, status, phase, active.source


# ---------------------------------------------------------------------------
# Breadcrumb loading: parse workflow.md, fall back to hardcoded defaults
# ---------------------------------------------------------------------------

# Supports STATUS values with letters, digits, underscores, hyphens
# (so "in-review" / "blocked-by-team" work alongside "in_progress").
_TAG_RE = re.compile(
    r"\[workflow-state:([A-Za-z0-9_-]+)\]\s*\n(.*?)\n\s*\[/workflow-state:\1\]",
    re.DOTALL,
)

def load_breadcrumbs(root: Path) -> dict[str, str]:
    """Parse workflow.md for [workflow-state:STATUS] blocks.

    Returns {status: body_text}. workflow.md is the single source of
    truth — there are no fallback dicts in this script. Missing tags
    (or a missing/unreadable workflow.md) fall back to a generic line
    in build_breadcrumb so users see the broken state and fix
    workflow.md, rather than the hook silently masking the issue.
    """
    workflow = root / ".trellis" / "workflow.md"
    if not workflow.is_file():
        return {}
    try:
        content = workflow.read_text(encoding="utf-8")
    except OSError:
        return {}

    result: dict[str, str] = {}
    for match in _TAG_RE.finditer(content):
        status = match.group(1)
        body = match.group(2).strip()
        if body:
            result[status] = body
    return result


def _read_trellis_config(root: Path) -> dict:
    """Load .trellis/config.yaml via the bundled trellis_config helper.

    The helper lives in .trellis/scripts/common; the hook lives outside the
    scripts tree, so we extend sys.path before importing.
    """
    scripts_dir = root / ".trellis" / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    try:
        from common.trellis_config import read_trellis_config  # type: ignore[import-not-found]
    except Exception:
        return {}
    try:
        return read_trellis_config(root)
    except Exception:
        return {}


def _codex_mode_banner(config: dict) -> str:
    """Emit a `<codex-mode>` banner for the additionalContext payload.

    Reads `codex.dispatch_mode` from .trellis/config.yaml; defaults to
    `inline` when missing or invalid because Codex sub-agents run with
    `fork_turns="none"` isolation and can't inherit the parent session's
    task context. The banner makes the active mode explicit to Codex AI
    per turn, complementing the workflow-state body which is per-status.
    Mode tells AI which dispatch protocol to follow; workflow-state tells
    AI what step it's at.
    """
    mode = "inline"
    if isinstance(config, dict):
        codex_cfg = config.get("codex")
        if isinstance(codex_cfg, dict):
            cfg_mode = codex_cfg.get("dispatch_mode")
            if cfg_mode in ("inline", "sub-agent"):
                mode = cfg_mode
    if mode == "sub-agent":
        meaning = (
            "sub-agent: implement/check work defaults to Trellis sub-agents; "
            "the main session still coordinates, clarifies, updates specs, commits, and finishes."
        )
    else:
        meaning = (
            "inline: the main session implements/checks directly; "
            "do not dispatch implement/check sub-agents."
        )
    return f"<codex-mode>{meaning}</codex-mode>"


def resolve_breadcrumb_key(
    status: str,
    platform: str | None,
    config: dict,
    phase: str | None = None,
    templates: dict[str, str] | None = None,
) -> str:
    """Pick the breadcrumb tag key based on Codex dispatch_mode and task phase.

    Codex defaults to ``inline`` because sub-agents run with ``fork_turns="none"``
    isolation and can't inherit the parent session's task context. Users can
    opt into ``codex.dispatch_mode: sub-agent`` in ``.trellis/config.yaml``
    to use the parallel ``<status>-inline`` tag → ``<status>`` flip. Invalid
    or missing values fall back to inline.

    Non-codex platforms return the plain status unchanged.

    Phase sub-state (design C-C1): status == "in_progress" and task.json
    ``phase == "finishing"`` and the corresponding tag exists in workflow.md →
    ``finishing`` (Codex inline → ``finishing-inline``). Tag missing → fall
    back to ``in_progress[-inline]`` (= legacy behavior; build_breadcrumb
    handles further inline→plain fallback). Missing phase = legacy behavior.
    """
    base = status
    if platform == "codex":
        mode = "inline"
        if isinstance(config, dict):
            codex_cfg = config.get("codex")
            if isinstance(codex_cfg, dict):
                cfg_mode = codex_cfg.get("dispatch_mode")
                if cfg_mode in ("inline", "sub-agent"):
                    mode = cfg_mode
        base = f"{status}-inline" if mode == "inline" else status

    if status == "in_progress" and phase == "finishing":
        candidate = "finishing-inline" if base.endswith("-inline") else "finishing"
        if templates and candidate in templates:
            return candidate
        # finishing tag 缺失 → 逐级回退 in_progress[-inline]（即 base）
    return base


def build_breadcrumb(
    task_id: Optional[str],
    status: str,
    templates: dict[str, str],
    source: str | None = None,
    breadcrumb_key: str | None = None,
) -> str:
    """Build the <workflow-state>...</workflow-state> block.

    - Known status (tag present in workflow.md) → detailed template body
    - Unknown status (no tag, or workflow.md missing) → generic
      "Refer to workflow.md for current step." line
    - `no_task` pseudo-status (task_id is None) → header omits task info
    """
    lookup_key = breadcrumb_key or status
    body = templates.get(lookup_key)
    if body is None and lookup_key != status:
        body = templates.get(status)
    if body is None:
        body = "Refer to workflow.md for current step."
    header = f"Status: {status}" if task_id is None else f"Task: {task_id} ({status})"
    return f"<workflow-state>\n{header}\n{body}\n</workflow-state>"


_COMPACT_MARKER = b'"isCompactSummary"'


def _last_compact_end_offset(transcript: str) -> int:
    """Return the byte offset *immediately after* the last compact-summary
    jsonl line in ``transcript`` (i.e. where post-compact growth starts), or
    0 if no compact marker exists.

    Claude Code's ``/compact`` does NOT shrink the transcript .jsonl — it
    appends a special user line whose JSON carries ``"isCompactSummary": true``
    (note: spacing varies between ``": true"`` and ``":true``). We search the
    raw bytes for the stable key ``"isCompactSummary"`` rather than parse JSON,
    so a single corrupt line cannot abort the scan.

    Reverse chunked scan so we never read the whole large file: compact
    summaries are usually near the tail, and we only need the *last* one.
    Overlap by len(marker)+32 bytes so a marker straddling a chunk boundary
    is still caught. Fail-open: any I/O / parse error → 0 (treat as
    never-compacted, full size used as baseline)."""
    try:
        fsize = os.path.getsize(transcript)
    except OSError:
        return 0
    chunk = 262144  # 256 KiB
    overlap = len(_COMPACT_MARKER) + 64
    pos = fsize
    found_at = -1
    try:
        with open(transcript, "rb") as fh:
            while pos > 0:
                read_start = max(0, pos - chunk)
                fh.seek(read_start)
                block = fh.read(pos - read_start)
                idx = block.rfind(_COMPACT_MARKER)
                if idx != -1:
                    found_at = read_start + idx
                    break
                if read_start == 0:
                    break
                pos = read_start + overlap  # re-scan the overlap next iter
    except OSError:
        return 0
    if found_at < 0:
        return 0
    # Found the marker mid-line; advance to the END of its jsonl line
    # (the byte after the trailing newline). Growth-since-compact starts there.
    try:
        with open(transcript, "rb") as fh:
            fh.seek(found_at)
            line_end = fh.readline()  # reads to and including the next \n
        end = found_at + len(line_end)
        if end > fsize:
            end = fsize
        return end
    except OSError:
        return 0


def _read_ctx_cache(data: dict, max_age_s: float = 180.0) -> Optional[dict]:
    """Read per-session ctx fill cached by statusline.py (``_cache_ctx_session``).

    UserPromptSubmit stdin does NOT carry ``context_window`` — that is
    StatusLine-only data. statusline.py bridges it by writing a per-session
    cache file (md5 of session_id) on each render; we read the same session
    here so the compact nudge keys on real ctx tokens
    (used_percentage × context_window_size) instead of a byte-growth proxy.
    Returns the cache dict, or None when missing/stale/parse error (fail-open)."""
    try:
        sid = data.get("session_id") or data.get("sessionId") or data.get("sessionID")
        if not sid or not isinstance(sid, str):
            return None
        h = hashlib.md5(sid.encode("utf-8")).hexdigest()[:12]
        f = Path.home() / ".claude" / "cache" / "ctx" / f"ctx-{h}.json"
        if not f.is_file():
            return None
        d = json.loads(f.read_text(encoding="utf-8"))
        if time.time() - float(d.get("ts", 0)) > max_age_s:
            return None  # stale — no recent statusline render
        return d
    except Exception:
        return None


def _compact_threshold_reminder(data: dict) -> str:
    """Append a one-line /compact reminder so the model archives key
    conclusions to task artifacts before the next ``/compact``.

    Primary signal (accurate): real ctx tokens bridged from statusline.py's
    per-session cache (UserPromptSubmit can't see ``context_window`` itself).
    Fires when ``used_tokens ≥ TRELLIS_COMPACT_TOKENS`` (default 300000).

    Fallback (when cache unavailable — no recent statusline render, StatusLine
    hook disabled, non-Claude platform): transcript byte-growth proxy,
    ``getsize(transcript) - last_compact_end_offset`` ≥ ``TRELLIS_COMPACT_THRESHOLD``
    (default 1600000 bytes). Reset-aware (subtracts last compact-summary marker
    offset) so the count genuinely resets ~0 right after a ``/compact``.

    Probe-based + fail-open: missing data / read error / sub-threshold → empty
    string. TRELLIS_HOOKS=0 short-circuits main()."""
    # --- Primary: real ctx tokens (bridged from statusline.py) ---
    tokens_env = os.environ.get("TRELLIS_COMPACT_TOKENS")
    try:
        token_threshold = int(tokens_env) if tokens_env else 300_000
    except ValueError:
        token_threshold = 300_000
    ctx = _read_ctx_cache(data)
    if ctx is not None:
        used = int(ctx.get("used_tokens") or 0)
        pct = int(ctx.get("ctx_pct") or 0)
        if used < token_threshold:
            return ""
        used_k = used // 1000
        thr_k = token_threshold // 1000
        return (
            f"\ncontext window ≈{used_k}K token（{pct}%）≥ 阈值（{thr_k}K token）；"
            f"先落盘关键结论到 task 工件再 /compact。"
        )
    # --- Fallback: transcript byte-growth proxy ---
    threshold_env = os.environ.get("TRELLIS_COMPACT_THRESHOLD")
    try:
        threshold = int(threshold_env) if threshold_env else 1_600_000
    except ValueError:
        threshold = 1_600_000
    transcript = data.get("transcript_path")
    if not transcript:
        return ""
    try:
        size = os.path.getsize(transcript)
    except OSError:
        return ""
    growth = size - _last_compact_end_offset(transcript)
    if growth < threshold:
        return ""
    growth_kb = growth // 1024
    threshold_kb = threshold // 1024
    # Fallback wording flags that this is the proxy, not the live ctx size.
    return f"\n[ctx 缓存不可用·字节代理] transcript 增长 ≈{growth_kb}K ≥ {threshold_kb}K；先落盘关键结论到 task 工件再 /compact。"


# ---------------------------------------------------------------------------
# Entry
# ---------------------------------------------------------------------------

def main() -> int:
    if os.environ.get("TRELLIS_HOOKS") == "0" or os.environ.get("TRELLIS_DISABLE_HOOKS") == "1":
        return 0

    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        data = {}

    cwd_str = data.get("cwd") or os.getcwd()
    cwd = Path(cwd_str)

    root = find_trellis_root(cwd)
    if root is None:
        return 0  # not a Trellis project

    templates = load_breadcrumbs(root)
    platform = _detect_platform(data)
    config = _read_trellis_config(root)
    task = get_active_task(root, data)
    if task is None:
        # No active task — still emit a breadcrumb nudging AI toward
        # trellis-brainstorm + task.py create when user describes real work.
        no_task_key = resolve_breadcrumb_key("no_task", platform, config)
        breadcrumb = build_breadcrumb(
            None, "no_task", templates, breadcrumb_key=no_task_key
        )
    else:
        task_id, status, phase, source = task
        status_key = resolve_breadcrumb_key(
            status, platform, config, phase=phase, templates=templates
        )
        source_for_breadcrumb = None if platform == "codex" else source
        breadcrumb = build_breadcrumb(
            task_id, status, templates, source_for_breadcrumb, breadcrumb_key=status_key
        )
    if platform == "codex":
        parts: list[str] = []
        if task is None:
            parts.append(CODEX_NO_TASK_BOOTSTRAP_NOTICE)
        parts.append(_codex_mode_banner(config))
        parts.append(breadcrumb)
        breadcrumb = "\n\n".join(parts)

    # PR-D item 2: append compact-threshold reminder when transcript size
    # exceeds the compact threshold (fail-open; no-op on platforms without
    # transcript_path or when sub-threshold).
    breadcrumb += _compact_threshold_reminder(data)

    # Kiro (CLI userPromptSubmit / IDE promptSubmit) adds a hook's stdout
    # directly to the conversation context — no JSON envelope. Emit the bare
    # breadcrumb text. Conditionally isolated: all other platforms keep the
    # hookSpecificOutput JSON path below unchanged.
    if platform == "kiro":
        print(breadcrumb)
        return 0

    # Gemini CLI 0.40.x rejects "UserPromptSubmit" — its per-turn event is
    # named "BeforeAgent". Other platforms (Claude/Cursor/Qoder/CodeBuddy/
    # Droid/Codex/Copilot) accept the original Claude-style name.
    hook_event_name = (
        "BeforeAgent" if platform == "gemini" else "UserPromptSubmit"
    )

    output = {
        "hookSpecificOutput": {
            "hookEventName": hook_event_name,
            "additionalContext": breadcrumb,
        }
    }
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
