#!/usr/bin/env python3
"""luals_check.py — LuaLS CLI wrapper for GMod static analysis.

Runs `lua-language-server --check` in workspace mode, parses the resulting
check.json (LSP Diagnostic format), filters to project-owned files, and
reports diagnostics in a format aligned with lua_contract_lint.py.

Replaces L1a's E2 (cross-file nil) and W3 (goto) with LuaLS's broader
undefined-global / type-check / goto diagnostics.

Usage:
    python tools/luals_check.py                  # Full scan, report all
    python tools/luals_check.py --staged         # Only report staged .lua files
    python tools/luals_check.py path/to/file.lua # Only report specific files
    python tools/luals_check.py --checklevel Hint  # Include hints/info

Exit codes:
    0 = no Error-level diagnostics (Warnings printed but don't fail)
    1 = Error-level diagnostics found
    2 = LuaLS not found / check.json not produced
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

# Same report scope as lua_contract_lint.py:
# Only report diagnostics for files we own (not third-party addons).
# Generic GMod layout: gamemodes/<name>/, addons/<your_prefix>.
# Edit this list to match your project-owned paths.
REPORT_PREFIXES = (
    "gamemodes/",
    "addons/",
)

# Severity names used in LuaLS stdout output
SEVERITY_ORDER = {"Error": 1, "Warning": 2, "Information": 3, "Hint": 4}


def find_luals_binary():
    """Find lua-language-server.exe in common Windows install locations."""
    candidates = [
        # winget
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages",
        # scoop
        Path(os.environ.get("USERPROFILE", "")) / "scoop" / "apps",
    ]
    for base in candidates:
        if not base.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            if "lua-language-server.exe" in filenames:
                return Path(dirpath) / "lua-language-server.exe"
            # Don't recurse too deep
            depth = Path(dirpath).relative_to(base).parts
            if len(depth) > 3:
                dirnames.clear()
    # Try PATH
    import shutil
    p = shutil.which("lua-language-server")
    if p:
        return Path(p)
    return None


def run_luals(checklevel="Warning"):
    """Run lua-language-server --check and return parsed diagnostics from stdout.

    LuaLS 3.18 prints diagnostics to stdout (not check.json). Format per line:
      path:line:col [Severity] message. (code)
    """
    binary = find_luals_binary()
    if not binary:
        print("ERROR: lua-language-server not found.", file=sys.stderr)
        print("Install: winget install LuaLS.lua-language-server", file=sys.stderr)
        return None

    logpath = REPO_ROOT / "tmp" / "luals"
    logpath.mkdir(parents=True, exist_ok=True)
    config = REPO_ROOT / ".luarc.json"

    cmd = [
        str(binary),
        f"--check=.",
        f"--configpath={config}",
        f"--logpath={logpath}",
        f"--checklevel={checklevel}",
    ]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=600,
                                cwd=str(REPO_ROOT))
    except subprocess.TimeoutExpired:
        print("ERROR: lua-language-server timed out after 600s", file=sys.stderr)
        return None
    except FileNotFoundError:
        print(f"ERROR: cannot execute {binary}", file=sys.stderr)
        return None

    return parse_stdout(result.stdout)


def parse_stdout(stdout_text):
    """Parse LuaLS --check stdout into a list of diagnostic dicts.

    Format: filepath:line:col [Severity] message. (code)
    Lines with ANSI escapes stripped. Multi-line diagnostics (source underline)
    are skipped — only the diagnostic line itself is captured.
    """
    import re
    # Defensive: subprocess reader thread may yield None on Windows GBK decode failure.
    if stdout_text is None:
        return []
    diagnostics = []
    # Strip ANSI escape codes
    clean = re.sub(r'\x1b\[[0-9;]*m', '', stdout_text)

    # Pattern: path:line:col [Severity] message. (code)
    diag_re = re.compile(
        r'^(.+?):(\d+):(\d+)\s*\[(\w+)\]\s*(.+?)\s*\(([\w-]+)\)\s*$'
    )

    for line in clean.split('\n'):
        line = line.strip()
        # Skip progress bars and non-diagnostic lines
        if not line or line.startswith('>') or line.startswith('Initializing') or 'Diagnosis complete' in line:
            continue
        # Must contain a diagnostic marker
        if ']' not in line or '(' not in line:
            continue

        m = diag_re.match(line)
        if m:
            filepath, lineno, col, severity, message, code = m.groups()
            diagnostics.append({
                "file": filepath.replace("\\", "/"),
                "line": int(lineno),
                "severity": severity,
                "message": message.strip(),
                "code": code,
            })

    return diagnostics


def is_our_file(filepath):
    """Check if a file is in our report scope (not third-party).

    LuaLS prints absolute paths like 'E:/work/<your-project>/addons/<your_addon>.../file.lua'
    or relative paths like 'addons/<your_addon>.../file.lua'.
    """
    fp = filepath.replace("\\", "/")
    # Try to make it relative to repo root
    root_str = str(REPO_ROOT).replace("\\", "/")
    if fp.startswith(root_str + "/"):
        fp = fp[len(root_str) + 1:]
    # Now fp should be relative like 'addons/<your_addon>/...'
    return any(fp.startswith(p) for p in REPORT_PREFIXES)


def normalize_path(filepath):
    """Convert absolute path to repo-relative POSIX path."""
    fp = filepath.replace("\\", "/")
    root_str = str(REPO_ROOT).replace("\\", "/")
    if fp.startswith(root_str + "/"):
        return fp[len(root_str) + 1:]
    return fp


def get_staged_files():
    """Return set of staged .lua file paths (POSIX relative)."""
    result = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--", "*.lua"],
        capture_output=True, text=True, cwd=str(REPO_ROOT)
    )
    return set(result.stdout.strip().split("\n")) if result.stdout.strip() else set()


def main():
    import argparse
    parser = argparse.ArgumentParser(description="LuaLS CLI wrapper for GMod")
    parser.add_argument("files", nargs="*", help="Specific files to report (default: all owned files)")
    parser.add_argument("--staged", action="store_true", help="Only report git-staged .lua files")
    parser.add_argument("--checklevel", default="Warning",
                       choices=["Hint", "Information", "Warning", "Error"],
                       help="Minimum diagnostic severity to report")
    parser.add_argument("--json", action="store_true", help="Output raw JSON instead of formatted text")
    args = parser.parse_args()

    diagnostics = run_luals(args.checklevel)
    if diagnostics is None:
        sys.exit(2)

    # Filter logic
    staged = get_staged_files() if args.staged else None
    target_files = set(f.replace("\\", "/") for f in args.files) if args.files else None

    findings = []
    error_count = 0
    warning_count = 0

    for diag in diagnostics:
        filepath = diag["file"]
        if not is_our_file(filepath):
            continue

        relpath = normalize_path(filepath)

        if staged is not None and relpath not in staged:
            continue
        if target_files is not None and relpath not in target_files:
            continue

        sev = diag["severity"]
        code = diag["code"]
        message = diag["message"]
        line = diag["line"]

        if sev == "Error":
            error_count += 1
        elif sev == "Warning":
            warning_count += 1

        findings.append((relpath, line, sev, code, message))

    if args.json:
        print(json.dumps({"findings": findings, "errors": error_count, "warnings": warning_count}, indent=2))
    else:
        findings.sort(key=lambda f: (f[0], f[1]))
        for relpath, line, sev, code, message in findings:
            print(f"  [{sev}] {relpath}:{line}  {code}: {message[:120]}")

        print(f"\n{'='*60}")
        print(f"LuaLS check: {error_count} errors, {warning_count} warnings "
              f"in {len(set(f[0] for f in findings))} files")
        print(f"{'='*60}")

    if error_count > 0:
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
