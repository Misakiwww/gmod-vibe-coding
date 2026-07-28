#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""gitnexus-guard — PreToolUse hook (Codex).

When GitNexus is available (vendor/gitnexus-gmod/dist/cli/index.js OR .gitnexus/
index present) and a Bash command runs grep/rg/find targeting indexed source
files, hard-block and direct the model to use gitnexus
query/context/impact/trace.

Escape hatch: ALLOW_GREP=1 env var bypasses the guard (for searching logs,
configs, and other non-indexed text).

Matcher: Bash (registered in .codex/hooks.json PreToolUse; Codex has no
independent Grep/shell tool — grep runs via Bash).
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# Force UTF-8 on Windows (non-ASCII deny reasons).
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

# Source-code suffixes (indexed by gitnexus). Config/doc/data excluded to
# avoid self-lockout (hooks.json, agents/*.toml, workflow.md, logs, etc.).
_SOURCE_SUFFIXES = frozenset({
    ".lua", ".py", ".js", ".ts", ".rs", ".mjs",
    ".go", ".java", ".c", ".cpp", ".cs", ".rb", ".php", ".kt",
})

# Search commands that gitnexus replaces.
_SEARCH_COMMANDS = frozenset({"grep", "rg", "find"})

DENY_REASON = (
    "gitnexus available — 代码搜索请用 gitnexus query/context/impact/trace。"
    "grep 被硬拦。确需搜非索引文本（log/config）设 ALLOW_GREP=1。"
)


def _find_repo_root(start: Path) -> Path | None:
    cur = start.resolve()
    while cur != cur.parent:
        if (cur / ".git").exists() or (cur / ".trellis").is_dir():
            return cur
        cur = cur.parent
    return None


def _gitnexus_available(repo_root: Path) -> bool:
    """GitNexus is available if vendor CLI, index dir, or MCP marker present."""
    if (repo_root / "vendor" / "gitnexus-gmod" / "dist" / "cli" / "index.js").is_file():
        return True
    if (repo_root / ".gitnexus").is_dir():
        return True
    return False


def _targets_source_files(text: str) -> bool:
    """Return True if `text` references a path ending in a source suffix.

    Conservative: only block when an explicit source file path appears.
    Returns False (allow) when no source suffix is found.
    """
    for match in re.finditer(r'[\w\-./\\]+\.[A-Za-z]+', text):
        suffix = Path(match.group(0).lower()).suffix
        if suffix in _SOURCE_SUFFIXES:
            return True
    return False


def _extract_search_text(tool_input: dict) -> str | None:
    """Extract the Bash command text to inspect, or None if not a search.

    Codex runs grep/rg/find through the Bash tool. Inspect tool_input.command
    for search-tool invocations only.
    """
    command = tool_input.get("command", "")
    if not isinstance(command, str) or not command:
        return None
    tokens = re.split(r'[\s|;&]+', command)
    if not any(tok in _SEARCH_COMMANDS for tok in tokens):
        return None
    return command


def main() -> int:
    if os.environ.get("ALLOW_GREP") == "1":
        return 0

    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return 0

    tool_input = data.get("tool_input") or data.get("toolInput") or {}
    if not isinstance(tool_input, dict):
        tool_input = {}

    cwd = data.get("cwd") or os.getcwd()
    repo_root = _find_repo_root(Path(cwd))
    if repo_root is None:
        return 0  # not a repo/Trellis project — allow

    if not _gitnexus_available(repo_root):
        return 0  # gitnexus unavailable — silent allow

    search_text = _extract_search_text(tool_input)
    if search_text is None:
        return 0  # not a grep/rg/find invocation — allow

    if not _targets_source_files(search_text):
        return 0  # not targeting source files (e.g. log/config search) — allow

    # Hit: deny. Official Codex/Claude PreToolUse block schema nests
    # permissionDecision under hookSpecificOutput (verified against official
    # docs learn.chatgpt.com/docs/hooks — top-level permissionDecision is NOT
    # honored; the nested shape is the documented contract on both platforms).
    # Belt-and-suspenders: also write reason to stderr + exit 2 (the
    # platform-agnostic exit-2 block path both hosts fall back to).
    result = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": DENY_REASON,
        }
    }
    print(json.dumps(result, ensure_ascii=False))
    print(DENY_REASON, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
