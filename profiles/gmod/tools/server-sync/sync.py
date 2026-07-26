"""Server → project repository sync tool.

Scans the server garrysmod directory against the project repository,
classifies differences according to policy, and optionally applies
CRLF-format sync.

Usage:
    python sync.py                  # dry-run (preview)
    python sync.py --apply          # execute sync
    python sync.py --report path    # write markdown report
    python sync.py --policy path    # custom policy file
    python sync.py --server-root D:/path  # override server root
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

# Allow running from tools/server-sync/ directly
sys.path.insert(0, str(Path(__file__).resolve().parent))

from policy import (  # noqa: E402
    Paths,
    copy_with_crlf,
    get_files_recursive,
    get_normalized_hash,
    get_paths,
    get_suspicious_hint,
    is_addon_excluded,
    is_addon_included,
    is_file_excluded,
    load_policy,
    relative_path,
)


# ---------------------------------------------------------------------------
# Helpers (re-exported from policy.py for convenience)
# ---------------------------------------------------------------------------

_get_files_recursive = get_files_recursive
_rel = relative_path


def _size_kb(size: int) -> float:
    return round(size / 1024, 1)


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

def _sync_diff_struct(result: dict[str, Any]) -> dict:
    """Build a structured ``progress.diff`` payload from a sync analysis.

    SyncEngine already holds structured data (``will_sync`` items with
    ``action``/``rel``/``addon``), so we skip the rsync-regex round-trip
    and assemble the diff dict directly.
    """
    from collections import Counter
    addon_counts: Counter[str] = Counter()
    files: list[dict[str, str]] = []
    action_map = {"ADD": "added", "UPDATE": "modified"}
    for item in result.get("will_sync", []):
        addon = item.get("addon") or _addon_group(item.get("rel", ""))
        rel = item.get("rel", "")
        change = action_map.get(item.get("action", ""), "unknown")
        addon_counts[addon] += 1
        files.append({"path": rel, "change": change})
    return {
        "total": sum(addon_counts.values()),
        "addons": [{"name": n, "count": c} for n, c in addon_counts.most_common()],
        "files": files,
    }


def _addon_group(rel: str) -> str:
    """Derive the addon/group name (first path segment) for grouping."""
    return rel.split("/")[0] or rel


class SyncEngine:
    def __init__(self, policy: dict[str, Any], paths: Paths):
        self.policy = policy
        self.paths = paths

    def run(
        self,
        apply: bool = False,
        report_path: str | None = None,
        on_progress=None,
    ) -> dict[str, Any]:
        """Run sync analysis. Returns report dict.

        ``on_progress(phase, files=..., raw=...)`` optional callback;
        ``None`` = no-op (text output unchanged, backward-compat guard).
        """
        result = self._analyze()

        if on_progress:
            stats = result.get("stats", {})
            on_progress(
                "analyze",
                files=stats.get("sync_total", 0),
                diff=_sync_diff_struct(result),
            )

        _print_console(result)

        if report_path:
            _write_markdown(result, report_path)
            print(f"\n报告已写入: {report_path}")

        if not apply:
            stats = result["stats"]
            print(f"\n[dry-run] 加 --apply 执行同步."
                  f" WILL_SYNC={stats['sync_total']} NEEDS_REVIEW={stats['needs_review']}")
            return result

        if result["needs_review"]:
            nr = len(result["needs_review"])
            print(f"\n[!] 检测到 {nr} 个 NEEDS_REVIEW addon, 已跳过未应用.")
            print("    要纳入或排除请先编辑 policy.yaml, 再重跑 --apply.")

        if not result["will_sync"]:
            print("\n无可同步项. 完成.")
            return result

        print(f"\n开始同步 {len(result['will_sync'])} 文件...")
        applied = 0
        for item in result["will_sync"]:
            copy_with_crlf(item["src"], item["dst"], self.policy)
            applied += 1
        print(f"完成. 同步 {applied} 文件.")
        print("下一步: git status 检查变更, 然后手动 commit + push.")
        return result

    # ------------------------------------------------------------------
    # Analysis
    # ------------------------------------------------------------------

    def _analyze(self) -> dict[str, Any]:
        p = self.policy
        result: dict[str, Any] = {
            "will_sync": [],
            "will_skip": [],
            "needs_review": [],
            "project_only": [],
            "stats": {
                "addons_common": 0,
                "addons_server_only": 0,
                "addons_project_only": 0,
                "sync_add": 0,
                "sync_update": 0,
                "sync_total": 0,
                "needs_review": 0,
            },
        }

        # --- <ProjectGamemode> ---
        self._analyze_jb(result)

        # --- addons ---
        self._analyze_addons(result)

        st = result["stats"]
        st["sync_total"] = st["sync_add"] + st["sync_update"]
        st["needs_review"] = len(result["needs_review"])
        return result

    def _analyze_jb(self, result: dict[str, Any]) -> None:
        paths = self.paths
        srv_root = paths.server_jb
        proj_root = paths.project_jb

        for sf in _get_files_recursive(srv_root):
            if not sf.is_file():
                continue
            rel = _rel(srv_root, sf)
            if is_file_excluded(rel, self.policy):
                result["will_skip"].append({"reason": "ExtExclude", "path": f"{self.policy['ProjectGamemode']}/{rel}"})
                continue
            dst = proj_root / rel
            if not dst.exists():
                result["will_sync"].append({
                    "kind": "jb", "addon": f"({self.policy['ProjectGamemode']})", "rel": rel,
                    "src": str(sf), "dst": str(dst), "action": "ADD",
                })
                result["stats"]["sync_add"] += 1
            else:
                sh = get_normalized_hash(str(sf))
                dh = get_normalized_hash(str(dst))
                if sh and dh and sh != dh:
                    result["will_sync"].append({
                        "kind": "jb", "addon": f"({self.policy['ProjectGamemode']})", "rel": rel,
                        "src": str(sf), "dst": str(dst), "action": "UPDATE",
                    })
                    result["stats"]["sync_update"] += 1

        # project-only jb files
        for pf in _get_files_recursive(proj_root):
            if not pf.is_file():
                continue
            rel = _rel(proj_root, pf)
            if is_file_excluded(rel, self.policy):
                continue
            srv_file = srv_root / rel
            if not srv_file.exists():
                hint = get_suspicious_hint(rel, self.policy)
                result["project_only"].append({
                    "kind": "jb", "addon": f"({self.policy['ProjectGamemode']})", "rel": rel, "hint": hint,
                })

    def _analyze_addons(self, result: dict[str, Any]) -> None:
        paths = self.paths
        srv_dir = paths.server_addons
        proj_dir = paths.project_addons

        srv_names = {d.name for d in srv_dir.iterdir() if d.is_dir()} if srv_dir.exists() else set()
        proj_names = {d.name for d in proj_dir.iterdir() if d.is_dir()} if proj_dir.exists() else set()

        common = srv_names & proj_names
        server_only = srv_names - proj_names
        project_only = proj_names - srv_names

        result["stats"]["addons_common"] = len(common)
        result["stats"]["addons_server_only"] = len(server_only)
        result["stats"]["addons_project_only"] = len(project_only)

        # common addons: file-by-file compare
        for name in sorted(common):
            if is_addon_excluded(name, self.policy):
                result["will_skip"].append({"reason": "AddonExclude", "path": f"addons/{name} (共有但显式排除)"})
                continue
            self._compare_addon_files(name, paths, result)

        # server-only addons
        for name in sorted(server_only):
            if is_addon_excluded(name, self.policy):
                result["will_skip"].append({"reason": "AddonExclude", "path": f"addons/{name} (服务端独有但显式排除)"})
                continue
            if is_addon_included(name, self.policy):
                srv_root = paths.server_addons / name
                dst_root = paths.project_addons / name
                for sf in _get_files_recursive(srv_root):
                    if not sf.is_file():
                        continue
                    rel = _rel(srv_root, sf)
                    dst = dst_root / rel
                    result["will_sync"].append({
                        "kind": "addon", "addon": name, "rel": rel,
                        "src": str(sf), "dst": str(dst), "action": "ADD",
                    })
                    result["stats"]["sync_add"] += 1
                continue
            # NEEDS_REVIEW
            srv_root = paths.server_addons / name
            all_files = [f for f in _get_files_recursive(srv_root) if f.is_file()]
            lua_files = [f for f in all_files if f.suffix.lower() == ".lua"]
            total_kb = _size_kb(sum(f.stat().st_size for f in all_files))
            if len(lua_files) == 0:
                hint = "看似纯资源 (无 lua) — 建议加入 ExcludeAddons 或 ExcludeDirPatterns"
            elif len(lua_files) < 3:
                hint = f"lua 极少 ({len(lua_files)}) — 评估是否真的需要"
            else:
                hint = f"含 {len(lua_files)} 个 lua — 评估业务相关性后追加到 IncludeAddons"
            result["needs_review"].append({
                "addon": name,
                "file_count": len(all_files),
                "lua_count": len(lua_files),
                "size_kb": total_kb,
                "hint": hint,
            })

        # project-only addons
        for name in sorted(project_only):
            hint = get_suspicious_hint(name, self.policy)
            result["project_only"].append({
                "kind": "addon-dir", "addon": name, "rel": "", "hint": hint,
            })

    def _compare_addon_files(self, name: str, paths: Paths, result: dict[str, Any]) -> None:
        srv_root = paths.server_addons / name
        dst_root = paths.project_addons / name

        srv_files = {
            _rel(srv_root, f): str(f)
            for f in _get_files_recursive(srv_root)
            if f.is_file() and not is_file_excluded(_rel(srv_root, f), self.policy)
        }
        dst_files = {
            _rel(dst_root, f): str(f)
            for f in _get_files_recursive(dst_root)
            if f.is_file() and not is_file_excluded(_rel(dst_root, f), self.policy)
        }

        for rel, src in srv_files.items():
            if rel not in dst_files:
                dst = str(dst_root / rel)
                result["will_sync"].append({
                    "kind": "addon", "addon": name, "rel": rel,
                    "src": src, "dst": dst, "action": "ADD",
                })
                result["stats"]["sync_add"] += 1
            else:
                sh = get_normalized_hash(src)
                dh = get_normalized_hash(dst_files[rel])
                if sh and dh and sh != dh:
                    result["will_sync"].append({
                        "kind": "addon", "addon": name, "rel": rel,
                        "src": src, "dst": dst_files[rel], "action": "UPDATE",
                    })
                    result["stats"]["sync_update"] += 1

        for rel, dst in dst_files.items():
            if rel not in srv_files:
                hint = get_suspicious_hint(rel, self.policy)
                result["project_only"].append({
                    "kind": "addon-file", "addon": name, "rel": rel, "hint": hint,
                })


# ---------------------------------------------------------------------------
# Report rendering
# ---------------------------------------------------------------------------

def _print_console(result: dict[str, Any]) -> None:
    st = result["stats"]
    sync_count = st["sync_total"]
    cyan = lambda s: s  # simplified; no color on non-Windows
    green = lambda s: s
    yellow = lambda s: s
    magenta = lambda s: s
    gray = lambda s: s
    red = lambda s: s
    _c = gray
    _g = green
    _y = yellow
    _m = magenta

    print()
    print("== 服务端 → 项目仓库 同步报告 ==")
    print()
    print("-- 概览 --")
    print(f"WILL_SYNC:    {sync_count} 文件 (+{st['sync_add']} ~{st['sync_update']})")
    print(f"WILL_SKIP:    {len(result['will_skip'])}")
    nr = len(result["needs_review"])
    print(f"NEEDS_REVIEW: {nr} 个新 addon")
    print(f"PROJECT_ONLY: {len(result['project_only'])} 项")
    print(f"Addons: 共有 {st['addons_common']}, "
          f"仅服务端 {st['addons_server_only']}, "
          f"仅项目 {st['addons_project_only']}")
    print()

    if result["needs_review"]:
        print("-- NEEDS_REVIEW --")
        for n in result["needs_review"]:
            print(f"  {n['addon']:<45} {n['file_count']:>4} files / "
                  f"{n['lua_count']:>3} lua / {n['size_kb']:>7} KB")
            print(f"      Hint: {n['hint']}")
        print("  → 审完后追加到 policy.yaml 的 IncludeAddons / ExcludeAddons / ExcludeDirPatterns")
        print()

    if result["will_sync"]:
        print("-- WILL_SYNC --")
        by_addon: dict[str, list[dict]] = defaultdict(list)
        for item in result["will_sync"]:
            by_addon[item["addon"]].append(item)
        for name in sorted(by_addon):
            items = by_addon[name]
            adds = sum(1 for i in items if i["action"] == "ADD")
            upds = sum(1 for i in items if i["action"] == "UPDATE")
            print(f"  {name:<50} +{adds} ~{upds}")
        print()

    suspicious = [po for po in result["project_only"] if po.get("hint")]
    if suspicious:
        print("-- PROJECT_ONLY (可疑) --")
        for po in suspicious:
            name = f"{po['addon']}/{po['rel']}" if po["rel"] else po["addon"]
            print(f"  {name:<60} (~{po['hint']})")
        print()


def _write_markdown(result: dict[str, Any], report_path: str) -> None:
    st = result["stats"]
    lines: list[str] = []
    lines.append("# 服务端 → 项目仓库 同步报告")
    lines.append("")
    lines.append(f"生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append("")

    # Overview
    lines.append("## 概览")
    lines.append(f"- WILL_SYNC:    {st['sync_total']} 文件 (新增 {st['sync_add']}, 修改 {st['sync_update']})")
    lines.append(f"- WILL_SKIP:    {len(result['will_skip'])} 文件/项")
    lines.append(f"- NEEDS_REVIEW: {len(result['needs_review'])} 个新 addon")
    lines.append(f"- PROJECT_ONLY: {len(result['project_only'])} 项")
    lines.append(f"- Addons: 共有 {st['addons_common']}, "
                 f"仅服务端 {st['addons_server_only']}, "
                 f"仅项目 {st['addons_project_only']}")
    lines.append("")

    # NEEDS_REVIEW
    if result["needs_review"]:
        lines.append("## NEEDS_REVIEW (服务端新 addon, 既不在 Include 也不在 Exclude)")
        for n in result["needs_review"]:
            lines.append(f"- `{n['addon']}` - {n['file_count']} 文件, {n['lua_count']} lua, {n['size_kb']} KB")
            lines.append(f"    Hint: {n['hint']}")
        lines.append("")
        lines.append("  → 请审完后追加到 policy.yaml 的 IncludeAddons 或 ExcludeAddons (或 ExcludeDirPatterns)")
        lines.append("")

    # WILL_SYNC
    if result["will_sync"]:
        lines.append("## WILL_SYNC")
        by_addon: dict[str, list[dict]] = defaultdict(list)
        for item in result["will_sync"]:
            by_addon[item["addon"]].append(item)
        for name in sorted(by_addon):
            items = by_addon[name]
            adds = sum(1 for i in items if i["action"] == "ADD")
            upds = sum(1 for i in items if i["action"] == "UPDATE")
            lines.append(f"- `{name}`: +{adds} 新增, ~{upds} 修改")
            for it in sorted(items, key=lambda x: (x["action"], x["rel"])):
                sym = "+" if it["action"] == "ADD" else "~"
                lines.append(f"    {sym} {it['rel']}")
        lines.append("")

    # PROJECT_ONLY
    if result["project_only"]:
        lines.append("## PROJECT_ONLY (仅记录, 绝不删除)")
        suspicious = [po for po in result["project_only"] if po.get("hint")]
        normal = [po for po in result["project_only"] if not po.get("hint")]
        if suspicious:
            lines.append("  可疑 (符合 SuspiciousProjectOnlyPatterns):")
            for po in suspicious:
                name = f"{po['addon']}/{po['rel']}" if po["rel"] else po["addon"]
                lines.append(f"- `{name}` (匹配: {po['hint']})")
        if normal:
            lines.append("  常规 (项目独有 addon/文件):")
            for po in sorted(normal, key=lambda x: x["addon"]):
                name = f"{po['addon']}/{po['rel']}" if po["rel"] else po["addon"]
                lines.append(f"- `{name}`")
        lines.append("")

    # WILL_SKIP
    if result["will_skip"]:
        lines.append("## WILL_SKIP (按 policy 跳过)")
        by_reason: dict[str, int] = defaultdict(int)
        for s in result["will_skip"]:
            by_reason[s["reason"]] += 1
        for reason, count in sorted(by_reason.items()):
            lines.append(f"- {reason}: {count} 项")
        lines.append("")

    with open(report_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="服务端 → 项目仓库 代码同步工具")
    parser.add_argument("--apply", action="store_true", help="执行同步 (默认 dry-run)")
    parser.add_argument("--report", type=str, help="将报告写入 markdown 文件")
    parser.add_argument("--policy", type=str, help="自定义 policy 文件路径")
    parser.add_argument("--server-root", type=str, help="覆盖 policy 中的 ServerRoot")
    parser.add_argument("--project-root", type=str, help="项目仓库根 (默认从脚本位置推算)")
    args = parser.parse_args()

    p = load_policy(args.policy)
    paths = get_paths(p, args.project_root, args.server_root)
    engine = SyncEngine(p, paths)
    engine.run(apply=args.apply, report_path=args.report)


if __name__ == "__main__":
    main()
