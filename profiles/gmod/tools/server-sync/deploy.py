"""Project → server deployment tool.

Deploys code from the project repository to the GMod server.
Detects server-side hotfixes before deploying to prevent overwrites.
Converts text files to LF for server use.

Usage:
    python deploy.py                # dry-run (preview)
    python deploy.py --apply        # execute deploy
    python deploy.py --apply --force  # skip hotfix check
    python deploy.py --policy path  # custom policy file
    python deploy.py --server-root D:/path  # override server root
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from policy import (  # noqa: E402
    Paths,
    copy_with_lf,
    get_files_recursive,
    get_normalized_hash,
    get_paths,
    is_addon_excluded,
    is_file_excluded,
    load_policy,
    relative_path,
)


_get_files_recursive = get_files_recursive
_rel = relative_path


def _deploy_diff_struct(plan: list[dict]) -> dict:
    """Build a structured ``progress.diff`` payload from a deploy plan.

    DeployEngine holds structured plan items (``action``/``where``/``rel``),
    so the diff is assembled directly (no rsync-regex round-trip).
    """
    from collections import Counter
    addon_counts: Counter[str] = Counter()
    files: list[dict[str, str]] = []
    action_map = {"ADD": "added", "UPDATE": "modified"}
    for p in plan:
        addon = p.get("where") or _addon_group(p.get("rel", ""))
        rel = p.get("rel", "")
        change = action_map.get(p.get("action", ""), "unknown")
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


class DeployEngine:
    def __init__(self, policy: dict[str, Any], paths: Paths):
        self.policy = policy
        self.paths = paths
        self.project_gamemode = policy["ProjectGamemode"]

    def run(self, apply: bool = False, force: bool = False, on_progress=None) -> dict[str, Any]:
        """Run deploy. Returns result dict with plan and hotfixes.

        ``on_progress(phase, files=..., diff=...)`` optional callback;
        ``None`` = no-op (text output unchanged, backward-compat guard).
        """
        result: dict[str, Any] = {"plan": [], "hotfixes": []}

        print()
        print("== 部署到服务端 ==")
        print(f"项目: {self.paths.project_root}")
        print(f"服务端: {self.policy['ServerRoot']}")
        print()

        # Hotfix detection
        if not force:
            print("检查服务端是否存在未入库改动...")
            result["hotfixes"] = self._find_hotfixes()
            if result["hotfixes"]:
                hf = result["hotfixes"]
                print()
                print(f"[警告] 检测到 {len(hf)} 处服务端独有改动, 部署会将其覆盖丢失.")
                for h in hf[:12]:
                    print(f"    {h['where']:<30} {h['rel']:<50} ({h['why']})")
                if len(hf) > 12:
                    print(f"    ... 另有 {len(hf) - 12} 处未列出")
                print()
                print("建议: 先运行 sync.py --apply 将这些改动同步回项目并提交, 再执行部署.")
                print("若已确认这些改动可以丢弃, 可使用 --force 跳过此检查.")
                if not apply:
                    print()
                    print("(当前为预览模式, 下方仍会列出预计部署的文件; 实际部署需先解决上述问题)")
                else:
                    print()
                    print("部署中止.")
                    sys.exit(1)
            else:
                print("服务端无未入库改动.")
                print()

        # Collect plan
        plan = self._collect_plan()
        result["plan"] = plan

        adds = sum(1 for p in plan if p["action"] == "ADD")
        upds = sum(1 for p in plan if p["action"] == "UPDATE")

        if on_progress:
            on_progress(
                "plan",
                files=len(plan),
                diff=_deploy_diff_struct(plan),
            )

        print("-- 部署清单 --")
        print(f"共 {len(plan)} 个文件 (新增 {adds}, 修改 {upds})")
        print()

        if plan:
            by_where: dict[str, list[dict]] = defaultdict(list)
            for p in plan:
                by_where[p["where"]].append(p)
            for where in sorted(by_where):
                items = by_where[where]
                a = sum(1 for i in items if i["action"] == "ADD")
                u = sum(1 for i in items if i["action"] == "UPDATE")
                print(f"  {where:<50} +{a} ~{u}")
            print()

        if not apply:
            if not plan:
                print("服务端已与项目一致, 无需部署.")
            else:
                print("当前为预览模式. 加 --apply 执行实际部署.")
            return result

        # Apply
        if not plan:
            print("无文件需要部署.")
            return result

        print("开始部署...")
        done = 0
        for it in plan:
            copy_with_lf(it["src"], it["dst"], self.policy)
            done += 1
        print(f"部署完成, 共写入 {done} 个文件.")
        print()
        print("请重启 gmod 服务端以加载新代码 (已加载的 lua 不会自动刷新).")
        return result

    # ------------------------------------------------------------------
    # Hotfix detection
    # ------------------------------------------------------------------

    def _find_hotfixes(self) -> list[dict]:
        hotfixes: list[dict] = []
        paths = self.paths
        p = self.policy

        # project gamemode tree
        gm = self.project_gamemode
        srv_root = paths.server_jb
        proj_root = paths.project_jb
        for sf in _get_files_recursive(srv_root):
            if not sf.is_file():
                continue
            if is_file_excluded(str(sf.relative_to(srv_root)), p):
                continue
            rel = _rel(srv_root, sf)
            dst = proj_root / rel
            if not dst.exists():
                hotfixes.append({"where": gm, "rel": rel, "why": "服务端独有, 项目缺失"})
                continue
            sh = get_normalized_hash(str(sf))
            dh = get_normalized_hash(str(dst))
            if sh and dh and sh != dh:
                hotfixes.append({"where": gm, "rel": rel, "why": "服务端版本较新"})

        # addons
        srv_dir = paths.server_addons
        proj_dir = paths.project_addons
        if srv_dir.exists():
            for d in sorted(srv_dir.iterdir()):
                if not d.is_dir():
                    continue
                name = d.name
                if is_addon_excluded(name, p):
                    continue
                srv_root = d
                dst_root = proj_dir / name
                if not dst_root.exists():
                    if name not in p.get("IncludeAddons", []):
                        continue
                    for sf in _get_files_recursive(srv_root):
                        if not sf.is_file():
                            continue
                        rel = _rel(srv_root, sf)
                        if is_file_excluded(rel, p):
                            continue
                        hotfixes.append({"where": f"addons/{name}", "rel": rel, "why": "应入库的 addon 在项目中缺失"})
                    continue
                for sf in _get_files_recursive(srv_root):
                    if not sf.is_file():
                        continue
                    rel = _rel(srv_root, sf)
                    if is_file_excluded(rel, p):
                        continue
                    dst = dst_root / rel
                    if not dst.exists():
                        hotfixes.append({"where": f"addons/{name}", "rel": rel, "why": "服务端独有文件"})
                        continue
                    sh = get_normalized_hash(str(sf))
                    dh = get_normalized_hash(str(dst))
                    if sh and dh and sh != dh:
                        hotfixes.append({"where": f"addons/{name}", "rel": rel, "why": "服务端版本较新"})

        return hotfixes

    # ------------------------------------------------------------------
    # Plan collection
    # ------------------------------------------------------------------

    def _collect_plan(self) -> list[dict]:
        plan: list[dict] = []
        paths = self.paths
        p = self.policy

        # project gamemode tree
        gm = self.project_gamemode
        proj_root = paths.project_jb
        srv_root = paths.server_jb
        for pf in _get_files_recursive(proj_root):
            if not pf.is_file():
                continue
            rel = _rel(proj_root, pf)
            if is_file_excluded(rel, p):
                continue
            dst = srv_root / rel
            if not dst.exists():
                plan.append({"where": gm, "rel": rel, "src": str(pf), "dst": str(dst), "action": "ADD"})
            else:
                ph = get_normalized_hash(str(pf))
                sh = get_normalized_hash(str(dst))
                if ph and sh and ph != sh:
                    plan.append({"where": gm, "rel": rel, "src": str(pf), "dst": str(dst), "action": "UPDATE"})

        # addons
        proj_dir = paths.project_addons
        srv_dir = paths.server_addons
        if proj_dir.exists():
            for d in sorted(proj_dir.iterdir()):
                if not d.is_dir():
                    continue
                name = d.name
                if is_addon_excluded(name, p):
                    continue
                p_root = d
                s_root = srv_dir / name
                for pf in _get_files_recursive(p_root):
                    if not pf.is_file():
                        continue
                    rel = _rel(p_root, pf)
                    if is_file_excluded(rel, p):
                        continue
                    dst = s_root / rel
                    if not dst.exists():
                        plan.append({"where": f"addons/{name}", "rel": rel, "src": str(pf), "dst": str(dst), "action": "ADD"})
                    else:
                        ph = get_normalized_hash(str(pf))
                        sh = get_normalized_hash(str(dst))
                        if ph and sh and sh != ph:
                            plan.append({"where": f"addons/{name}", "rel": rel, "src": str(pf), "dst": str(dst), "action": "UPDATE"})

        return plan


def main() -> None:
    parser = argparse.ArgumentParser(description="项目 → 服务端 代码部署工具")
    parser.add_argument("--apply", action="store_true", help="执行部署 (默认预览)")
    parser.add_argument("--force", action="store_true", help="跳过 hotfix 检查 (确认无未入库改动时使用)")
    parser.add_argument("--policy", type=str, help="自定义 policy 文件路径")
    parser.add_argument("--server-root", type=str, help="覆盖 policy 中的 ServerRoot")
    parser.add_argument("--project-root", type=str, help="项目仓库根 (默认从脚本位置推算)")
    args = parser.parse_args()

    p = load_policy(args.policy)
    paths = get_paths(p, args.project_root, args.server_root)
    engine = DeployEngine(p, paths)
    engine.run(apply=args.apply, force=args.force)


if __name__ == "__main__":
    main()
