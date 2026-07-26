"""Interactive CLI menu for GMod server-sync tools.

Orchestrates sync, deploy, remote, and git operations.
Run directly for an interactive menu:

    python cli.py
"""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# Windows 控制台默认 GBK, ✓/⚠/中文输出会炸 (同 server-sync.py 入口处理)
if sys.platform.startswith("win"):
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

# Ensure local modules can be imported
_script_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(_script_dir))

from policy import get_paths, load_policy  # noqa: E402
from sync import SyncEngine  # noqa: E402
from deploy import DeployEngine  # noqa: E402
from remote import RemoteEngine  # noqa: E402

PROJECT_ROOT = _script_dir.parent.parent.resolve()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _clear():
    os.system("clear" if os.name == "posix" else "cls")


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git"] + list(args), cwd=str(PROJECT_ROOT))


def _git_output(*args: str) -> str:
    result = subprocess.run(
        ["git"] + list(args), cwd=str(PROJECT_ROOT),
        capture_output=True, text=True,
    )
    return result.stdout.strip()


def _confirm(prompt: str) -> bool:
    a = input(f"{prompt} (y/n): ").strip().lower()
    return a in ("y", "yes")


def _wait_enter():
    input("\n按 Enter 返回菜单...")


def _get_branch() -> str:
    try:
        return _git_output("rev-parse", "--abbrev-ref", "HEAD")
    except Exception:
        return "?"


def _is_dirty() -> bool:
    try:
        return bool(_git_output("status", "--porcelain"))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Display
# ---------------------------------------------------------------------------

def _header():
    _clear()
    print()
    print("  ===============================================")
    print("   GMod 服务端 ↔ 项目仓库 同步工具")
    print("  ===============================================")
    print("  本菜单仅操作 test 目标; 正式服 (prod) 请走: python server-sync.py remote --target prod --apply")
    print()
    branch = _get_branch()
    dirty = _is_dirty()
    dirty_txt = " (有未提交改动)" if dirty else ""
    if branch:
        print(f"  当前分支: {branch}{dirty_txt}")
    print()


def _menu():
    print("  半自动:")
    print("   [A] 拉回服务端改动 → 提交 → 部署 (分步确认)")
    print()
    print("  服务端 → 项目仓库:")
    print("   [1] 检查服务端的差异 (预览, 不修改文件)")
    print("   [2] 同步服务端改动到项目")
    print()
    print("  项目仓库 → 服务端 (本机):")
    print("   [3] 检查待部署的文件 (预览, 不修改文件)")
    print("   [4] 部署项目代码到服务端")
    print("   [5] 强制部署 (跳过 hotfix 检查)")
    print()
    print("  远程 SSH (testserver, tar+rsync):")
    print("   [E] 远程部署预览 (dry-run, 不写 live)")
    print("   [D] 远程部署到 live (-Apply)")
    print("   [F] 远程 hotfix 反向检测 (-Pull, 只读)")
    print()
    print("  Git:")
    print("   [6] 查看 status / 最近提交")
    print("   [7] 拉取远端最新 (git pull)")
    print("   [8] 提交当前改动")
    print("   [9] 推送当前分支 (git push)")
    print()
    print("  其他:")
    print("   [H] 使用说明 / 推荐流程")
    print("   [P] 编辑 policy.yaml")
    print("   [R] 输出 markdown 报告")
    print("   [Q] 退出")
    print()


def _help():
    _clear()
    print()
    print("  ===============================================")
    print("   使用说明")
    print("  ===============================================")
    print()
    print("  这个工具用来在两个地方之间搬代码:")
    print("    - 服务端: garrysmod 实际跑的代码")
    print("    - 项目仓库: 当前 git 仓库 (代码版本归档)")
    print()
    print("  两个端都可能被改动:")
    print("    - admin 在服务端临时改 lua (称为 hotfix)")
    print("    - 开发者在 git 里 commit (称为开发改动)")
    print()
    print("  两个方向的操作:")
    print("    [1][2] 同步: 服务端 → 项目  (把 hotfix 拉回 git)")
    print("    [3][4] 部署: 项目 → 服务端  (把 git 代码推到运行环境)")
    print()
    print("  推荐流程 (避免覆盖丢失):")
    print("    1. 先 [1] 看一眼服务端有没有未入库的 hotfix")
    print("    2. 如果有, [2] 同步回项目, 然后 [8] 提交, [9] 推送")
    print("    3. 此时 git 里包含了所有改动, [4] 部署到服务端是安全的")
    print("    4. 部署完成后, 重启 gmod 服务端让代码生效")
    print()
    print("  快捷方式:")
    print("    [A] 把 1→2→8→9→4 串起来执行, 每一步都会停下来等你确认.")
    print("         适合'服务端有 hotfix 但没冲突'的常规场景.")
    print()
    print("  其他端的关系:")
    print("    - 部署前会自动检查服务端 hotfix, 有就中止防止覆盖")
    print("    - [5] 强制部署会跳过这个检查, 服务端的 hotfix 会丢失")
    print("    - 资源文件 (.vtf .mdl .ani 等) 永远不在同步范围内")
    print("    - 项目独有的 addon (开发用工具等) 部署时也会推过去")
    print("      不希望部署的, 把名字加到 policy.yaml 的 ExcludeAddons")
    print()
    _wait_enter()


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------

