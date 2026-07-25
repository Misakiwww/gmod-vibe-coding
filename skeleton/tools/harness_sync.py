#!/usr/bin/env python3
"""Harness sync: canonical shared base -> platform mirror directories.

Fan-out flow
------------
``.harness/shared/`` is the source of truth for agents and skills that should
converge across platforms. This script copies into per-platform mirrors and
into ``.agents/skills/`` (skills only, when syncing all configured platforms).

Overlay manifests declare intentional divergence: matching fan-out targets are
never overwritten (SKIPPED-DIVERGENT).

First hop: shared -> mirrors. Second hop: ``tools/zcode_agent_sync.py``.

Usage
-----
    python tools/harness_sync.py
    python tools/harness_sync.py --check
    python tools/harness_sync.py --check --platform zcode --include-legacy
"""
from __future__ import annotations

import argparse
import filecmp
import json
import shutil
import sys
from pathlib import Path, PurePosixPath

try:
    from tools.trellis_workspace.integration import IntegrationError, PlatformLifecycle, load_platform_lifecycle
except ImportError:  # pragma: no cover - direct script execution from tools/
    from trellis_workspace.integration import IntegrationError, PlatformLifecycle, load_platform_lifecycle

DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = DEFAULT_REPO_ROOT
SHARED_ROOT = REPO_ROOT / ".harness" / "shared"
SHARED_AGENTS = SHARED_ROOT / "agents"
SHARED_SKILLS = SHARED_ROOT / "skills"
JB_PREFIX = "jb-"
PLATFORM_CHOICES = ("claude", "codex", "zcode")
MIRROR_PLATFORMS = frozenset({"claude", "zcode"})


def _normalize_manifest_path(path: str) -> tuple[str, str] | None:
    pp = PurePosixPath(path.replace("\\", "/"))
    parts = pp.parts
    if not parts:
        return None
    if parts[0] == "agents" and len(parts) >= 2:
        return ("agents", Path(parts[-1]).stem)
    if parts[0] == "skills" and len(parts) >= 2:
        return ("skills", parts[1])
    return None


def _load_divergent_keys(platform: str) -> set[tuple[str, str]]:
    manifest_path = REPO_ROOT / ".harness" / "overlays" / platform / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"overlay manifest not found: {manifest_path}")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON in {manifest_path}: {exc}") from exc
    out: set[tuple[str, str]] = set()
    for entry in data.get("overrides", []):
        path = entry.get("path")
        if not isinstance(path, str):
            continue
        key = _normalize_manifest_path(path)
        if key:
            out.add(key)
    return out


def _platform_agent_dst(platform: str, agent_stem: str) -> Path:
    if platform == "zcode":
        return REPO_ROOT / ".zcode" / "cli" / "agents" / f"{JB_PREFIX}{agent_stem}.md"
    if platform == "claude":
        return REPO_ROOT / ".claude" / "agents" / f"{agent_stem}.md"
    raise ValueError(platform)


def _platform_skill_dst(platform: str, skill_name: str) -> Path:
    if platform == "zcode":
        return REPO_ROOT / ".zcode" / "skills" / skill_name
    if platform == "claude":
        return REPO_ROOT / ".claude" / "skills" / skill_name
    raise ValueError(platform)


def _agents_skill_dst(skill_name: str) -> Path:
    return REPO_ROOT / ".agents" / "skills" / skill_name


def _list_shared_agents() -> list[Path]:
    if not SHARED_AGENTS.is_dir():
        return []
    return sorted(SHARED_AGENTS.glob("*.md"))


def _list_shared_skills() -> list[Path]:
    if not SHARED_SKILLS.is_dir():
        return []
    return sorted(p for p in SHARED_SKILLS.iterdir() if p.is_dir())


def _skill_tree_equal(src: Path, dst: Path) -> bool:
    if not dst.is_dir():
        return False
    def tracked_files(root: Path) -> set[str]:
        return {
            item.relative_to(root).as_posix()
            for item in root.rglob("*")
            if item.is_file() and "__pycache__" not in item.parts and item.suffix != ".pyc"
        }
    src_files = {
        item for item in tracked_files(src)
    }
    dst_files = {
        item for item in tracked_files(dst)
    }
    if src_files != dst_files:
        return False
    return all(
        filecmp.cmp(src / rel, dst / rel, shallow=False)
        for rel in src_files
    )


