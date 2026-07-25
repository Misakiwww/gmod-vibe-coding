#!/usr/bin/env python3
"""glua_sim_runner.py — Python 调用层 for glua_test (B5-1).

Subprocess-wraps the Rust `glua_test` binary, parses its JSON report, and exposes
a small API for trellis-check to consume:
  - run_glua_sim(changed_files)  -> dict   (full report)
  - high_anomalies(report)       -> list   (hard-gate set)
  - summarize(report)            -> str    (human-readable digest for AI dispatch)

Incremental scanning: when called with no args, derives changed .lua files from
`git diff --name-only` (staged + unstaged vs the default branch) so Phase 2.2
only analyzes what changed.

Design ref: .trellis/tasks/07-16-glua-sim-engine/design.md §"集成进 trellis-check".
Net-check ownership migrated from lua_contract_lint.py W5 (B5-3): glua_test sees
real net.Start/Receive/AddNetworkString call flow, so net_unpaired lives here.

Usage:
  python tools/glua_sim_runner.py <file.lua> [<file.lua> ...]   # explicit files
  python tools/glua_sim_runner.py                                # incremental (git diff)
  python tools/glua_sim_runner.py --summary <file.lua>          # human digest
Exit code mirrors glua_test: 0 = no high anomaly, 1 = high present, 2 = engine error.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable

# Repo root = parent of tools/.
REPO_ROOT = Path(__file__).resolve().parent.parent
BINARY = REPO_ROOT / "tools" / "glua_test" / "target" / "release" / "glua_test"
# Fall back to the debug build if release wasn't compiled (e.g. dev machine).
BINARY_DEBUG = REPO_ROOT / "tools" / "glua_test" / "target" / "debug" / "glua_test"
TIMEOUT_SEC = 60


def _resolve_binary() -> Path:
    """Return the glua_test binary path, preferring release, falling back to debug.

    On Windows the binary carries a .exe suffix; we probe both the bare name and the
    .exe variant so the runner is cross-platform. If neither exists, the caller gets a
    clear error pointing at `cargo build --release`.
    """
    for base in (BINARY, BINARY_DEBUG):
        for candidate in (base, base.with_suffix(base.suffix + ".exe")):
            if candidate.exists():
                return candidate
    raise FileNotFoundError(
        "glua_test binary not found. Run:\n"
        "  cargo build --release --manifest-path tools/glua_test/Cargo.toml"
    )


def changed_lua_files() -> list[Path]:
    """Derive changed .lua files from git diff (staged + unstaged) vs HEAD.

    Only files that still exist on disk are returned (deletions are skipped).
    """
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "diff", "--name-only", "HEAD"],
            capture_output=True, text=True, timeout=15, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []
    files: list[Path] = []
    for line in out.stdout.splitlines():
        line = line.strip()
        if line and line.endswith(".lua"):
            p = REPO_ROOT / line
            if p.exists():
                files.append(p)
    return files


def run_glua_sim(
    files: Iterable[str | Path] | None = None,
    *,
    max_paths: int = 100,
    max_depth: int = 20,
    timeout: int = TIMEOUT_SEC,
) -> dict[str, Any]:
    """Run glua_test over the given .lua files and return its JSON report.

    files=None triggers incremental scanning (git diff vs HEAD). Raises
    RuntimeError on engine error (non-JSON stdout / timeout / missing binary).
    The exit-code-1 (high anomaly) case is NOT an error here: it's the normal
    "hard gate fired" signal, returned in the report dict.
    """
    if files is None:
        files = changed_lua_files()
    file_list = [str(f) for f in files]
    if not file_list:
        return _empty_report()

    binary = _resolve_binary()
    cmd = [
        str(binary), "--json",
        "--max-paths", str(max_paths),
        "--max-depth", str(max_depth),
        *file_list,
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"glua_test timed out after {timeout}s on {file_list}") from e

    if proc.returncode == 2:
        # Engine-level error (parse/IO crash). Surface stderr.
        raise RuntimeError(
            f"glua_test engine error (exit 2): {proc.stderr.strip() or proc.stdout.strip()}"
        )

    try:
        report = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"glua_test produced non-JSON output: {e}\nstdout: {proc.stdout[:500]}"
        ) from e

    # Stash the exit code so callers can branch on the hard gate without re-parsing.
    report["_exit_code"] = proc.returncode
    return report


def _empty_report() -> dict[str, Any]:
    return {
        "engine": "glua_test/runner",
        "files": [],
        "entry_points": [],
        "traces": [],
        "anomalies": [],
        "summary": {
            "total_anomalies": 0,
            "by_severity": {"high": 0, "medium": 0, "unknown": 0},
            "coverage": {"paths_explored": 0, "unknown_apis": []},
        },
        "_exit_code": 0,
    }


def high_anomalies(report: dict[str, Any]) -> list[dict[str, Any]]:
    """The hard-gate set: high-severity anomalies that block check (decision 10).

    trellis-check must verify each of these before allowing the commit; a
    confirmed high anomaly → REVISE. A false positive → AI marks skip with reason.
    """
    return [a for a in report.get("anomalies", []) if a.get("severity") == "high"]


def anomalies_by_type(report: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Group anomalies by type for the AI digest."""
    out: dict[str, list[dict[str, Any]]] = {}
    for a in report.get("anomalies", []):
        out.setdefault(a.get("type", "?"), []).append(a)
    return out


