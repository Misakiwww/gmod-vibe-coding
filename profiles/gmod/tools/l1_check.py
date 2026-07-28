#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""l1_check.py — GMod L1 unified dispatch entry (L1a LuaLS / L1b Rust sim / L1d lint).

This is the single entry `trellis-check` calls to run the GMod L1 verification
matrix. It scans changed `.lua` files and dispatches each L1 sub-tool in turn,
capturing crashes and missing-binary failures as WARN (non-blocking) so a
partial toolchain still produces a report instead of aborting silently.

Why this exists (audit-report §7 B-arch1): before this entry, `trellis-check` had no
L1a-d orchestration — the AI declared "no lint configured" even on GMod
projects. This entry + the conditional patch in `add-gmod.mjs` (which injects
a `tools/l1_check.py` call into trellis-check.md/.toml) close that gap.

L1 layer mapping (see profiles/gmod/spec/guides/testing-layers.md):
    L1a  LuaLS static diagnostics   → luals_check.py
    L1b  Rust glua_sim simulation   → glua_sim_runner.py
    L1c  pure-function LuaJIT       → (not wrapped here; trellis-check runs
                                       `luajit -e "assert(loadfile(...))"` directly)
    L1d  project conventions lint   → lua_contract_lint.py

Non-GMod projects: this file is not overlaid (it ships under profiles/gmod/),
so trellis-check's conditional "if tools/l1_check.py exists" guard skips it.

Usage:
    python tools/l1_check.py                         # scan git-diff .lua
    python tools/l1_check.py --staged                # scan staged .lua only
    python tools/l1_check.py a.lua b.lua             # scan specific files
    python tools/l1_check.py --json                  # machine-readable output
    python tools/l1_check.py --checklevel Hint       # pass-through to luals_check

Exit codes (testing-layers.md:60 "binary absent runner degrades gracefully"):
    0 = no Error-level finding (WARN allowed; missing tools never fail)
    1 = at least one sub-tool reported an Error (BLOCKER — fix before commit)
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = Path(__file__).resolve().parent


def _python() -> str:
    """Absolute path to the current Python interpreter (so sub-tools inherit venv)."""
    return sys.executable or "python"


def scan_lua_files(staged: bool, explicit_files: list[str]) -> list[str]:
    """Resolve the .lua file set to scan.

    Priority:
      1. explicit --files args (caller-driven)
      2. `git diff --name-only -- '*.lua'` (staged=False) or
         `git diff --cached --name-only -- '*.lua'` (staged=True)
      3. empty list if git fails (caller decides — sub-tools degrade to WARN)
    """
    if explicit_files:
        return [f for f in explicit_files if f.endswith(".lua")]

    cmd = ["git", "diff"]
    if staged:
        cmd.append("--cached")
    cmd += ["--name-only", "--", "*.lua"]

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, cwd=REPO_ROOT)
    except (OSError, subprocess.SubprocessError):
        return []
    if res.returncode != 0:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip().endswith(".lua")]


def _run_subtool(name: str, args: list[str]) -> dict:
    """Run one L1 sub-tool, capturing all failure modes as WARN (non-blocking).

    Returns a result dict:
      {tool, status: PASS|FAIL|WARN|SKIP, exit, stdout, stderr, error}
    where
      PASS = exit 0, no error output
      FAIL = non-zero exit (Error-level finding)
      WARN = tool missing / crashed / not applicable (never blocks commit)
      SKIP = nothing to scan (empty file set)
    """
    result = {"tool": name, "status": "SKIP", "exit": 0,
              "stdout": "", "stderr": "", "error": ""}

    try:
        proc = subprocess.run(
            [_python()] + args,
            capture_output=True, text=True, cwd=REPO_ROOT,
        )
    except FileNotFoundError:
        # Python interpreter itself missing — extreme edge, non-blocking.
        result.update(status="WARN", error=f"{name}: python interpreter not found")
        return result
    except (OSError, subprocess.SubprocessError) as exc:
        # Subprocess spawn failure (missing binary inside the sub-tool, etc.).
        result.update(status="WARN", error=f"{name}: spawn failed: {exc}")
        return result

    result["exit"] = proc.returncode
    result["stdout"] = (proc.stdout or "").strip()
    result["stderr"] = (proc.stderr or "").strip()

    if proc.returncode == 0:
        result["status"] = "PASS"
    else:
        # Map LuaLS exit 2 (binary/check.json missing) → WARN, not FAIL.
        # Other non-zero = real Error-level finding → FAIL.
        if name == "luals_check" and proc.returncode == 2:
            result.update(status="WARN",
                          error="luals_check: lua-language-server not found / check.json missing")
        else:
            result["status"] = "FAIL"
    return result