def _run_sync(apply: bool = False, report_path: str | None = None):
    p = load_policy()
    paths = get_paths(p, str(PROJECT_ROOT))
    engine = SyncEngine(p, paths)
    engine.run(apply=apply, report_path=report_path)


def _run_deploy(apply: bool = False, force: bool = False):
    p = load_policy()
    paths = get_paths(p, str(PROJECT_ROOT))
    engine = DeployEngine(p, paths)
    engine.run(apply=apply, force=force)


def _run_remote(apply: bool = False, pull: bool = False, force: bool = False):
    p = load_policy()
    engine = RemoteEngine(p, str(PROJECT_ROOT), target="test")
    if pull:
        engine.pull()
    else:
        engine.deploy(apply=apply, force=force)


def _auto_flow():
    _clear()
    print()
    print("== 半自动: 同步 → 提交 → 部署 ==")
    print("将依次执行 5 步, 每一步前都会停下确认.")
    print()

    # Step 0: branch protection
    branch = _get_branch()
    if branch in ("main", "master"):
        print(f"[提醒] 你当前在 {branch} 分支.")
        print("直接在 main 上 commit 会绕过 PR 流程, 建议先开一个临时同步分支.")
        default = f"sync/{datetime.now().strftime('%Y-%m-%d')}"
        new_branch = input(f"新分支名 (回车 = {default}, 输入 - 表示就在 {branch} 上继续): ").strip()
        if not new_branch:
            new_branch = default
        if new_branch != "-":
            # Check if branch exists
            existing = _git_output("rev-parse", "--verify", "--quiet", f"refs/heads/{new_branch}")
            if existing:
                print(f"切换到已有分支 {new_branch}...")
                _git("checkout", new_branch)
            else:
                print(f"新建并切换到分支 {new_branch}...")
                _git("checkout", "-b", new_branch)
            print()
        else:
            print(f"继续在 {branch} 上操作...")
            print()

    # Step 1: preview
    print("[步骤 1/5] 检查服务端有哪些未入库改动...")
    print()
    _run_sync(apply=False)
    print()
    if not _confirm("继续?"):
        print("已取消.")
        return

    # Step 2: sync
    print()
    print("[步骤 2/5] 把服务端的改动写入项目工作树 (CRLF 格式)...")
    print()
    _run_sync(apply=True)
    print()

    print("当前 git 状态:")
    _git("status", "--short")
    print()
    if not _confirm("上面这些改动看起来 OK, 继续提交?"):
        print("已取消, 改动已写入工作树, 你可以手动处理.")
        return

    # Step 3: commit
    print()
    print("[步骤 3/5] 提交改动到 git...")
    default_msg = f"chore: 同步服务端 hotfix {datetime.now().strftime('%Y-%m-%d')}"
    msg = input(f'commit message (回车 = "{default_msg}"): ').strip()
    if not msg:
        msg = default_msg
    _git("add", "-A")
    _git("commit", "-m", msg)
    print()
    if not _confirm("继续推送到远端?"):
        print("已取消, commit 留在本地.")
        return

    # Step 4: push
    print()
    print("[步骤 4/5] 推送到远端...")
    cur_branch = _get_branch()
    has_upstream = bool(_git_output("rev-parse", "--abbrev-ref", f"{cur_branch}@{{upstream}}"))
    if has_upstream:
        _git("push")
    else:
        print(f"首次推送, 设置 origin/{cur_branch} 追踪...")
        _git("push", "-u", "origin", cur_branch)
    print()
    if not _confirm("继续部署到服务端?"):
        print("已取消, 远端已更新但服务端未部署.")
        return

    # Step 5: deploy
    print()
    print("[步骤 5/5] 部署项目代码到服务端 (LF 格式)...")
    print()
    _run_deploy(apply=True)
    print()
    print("全部完成. 记得重启 gmod 服务端.")
    if cur_branch not in ("main", "master"):
        print()
        print(f"提示: 当前在 {cur_branch} 分支, 改动已 push 但还没合并到 main.")
        print("你可以在 GitHub 开 PR, 或本地 git checkout main && git merge ...")


