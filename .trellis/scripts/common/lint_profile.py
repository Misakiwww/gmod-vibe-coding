"""GMod profile lint plugin — lua_contract_lint on the task's changed .lua files.

Installed by the GMod profile (add:gmod) into .trellis/scripts/common/. Base
gates.cmd_complete calls ``run_profile_lint`` if this module is importable;
non-GMod projects have no lint_profile.py and skip lint entirely — base stays
project-agnostic (design §6).

Reuses base gates' change-list helpers (baseline / pending / declared / dirty).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from .gates import (
    _is_baseline_dirty,
    _load_baseline,
    _pending_since,
    parse_change_list,
)
from .log import Colors, colored


def _task_lua_files(task_dir: Path, repo_root: Path) -> tuple[list[str], bool]:
    """Return current-Task Lua paths and whether a usable baseline exists."""
    base, dirty, _err = _load_baseline(task_dir)
    if base is None:
        return [], False
    changed = _pending_since(base, repo_root)
    if changed is None:
        raise RuntimeError("git diff failed while collecting Task Lua files")
    declared = parse_change_list(task_dir)
    return [
        str(repo_root / path)
        for path in sorted(changed)
        if path in declared
        and not _is_baseline_dirty(path, dirty)
        and path.endswith(".lua")
        and (repo_root / path).is_file()
    ], True


def run_profile_lint(task_dir: Path, repo_root: Path) -> int:
    """GMod lua_contract_lint on the task's changed .lua files.

    Returns 0 on pass or skip, 1 on lint failure. Skip cases (no baseline,
    no .lua in changeset, lint tool absent) print a YELLOW notice and return 0.
    """
    try:
        lua_files, has_baseline = _task_lua_files(task_dir, repo_root)
    except RuntimeError as exc:
        print(colored("complete: %s" % exc, Colors.RED), file=sys.stderr)
        return 1
    if not has_baseline:
        print(colored("complete: 无基线，改动集未知——lint 跳过（旧任务）", Colors.YELLOW))
        return 0
    if not lua_files:
        print("complete: 改动集无 .lua，lint 跳过")
        return 0
    lint = repo_root / "tools" / "lua_contract_lint.py"
    if not lint.is_file():
        print(colored(
            "complete: 改动集含 .lua 但 tools/lua_contract_lint.py 不存在"
            "——lint 跳过（GMod 项目可通过 add:gmod 启用）", Colors.YELLOW))
        return 0
    r = subprocess.run(
        [sys.executable, str(lint), *lua_files],
        capture_output=True, text=True, cwd=repo_root, timeout=300,
    )
    if r.stdout:
        print(r.stdout.rstrip())
    if r.returncode != 0:
        if r.stderr:
            print(r.stderr.rstrip(), file=sys.stderr)
        print(colored("complete: lua_contract_lint E 级未过，status 不变", Colors.RED),
              file=sys.stderr)
        return 1
    return 0