def _copy_skill_tree(src: Path, dst: Path) -> None:
    for src_file in src.rglob("*"):
        if src_file.is_dir():
            continue
        rel = src_file.relative_to(src)
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, out)


def _divergent_platforms(
    key: tuple[str, str],
    platforms: tuple[str, ...],
    divergent: dict[str, set[tuple[str, str]]],
) -> list[str]:
    return [plat for plat in platforms if key in divergent[plat]]


def _fixture_lifecycle() -> PlatformLifecycle:
    """Legacy policy used only by patched/disposable unit-test repositories."""
    from types import MappingProxyType

    try:
        from tools.trellis_workspace.integration import PlatformLifecycleEntry
    except ImportError:  # pragma: no cover - direct script execution from tools/
        from trellis_workspace.integration import PlatformLifecycleEntry

    entries = {
        "claude": PlatformLifecycleEntry("primary", True, True, True),
        "codex": PlatformLifecycleEntry("fallback", False, True, True),
        "zcode": PlatformLifecycleEntry("compatibility", False, False, True),
    }
    return PlatformLifecycle(1, "fixture", "claude", ("codex",), MappingProxyType(entries), "fixture")


def _load_lifecycle(*, allow_legacy_fixture: bool) -> PlatformLifecycle:
    path = REPO_ROOT / ".harness" / "shared" / "platform-lifecycle.json"
    try:
        return load_platform_lifecycle(path)
    except IntegrationError:
        if allow_legacy_fixture and REPO_ROOT.resolve() != DEFAULT_REPO_ROOT.resolve() and not path.exists():
            return _fixture_lifecycle()
        raise