def run_l1a(files: list[str], staged: bool, checklevel: str) -> dict:
    """L1a — LuaLS static diagnostics (undefined-global / type / goto)."""
    if not files and not staged:
        return {"tool": "luals_check", "status": "SKIP", "exit": 0,
                "stdout": "", "stderr": "", "error": "no .lua files to scan"}
    args = [str(TOOLS_DIR / "luals_check.py")]
    if staged:
        args.append("--staged")
    if checklevel:
        args.append(f"--checklevel={checklevel}")
    args += files
    return _run_subtool("luals_check", args)


def run_l1b(files: list[str]) -> dict:
    """L1b — Rust glua_sim simulation (high anomaly = BLOCKER when present)."""
    if not files:
        return {"tool": "glua_sim_runner", "status": "SKIP", "exit": 0,
                "stdout": "", "stderr": "", "error": "no .lua files to scan"}
    # glua_sim_runner --summary prints a human digest; the underlying engine
    # binary (glua_test) may be absent on this host → degrade to WARN.
    args = [str(TOOLS_DIR / "glua_sim_runner.py"), "--summary"] + files
    return _run_subtool("glua_sim_runner", args)


def run_l1d(files: list[str], staged: bool) -> dict:
    """L1d — project-conventions lint (G2/G6/G9; E-level blocks commit)."""
    if not files and not staged:
        return {"tool": "lua_contract_lint", "status": "SKIP", "exit": 0,
                "stdout": "", "stderr": "", "error": "no .lua files to scan"}
    args = [str(TOOLS_DIR / "lua_contract_lint.py")]
    if staged:
        args.append("--staged")
    args += files
    return _run_subtool("lua_contract_lint", args)


def format_text(results: list[dict]) -> str:
    """Human-readable summary — one block per layer + a final verdict line."""
    lines = ["=" * 60, "GMod L1 verification matrix", "=" * 60]
    has_fail = False
    for r in results:
        lines.append("")
        lines.append(f"[{r['tool']}] → {r['status']}")
        if r["status"] == "FAIL":
            has_fail = True
        if r.get("error"):
            lines.append(f"  note: {r['error']}")
        if r["stdout"]:
            # Indent sub-tool stdout so the per-layer boundary stays clear.
            for ln in r["stdout"].splitlines():
                lines.append(f"  {ln}")
        if r["stderr"]:
            for ln in r["stderr"].splitlines()[:5]:  # cap noise
                lines.append(f"  ! {ln}")
    lines.append("")
    lines.append("-" * 60)
    if has_fail:
        lines.append("VERDICT: FAIL — at least one L1 layer reported Error.")
        lines.append("  Fix the findings above before commit (BLOCKER).")
    else:
        lines.append("VERDICT: PASS — no L1 Error-level finding (WARN allowed).")
    return "\n".join(lines)


def format_json(results: list[dict]) -> str:
    has_fail = any(r["status"] == "FAIL" for r in results)
    return json.dumps({
        "matrix": "GMod-L1",
        "verdict": "FAIL" if has_fail else "PASS",
        "results": results,
    }, indent=2, ensure_ascii=False)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="GMod L1 unified dispatch (L1a LuaLS / L1b Rust sim / L1d lint).",
    )
    parser.add_argument("files", nargs="*",
                        help="Specific .lua files to scan (default: git-diff .lua)")
    parser.add_argument("--staged", action="store_true",
                        help="Scan staged .lua only (pre-commit mode)")
    parser.add_argument("--checklevel", default="Warning",
                        help="LuaLS check level pass-through (default: Warning)")
    parser.add_argument("--json", action="store_true",
                        help="Emit machine-readable JSON instead of text")
    args = parser.parse_args(argv)

    files = scan_lua_files(args.staged, list(args.files))

    results = [
        run_l1a(files, args.staged, args.checklevel),
        run_l1b(files),
        run_l1d(files, args.staged),
    ]

    if args.json:
        print(format_json(results))
    else:
        print(format_text(results))

    # FAIL only on real Error-level findings; WARN (missing/binary) never blocks.
    return 1 if any(r["status"] == "FAIL" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
