#!/usr/bin/env python3
"""热更新 — stage 入口(在操作机运行)。

职责(详见 .trellis/tasks/06-14-prod-hotreload-mapchange/design.md §5):
    复用 server-sync 的白名单 staging 构建 + tar-over-ssh,把 prod 白名单文件
    推到远程**影子暂存目录(HotreloadShadow)**——不碰 live——然后置 pending 标志。
    慢的网络传输发生在这里,与换图挂起窗口解耦;挂起窗口里只剩 apply 守护的
    本地秒级 rsync。

    文件集 = server-sync 同 target 白名单(DeployInclude* / ExcludeAddons /
    config.lua 保护),与 restart 部署完全一致,只是落点(shadow)与时机不同。

用法:
    python stage.py --target test          # 先在 test 演练
    python stage.py --target prod           # prod(交互式二次确认)
    python stage.py --target prod --yes     # 跳过确认(CI / 明确授权)
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_THIS = Path(__file__).resolve()
PROJECT_ROOT = _THIS.parent.parent.parent  # tools/hotreload → tools → repo
_SERVER_SYNC = PROJECT_ROOT / "tools" / "server-sync"
sys.path.insert(0, str(_SERVER_SYNC))

from policy import (  # noqa: E402
    MarkdownRunReport,
    RunLogger,
    add_gluapack_plugin_files,
    collect_include_paths,
    gluapack_config,
    print_report_path,
    report_write_safe,
    load_policy,
    shared_log_dir,
    try_init_markdown_report,
)
from remote import RemoteEngine, ssh_base_args, ssh_exec  # noqa: E402
from remote_log import log_remote, pull_remote_logs  # noqa: E402

# Windows 控制台 UTF-8(同 server-sync.py)
if sys.platform.startswith("win"):
    for _s in (sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            try:
                _s.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

# 影子内布局须镜像 live(daemon 据此 rsync shadow→live):
#   staging/addons         → shadow/addons
#   staging/<project_gamemode>  → shadow/<RemoteGamemode>  (= gamemodes/<tree>)
FLAG_REL = "data/hotreload"
MANIFEST_REL = "data/hotreload/manifest.json"


def _upload_subtree(alias: str, local_dir: Path, remote_dest: str, ssh_config: str | None = None) -> None:
    """tar 本地子目录内容 → ssh 全量替换远程 dest(rm -rf + mkdir + 解包)。"""
    if not local_dir.is_dir():
        return
    with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tf:
        tarball = tf.name
    try:
        subprocess.run(["tar", "-czf", tarball, "-C", str(local_dir), "."], check=True)
        unpack = f"rm -rf '{remote_dest}' && mkdir -p '{remote_dest}' && tar xzf - -C '{remote_dest}'"
        with open(tarball, "rb") as f:
            subprocess.run([*ssh_base_args(alias, ssh_config), unpack], stdin=f, check=True)
        print(f"    ✓ 上传 → {remote_dest}")
    finally:
        Path(tarball).unlink(missing_ok=True)


def _upload_text(alias: str, text: str, remote_file: str, ssh_config: str | None = None) -> None:
    parent = str(Path(remote_file).parent).replace("\\", "/")
    cmd = f"mkdir -p '{parent}' && cat > '{remote_file}'"
    subprocess.run([*ssh_base_args(alias, ssh_config), cmd], input=text, text=True, check=True)


def _stage_group(rel: str, gm_rel: str, addons_rel: str, gm_name: str) -> str:
    """Derive the addon/group name for a staged file (diff grouping)."""
    rel = rel.replace("\\", "/").strip("/")
    if rel.startswith(gm_rel + "/"):
        return f"({gm_name})"
    if rel.startswith(addons_rel + "/"):
        return rel[len(addons_rel) + 1:].split("/")[0] or addons_rel
    return rel.split("/")[0] or rel


def main() -> None:
    ap = argparse.ArgumentParser(description="热更新 stage(推到影子暂存 + 置 pending)")
    ap.add_argument("--target", choices=["test", "prod"], help="部署目标(默认 policy.DefaultRemoteTarget)")
    ap.add_argument("--policy", type=str, help="自定义 policy 路径")
    ap.add_argument("--yes", action="store_true", help="prod 跳过交互式二次确认")
    ap.add_argument("--ssh-config", type=str, help="可选 SSH config 路径 (等价于 ssh -F)")
    ap.add_argument("--path", action="append", default=[], help="只热更新指定仓库相对文件/目录; 可重复")
    ap.add_argument("--file", action="append", default=[], help="精确仓库相对单文件(须存在); 可重复")
    ap.add_argument("--sync-md", action="append", default=[], dest="sync_md", help="从 task sync.md 表格读取文件清单; 可重复")
    ap.add_argument("--summary", type=str, default=None, help="操作内容简述（AI 提供；自动生成缺省描述）")
    ap.add_argument("--json", action="store_true", help="以 NDJSON 事件流输出（供 GUI/脚本解析）")
    ap.add_argument("--non-interactive", action="store_true", help="跳过 prod 二次确认的 input（由调用方已确认）")
    args = ap.parse_args()

    policy = load_policy(args.policy)
    target = args.target or policy.get("DefaultRemoteTarget", "test")
    engine = RemoteEngine(
        policy,
        str(PROJECT_ROOT),
        target=target,
        include_paths=collect_include_paths(
            path_args=args.path,
            file_args=args.file,
            sync_md_args=args.sync_md,
            project_root=PROJECT_ROOT,
        ),
        ssh_config=args.ssh_config,
        non_interactive=args.non_interactive,
    )
    logger = RunLogger(shared_log_dir(), "hotreload", "stage", target)
    report: MarkdownRunReport | None = None
    report_error: str | None = None
    remote_manifest_path: str | None = None

    def _report_path_payload() -> dict[str, Any]:
        if report is not None:
            return {"report_path": str(report.path())}
        return {"report_path": None, "report_error": report_error}

    def _emit(event, **extra):
        """Emit one NDJSON event to stdout (json mode only)."""
        if not args.json:
            return
        import json as _json
        from datetime import datetime as _dt
        payload = {"event": event, "op": "hotreload", "server": target,
                   "mode": "live", "ts": _dt.now().isoformat(timespec="seconds")}
        payload.update(extra)
        sys.stdout.write(_json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    _emit("started", summary=args.summary)
    log_remote(engine, "hotreload|stage|started", detail=f"target={target}", summary=args.summary)

    try:
        tgt = policy["RemoteTargets"][target]
        shadow = tgt.get("HotreloadShadow")
        if not shadow:
            raise SystemExit(f"target '{target}' 未配置 HotreloadShadow(见 policy.yaml)。")
        shadow = shadow.rstrip("/")
        root = tgt["Root"].rstrip("/")
        # 安全断言:shadow 不得等于/包含 live root(与 daemon 一致)
        if shadow == root or root.startswith(shadow + "/"):
            raise SystemExit(f"HotreloadShadow({shadow})与 live root({root})冲突,中止。")

        gm_rel = policy["RemoteGamemode"].strip("/")        # gamemodes/<tree>
        addons_rel = policy["RemoteAddons"].strip("/")    # addons
        gm_name = engine.project_gamemode                  # repo-local tree name

        print(f"== 热更新 stage  [target={target}] ==")
        print(f"  影子暂存: {shadow}")
        print(f"  (不碰 live: {root})")
        if engine.include_paths:
            print(f"  指定路径: {', '.join(engine.include_paths)}")
        print()

        if target == "prod" and not args.yes:
            engine._prod_confirm()  # 复用 server-sync 的 prod 二次确认

        # 1) 复用 server-sync 白名单 staging 构建(含大小写映射)
        case_map = engine._get_remote_case_map()
        local_stage = engine._build_staging(case_map)
        report, report_error = try_init_markdown_report(
            shared_log_dir(), "hotreload", "stage", target,
        )
        if report is None:
            print(f"    [report] warning: 初始化报告失败: {report_error}")
        else:
            engine._write_staging_report_sections(report)
        plugin_files = add_gluapack_plugin_files(
            policy, local_stage,
            alias=engine.alias, live_root=root, ssh_config=engine.ssh_config,
        )
        staged_files = list(engine._last_staged_files) + plugin_files
        pack_relevant_files = list(engine._last_pack_relevant_files)
        _emit("progress", phase="stage", files=len(staged_files),
              diff={"total": len(staged_files),
                    "addons": [{"name": _stage_group(f, gm_rel, addons_rel, gm_name), "count": 1}
                               for f in staged_files],
                    "files": [{"path": f, "change": "modified"} for f in staged_files]})
        logger.event(
            "staging_built",
            paths=engine.include_paths,
            staged_files=staged_files,
            staged_count=len(staged_files),
            pack_relevant_files=pack_relevant_files,
            pack_relevant_count=len(pack_relevant_files),
            gluapack_plugin_files=plugin_files,
        )

        manifest = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "target": target,
            "paths": engine.include_paths,
            "staged_files": staged_files,
            # Gamemode identity for the apply daemon: local tree name (repo_rel prefix)
            # and remote subpath (gamemodes/<tree>) so the daemon can enumerate/merge
            # the correct live tree without holding policy.yaml.
            "project_gamemode": gm_name,
            "gamemode_subpath": gm_rel,
            "contains_pack_relevant_lua": bool(pack_relevant_files),
            "pack_relevant_files": pack_relevant_files,
            "gluapack": {
                "enabled": bool((policy.get("Gluapack") or {}).get("enabled")),
                "required_for_client_lua": bool(gluapack_config(policy).get("RequiredForClientLua", True)),
                "pack_dir": gluapack_config(policy).get("PackDir"),
                "console_log": gluapack_config(policy).get("ConsoleLog"),
                "verify_timeout_seconds": gluapack_config(policy).get("VerifyTimeoutSeconds"),
                "poll_seconds": gluapack_config(policy).get("PollSeconds"),
                "cdn_download_checks": gluapack_config(policy).get("CdnDownloadChecks"),
                "cdn_check_interval_seconds": gluapack_config(policy).get("CdnCheckIntervalSeconds"),
                "require_resource_registration": gluapack_config(policy).get("RequireResourceRegistration"),
            },
            "gluapack_plugin_files": plugin_files,
        }
        remote_manifest_path = f"{shadow}/{MANIFEST_REL}"
        if report is not None:
            report_write_safe(
                report, "manifest", report.write_code,
                "manifest", "Hotreload manifest",
                json.dumps(manifest, ensure_ascii=False, indent=2),
                language="json",
            )

        # 2) 按子树上传到影子(重映射 <project_gamemode> → gamemodes/<tree>)
        print("[3] tar over ssh 上传到影子暂存(全量替换)...")
        _upload_subtree(engine.alias, local_stage / "addons", f"{shadow}/{addons_rel}", engine.ssh_config)
        _upload_subtree(engine.alias, local_stage / gm_name, f"{shadow}/{gm_rel}", engine.ssh_config)
        _upload_subtree(engine.alias, local_stage / "lua" / "bin", f"{shadow}/lua/bin", engine.ssh_config)
        _upload_text(
            engine.alias,
            json.dumps(manifest, ensure_ascii=False, indent=2),
            remote_manifest_path,
            engine.ssh_config,
        )
        print(f"    ✓ manifest → {remote_manifest_path}")

        # 3) 置 pending 标志(srcds 下次换图据此挂起)
        print("[4] 置 pending 标志...")
        flag_dir = f"{root}/{FLAG_REL}"
        ssh_exec(engine.alias, f"mkdir -p '{flag_dir}' && date +%s > '{flag_dir}/pending.txt'", engine.ssh_config)
        print(f"    ✓ pending 已置: {flag_dir}/pending.txt")

        print()
        print("[完成] 已暂存到影子并置 pending。下次换图时 apply 守护将合并进 live,")
        if pack_relevant_files:
            print("       apply 守护会先等待 gluapack pack/CDN 验证成功，再写 done 放行换图。")
        print("       srcds 不重启,gamemode 改动随新图生效。addon autorun/二进制插件改动仍需 restart。")
        # 生成摘要
        summary = args.summary
        if not summary:
            summary_parts = [f"热更新暂存 {target}: {len(staged_files)} 文件"]
            if engine.include_paths:
                summary_parts.append(f"限定路径: {','.join(engine.include_paths)}")
            if pack_relevant_files:
                summary_parts.append("含客户端/共享Lua→触发gluapack")
            summary = "; ".join(summary_parts)
        if report is not None:
            summary_lines = [
                f"- `tool`: hotreload",
                f"- `mode`: stage",
                f"- `target`: {target}",
                f"- `staged_files`: {len(staged_files)}",
                f"- `pack_relevant_files`: {len(pack_relevant_files)}",
                f"- `remote_manifest`: {remote_manifest_path}",
                f"- `local_manifest`: manifest.md",
                f"- `summary`: {summary}",
            ]
            if report.partial_failures:
                summary_lines.extend([
                    "",
                    "⚠ **部分报告段写入失败**",
                    "",
                    ", ".join(report.partial_failures),
                ])
            report_write_safe(
                report, "summary", report.write_section,
                "summary", "Summary", "\n".join(summary_lines) + "\n",
            )
            if not args.json:
                print_report_path(report)
        logger.finish("ok", summary=summary, pending=f"{flag_dir}/pending.txt", manifest=remote_manifest_path)
        _emit("ok", summary=summary, files=len(staged_files), **_report_path_payload())
        log_remote(engine, "hotreload|stage|ok", detail=f"target={target}", summary=summary)
    except Exception as e:
        summary = args.summary or f"热更新暂存 {target}: 失败"
        if report is not None:
            import traceback
            report_write_safe(
                report, "error", report.write_code,
                "error", "Error",
                "".join(traceback.format_exception(type(e), e, e.__traceback__)),
            )
            report_write_safe(
                report, "summary", report.write_section,
                "summary", "Summary", f"- `error`: {e}\n",
            )
            if not args.json:
                print_report_path(report)
        logger.finish("error", summary=summary, error=str(e))
        _emit("fail", error=str(e), **_report_path_payload())
        log_remote(engine, "hotreload|stage|fail", detail=f"target={target}", summary=summary)
        raise
    finally:
        pull_remote_logs(engine, target)


if __name__ == "__main__":
    main()