def _resolve_targets(
    lifecycle: PlatformLifecycle,
    requested: tuple[str, ...] | None,
    *,
    dry_run: bool,
    include_legacy: bool,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return mirror targets and lifecycle-skipped descriptions before any copy."""
    selected = lifecycle.sync_platforms() if requested is None else requested
    if requested is not None:
        if not requested or len(set(requested)) != len(requested) or any(
            name not in lifecycle.platforms for name in requested
        ):
            raise ValueError("requested lifecycle platforms must be unique known names")
    if include_legacy:
        if not dry_run or requested != ("zcode",):
            raise ValueError("--include-legacy requires --check --platform zcode")
    elif requested and "zcode" in requested:
        entry = lifecycle.platforms["zcode"]
        if entry.state in {"compatibility", "retired"}:
            raise ValueError("zcode compatibility/retired access requires --check --platform zcode --include-legacy")

    mirrors: list[str] = []
    skipped: list[str] = []
    for name in selected:
        entry = lifecycle.platforms[name]
        if name not in MIRROR_PLATFORMS:
            skipped.append(f"{name} ({entry.state}: shared .agents/skills only)")
            continue
        if entry.state in {"compatibility", "retired"}:
            if include_legacy and name == "zcode":
                mirrors.append(name)
                continue
            raise ValueError(f"{name} {entry.state} mirror is read-only and requires explicit legacy check")
        if not entry.sync:
            if not dry_run:
                raise ValueError(f"{name} has sync=false; write fan-out is disabled")
            skipped.append(f"{name} ({entry.state}: sync=false)")
            continue
        mirrors.append(name)

    if requested is None:
        for name, entry in sorted(lifecycle.platforms.items()):
            if name not in selected:
                skipped.append(f"{name} ({entry.state}: sync=false)")
    return tuple(mirrors), tuple(skipped)


def sync(
    dry_run: bool = False,
    platforms: tuple[str, ...] | None = None,
    *,
    include_legacy: bool = False,
    allow_legacy_fixture: bool | None = None,
) -> int:
    if not SHARED_ROOT.is_dir():
        print(f"ERROR: shared root not found: {SHARED_ROOT}", file=sys.stderr)
        return 2

    if allow_legacy_fixture is None:
        allow_legacy_fixture = REPO_ROOT.resolve() != DEFAULT_REPO_ROOT.resolve()
    try:
        lifecycle = _load_lifecycle(allow_legacy_fixture=allow_legacy_fixture)
        mirror_platforms, lifecycle_skipped = _resolve_targets(
            lifecycle, platforms, dry_run=dry_run, include_legacy=include_legacy,
        )
    except (IntegrationError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    divergent: dict[str, set[tuple[str, str]]] = {}
    try:
        for plat in mirror_platforms:
            divergent[plat] = _load_divergent_keys(plat)
    except (FileNotFoundError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    copied: list[str] = []
    uptodate: list[str] = []
    skipped: list[str] = []

    for src in _list_shared_agents():
        stem = src.stem
        key = ("agents", stem)
        skip_plats = _divergent_platforms(key, mirror_platforms, divergent)
        targets = [
            _platform_agent_dst(plat, stem)
            for plat in mirror_platforms
            if plat not in skip_plats
        ]
        if skip_plats:
            skipped.append(
                f"agents/{stem} ({', '.join(skip_plats)}: declared divergence)"
            )
        if not targets:
            continue
        all_match = all(
            dst.is_file() and filecmp.cmp(src, dst, shallow=False) for dst in targets
        )
        if all_match:
            uptodate.append(
                f"agents/{stem} -> {', '.join(d.as_posix() for d in targets)}"
            )
            continue
        if not dry_run:
            for dst in targets:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        copied.append(
            f"agents/{stem} -> {', '.join(d.as_posix() for d in targets)}"
        )

    for src_dir in _list_shared_skills():
        name = src_dir.name
        key = ("skills", name)
        skip_plats = _divergent_platforms(key, mirror_platforms, divergent)
        dests = [
            _platform_skill_dst(plat, name)
            for plat in mirror_platforms
            if plat not in skip_plats
        ]
        # Codex/shared skill coverage is independent from platform mirror selection.
        dests.append(_agents_skill_dst(name))
        if skip_plats:
            skipped.append(
                f"skills/{name} ({', '.join(skip_plats)}: declared divergence)"
            )
        if not dests:
            continue
        all_match = all(_skill_tree_equal(src_dir, dst) for dst in dests)
        if all_match:
            uptodate.append(
                f"skills/{name} -> {', '.join(d.as_posix() for d in dests)}"
            )
            continue
        if not dry_run:
            for dst in dests:
                _copy_skill_tree(src_dir, dst)
        copied.append(
            f"skills/{name} -> {', '.join(d.as_posix() for d in dests)}"
        )

    target_lines: list[str] = []
    if "zcode" in mirror_platforms:
        target_lines.append(".zcode/cli/agents (+ jb-), .zcode/skills")
    if "claude" in mirror_platforms:
        target_lines.append(".claude/agents, .claude/skills")
    target_lines.append(".agents/skills")

    print(f"source : {SHARED_ROOT}")
    print(f"targets: {', '.join(target_lines) if target_lines else '(none)'}")
    print(f"lifecycle: primary={lifecycle.primary}; mirrors={','.join(mirror_platforms) or '(none)'}")
    for line in lifecycle_skipped:
        print(f"lifecycle-skipped: {line}")
    print()

    if copied:
        label = "WOULD copy" if dry_run else "copied"
        print(f"{label} ({len(copied)}):")
        for line in copied:
            print(f"  + {line}")
    if uptodate:
        print(f"up-to-date ({len(uptodate)}):")
        for line in uptodate:
            print(f"  = {line}")
    if skipped:
        print(f"skipped-divergent ({len(skipped)}):")
        for line in skipped:
            print(f"  ~ {line}")


    if not copied and not skipped and not uptodate:
        print("nothing to do - no shared agents or skills to fan out.")
    elif not copied:
        print("nothing else to do.")

    return 1 if (dry_run and copied) else 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "--check",
        action="store_true",
        help="dry-run: report drift, copy nothing",
    )
    ap.add_argument(
        "--platform",
        choices=PLATFORM_CHOICES,
        action="append",
        dest="platforms",
        help="limit fan-out/check to one lifecycle platform (default: sync=true platforms)",
    )
    ap.add_argument(
        "--include-legacy",
        action="store_true",
        help="allow a read-only compatibility/retired ZCode check",
    )
    args = ap.parse_args()
    if args.platforms:
        seen = []
        for plat in args.platforms:
            if plat not in seen:
                seen.append(plat)
        platforms = tuple(seen)
    else:
        platforms = None
    return sync(dry_run=args.check, platforms=platforms, include_legacy=args.include_legacy)


if __name__ == "__main__":
    raise SystemExit(main())
