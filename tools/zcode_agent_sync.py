#!/usr/bin/env python3
"""ZCode agent sync: project source -> global ~/.zcode/agents/.

Why this exists
---------------
ZCode reads sub-agents from the **global** ``~/.zcode/agents/`` directory, NOT
from a project-local directory. Multiple projects therefore share that global
folder and the last writer wins — one project's ``trellis-*`` agents can be
overwritten by another project's versions (with project-specific gate logic
leaked in).

This script fixes that with a **per-project prefix** convention:

- This project's agents are prefixed ``jb-`` (or your chosen prefix) and live
  as the source of truth in ``<repo>/.zcode/cli/agents/jb-*.md``.
- Other projects keep their own agents in the global folder untouched.

This script copies every ``jb-*.md`` from the project source into the global
folder, and ONLY touches ``jb-`` prefixed files there — it never deletes or
overwrites any other project's agents.

Usage
-----
    python tools/zcode_agent_sync.py            # sync (default)
    python tools/zcode_agent_sync.py --check    # dry-run, report drift only
    python tools/zcode_agent_sync.py --prune    # also remove stale jb-* in global
                                                 that no longer exist in source

Run it whenever you switch INTO this project in ZCode, or after
editing any ``.zcode/cli/agents/jb-*.md``.
"""
from __future__ import annotations

import argparse
import filecmp
import shutil
import sys
from pathlib import Path

# --- paths -----------------------------------------------------------------
REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = REPO_ROOT / ".zcode" / "cli" / "agents"
GLOBAL_DIR = Path.home() / ".zcode" / "agents"

PREFIX = "jb-"


def list_source_files() -> list[Path]:
    """All jb-*.md agent files in the project source dir."""
    if not SOURCE_DIR.is_dir():
        return []
    return sorted(SOURCE_DIR.glob(f"{PREFIX}*.md"))


def list_global_jb_files() -> list[Path]:
    """All jb-*.md currently in the global dir (regardless of who wrote them)."""
    if not GLOBAL_DIR.is_dir():
        return []
    return sorted(GLOBAL_DIR.glob(f"{PREFIX}*.md"))


def verify_name_matches_filename(path: Path) -> bool:
    """frontmatter ``name:`` must equal the stem (e.g. jb-trellis-check).

    ZCode dispatches by name; a mismatch means the agent is undiscoverable.
    """
    import re

    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    m = re.search(r"^name:\s*(\S+)", text, re.M)
    if not m:
        return False
    return m.group(1) == path.stem


def sync(dry_run: bool = False, prune: bool = False) -> int:
    if not SOURCE_DIR.is_dir():
        print(f"ERROR: source dir not found: {SOURCE_DIR}", file=sys.stderr)
        return 2

    GLOBAL_DIR.mkdir(parents=True, exist_ok=True)

    sources = list_source_files()
    if not sources:
        print(f"ERROR: no {PREFIX}*.md files in {SOURCE_DIR}", file=sys.stderr)
        return 2

    # Pre-flight: every source file's frontmatter name must match its filename.
    bad = [s for s in sources if not verify_name_matches_filename(s)]
    if bad:
        print("ERROR: frontmatter `name:` does not match filename (ZCode won't find these):",
              file=sys.stderr)
        for b in bad:
            print(f"  {b.name}", file=sys.stderr)
        return 2

    copied: list[str] = []
    uptodate: list[str] = []
    for src in sources:
        dst = GLOBAL_DIR / src.name
        if dst.exists() and filecmp.cmp(src, dst, shallow=False):
            uptodate.append(src.name)
            continue
        if not dry_run:
            shutil.copy2(src, dst)
        copied.append(src.name)

    pruned: list[str] = []
    if prune:
        source_names = {s.name for s in sources}
        for g in list_global_jb_files():
            if g.name not in source_names:
                if not dry_run:
                    g.unlink()
                pruned.append(g.name)

    # Report
    print(f"source : {SOURCE_DIR}")
    print(f"global : {GLOBAL_DIR}")
    print(f"prefix : {PREFIX}*  (only {PREFIX}-prefixed files are touched)")
    print()
    if copied:
        print(f"{'WOULD copy' if dry_run else 'copied'} ({len(copied)}):")
        for n in copied:
            print(f"  + {n}")
    if uptodate:
        print(f"up-to-date ({len(uptodate)}):")
        for n in uptodate:
            print(f"  = {n}")
    if pruned:
        print(f"{'WOULD prune' if dry_run else 'pruned'} stale {PREFIX}* ({len(pruned)}):")
        for n in pruned:
            print(f"  - {n}")
    if not copied and not pruned:
        print("nothing to do — global is in sync with source.")

    # Safety note: list non-jb files so the user sees coexisting projects.
    others = [p.name for p in GLOBAL_DIR.glob("*.md") if not p.name.startswith(PREFIX)]
    if others:
        print()
        print(f"untouched (other projects, {len(others)}):")
        for n in sorted(others):
            print(f"  ~ {n}")

    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="dry-run: report drift, copy nothing")
    ap.add_argument("--prune", action="store_true", help="remove jb-* in global that no longer exist in source")
    args = ap.parse_args()
    return sync(dry_run=args.check, prune=args.prune)


if __name__ == "__main__":
    raise SystemExit(main())
