#!/usr/bin/env python3
"""GMod Server Sync — unified CLI for AI and scripting.

Subcommands:
    sync      Server → project repository sync
    deploy    Project → server deployment
    remote    SSH remote sync (test/prod)

Usage:
    python server-sync.py sync [--apply] [--report PATH]
    python server-sync.py deploy [--apply] [--force]
    python server-sync.py remote [--target test|prod] [--apply] [--pull] [--backup] [--restore DIR] [--stage-only]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Windows 控制台默认 GBK, ✓/⚠/中文输出会炸 UnicodeEncodeError
# (2026-06-12 首次实战 --apply 实锤; 模式抄 .claude/hooks/stop-quality-gate.py)
if sys.platform.startswith("win"):
    for _stream in (sys.stdout, sys.stderr):
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

_script_dir = Path(__file__).resolve().parent
sys.path.insert(0, str(_script_dir))

from policy import collect_include_paths, get_paths, load_policy  # noqa: E402
from sync import SyncEngine  # noqa: E402
from deploy import DeployEngine  # noqa: E402
from remote import RemoteEngine, _auto_summary  # noqa: E402
from remote_log import log_remote, pull_remote_logs  # noqa: E402

PROJECT_ROOT = _script_dir.parent.parent.resolve()


def _common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--policy", type=str, help="Custom policy file path")
    parser.add_argument("--server-root", type=str, help="Override policy ServerRoot")
    parser.add_argument("--project-root", type=str, help="Project root (default: auto-detect)")


def cmd_sync(args: argparse.Namespace) -> None:
    p = load_policy(args.policy)
    project_root = args.project_root or str(PROJECT_ROOT)
    paths = get_paths(p, project_root, args.server_root)
    engine = SyncEngine(p, paths)
    engine.run(apply=args.apply, report_path=args.report)


def cmd_deploy(args: argparse.Namespace) -> None:
    p = load_policy(args.policy)
    project_root = args.project_root or str(PROJECT_ROOT)
    paths = get_paths(p, project_root, args.server_root)
    engine = DeployEngine(p, paths)
    engine.run(apply=args.apply, force=args.force)


def cmd_remote(args: argparse.Namespace) -> None:
    p = load_policy(args.policy)
    target = args.target or p.get("DefaultRemoteTarget", "test")
    project_root = args.project_root or str(PROJECT_ROOT)
    engine = RemoteEngine(
        p,
        project_root,
        target=target,
        ssh_alias=args.alias,
        include_paths=collect_include_paths(
            path_args=args.path,
            file_args=getattr(args, "file", None),
            sync_md_args=getattr(args, "sync_md", None),
            project_root=PROJECT_ROOT,
        ),
        ssh_config=args.ssh_config,
        summary=getattr(args, "summary", None),
    )

    # Derive a machine-oriented operation label + mode, mirroring cli's
    # remote_cmd.py so remote logs are consistent across entry points.
    if args.pull:
        op_label, op_mode = "pull", "dry-run"
    elif args.backup:
        op_label, op_mode = "backup", "live"
    elif args.restore:
        op_label, op_mode = "restore", "live" if args.apply else "dry-run"
    elif args.stage_only:
        op_label, op_mode = "stage-only", "dry-run"
    else:
        op_label = "deploy"
        op_mode = "live" if args.apply else "dry-run"

    _summary = getattr(args, "summary", None)
    detail = f"target={target}"

    log_remote(engine, f"{op_label}|{op_mode}|started", detail=detail, summary=_summary)
    try:
        if args.backup:
            engine.backup()
        elif args.restore:
            engine.restore(args.restore, apply=args.apply)
        elif args.pull:
            engine.pull()
        elif args.stage_only:
            engine.stage_only()
        else:
            engine.deploy(apply=args.apply, force=args.force)
        log_remote(engine, f"{op_label}|{op_mode}|ok", detail=detail, summary=_summary)
    except BaseException:
        log_remote(engine, f"{op_label}|{op_mode}|fail", detail=detail,
                   summary=_summary or _auto_summary(op_label, target, error=True))
        raise
    finally:
        pull_remote_logs(engine, target)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="GMod Server Sync — unified CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # sync
    p_sync = sub.add_parser("sync", help="Server → project sync")
    _common_args(p_sync)
    p_sync.add_argument("--apply", action="store_true", help="Execute sync (default: dry-run)")
    p_sync.add_argument("--report", type=str, help="Write markdown report to file")
    p_sync.set_defaults(func=cmd_sync)

    # deploy
    p_deploy = sub.add_parser("deploy", help="Project → server deploy")
    _common_args(p_deploy)
    p_deploy.add_argument("--apply", action="store_true", help="Execute deploy (default: dry-run)")
    p_deploy.add_argument("--force", action="store_true", help="Skip hotfix check")
    p_deploy.set_defaults(func=cmd_deploy)

    # remote
    p_remote = sub.add_parser("remote", help="SSH remote sync")
    _common_args(p_remote)
    p_remote.add_argument("--apply", action="store_true", help="Write to live (default: dry-run)")
    p_remote.add_argument("--pull", action="store_true", help="Hotfix detection (read-only)")
    p_remote.add_argument("--backup", action="store_true", help="Pre-deploy backup only")
    p_remote.add_argument("--restore", type=str, help="Restore from backup dir (needs --apply)")
    p_remote.add_argument("--force", action="store_true", help="Skip NEEDS_REVIEW guard")
    p_remote.add_argument("--stage-only", action="store_true", help="Offline audit (no SSH)")
    p_remote.add_argument("--target", choices=["test", "prod"], help="Deploy target")
    p_remote.add_argument("--alias", type=str, help="Override SSH alias")
    p_remote.add_argument("--ssh-config", type=str, help="Optional SSH config path (passes ssh -F)")
    p_remote.add_argument("--path", action="append", default=[], help="Only sync this repo-relative file/dir; repeatable")
    p_remote.add_argument("--file", action="append", default=[], help="Exact repo-relative file; must exist; repeatable")
    p_remote.add_argument("--sync-md", action="append", default=[], dest="sync_md", help="Read file list from task sync.md table; repeatable")
    p_remote.add_argument("--summary", type=str, help="操作内容简述(写远端日志用; 省略则自动生成)")
    p_remote.set_defaults(func=cmd_remote)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