def _edit_policy():
    policy_path = str(_script_dir / "policy.yaml")
    editor = os.environ.get("EDITOR", os.environ.get("VISUAL", "nano"))
    print()
    print(f"在编辑器中打开 {policy_path}")
    print("保存并关闭编辑器后即可生效.")
    _wait_enter()
    subprocess.run([editor, policy_path])


def _gen_report():
    print()
    default = str(PROJECT_ROOT / "sync-report.md")
    path = input(f"报告输出路径 (回车 = {default}): ").strip()
    if not path:
        path = default
    _run_sync(apply=False, report_path=path)
    _wait_enter()


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def main():
    while True:
        try:
            _header()
            _menu()
            choice = input("请选择: ").strip().upper()
        except (EOFError, KeyboardInterrupt):
            print("\n已退出.")
            break

        if choice == "Q":
            print()
            print("已退出.")
            break
        elif choice == "H":
            _help()
        elif choice == "A":
            _auto_flow()
            _wait_enter()
        elif choice == "1":
            print()
            _run_sync(apply=False)
            _wait_enter()
        elif choice == "2":
            print()
            print("此操作会将服务端的改动写入项目工作树 (CRLF 格式).")
            if _confirm("继续?"):
                _run_sync(apply=True)
                print()
                print("完成后建议运行 git status 查看改动并提交.")
            else:
                print("已取消.")
            _wait_enter()
        elif choice == "3":
            print()
            _run_deploy(apply=False)
            _wait_enter()
        elif choice == "4":
            print()
            print("此操作会将项目代码写入服务端 (LF 格式), 重启后生效.")
            print("若服务端存在未入库改动, 脚本会自动中止并提示.")
            if _confirm("执行部署?"):
                _run_deploy(apply=True)
            else:
                print("已取消.")
            _wait_enter()
        elif choice == "5":
            print()
            print("强制部署会跳过 hotfix 检查, 服务端的未入库改动将被覆盖.")
            if _confirm("确认?"):
                _run_deploy(apply=True, force=True)
            else:
                print("已取消.")
            _wait_enter()
        elif choice == "E":
            print()
            print("远程部署预览 (tar+rsync dry-run, 不写 live)...")
            _run_remote(apply=False)
            _wait_enter()
        elif choice == "D":
            print()
            print("此操作会通过远程 rsync 把项目代码合并进 testserver 的 live (LF 格式).")
            print("不加 --delete, 远程独有目录/配置/data 全部保留. 重启服务端后生效.")
            if _confirm("执行远程部署 -Apply?"):
                _run_remote(apply=True)
            else:
                print("已取消.")
            _wait_enter()
        elif choice == "F":
            print()
            print("远程 hotfix 反向检测 (只读, 列出远程比本地新/不同的代码)...")
            _run_remote(pull=True)
            _wait_enter()
        elif choice == "6":
            print()
            print("-- git status --")
            _git("status", "--short")
            print()
            print("-- 最近 8 条提交 --")
            _git("log", "--oneline", "-8")
            _wait_enter()
        elif choice == "7":
            print()
            print("从远端拉取最新...")
            _git("pull", "--ff-only")
            _wait_enter()
        elif choice == "8":
            print()
            _git("status", "--short")
            print()
            msg = input("请输入 commit message (留空取消): ").strip()
            if not msg:
                print("已取消.")
            else:
                _git("add", "-A")
                _git("commit", "-m", msg)
            _wait_enter()
        elif choice == "9":
            print()
            _git("push")
            _wait_enter()
        elif choice == "P":
            _edit_policy()
        elif choice == "R":
            _gen_report()
        elif choice == "":
            pass
        else:
            print(f"\n无效选项: {choice}")
            _wait_enter()


if __name__ == "__main__":
    main()