def summarize(report: dict[str, Any]) -> str:
    """Human-readable digest for the trellis-check dispatch prompt.

    Lists each anomaly (type/severity/loc/detail/fix) plus coverage, so the AI
    can verify findings without reading the full trace.
    """
    lines: list[str] = []
    summ = report.get("summary", {})
    by = summ.get("by_severity", {})
    lines.append(
        f"glua_test report: {summ.get('total_anomalies', 0)} anomaly(ies) "
        f"[high={by.get('high', 0)} medium={by.get('medium', 0)} unknown={by.get('unknown', 0)}]"
    )
    files = report.get("files", [])
    if files:
        lines.append(f"  files: {', '.join(files)}")
    cov = summ.get("coverage", {})
    if cov.get("unknown_apis"):
        lines.append(f"  unmocked APIs (unknown_api, non-blocking): {', '.join(cov['unknown_apis'])}")

    highs = high_anomalies(report)
    if highs:
        lines.append("")
        lines.append("HIGH anomalies (hard gate — verify each before allowing commit):")
        for a in highs:
            loc = a.get("loc")
            loc_str = f" @ {loc[0]}:{loc[1]}" if loc else ""
            lines.append(f"  [{a.get('type')}] {a.get('detail','')}{loc_str}")
            lines.append(f"      fix: {a.get('fix','')}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    args = argv[1:]
    summary_mode = False
    if args and args[0] == "--summary":
        summary_mode = True
        args = args[1:]

    if args:
        files: list[str | Path] = args
    else:
        files = changed_lua_files()
        if not files:
            print("glua_sim_runner: no changed .lua files in git diff vs HEAD", file=sys.stderr)
            return 0

    try:
        report = run_glua_sim(files)
    except (RuntimeError, FileNotFoundError) as e:
        # Engine unavailable: degrade gracefully — do NOT block check (design §回滚形态).
        # Print a JSON-shaped degraded report so trellis-check can detect the skip.
        print(json.dumps({
            "engine": "glua_test/runner",
            "degraded": True,
            "error": str(e),
            "anomalies": [],
            "summary": {"total_anomalies": 0,
                        "by_severity": {"high": 0, "medium": 0, "unknown": 0},
                        "coverage": {"paths_explored": 0, "unknown_apis": []}},
        }, indent=2))
        print(f"glua_sim_runner: degraded (sim unavailable) — {e}", file=sys.stderr)
        return 0

    if summary_mode:
        print(summarize(report))
    else:
        print(json.dumps(report, indent=2))
    return int(report.get("_exit_code", 0))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
