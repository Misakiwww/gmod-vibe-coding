"""SSH remote sync tool (project repository <-> remote GMod server).

Local machine has no rsync; remote has rsync. Strategy:
    local LF staging → tar over ssh → remote isolated staging → remote rsync merge to live.

Reuses policy.yaml filtering and deploy LF conversion logic.

Deploy direction: project → remote live
    1. Build local LF staging (whitelist-driven + policy filtering, case-mapping)
    2. List remote addons for case-mapping (case-insensitive match)
    3. tar czf staging | ssh "rm -rf STAGING && mkdir -p && tar xzf -"
    4. ssh "rsync -rlcii STAGING/addons/ ROOT/addons/" (same for the project gamemode tree)
       Default: --dry-run (-n); --apply removes -n. Never uses --delete.

Hotfix detection (pull direction): --pull
    Reverse rsync -rlcnii (always dry-run) lists remote files that are newer/different
    than local staging. Report only, no auto-overwrite.

Backup/Restore:
    --backup: remote tar → ssh → local backup directory
    --restore <dir> --apply: local backup → tar → ssh → remote rsync to live

Config protection:
    RemoteExcludeFileNames (default: config.lua) excluded from deploy staging;
    backup/restore preserves config.lua.

Usage:
    python remote.py                        # deploy dry-run (test target)
    python remote.py --target test --apply  # deploy to test live
    python remote.py --target prod --apply  # deploy to prod live (with confirmation)
    python remote.py --pull                 # hotfix detection
    python remote.py --backup               # pre-deploy backup
    python remote.py --restore <dir> --apply  # restore from backup
    python remote.py --stage-only           # offline audit
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from policy import (  # noqa: E402
    MarkdownRunReport,
    RunLogger,
    collect_pack_relevant,
    copy_with_lf,
    gluapack_config,
    print_report_path,
    report_write_safe,
    shared_log_dir,
    try_init_markdown_report,
    get_files_recursive,
    is_addon_deploy_included,
    is_addon_excluded,
    is_file_excluded,
    load_policy,
    normalize_include_paths,
    path_matches_include,
    remote_log_path_for_repo_rel,
    relative_path,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def ssh_base_args(
    alias: str,
    ssh_config: str | None = None,
    ssh_host: str | None = None,
    ssh_port: int | None = None,
    ssh_user: str | None = None,
) -> list[str]:
    """Build base SSH argument list.

    When *ssh_host* is provided, connect directly via ``ssh -p <port> <user>@<host>``
    instead of relying on ``~/.ssh/config`` alias resolution.  This lets the new CLI
    inject server connection info from ``servers.yaml`` without writing SSH config.
    """
    if ssh_host:
        args = ["ssh"]
        if ssh_port:
            args.extend(["-p", str(ssh_port)])
        if ssh_user:
            args.append(f"{ssh_user}@{ssh_host}")
        else:
            args.append(ssh_host)
        return args

    # Original alias-based path (backward compatible)
    cfg = ssh_config or os.environ.get("SERVERSYNC_SSH_CONFIG")
    args = ["ssh"]
    if cfg:
        args.extend(["-F", cfg])
    args.append(alias)
    return args


def ssh_exec(
    alias: str,
    remote_cmd: str,
    ssh_config: str | None = None,
    ssh_host: str | None = None,
    ssh_port: int | None = None,
    ssh_user: str | None = None,
) -> list[str]:
    """Execute a command on remote via SSH, return stdout lines."""
    # text=True 在 Windows 走 locale(cp936/gbk),远端输出含 0xad/中文时抛
    # 'gbk' codec can't decode。强制 UTF-8 + replace,与 changelog_gen/branch-doctor 一致。
    result = subprocess.run(
        [*ssh_base_args(alias, ssh_config, ssh_host, ssh_port, ssh_user), remote_cmd],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    # SSH may return non-zero for rsync itemize output — accept exit 0 or 23 (partial transfer)
    if result.returncode not in (0, 23):
        raise RuntimeError(
            f"SSH command failed (exit {result.returncode}): "
            f"{' '.join(ssh_base_args(alias, ssh_config, ssh_host, ssh_port, ssh_user))} {remote_cmd}\n"
            f"stderr: {result.stderr}"
        )
    return result.stdout.splitlines()


_get_files_recursive = get_files_recursive
_rel = relative_path

# 备份目录时间戳命名 (_do_backup 的 stamp 格式: %Y-%m-%d_%H%M%S)
_BACKUP_STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{6}$")

_YELLOW = "\033[33m"
_RESET = "\033[0m"


def _q(value: str | Path) -> str:
    return shlex.quote(str(value))


def _download_url(url: str, expected_md5: str | None = None) -> dict[str, Any]:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - operator configured URL
            etag = resp.headers.get("Etag", "").strip('"')
            expected_length = resp.headers.get("Content-Length")
            hasher = hashlib.md5()
            total = 0
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                hasher.update(chunk)
            md5 = hasher.hexdigest()
            result: dict[str, Any] = {
                "url": url,
                "status": resp.status,
                "etag": etag or "unknown",
                "content_length": expected_length or "unknown",
                "bytes_read": total,
                "md5": md5,
                "ok": 200 <= resp.status < 400 and total > 0,
            }
            if expected_length and expected_length.isdigit():
                result["content_length_matches"] = total == int(expected_length)
                if total != int(expected_length):
                    result["ok"] = False
            if expected_md5:
                result["etag_matches"] = etag.lower() == expected_md5.lower() if etag else "unknown"
                result["md5_matches"] = md5.lower() == expected_md5.lower()
                if not result["md5_matches"]:
                    result["ok"] = False
                if etag and etag.lower() != expected_md5.lower():
                    result["ok"] = False
            return result
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as e:
        return {"url": url, "status": "unknown", "etag": "unknown", "ok": False, "error": str(e)}


def _prune_backups(backup_root: Path, keep: int = 10) -> None:
    """Keep only the newest `keep` timestamp-named backup dirs under backup_root.

    只清理形如时间戳 (2026-06-06_161501) 命名的子目录; 非常规命名条目跳过
    (防误删手工目录)。清理失败单条 warning, 不中断备份主流程。
    """
    backup_root = Path(backup_root)
    if not backup_root.is_dir() or keep <= 0:
        return
    stamped = sorted(
        d for d in backup_root.iterdir()
        if d.is_dir() and _BACKUP_STAMP_RE.match(d.name)
    )
    removed = 0
    for d in stamped[:-keep] if len(stamped) > keep else []:
        try:
            shutil.rmtree(d)
            removed += 1
        except Exception as e:
            print(f"    [警告] 清理旧备份失败 (跳过): {d.name}: {e}")
    if removed:
        print(f"    [清理] 删除 {removed} 份旧备份 (保留最近 {keep})")


# ---------------------------------------------------------------------------
# Log summary helper
# ---------------------------------------------------------------------------


def _auto_summary(operation: str, target: str, details: dict | None = None, *,
                  error: bool = False, backup_dir: str | None = None) -> str:
    """Generate a human-readable one-line summary for the log."""
    if error:
        return f"{operation} {target}: 失败"
    parts = [operation, target]
    if details:
        if "total" in details:
            d = ", ".join(f"{k}={v}" for k, v in details.items() if k != "total")
            parts.append(f": {details['total']} 个变更 ({d})")
        elif "file_count" in details:
            parts.append(f": {details['file_count']} 文件 {details.get('size_mb', '?')} MB")
        elif "staged" in details:
            parts.append(f": 暂存 {details['staged']} 文件")
        elif "dir" in details:
            parts.append(f": {details['dir']}")
        else:
            flat = "; ".join(f"{k}={v}" for k, v in details.items())
            parts.append(f" ({flat})")
    if backup_dir:
        parts.append(" [已备份]")
    return "".join(parts)


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

class RemoteEngine:
    def __init__(
        self,
        policy: dict[str, Any],
        project_root: str,
        target: str = "test",
        ssh_alias: str | None = None,
        include_paths: list[str] | None = None,
        ssh_config: str | None = None,
        ssh_host: str | None = None,
        ssh_port: int | None = None,
        ssh_user: str | None = None,
        non_interactive: bool = False,
        summary: str | None = None,
    ):
        self.policy = policy
        self.project_root = Path(project_root).resolve()
        self.target = target.lower()
        self.include_paths = normalize_include_paths(include_paths)
        self.ssh_host = ssh_host
        self.ssh_port = ssh_port
        self.ssh_user = ssh_user
        self.non_interactive = non_interactive
        self.summary = summary

        # Resolve target config
        targets = policy.get("RemoteTargets", {})
        if target not in targets:
            avail = ", ".join(sorted(targets.keys()))
            raise ValueError(f"Unknown target '{target}'. Available: {avail}")

        self.tgt = targets[target]
        self.alias = ssh_alias or self.tgt["SshAlias"]
        self.ssh_config = ssh_config or self.tgt.get("SshConfig") or os.environ.get("SERVERSYNC_SSH_CONFIG")
        self.remote_root = self.tgt["Root"].rstrip("/")
        self.remote_addons = f"{self.remote_root}/{policy['RemoteAddons'].strip('/')}"
        self.remote_jb = f"{self.remote_root}/{policy['RemoteGamemode'].strip('/')}"
        self.remote_stage = self.tgt["Staging"].rstrip("/")

        # Safety check: staging must not equal or contain live root
        if self.remote_stage == self.remote_root or self.remote_root.startswith(self.remote_stage + "/"):
            raise ValueError(
                f"Remote staging ({self.remote_stage}) conflicts with live root ({self.remote_root}), aborting."
            )

        # Paths for local project
        self.proj_addons = self.project_root / policy["ProjectAddons"]
        self.proj_jb = self.project_root / policy["ProjectGamemode"]
        # Project gamemode tree name (local staging dir + repo_rel prefix).
        # Parameterized via policy so this tool is gamemode-agnostic.
        self.project_gamemode = policy["ProjectGamemode"]
        # Propagate to policy.py path helpers (normalize_repo_path etc.) so
        # include-path validation and remote-log mapping are gamemode-agnostic.
        try:
            from policy import set_project_gamemode
            set_project_gamemode(self.project_gamemode)
        except Exception:
            pass

        # Derived exclude lists
        self.remote_exclude_addons = list(policy.get("RemoteExcludeAddons", []))
        self.target_exclude_addons = list(self.tgt.get("ExcludeAddons", []))

        # Tracked across operations
        self._needs_review: list[str] = []
        self._last_staged_files: list[str] = []
        self._last_pack_relevant_files: list[str] = []
        self._last_staging_meta: dict[str, Any] = {}

    def _try_init_report(self, mode: str, *, apply: bool = False) -> MarkdownRunReport | None:
        report, err = try_init_markdown_report(
            shared_log_dir(), "server-sync", mode, self.target,
        )
        if report is not None:
            return report
        print(f"    [report] warning: 初始化报告失败: {err}")
        if apply:
            raise RuntimeError(f"报告初始化失败, 中止部署: {err}")
        return None

    def _collect_stage_integrity(self, local_stage: Path) -> dict[str, Any]:
        integrity: dict[str, Any] = {
            "leak_png": 0,
            "leak_ani": 0,
            "leak_zip": 0,
            "filename_leaks": [],
            "templates": [],
            "has_issues": False,
        }
        stage_addons = local_stage / "addons"
        if not stage_addons.exists():
            return integrity

        integrity["leak_png"] = len(list(stage_addons.rglob("*.png")))
        integrity["leak_ani"] = len(list(stage_addons.rglob("*.ani")))
        integrity["leak_zip"] = len(list(stage_addons.rglob("*.zip")))
        if integrity["leak_png"] or integrity["leak_ani"] or integrity["leak_zip"]:
            integrity["has_issues"] = True

        for fn_raw in self.policy.get("RemoteExcludeFileNames", []):
            fn = fn_raw.lower()
            leak_paths = [
                str(f.relative_to(stage_addons))
                for f in stage_addons.rglob("*")
                if f.is_file() and f.name.lower() == fn
            ]
            integrity["filename_leaks"].append({"name": fn_raw, "paths": leak_paths})
            if leak_paths:
                integrity["has_issues"] = True

        for tpl in ["config.example.lua", "config.default.lua"]:
            kept = len([
                f for f in stage_addons.rglob("*")
                if f.is_file() and f.name.lower() == tpl
            ])
            integrity["templates"].append({"name": tpl, "count": kept})

        return integrity

    def _print_staging_terminal_summary(self) -> None:
        meta = self._last_staging_meta
        included = meta.get("included_names") or []
        skipped_third = meta.get("skipped_third") or []
        skipped_conflict = meta.get("skipped_conflict") or []
        needs_review = meta.get("needs_review") or []
        case_remapped = meta.get("case_remapped") or []
        integrity = meta.get("integrity") or {}

        if included:
            print(f"    [白名单] 纳入 {len(included)} 个 addon (+ {self.project_gamemode}) → whitelist.md")
        if skipped_third:
            print(f"    [白名单] 跳过 {len(skipped_third)} 个白名单外 addon → whitelist.md")
        if skipped_conflict:
            print(
                f"    {_YELLOW}[冲突] {len(skipped_conflict)} 个 addon 命中白名单与排除表"
                f" → whitelist.md{_RESET}"
            )
        if case_remapped:
            print(f"    大小写映射 {len(case_remapped)} 项 → whitelist.md")
        if needs_review:
            print(f"    [NEW_ADDON] {len(needs_review)} 个远程尚不存在 → whitelist.md")

        if integrity:
            total_leak = (
                integrity.get("leak_png", 0)
                + integrity.get("leak_ani", 0)
                + integrity.get("leak_zip", 0)
            )
            fn_leak_count = sum(
                len(x.get("paths") or [])
                for x in integrity.get("filename_leaks") or []
            )
            if integrity.get("has_issues"):
                print(
                    f"    [StageOnly] ⚠ 完整性异常: png/ani/zip={total_leak},"
                    f" 文件名泄漏={fn_leak_count} → staging-integrity.md"
                )
            else:
                print("    [StageOnly] 完整性检查: 通过 (png/ani/zip=0, 模板 OK)")
        print()

    def _write_staging_report_sections(self, report: MarkdownRunReport | None) -> None:
        if report is None:
            return
        meta = self._last_staging_meta
        wl_lines: list[str] = []
        if meta.get("included_names"):
            wl_lines.extend(["## Included addons", ""])
            wl_lines.extend(f"+ {n}" for n in sorted(meta["included_names"]))
            wl_lines.append("")
        if meta.get("skipped_third"):
            wl_lines.extend(["## Skipped (not in whitelist)", ""])
            wl_lines.extend(f"- {n}" for n in sorted(meta["skipped_third"]))
            wl_lines.append("")
        if meta.get("skipped_conflict"):
            wl_lines.extend(["## Skipped (whitelist ∩ exclude conflict)", ""])
            wl_lines.extend(f"! {n}" for n in sorted(meta["skipped_conflict"]))
            wl_lines.append("")
        if meta.get("needs_review"):
            wl_lines.extend(["## Needs review (new on remote)", ""])
            wl_lines.extend(n for n in meta["needs_review"])
            wl_lines.append("")
        if meta.get("case_remapped"):
            wl_lines.extend(["## Case remapping (local → remote)", ""])
            for m in meta["case_remapped"]:
                wl_lines.append(f"{m['local']} -> {m['remote']}")
            wl_lines.append("")
        if wl_lines:
            report_write_safe(
                report, "whitelist", report.write_section,
                "whitelist", "Whitelist", "\n".join(wl_lines),
            )

        staging_parts = [
            "## staged_files",
            "",
            f"Total: {len(self._last_staged_files)}",
            "",
            "```text",
            *self._last_staged_files,
            "```",
            "",
            "## pack_relevant_files",
            "",
            f"Total: {len(self._last_pack_relevant_files)}",
            "",
            "```text",
            *(self._last_pack_relevant_files or ["(none)"]),
            "```",
            "",
        ]
        report_write_safe(
            report, "staging", report.write_section,
            "staging", "Staging file lists", "\n".join(staging_parts),
        )

        integrity = meta.get("integrity") or {}
        if integrity:
            ig_lines = [
                f"png leaks: {integrity.get('leak_png', 0)}",
                f"ani leaks: {integrity.get('leak_ani', 0)}",
                f"zip leaks: {integrity.get('leak_zip', 0)}",
                "",
            ]
            for fl in integrity.get("filename_leaks") or []:
                ig_lines.append(f"### {fl['name']} ({len(fl.get('paths') or [])} leaks)")
                ig_lines.append("")
                paths = fl.get("paths") or []
                if paths:
                    ig_lines.append("```text")
                    ig_lines.extend(paths)
                    ig_lines.append("```")
                else:
                    ig_lines.append("(none)")
                ig_lines.append("")
            for tpl in integrity.get("templates") or []:
                ig_lines.append(f"Template `{tpl['name']}` kept: {tpl['count']}")
            report_write_safe(
                report, "staging-integrity", report.write_section,
                "staging-integrity", "StageOnly integrity checks", "\n".join(ig_lines),
            )

    def _write_rsync_report(
        self,
        report: MarkdownRunReport | None,
        ra: list[str],
        rj: list[str],
        *,
        pull: bool = False,
    ) -> dict[str, dict[str, int]]:
        """Write modular rsync diff reports, split by change category.

        Replaces the old monolithic ``rsync.md`` with four files so AI readers
        can load ``summary.md`` + the one module they need instead of a single
        huge dump:

          diff-changed.md     content differences (checksum/size/new) - actionable
          diff-meta-only.md   mtime/perm-only, content identical (pull false-positives)
          diff-special.md     *deleting / *missing / rsync message lines
          diff-unchanged.md   matched files (default-unread audit trail)

        Returns per-category counts keyed by tree, e.g.::

            {'changed': {'addons': N, '<project_gamemode>': M}, 'meta_only': {...}, ...}

        Callers use the returned counts for the terminal one-liner and for the
        summary index; ``ra`` / ``rj`` are the full rsync line lists.
        """
        categories = ("changed", "meta_only", "special", "unchanged")
        gm = self.project_gamemode
        buckets: dict[str, dict[str, list[str]]] = {
            cat: {"addons": [], gm: []} for cat in categories
        }
        for line in ra:
            buckets[self._classify_rsync_line(line)]["addons"].append(line)
        for line in rj:
            buckets[self._classify_rsync_line(line)][gm].append(line)

        verb = "hotfix 候选" if pull else "实际改动"
        labels = {
            "changed": (
                "diff-changed", "Changed (content differs)",
                f"内容差异: checksum/size 变化或新文件. pull={verb}, deploy=待写 live",
            ),
            "meta_only": (
                "diff-meta-only", "Meta-only (mtime/perm, content identical)",
                "仅 mtime/权限差异, 内容相同. pull 时常为噪音, 非真 hotfix",
            ),
            "special": (
                "diff-special", "Special (deletions / messages)",
                "*deleting / *missing / rsync 消息行",
            ),
            "unchanged": (
                "diff-unchanged", "Unchanged (matched)",
                "匹配文件清单. 默认不读, 留作审计",
            ),
        }
        counts: dict[str, dict[str, int]] = {}
        for cat in categories:
            fname, title, note = labels[cat]
            b = buckets[cat]
            counts[cat] = {
                "addons": len(b["addons"]),
                self.project_gamemode: len(b[gm]),
            }
            report_write_safe(
                report, fname, report.write_section,
                fname, title, self._render_diff_module(b, note),
            )
        return counts

    def _write_gluapack_report(
        self,
        report: MarkdownRunReport | None,
        result: dict[str, Any],
    ) -> None:
        if report is None or not result:
            return
        # Skip the placeholder: keep section-file existence aligned with the
        # summary index (which only lists gluapack when status is meaningful).
        if result.get("status") in (None, "not_required"):
            return
        report_write_safe(
            report, "gluapack", report.write_code,
            "gluapack", "Gluapack gate result",
            json.dumps(result, ensure_ascii=False, indent=2),
            language="json",
        )

    def _write_error_report(self, report: MarkdownRunReport | None, error: BaseException) -> None:
        if report is None:
            return
        import traceback
        report_write_safe(
            report, "error", report.write_code,
            "error", "Error",
            "".join(traceback.format_exception(type(error), error, error.__traceback__)),
        )

    def _finalize_summary_report(
        self,
        report: MarkdownRunReport | None,
        *,
        mode: str,
        extra: dict[str, Any] | None = None,
        sections: list[str] | None = None,
        diff_counts: dict[str, dict[str, int]] | None = None,
    ) -> None:
        if report is None:
            return
        lines = [
            f"- `tool`: server-sync",
            f"- `mode`: {mode}",
            f"- `target`: {self.target}",
            f"- `staged_files`: {len(self._last_staged_files)}",
            f"- `pack_relevant_files`: {len(self._last_pack_relevant_files)}",
        ]
        if self.include_paths:
            lines.append(f"- `include_paths`: {', '.join(self.include_paths)}")
        if extra:
            for k, v in extra.items():
                lines.append(f"- `{k}`: {v}")
        if diff_counts:
            # Index into the four diff-*.md modules. AI readers consult this
            # block + load only the module they need instead of the whole dump.
            lines.extend(["", "## Diff 分类 (按需读对应模块)", ""])
            cat_meta = [
                ("changed", "diff-changed.md", "★ 内容差异(hotfix/部署候选)"),
                ("meta_only", "diff-meta-only.md", "仅 mtime/权限,内容相同"),
                ("special", "diff-special.md", "*deleting/异常"),
                ("unchanged", "diff-unchanged.md", "匹配(默认不读)"),
            ]
            for cat, fname, note in cat_meta:
                c = diff_counts.get(cat, {})
                total = sum(c.values()) if c else 0
                lines.append(f"- `{cat}`: {total} → [{fname}]({fname})  {note}")
            lines.append("")
        if sections:
            lines.extend(["", "## Report sections", ""])
            for name in sections:
                fname = name if name.endswith(".md") else f"{name}.md"
                lines.append(f"- [{fname}]({fname})")
        if report.partial_failures:
            lines.extend([
                "",
                "⚠ **部分报告段写入失败**",
                "",
                ", ".join(report.partial_failures),
            ])
        report_write_safe(
            report, "summary", report.write_section,
            "summary", "Summary", "\n".join(lines) + "\n",
        )
        print_report_path(report)

    def _logger(self, mode: str) -> RunLogger:
        return RunLogger(shared_log_dir(), "server-sync", mode, self.target)

    def _ssh_cmd(self, remote_cmd: str) -> list[str]:
        return [*ssh_base_args(self.alias, self.ssh_config, self.ssh_host, self.ssh_port, self.ssh_user), remote_cmd]

    def _ssh_exec(self, remote_cmd: str) -> list[str]:
        return ssh_exec(self.alias, remote_cmd, self.ssh_config, self.ssh_host, self.ssh_port, self.ssh_user)

    def _log_stage(self, logger: RunLogger, apply: bool = False) -> None:
        logger.event(
            "staging_built",
            apply=apply,
            paths=self.include_paths,
            staged_files=self._last_staged_files,
            staged_count=len(self._last_staged_files),
            pack_relevant_files=self._last_pack_relevant_files,
            pack_relevant_count=len(self._last_pack_relevant_files),
        )

    # ==================================================================
    # Public API
    # ==================================================================

    def stage_only(self, on_progress=None) -> None:
        """Build local LF staging only, for offline audit. No SSH."""
        logger = self._logger("stage-only")
        print()
        print(f"== StageOnly (离线审计) ==")
        print(f"  Target: {self.target}")
        if self.include_paths:
            print(f"  指定路径: {', '.join(self.include_paths)}")
        print()

        try:
            local_stage = self._build_staging(offline=True)
            report = self._try_init_report("stage-only", apply=False)
            self._write_staging_report_sections(report)
            self._log_stage(logger)
            staged_count = len(self._last_staged_files)
            summary = self.summary or _auto_summary("离线审计", self.target, {"staged": staged_count, "dir": str(local_stage)})
            print(f"\n[StageOnly] 暂存目录: {local_stage} (未清理, 供检查)")
            print("[StageOnly] 跳过 SSH 上传与 rsync, 提前退出.")
            sections = ["summary", "whitelist", "staging", "staging-integrity"]
            self._finalize_summary_report(
                report, mode="stage-only",
                extra={"local_stage": str(local_stage), "summary": summary},
                sections=[s for s in sections if report is not None],
            )
            logger.finish("ok", summary=summary, local_stage=str(local_stage))
        except Exception as e:
            summary = self.summary or _auto_summary("离线审计", self.target, error=True)
            logger.finish("error", summary=summary, error=str(e))
            raise
        finally:
            pass  # Don't clean up — user can inspect

    def backup(self, on_progress=None) -> str:
        """Pre-deploy backup: remote live → local backup directory. Returns backup path."""
        logger = self._logger("backup")
        try:
            # Get remote addon names for case mapping
            remote_case_map = self._get_remote_case_map()
            backup_dir = self._do_backup(remote_case_map)
            print()
            print(f"[完成] 备份目录: {backup_dir}")
            print("该目录即首次部署前的回滚点 (已被 .gitignore 排除, 不入库).")
            summary = self.summary or _auto_summary("备份", self.target, {"dir": backup_dir})
            logger.finish("ok", summary=summary, backup_dir=backup_dir)
            return backup_dir
        except Exception as e:
            summary = self.summary or _auto_summary("备份", self.target, error=True)
            logger.finish("error", summary=summary, error=str(e))
            raise

    def restore(self, backup_dir: str, apply: bool = False, on_progress=None) -> None:
        """Restore from a local backup directory to remote live."""
        logger = self._logger("restore")
        src = Path(backup_dir).resolve()
        try:
            if not src.is_dir():
                raise ValueError(f"Backup directory not found: {src}")

            has_addons = (src / "addons").is_dir()
            gm_rel = self.policy["RemoteGamemode"].strip("/")
            gm_local = src / gm_rel
            has_gm = gm_local.is_dir()

            if not has_addons and not has_gm:
                raise ValueError(f"Backup directory contains neither addons/ nor {gm_rel}: {src}")

            dry_flag = "" if apply else "-n"
            label = "APPLY (写 live)" if apply else "DRY-RUN (-n, 仅预览)"

            if self.target == "prod" and apply:
                self._prod_confirm()

            print()
            print(f"== 从备份恢复到远程 live  [{label}] ==")
            print(f"  备份源:   {src}")
            print(f"  远程 live: {self.remote_root}")
            print("  永不加 --delete: 仅覆盖备份内含的文件, 远程其余内容保留.")
            print()

            # 1) tar backup → ssh upload to staging
            with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tf:
                tarball = tf.name
            try:
                subprocess.run(["tar", "-czf", tarball, "-C", str(src), "."], check=True)
                unpack_cmd = f"rm -rf '{self.remote_stage}' && mkdir -p '{self.remote_stage}' && tar xzf - -C '{self.remote_stage}'"
                with open(tarball, "rb") as f:
                    subprocess.run(self._ssh_cmd(unpack_cmd), stdin=f, check=True)

                print(f"  已上传备份到远程暂存 {self.remote_stage}")
                print()

                # 2) rsync staging → live
                if has_addons:
                    print("  -- addons --")
                    rsync_cmd = f"rsync -rlcii {dry_flag} '{self.remote_stage}/addons/' '{self.remote_addons}/'"
                    for line in self._ssh_exec(rsync_cmd):
                        print(f"    {line}")

                if has_gm:
                    gm_name = gm_rel.split("/")[-1]
                    print(f"  -- {gm_name} --")
                    rsync_cmd = f"rsync -rlcii {dry_flag} '{self.remote_stage}/{gm_rel}/' '{self.remote_jb}/'"
                    for line in self._ssh_exec(rsync_cmd):
                        print(f"    {line}")

                print()
                label = "恢复" if apply else "恢复预览"
                summary = self.summary or _auto_summary(label, self.target, {"dir": str(src)})
                if apply:
                    print("[完成] 已从备份恢复到 live。请重启 gmod 服务端以加载。")
                else:
                    print("[dry-run] 以上为恢复预览。加 --apply 执行实际回写。")
                logger.finish("ok", summary=summary, apply=apply, backup_dir=str(src))
            finally:
                if os.path.exists(tarball):
                    os.unlink(tarball)
        except Exception as e:
            summary = self.summary or _auto_summary("恢复", self.target, error=True)
            logger.finish("error", summary=summary, apply=apply, backup_dir=str(src), error=str(e))
            raise

    def deploy(self, apply: bool = False, force: bool = False,
               on_progress=None) -> None:
        """Deploy project → remote live (with backup if applying).

        ``on_progress(phase, files=..., raw=...)`` optional callback for
        structured event emission. ``None`` (default) = no-op, text output
        unchanged (backward-compat guard).
        """
        logger = self._logger("deploy-apply" if apply else "deploy-dry-run")
        mode = "DEPLOY -Apply (写 live)" if apply else "DEPLOY dry-run (预览)"
        local_stage: Path | None = None
        report: MarkdownRunReport | None = None
        gluapack_result: dict[str, Any] = {"status": "not_required"}

        try:
            print()
            print("== 远程 SSH 同步 ==")
            print(f"  目标:     {self.target}")
            print(f"  别名:     {self.alias}")
            print(f"  远程 live: {self.remote_root}")
            print(f"  远程暂存: {self.remote_stage}")
            print(f"  本地仓库: {self.project_root}")
            print(f"  模式:     {mode}")
            if self.include_paths:
                print(f"  指定路径: {', '.join(self.include_paths)}")
            print()

            if self.target == "prod" and apply:
                self._prod_confirm()

            # Step 1: remote addon list → case map
            remote_case_map = self._get_remote_case_map()

            # Step 2: build local LF staging
            local_stage = self._build_staging(remote_case_map)
            report = self._try_init_report(
                "deploy-apply" if apply else "deploy-dry-run", apply=apply,
            )
            self._write_staging_report_sections(report)
            self._log_stage(logger, apply=apply)
            if on_progress:
                on_progress("stage")
            # News addon guard (force skips)
            if self._needs_review and not force:
                print()
                print(f"[!] 检测到 {len(self._needs_review)} 个白名单内但远程尚不存在的新 addon:")
                for n in self._needs_review:
                    print(f"      {n}")
                print()
                print("    这些是我们维护的新组件, 远程会新建目录。确认无问题后加 --force 继续。")
                print(f"    或先手动在远程 {self.remote_addons} 创建对应空目录再重试。")
                logger.finish("error", error="new addon requires --force", needs_review=self._needs_review)
                sys.exit(1)

            # Step 3: tar over ssh upload
            print("[3] tar over ssh 上传暂存到远程隔离目录...")
            with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tf:
                tarball = tf.name
            try:
                subprocess.run(["tar", "-czf", tarball, "-C", str(local_stage), "."], check=True)
                unpack_cmd = (
                    f"rm -rf '{self.remote_stage}' && "
                    f"mkdir -p '{self.remote_stage}' && "
                    f"tar xzf - -C '{self.remote_stage}'"
                )
                with open(tarball, "rb") as f:
                    subprocess.run(self._ssh_cmd(unpack_cmd), stdin=f, check=True)
                print(f"    已上传到 {self.remote_stage}")
                print()
            finally:
                if os.path.exists(tarball):
                    os.unlink(tarball)
            if on_progress:
                on_progress("tar")

            # Step 3.5: filter out files that only differ in line endings
            skipped = self._filter_line_ending_only()
            if skipped:
                print(f"[3.5] 过滤换行符差异: {skipped} 个文件内容相同 (仅 CRLF/LF 不同), 已跳过.")
                print()
                logger.event("line_ending_only_filtered", count=skipped)

            # Step 4: auto backup before applying
            if apply:
                print()
                try:
                    auto_backup_dir = self._do_backup(remote_case_map)
                    print(f"    已备份到 {auto_backup_dir}, 开始部署...")
                    print()
                    logger.event("backup_created", backup_dir=auto_backup_dir)
                except Exception as e:
                    raise RuntimeError(f"部署前自动备份失败, 中止部署: {e}") from e

            # Step 5: remote rsync
            dry_flag = "" if apply else "-n"
            label = "APPLY (写 live)" if apply else "DRY-RUN (-n, 仅预览)"
            print(f"[4] 远程 rsync 合并暂存 -> live  [{label}]")
            print("    永不加 --delete: 远程独有目录/配置/data 全保留.")
            print()

            rsync_addons = f"rsync -rlcii {dry_flag} '{self.remote_stage}/addons/' '{self.remote_addons}/'"
            rsync_jb = f"rsync -rlcii {dry_flag} '{self.remote_stage}/{self.project_gamemode}/' '{self.remote_jb}/'"

            ra = self._ssh_exec(rsync_addons)
            rj = self._ssh_exec(rsync_jb)
            diff_counts = self._write_rsync_report(report, ra, rj)
            changed = diff_counts.get("changed", {})
            changes_a = changed.get("addons", 0)
            changes_j = changed.get(self.project_gamemode, 0)

            print(f"  rsync addons: {changes_a} 项变更, {self.project_gamemode}: {changes_j} 项 → diff-changed.md")

            print()
            total = changes_a + changes_j
            if on_progress:
                on_progress(
                    "rsync",
                    files=total,
                    raw="\n".join([*ra, *rj]),
                )
            if apply:
                print(f"[完成] 已合并到 live (addons 变更 {changes_a}, {self.project_gamemode} 变更 {changes_j}).")
                self._verify_live()
                # gluapack gate: detect whether gluapack_pure or original gluapack
                # is running, and use the matching gate. pure exposes its state
                # via data/gluapack_pure.state.json + a repack trigger file;
                # the original exposes success via console.log strings.
                is_pure = self._remote_is_pure_plugin()
                if is_pure and self._last_pack_relevant_files and gluapack_config(self.policy).get("RequiredForClientLua", True):
                    gluapack_result = self._run_gluapack_pure_gate(
                        self._last_pack_relevant_files, logger,
                    )
                else:
                    # original gluapack: offset/before must be captured AFTER
                    # rsync writes live (fixed 2026-06-19: capturing before left
                    # offset pinned to old EOF → false timeout).
                    gluapack_console_offset: int | None = None
                    gluapack_before: dict[str, Any] | None = None
                    if self._last_pack_relevant_files and gluapack_config(self.policy).get("RequiredForClientLua", True):
                        gluapack_console_offset = self._remote_console_size()
                        gluapack_before = self._remote_gluapack_pack_state()
                        logger.event(
                            "gluapack_gate_armed",
                            console_offset=gluapack_console_offset,
                            before=gluapack_before,
                            pack_relevant_files=self._last_pack_relevant_files,
                        )
                    gluapack_result = self._run_gluapack_gate(
                        self._last_pack_relevant_files,
                        gluapack_console_offset,
                        gluapack_before,
                        logger,
                    )
                utc_now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
                print(f"⚠ addon 改动需真正重启 srcds 生效（换图/面板操作不重载 addon）。")
                print(f"  当前 UTC ≈ {utc_now}（服务器时区=UTC, 本机 CST=UTC+8）。")
            else:
                if self._last_pack_relevant_files:
                    print("    [gluapack] dry-run 发现客户端/共享 Lua；仅预览，不触发 pack/CDN。")
                print(f"[dry-run] 预计变更 addons {changes_a} + {self.project_gamemode} {changes_j} = {total} 项。")
                print("加 --apply 执行实际部署。")

            summary = self.summary or _auto_summary("部署", self.target, {
                "addons": changes_a, self.project_gamemode: changes_j, "total": total,
            }, backup_dir=auto_backup_dir if apply else None)
            self._write_gluapack_report(report, gluapack_result)
            section_names = ["summary", "whitelist", "staging", "staging-integrity",
                             "diff-changed", "diff-meta-only", "diff-special", "diff-unchanged"]
            if gluapack_result.get("status") not in (None, "not_required"):
                section_names.append("gluapack")
            self._finalize_summary_report(
                report,
                mode="deploy-apply" if apply else "deploy-dry-run",
                extra={
                    "apply": apply,
                    "changes_addons": changes_a,
                    "changes_gamemode": changes_j,
                    "changes_total": total,
                    "summary": summary,
                },
                diff_counts=diff_counts,
                sections=section_names if report is not None else None,
            )
            logger.finish(
                "ok",
                summary=summary,
                apply=apply,
                paths=self.include_paths,
                changes={"addons": changes_a, self.project_gamemode: changes_j, "total": total},
                gluapack=gluapack_result,
            )
        except Exception as e:
            self._write_error_report(report, e)
            summary = self.summary or _auto_summary("部署", self.target, error=True)
            if report is not None:
                self._finalize_summary_report(
                    report,
                    mode="deploy-apply" if apply else "deploy-dry-run",
                    extra={"error": str(e), "summary": summary},
                    sections=["summary", "error"],
                )
            logger.finish("error", summary=summary, apply=apply, paths=self.include_paths, error=str(e))
            raise
        finally:
            if local_stage is not None:
                self._cleanup_local(local_stage)

    def _verify_live(self) -> None:
        """部署后验证: 重跑同款 rsync 强制 -n, 零差异=live 与暂存一致。

        与 deploy 的变更计数同口径(^[<>c][fdL]); fail-soft——验证自身故障
        只打 warning, 不改变部署完成的结果判定。
        """
        try:
            print("[验证] 重跑 dry-run 核实 live 与仓库一致性 ...")
            cmds = (
                f"rsync -rlcii -n '{self.remote_stage}/addons/' '{self.remote_addons}/'",
                f"rsync -rlcii -n '{self.remote_stage}/{self.project_gamemode}/' '{self.remote_jb}/'",
            )
            leftover: list[str] = []
            for cmd in cmds:
                for line in self._ssh_exec(cmd):
                    if re.match(r"^[<>c][fdL]", line):
                        leftover.append(line)
            if not leftover:
                print("[验证] ✓ live 与仓库一致。")
            else:
                print(f"[验证] ⚠ 仍有 {len(leftover)} 项差异——请人工复查:")
                for line in leftover[:5]:
                    print(f"    {line}")
        except Exception as e:  # fail-soft: 验证失败不否定部署
            print(f"[验证] warning: 验证步骤自身失败({e}), 不影响部署结果, 可手动重跑 dry-run 核实。")

    def _parse_rsync_file(self, line: str) -> str | None:
        stripped = line.strip()
        if not re.match(r"^[<>c][fdL]", stripped):
            return None
        parts = stripped.split(maxsplit=1)
        if len(parts) != 2:
            return None
        rel = parts[1].strip()
        if not rel or rel.endswith("/"):
            return None
        return rel

    def _classify_rsync_line(self, line: str) -> str:
        """Classify an ``rsync -ii`` itemize-changes line into a status bucket.

        Returns one of ``changed`` / ``meta_only`` / ``special`` / ``unchanged``.

        rsync -ii emits an 11-char flags field then the path:
          [0]      update type: > < c h . *
          [1]      item type:   f d L D
          [2:11]   9 attribute slots: c(checksum) s(size) t(time) p(perm)
                   o(owner) g(group) u(unused) a(acl) x(xattr);
                   '.' = no change, '+' = newly added (missing on dest)

        Mapping:
          * ........            -> special      (*deleting / *missing / messages)
          . <blank>             -> unchanged    (matched files / dirs)
          > < c h, attrs c/s/+  -> changed      (real content diff / new file)
          > < h, meta-only      -> meta_only    (mtime/perm/owner, content same)
        """
        s = line.strip()
        if not s:
            return "unchanged"
        head = s[0]
        if head == "*":
            return "special"
        if head == ".":
            return "unchanged"
        if head == "c":
            # position-0 'c' = local checksum/verification mismatch -> content
            return "changed"
        if head in "><h":
            attrs = s[2:11]
            if "c" in attrs or "s" in attrs or "+" in attrs:
                return "changed"
            return "meta_only"
        # Unknown leading char that is neither dot/blank/star -> surface it
        return "changed"

    def _changed_lines(self, *line_lists: list[str]) -> list[str]:
        """Flatten lists, keep only lines classified as content-changed.

        Used for backward-compatible ``on_progress`` raw payloads that
        previously carried just the changed lines.
        """
        out: list[str] = []
        for lines in line_lists:
            out.extend(l for l in lines if self._classify_rsync_line(l) == "changed")
        return out

    def _render_diff_module(self, buckets: dict[str, list[str]], note: str) -> str:
        """Render one diff-*.md body: note + per-tree code blocks."""
        lines: list[str] = [note, ""]
        for tree in ("addons", self.project_gamemode):
            items = buckets[tree]
            lines.append(f"## {tree} ({len(items)})")
            lines.append("")
            if items:
                lines.append("```text")
                lines.extend(items)
                lines.append("```")
            else:
                lines.append("(none)")
            lines.append("")
        return "\n".join(lines)

    def _format_change_metadata(self, tree: str, line: str) -> str:
        rel = self._parse_rsync_file(line)
        if rel is None:
            return ""
        if tree == "addons":
            repo_rel = f"addons/{rel}"
            remote_path = f"{self.remote_addons}/{rel}"
        else:
            repo_rel = f"{self.project_gamemode}/{rel}"
            remote_path = f"{self.remote_jb}/{rel}"
        mtime = "unknown"
        commit = "unknown"
        try:
            stat_lines = self._ssh_exec(f"stat -c '%y' {_q(remote_path)} 2>/dev/null || true")
            if stat_lines and stat_lines[0].strip():
                mtime = stat_lines[0].split(".")[0].strip()
        except Exception:
            pass
        try:
            result = subprocess.run(
                ["git", "log", "-1", "--format=%h %cI", "--", repo_rel],
                cwd=self.project_root,
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                check=False,
            )
            commit = result.stdout.strip() or "none"
        except Exception:
            commit = "unknown"
        return f"    [remote_mtime={mtime} commit={commit}]"

    def _remote_console_size(self) -> int:
        cfg = gluapack_config(self.policy)
        path = f"{self.remote_root}/{str(cfg['ConsoleLog']).strip('/')}"
        try:
            lines = self._ssh_exec(f"wc -c < {_q(path)} 2>/dev/null || echo 0")
            return int((lines[0] if lines else "0").strip() or "0")
        except Exception:
            return 0

    def _remote_console_since(self, offset: int | None) -> str:
        cfg = gluapack_config(self.policy)
        path = f"{self.remote_root}/{str(cfg['ConsoleLog']).strip('/')}"
        start = max(int(offset or 0) + 1, 1)
        lines = self._ssh_exec(f"if [ -f {_q(path)} ]; then tail -c +{start} {_q(path)} 2>/dev/null || true; fi")
        return "\n".join(lines)

    def _remote_gluapack_pack_state(self) -> dict[str, Any]:
        cfg = gluapack_config(self.policy)
        pack_dir = f"{self.remote_root}/{str(cfg['PackDir']).strip('/')}"
        try:
            find_cmd = (
                f"find {_q(pack_dir)} -maxdepth 1 -type f -name '*.bsp.bz2' "
                "-printf '%T@|%s|%f\\n' 2>/dev/null | sort -n | tail -n 1"
            )
            lines = self._ssh_exec(find_cmd)
            if not lines or not lines[0].strip():
                return {"status": "unknown", "file": "unknown"}
            mtime, size, name = lines[0].split("|", 2)
            remote_file = f"{pack_dir}/{name}"
            md5_lines = self._ssh_exec(f"md5sum {_q(remote_file)} 2>/dev/null | awk '{{print $1}}' || true")
            md5 = md5_lines[0].strip() if md5_lines else "unknown"
            stem = name.removesuffix(".bsp.bz2")
            return {
                "status": "ok",
                "file": name,
                "stem": stem,
                "mtime": mtime,
                "size": size,
                "md5": md5 or "unknown",
                "md5_matches_stem": md5.lower() == stem.lower() if md5 else "unknown",
            }
        except Exception as e:
            return {"status": "unknown", "file": "unknown", "error": str(e)}

    def _remote_download_url(self) -> str | None:
        cfg = gluapack_config(self.policy)
        fallback = cfg.get("DownloadUrl")
        if fallback:
            return str(fallback).rstrip("/")
        console_path = f"{self.remote_root}/{str(cfg['ConsoleLog']).strip('/')}"
        try:
            lines = self._ssh_exec(
                f"grep -a 'gluapack | FastDL URL:' {_q(console_path)} 2>/dev/null | tail -n 1 || true"
            )
            if lines and lines[0].strip():
                value = lines[0].split("FastDL URL:", 1)[-1].strip()
                if value:
                    return value.rstrip("/")
        except Exception:
            pass
        convar = re.escape(str(cfg.get("DownloadUrlConVar", "sv_downloadurl")))
        cmd = (
            f"cd {_q(self.remote_root)} && "
            f"(grep -RhsE '^[[:space:]]*{convar}[[:space:]]+' cfg/server.cfg cfg/autoexec.cfg server.vdf 2>/dev/null || true) | tail -n 1"
        )
        try:
            lines = self._ssh_exec(cmd)
            text = lines[0].strip() if lines else ""
            m = re.search(r"sv_downloadurl\s+\"?([^\"\s]+)", text)
            if m:
                return m.group(1).rstrip("/")
        except Exception:
            return None
        return None

    def _pack_cdn_download(self, state: dict[str, Any]) -> dict[str, Any]:
        if state.get("status") != "ok" or not state.get("stem"):
            return {"ok": False, "status": "unknown", "error": "pack state unavailable"}
        base = self._remote_download_url()
        if not base:
            return {"ok": False, "status": "unknown", "error": "sv_downloadurl unavailable"}
        url = f"{base}/data/gluapack/{state['stem']}.bsp.bz2"
        return _download_url(url, expected_md5=str(state["stem"]))

    def _remote_is_pure_plugin(self) -> bool:
        """Detect whether gluapack_pure (vs original gluapack) is running on
        the remote. Matches the daemon's _is_pure_plugin: state.json OR the
        repack trigger file being present counts as pure installed."""
        lines = self._ssh_exec(
            f"test -f {_q(self.remote_root + '/data/gluapack_pure.state.json')} "
            f"|| test -f {_q(self.remote_root + '/data/gluapack_pure.repack')} "
            f"&& echo yes || echo no"
        )
        return bool(lines) and lines[0].strip() == "yes"

    def _remote_pure_state_name(self) -> str:
        """Read the current pack name from gluapack_pure.state.json via SSH."""
        f = _q(self.remote_root + "/data/gluapack_pure.state.json")
        lines = self._ssh_exec(f"grep '\"file\"' {f} 2>/dev/null | head -1 || true")
        if not lines:
            return ""
        # line looks like:  "file": "<hash>",
        import re as _re
        m = _re.search(r'"file":\s*"([0-9a-fA-F]+)"', lines[0])
        return m.group(1).lower() if m else ""

    def _run_gluapack_pure_gate(
        self,
        pack_relevant_files: list[str],
        logger: RunLogger,
        before_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """pure gate (remote/SSH): trigger repack via file, wait for pack file
        change, verify CDN body download. Mirrors the daemon's pure gate but
        operates over SSH since server-sync runs on the operator machine.

        Signal source is the pack file on disk (data/gluapack/*.bsp.bz2), NOT
        gluapack_pure.state.json — the live pure .so's autorefresh-repack path
        regenerates the pack + sets the gluapack_file convar but does NOT write
        state.json. state.json is kept as a secondary signal."""
        cfg = gluapack_config(self.policy)
        timeout_s = int(cfg.get("VerifyTimeoutSeconds", 75))
        poll_s = float(cfg.get("PollSeconds", 1.0))
        download_checks_required = max(1, int(cfg.get("CdnDownloadChecks", 2)))
        download_interval_s = max(poll_s, float(cfg.get("CdnCheckIntervalSeconds", 5.0)))

        state_file = f"{self.remote_root}/data/gluapack_pure.state.json"
        trigger_file = f"{self.remote_root}/data/gluapack_pure.repack"

        if before_state is None:
            before_state = self._remote_gluapack_pack_state()
        before_name = self._remote_pure_state_name()
        print(f"[gluapack_pure] 检测到客户端/共享 Lua，触发 repack "
              f"(before pack={before_state.get('file', 'unknown')} "
              f"state.json={before_name or 'none'})...")
        logger.event("gluapack_pure_gate_armed",
                     before=before_state.get("file", "unknown"),
                     state_json_before=before_name,
                     pack_relevant_files=pack_relevant_files)

        # Write the repack trigger via SSH. pure's game_frame will consume it
        # if wired up; if not, srcds autorefresh (triggered by the rsync that
        # just wrote live) still rebuilds the pack.
        self._ssh_exec(
            f"mkdir -p {_q(self.remote_root + '/data')} && "
            f"date +%s > {_q(trigger_file)}"
        )

        started = time.monotonic()
        next_download_check = 0.0
        download_successes = 0
        last_state: dict[str, Any] = before_state
        last_download: dict[str, Any] = {"ok": False, "status": "unknown"}
        while time.monotonic() - started <= timeout_s:
            last_state = self._remote_gluapack_pack_state()
            last_name = self._remote_pure_state_name()
            # Primary signal: pack file changed (file/mtime/md5) — same logic
            # as the original-gluapack gate.
            changed_pack = bool(
                last_state.get("status") == "ok"
                and (
                    last_state.get("file") != before_state.get("file")
                    or last_state.get("mtime") != before_state.get("mtime")
                    or last_state.get("md5") != before_state.get("md5")
                )
            )
            # Secondary signal: state.json file field changed.
            changed_state = bool(last_name) and last_name != before_name
            changed = changed_pack or changed_state
            pack_hash_ok = last_state.get("md5_matches_stem") is True
            if changed and pack_hash_ok and time.monotonic() >= next_download_check:
                last_download = self._pack_cdn_download(last_state)
                if last_download.get("ok"):
                    download_successes += 1
                    print(f"    [gluapack_pure] CDN body 验证成功 {download_successes}/{download_checks_required}")
                else:
                    download_successes = 0
                next_download_check = time.monotonic() + download_interval_s
            elif not (changed and pack_hash_ok):
                download_successes = 0
            if changed and pack_hash_ok and download_successes >= download_checks_required:
                # Clean up the trigger file so it doesn't linger.
                self._ssh_exec(f"rm -f {_q(trigger_file)}")
                result = {
                    "status": "ok",
                    "required": True,
                    "pack_relevant_files": pack_relevant_files,
                    "pack_before": before_state.get("file", "unknown"),
                    "pack_after": last_state.get("file", "unknown"),
                    "cdn_download": last_download,
                    "cdn_download_successes": download_successes,
                    "cdn_download_checks_required": download_checks_required,
                }
                logger.event("gluapack", **result)
                print(f"[gluapack_pure] ✓ pack/CDN 已完整下载验证: {last_state.get('file', 'unknown')}")
                return result
            time.sleep(poll_s)

        result = {
            "status": "timeout",
            "required": True,
            "pack_relevant_files": pack_relevant_files,
            "pack_before": before_state.get("file", "unknown"),
            "pack_after": last_state.get("file", "unknown"),
            "cdn_download": last_download,
            "cdn_download_successes": download_successes,
            "cdn_download_checks_required": download_checks_required,
        }
        logger.event("gluapack", **result)
        raise RuntimeError(
            "gluapack_pure pack/CDN 未在超时内完成验证。不要换图/放人进入新 Lua 状态; "
            f"pack_relevant={pack_relevant_files}"
        )

    def _run_gluapack_gate(
        self,
        pack_relevant_files: list[str],
        console_offset: int | None,
        before_state: dict[str, Any] | None,
        logger: RunLogger,
    ) -> dict[str, Any]:
        if not pack_relevant_files:
            result = {"status": "pack_not_required", "required": False}
            logger.event("gluapack", **result)
            return result
        cfg = gluapack_config(self.policy)
        if not cfg.get("RequiredForClientLua", True):
            result = {"status": "disabled", "required": False, "pack_relevant_files": pack_relevant_files}
            logger.event("gluapack", **result)
            return result

        print("[gluapack] 检测到客户端/共享 Lua，等待服务器侧 pack/CDN 预上传验证...")
        pre_cmd = str(cfg.get("PreuploadCommand") or "").strip()
        if pre_cmd:
            logger.event("gluapack_preupload_command", command=pre_cmd)
            self._ssh_exec(f"cd {_q(self.remote_root)} && {pre_cmd}")

        timeout_s = int(cfg.get("VerifyTimeoutSeconds", 75))
        poll_s = float(cfg.get("PollSeconds", 1.0))
        download_checks_required = max(1, int(cfg.get("CdnDownloadChecks", 2)))
        download_interval_s = max(poll_s, float(cfg.get("CdnCheckIntervalSeconds", 5.0)))
        started = time.monotonic()
        next_download_check = 0.0
        download_successes = 0
        expected_log_paths = [remote_log_path_for_repo_rel(p) for p in pack_relevant_files]
        last_state: dict[str, Any] = before_state or {}
        last_download: dict[str, Any] = {"ok": False, "status": "unknown"}
        while time.monotonic() - started <= timeout_s:
            text = self._remote_console_since(console_offset)
            last_state = self._remote_gluapack_pack_state()
            has_success = (
                ("gluapack | Verified!" in text or "Verified successfully" in text)
                and "gluapack | Accelerating Lua file downloads!" in text
            )
            has_trigger = (
                "gluapack | Autorefresh detected! Repacking..." in text
                or "gluapack | Packing up the server..." in text
                or any(path in text for path in expected_log_paths)
            )
            changed_pack = bool(
                before_state
                and last_state.get("status") == "ok"
                and (
                    last_state.get("file") != before_state.get("file")
                    or last_state.get("mtime") != before_state.get("mtime")
                    or last_state.get("md5") != before_state.get("md5")
                )
            )
            pack_hash_ok = last_state.get("md5_matches_stem") is True
            ready_for_cdn_check = has_success and (has_trigger or changed_pack) and pack_hash_ok
            if ready_for_cdn_check and time.monotonic() >= next_download_check:
                last_download = self._pack_cdn_download(last_state)
                if last_download.get("ok"):
                    download_successes += 1
                else:
                    download_successes = 0
                next_download_check = time.monotonic() + download_interval_s
            elif not ready_for_cdn_check:
                download_successes = 0
            if ready_for_cdn_check and download_successes >= download_checks_required:
                result = {
                    "status": "ok",
                    "required": True,
                    "pack_relevant_files": pack_relevant_files,
                    "pack_before": before_state or {},
                    "pack_after": last_state,
                    "cdn_download": last_download,
                    "cdn_download_successes": download_successes,
                    "cdn_download_checks_required": download_checks_required,
                }
                logger.event("gluapack", **result)
                print(f"[gluapack] ✓ pack/CDN 已完整下载验证: {last_state.get('file')} ({last_download.get('url')})")
                return result
            time.sleep(poll_s)

        result = {
            "status": "timeout",
            "required": True,
            "pack_relevant_files": pack_relevant_files,
            "pack_before": before_state or {},
            "pack_after": last_state,
            "cdn_download": last_download,
            "cdn_download_successes": download_successes,
            "cdn_download_checks_required": download_checks_required,
        }
        logger.event("gluapack", **result)
        raise RuntimeError(
            "gluapack pack/CDN 未在超时内完成验证。不要换图/放人进入新 Lua 状态; "
            f"pack_relevant={pack_relevant_files}"
        )

    def pull(self, on_progress=None) -> None:
        """Reverse hotfix detection: remote live → local staging (dry-run, read-only).

        When ``on_progress`` is provided, called with ``("rsync", files=N,
        raw=<rsync output>)`` so callers can build a structured diff.
        """
        logger = self._logger("pull")
        local_stage: Path | None = None
        report: MarkdownRunReport | None = None
        print()
        print("== 远程 SSH 同步 ==")
        print(f"  目标:     {self.target}")
        print(f"  别名:     {self.alias}")
        print(f"  远程 live: {self.remote_root}")
        print(f"  模式:     PULL (hotfix 只读检测)")
        if self.include_paths:
            print(f"  指定路径: {', '.join(self.include_paths)}")
        print()

        try:
            remote_case_map = self._get_remote_case_map()
            local_stage = self._build_staging(remote_case_map)
            report = self._try_init_report("pull", apply=False)
            self._write_staging_report_sections(report)
            self._log_stage(logger)
            # Upload staging for comparison
            print("[3] tar over ssh 上传暂存到远程隔离目录...")
            with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tf:
                tarball = tf.name
            try:
                subprocess.run(["tar", "-czf", tarball, "-C", str(local_stage), "."], check=True)
                unpack_cmd = (
                    f"rm -rf '{self.remote_stage}' && "
                    f"mkdir -p '{self.remote_stage}' && "
                    f"tar xzf - -C '{self.remote_stage}'"
                )
                with open(tarball, "rb") as f:
                    subprocess.run(self._ssh_cmd(unpack_cmd), stdin=f, check=True)
                print(f"    已上传到 {self.remote_stage}")
                print()
            finally:
                if os.path.exists(tarball):
                    os.unlink(tarball)

            # Reverse rsync: live → staging (read-only, always -n)
            print("[4] hotfix 反向检测 (远程 live vs 本地暂存镜像, 只读)...")
            print("    --existing: 只比对我们托管的文件, 远程独有的第三方/资源文件不进对比.")
            print()

            pull_addons = f"rsync -rlcnii --existing '{self.remote_addons}/' '{self.remote_stage}/addons/'"
            pull_jb = f"rsync -rlcnii --existing '{self.remote_jb}/' '{self.remote_stage}/{self.project_gamemode}/'"

            print("  -- addons --")
            pull_ra: list[str] = list(self._ssh_exec(pull_addons))

            print(f"  -- {self.project_gamemode} --")
            pull_rj: list[str] = list(self._ssh_exec(pull_jb))

            diff_counts = self._write_rsync_report(report, pull_ra, pull_rj, pull=True)
            changed = diff_counts.get("changed", {})
            changes_a = changed.get("addons", 0)
            changes_j = changed.get(self.project_gamemode, 0)
            meta = diff_counts.get("meta_only", {})
            meta_total = sum(meta.values())
            spec = diff_counts.get("special", {})
            spec_total = sum(spec.values())
            print(
                f"  pull 检测: addons changed={changes_a}, {self.project_gamemode} changed={changes_j}"
                + (f"  (另 meta-only={meta_total}, special={spec_total})" if (meta_total or spec_total) else "")
                + " → diff-changed.md"
            )

            print()
            print("    [Pull] 仅报告, 不自动覆盖本地。如确认是 hotfix, 请人工拉回入库后再部署。")
            total_pull = changes_a + changes_j
            if on_progress:
                on_progress(
                    "rsync",
                    files=total_pull,
                    raw="\n".join(self._changed_lines(pull_ra, pull_rj)),
                )
            summary = self.summary or _auto_summary("热修复检测", self.target, {"addons": changes_a, "jb": changes_j, "total": total_pull})
            self._finalize_summary_report(
                report,
                mode="pull",
                extra={
                    "changes_addons": changes_a,
                    "changes_gamemode": changes_j,
                    "changes_total": total_pull,
                    "summary": summary,
                },
                diff_counts=diff_counts,
                sections=["summary", "whitelist", "staging", "staging-integrity",
                          "diff-changed", "diff-meta-only", "diff-special", "diff-unchanged"],
            )
            logger.finish(
                "ok",
                summary=summary,
                paths=self.include_paths,
                changes={"addons": changes_a, self.project_gamemode: changes_j},
            )
        except Exception as e:
            self._write_error_report(report, e)
            summary = self.summary or _auto_summary("热修复检测", self.target, error=True)
            if report is not None:
                self._finalize_summary_report(
                    report, mode="pull",
                    extra={"error": str(e), "summary": summary},
                    sections=["summary", "error"],
                )
            logger.finish("error", summary=summary, paths=self.include_paths, error=str(e))
            raise
        finally:
            if local_stage is not None:
                self._cleanup_local(local_stage)

    # ==================================================================
    # Internal helpers
    # ==================================================================

    def _prod_confirm(self) -> None:
        """Require typed confirmation before writing to prod live."""
        if getattr(self, "non_interactive", False):
            return  # 由调用方(GUI/--non-interactive)已确认,跳过 input
        print("!! 你即将向【正式服 prod】写入 live !!")
        print(f"   目标: {self.alias}  ({self.remote_root})")
        print("   这会改动线上玩家正在使用的服务器。若本意是测试服, 请改用 --target test。")
        confirm = input("   确认部署到正式服请输入 prod 回车 (其它任何输入将中止): ")
        if confirm != "prod":
            print("[中止] 二次确认未通过, 未对正式服做任何写入。")
            sys.exit(0)
        print("   已确认正式服部署, 继续...")
        print()

    def _filter_line_ending_only(self) -> int:
        """Remove staging files whose content differs from live only in line endings.

        Remote GMod server should use LF. If the live file is CRLF (old deploy
        artifact) and our staging is LF with identical content, skip the file
        to avoid flagging it as a change.
        """
        cmd = (
            f"find '{self.remote_stage}' -type f | while read f; do "
            f"  rel=\"${{f#'{self.remote_stage}'/}}\"; "
            f"  livef='{self.remote_root}/'\"$rel\"; "
            f"  [ -f \"$livef\" ] || continue; "
            f"  sh=$(tr -d '\\r' < \"$f\" | md5sum | cut -d' ' -f1); "
            f"  lh=$(tr -d '\\r' < \"$livef\" | md5sum | cut -d' ' -f1); "
            f"  if [ \"$sh\" = \"$lh\" ]; then "
            f"    rm -f \"$f\"; "
            f"    echo \"$rel\"; "
            f"  fi; "
            f"done"
        )
        lines = self._ssh_exec(cmd)
        # Also clean up empty directories
        self._ssh_exec(f"find '{self.remote_stage}' -type d -empty -delete 2>/dev/null || true")
        return len([l for l in lines if l.strip()])

    def _get_remote_case_map(self) -> dict[str, str]:
        """List remote addons and build case-insensitive name → actual name map."""
        print("[1] 读取远程 addons 实际目录名 (大小写映射)...")
        lines = self._ssh_exec(f"ls -1 '{self.remote_addons}'")
        names = [l.strip() for l in lines if l.strip()]
        if not names:
            raise RuntimeError(f"无法列出远程 addons ({self.remote_addons}), 检查 SSH 连接与路径。")
        case_map = {n.lower(): n for n in names}
        print(f"    远程 addons: {len(names)} 个")
        return case_map

    def _is_addon_fully_excluded(self, name: str) -> bool:
        """Check all exclusion layers."""
        p = self.policy
        if is_addon_excluded(name, p, extra_excludes=self.remote_exclude_addons):
            return True
        if name.lower() in [x.lower() for x in self.target_exclude_addons]:
            return True
        return False

    def _build_staging(
        self, remote_case_map: dict[str, str] | None = None, offline: bool = False
    ) -> Path:
        """Build local LF staging mirror. Returns path to staging directory."""
        if remote_case_map is None:
            remote_case_map = {}
        if offline:
            print("[1] [StageOnly] 跳过远程 ls (离线), 大小写映射用本地名恒等。")

        local_stage = Path(tempfile.mkdtemp(prefix="serversync_stage_"))
        stage_addons = local_stage / "addons"
        stage_jb = local_stage / self.project_gamemode
        stage_addons.mkdir(parents=True, exist_ok=True)
        stage_jb.mkdir(parents=True, exist_ok=True)

        needs_review: list[str] = []
        case_remapped: list[dict] = []
        included_names: list[str] = []
        skipped_third: list[str] = []
        skipped_conflict: list[str] = []
        staged_files = 0
        staged_file_paths: list[str] = []

        print("[2] 构建本地 LF 暂存镜像 (白名单驱动, CRLF->LF, 按 policy 过滤)...")
        if self.include_paths:
            print(f"    指定路径过滤: {', '.join(self.include_paths)}")

        # --- addons (whitelist driven) ---
        if self.proj_addons.exists():
            for d in sorted(self.proj_addons.iterdir()):
                if not d.is_dir():
                    continue
                name = d.name
                addon_prefix = f"addons/{name}".replace("\\", "/")
                if self.include_paths and not any(
                    addon_prefix == inc
                    or addon_prefix.startswith(inc.rstrip("/") + "/")
                    or inc.startswith(addon_prefix.rstrip("/") + "/")
                    for inc in self.include_paths
                ):
                    continue

                # Whitelist gate
                if not is_addon_deploy_included(name, self.policy):
                    skipped_third.append(name)
                    continue
                if self._is_addon_fully_excluded(name):
                    # 白名单已中但被排除表压制 → 冲突, 单列警告 (不混入"白名单外")
                    skipped_conflict.append(name)
                    continue

                lower = name.lower()
                if lower in remote_case_map:
                    stage_name = remote_case_map[lower]
                    if stage_name != name:
                        case_remapped.append({"local": name, "remote": stage_name})
                else:
                    stage_name = name
                    needs_review.append(name)

                included_names.append(stage_name)

                src_root = d
                dst_root = stage_addons / stage_name
                for f in _get_files_recursive(src_root):
                    if not f.is_file():
                        continue
                    rel = _rel(src_root, f)
                    repo_rel = f"addons/{name}/{rel}".replace("\\", "/")
                    if not path_matches_include(repo_rel, self.include_paths):
                        continue
                    if is_file_excluded(rel, self.policy):
                        continue
                    dst = dst_root / rel
                    copy_with_lf(str(f), str(dst), self.policy)
                    staged_files += 1
                    staged_file_paths.append(repo_rel)

        # --- project gamemode tree ---
        if self.proj_jb.exists():
            for f in _get_files_recursive(self.proj_jb):
                if not f.is_file():
                    continue
                rel = _rel(self.proj_jb, f)
                repo_rel = f"{self.project_gamemode}/{rel}".replace("\\", "/")
                if not path_matches_include(repo_rel, self.include_paths):
                    continue
                if is_file_excluded(rel, self.policy):
                    continue
                dst = stage_jb / rel
                copy_with_lf(str(f), str(dst), self.policy)
                staged_files += 1
                staged_file_paths.append(repo_rel)

        print(f"    暂存文件: {staged_files}")
        self._needs_review = needs_review
        self._last_staged_files = sorted(staged_file_paths)
        self._last_pack_relevant_files = collect_pack_relevant(self._last_staged_files)
        integrity = self._collect_stage_integrity(local_stage)
        self._last_staging_meta = {
            "included_names": included_names,
            "skipped_third": skipped_third,
            "skipped_conflict": skipped_conflict,
            "case_remapped": case_remapped,
            "needs_review": needs_review,
            "integrity": integrity,
        }
        self._print_staging_terminal_summary()

        return local_stage

    def _do_backup(self, remote_case_map: dict[str, str]) -> str:
        """Remote tar → ssh → local backup directory. Returns backup path."""
        # Calculate scope: whitelisted addons that exist on remote
        scope_remote_dirs: list[str] = []
        scope_addon_names: list[str] = []
        new_addon_skipped: list[str] = []

        if self.proj_addons.exists():
            for d in sorted(self.proj_addons.iterdir()):
                if not d.is_dir():
                    continue
                name = d.name
                if not is_addon_deploy_included(name, self.policy):
                    continue
                if self._is_addon_fully_excluded(name):
                    continue
                lower = name.lower()
                if lower in remote_case_map:
                    remote_name = remote_case_map[lower]
                    scope_remote_dirs.append(f"addons/{remote_name}")
                    scope_addon_names.append(remote_name)
                else:
                    new_addon_skipped.append(name)

        gm_rel = self.policy["RemoteGamemode"].strip("/")
        scope_remote_dirs.append(gm_rel)

        if not scope_remote_dirs:
            raise RuntimeError("备份作用域为空 (无任何远程已存在的 in-scope 目录), 中止。")

        # Exclude args for tar
        exclude_args = []
        for ext in self.policy.get("ExcludeExtensions", []):
            e = str(ext).lstrip(".")
            if e:
                exclude_args.append(f"--exclude=*.{e}")

        # Backup dir
        stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
        script_dir = Path(__file__).resolve().parent
        backup_root = script_dir / "backups" / self.target
        backup_dir = backup_root / stamp
        backup_dir.mkdir(parents=True, exist_ok=True)

        print("[备份] 部署前备份 (远程当前版本 -> 本地回滚点)...")
        print(f"    作用域: {len(scope_addon_names)} 个 addon (+ {self.project_gamemode}):")
        for a in sorted(scope_addon_names):
            print(f"      * addons/{a}")
        print(f"      * {gm_rel}")
        if new_addon_skipped:
            print(f"    跳过 {len(new_addon_skipped)} 个白名单内但远程不存在的新 addon: {', '.join(new_addon_skipped)}")

        # Remote tar → ssh stdout → local tar file
        target_str = " ".join(f"'{d}'" for d in scope_remote_dirs)
        exclude_str = " ".join(exclude_args)
        remote_tar_cmd = f"tar czf - -C '{self.remote_root}' {exclude_str} {target_str}"

        with tempfile.NamedTemporaryFile(suffix=".tar.gz", delete=False) as tf:
            local_tar = tf.name

        try:
            with open(local_tar, "wb") as f:
                subprocess.run(
                    self._ssh_cmd(remote_tar_cmd),
                    stdout=f, stderr=subprocess.PIPE, check=True,
                )

            if os.path.getsize(local_tar) == 0:
                raise RuntimeError("回传的备份 tar 为空, 中止 (检查远程路径/权限).")

            # Extract to backup dir
            subprocess.run(["tar", "-xzf", local_tar, "-C", str(backup_dir)], check=True)

            # Stats
            backup_files = list(backup_dir.rglob("*"))
            file_count = sum(1 for f in backup_files if f.is_file())
            total_bytes = sum(f.stat().st_size for f in backup_files if f.is_file())
            size_mb = round(total_bytes / (1024 * 1024), 2) if total_bytes else 0

            print(f"    [备份] 已备份到: {backup_dir}")
            print(f"    [备份] 文件数: {file_count}, 大小: {size_mb} MB")
        finally:
            if os.path.exists(local_tar):
                os.unlink(local_tar)

        # 备份成功后滚动清理 (先备后清; 清理失败不影响本次备份有效性)
        _prune_backups(backup_root, keep=10)

        return str(backup_dir)

    def _cleanup_local(self, stage: Path) -> None:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="SSH 远程双向同步工具")
    parser.add_argument("--apply", action="store_true", help="实际执行远程 rsync 合并到 live (去掉 --dry-run)")
    parser.add_argument("--pull", action="store_true", help="反向 hotfix 检测模式 (远程 -> 本地暂存, 只读)")
    parser.add_argument("--backup", action="store_true", help="独立部署前备份 (远程当前版本 -> 本地)")
    parser.add_argument("--restore", type=str, help="从指定本地备份目录推回远程 (需 --apply 真写)")
    parser.add_argument("--force", action="store_true", help="跳过 NEEDS_REVIEW 中止")
    parser.add_argument("--stage-only", action="store_true", help="仅构建本地 LF 暂存镜像并报告, 不触碰 SSH")
    parser.add_argument("--target", choices=["test", "prod"], help="部署目标 (默认 policy.DefaultRemoteTarget)")
    parser.add_argument("--policy", type=str, help="自定义 policy 文件路径")
    parser.add_argument("--alias", type=str, help="覆盖所选 target 的 SshAlias")
    parser.add_argument("--ssh-config", type=str, help="可选 SSH config 路径 (等价于 ssh -F)")
    parser.add_argument("--project-root", type=str, help="项目仓库根 (默认从脚本位置推算)")
    parser.add_argument("--path", action="append", default=[], help="只同步指定仓库相对文件/目录; 可重复")
    parser.add_argument("--summary", type=str, default=None, help="操作内容简述（AI 提供；自动生成缺省描述）")
    args = parser.parse_args()

    p = load_policy(args.policy)

    # Resolve target
    target = args.target or p.get("DefaultRemoteTarget", "test")
    if not target:
        target = "test"

    if args.project_root is None:
        project_root = str(Path(__file__).resolve().parent.parent.parent)
    else:
        project_root = args.project_root

    engine = RemoteEngine(
        p,
        project_root,
        target=target,
        ssh_alias=args.alias,
        include_paths=args.path,
        ssh_config=args.ssh_config,
        summary=args.summary,
    )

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


if __name__ == "__main__":
    main()
