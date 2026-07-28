#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stop hook 质量门禁（项目 guardrails 指南配套，弱模型批次2 A6 + 批次8 S1 漂移哨兵）。

当前任务 in_progress 且工作区（git diff + --cached 并集）有 .lua 改动时，
跑 tools/lua_contract_lint.py；E 级未过 → stdout 输出
{"decision":"block","reason":"<lint 输出>"} 阻止收工并把原因反馈给模型修复。

漂移哨兵（批次8 S1）：同条件下与 task.py reconcile 同源核对（gates.py
parse_change_list/parse_budget_lines/baseline 过滤），清单外改动或行数超
自报预算 ×1.5 → 在输出对象附加顶层 systemMessage 一行提醒（只提醒不
block——正式裁决仍在 reconcile/complete 收尾门禁）；无漂移零输出。

Wiki overlap 提醒（design D5，原 wiki-update-check.py 逻辑并入）：工作区
改动与 .trellis/wiki/ 页面 sources 字段重叠时，附加 systemMessage 提醒
运行 /wiki-ingest。独立 try/except fail-open。

防死锁 / 兼容行为：
  - stop_hook_active=true（本次继续运行已是 block 所致）→ 直接放行，防自循环
  - TRELLIS_GATES_OFF 已弃用，不再关闭门禁；只附加 systemMessage 提醒
  - 任何内部异常 → 静默放行（fail-open，hook 不得因自身故障锁死会话）
  - Claude Code 内置：连续 block 8 次无进展自动放行（兜底）

测试 / 调试：手动管道调用无 session 身份，可设 STOPGATE_TASK_DIR=<任务目录>
（相对 repo root 或绝对路径）跳过 session 解析直接指定任务。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

# 三流 UTF-8（Windows 默认代码页会炸中文——抄 session-start.py 模式）
if sys.platform.startswith("win"):
    import io as _io
    for _stream_name in ("stdin", "stdout", "stderr"):
        _stream = getattr(sys, _stream_name, None)
        if _stream is None:
            continue
        if hasattr(_stream, "reconfigure"):
            try:
                _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
            except Exception:
                pass
        elif hasattr(_stream, "detach"):
            try:
                setattr(sys, _stream_name,
                        _io.TextIOWrapper(_stream.detach(), encoding="utf-8", errors="replace"))
            except Exception:
                pass


LEGACY_GATES_WARNING = (
    "[Trellis 门禁提醒] TRELLIS_GATES_OFF 已弃用且不会跳过 Stop 质量门禁；"
    "请修复门禁问题或使用受审的 break-glass 流程。"
)


def _append_system_message(out_obj: dict, message: str | None) -> None:
    """Append one reminder without overwriting earlier gate messages."""
    if not message:
        return
    existing = out_obj.get("systemMessage")
    if isinstance(existing, str) and existing:
        out_obj["systemMessage"] = existing + "\n" + message
    else:
        out_obj["systemMessage"] = message


def _is_codex() -> bool:
    """Detect Codex host: this hook lives under .codex/hooks/ (script path)."""
    return ".codex" in set(Path(sys.argv[0]).parts)


def _emit_output(out_obj: dict) -> None:
    """Print a hook response only when at least one gate produced output.

    Codex Stop protocol uses {continue:false, stopReason} (research §4);
    Claude uses {decision:"block", reason}. Translate the block decision
    to Codex schema when running under .codex/.
    """
    if not out_obj:
        return
    if _is_codex() and out_obj.get("decision") == "block":
        reason = out_obj.pop("reason", "")
        out_obj.pop("decision", None)
        out_obj["continue"] = False
        out_obj["stopReason"] = reason
    print(json.dumps(out_obj, ensure_ascii=False))


def _lint_environment() -> dict[str, str]:
    """Keep the retired bypass from indirectly downgrading the lint subprocess."""
    env = os.environ.copy()
    env.pop("TRELLIS_GATES_OFF", None)
    return env


def _find_root() -> str | None:
    d = os.getcwd()
    for _ in range(20):
        if os.path.isdir(os.path.join(d, ".trellis")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def _resolve_task_dir(root: str) -> str | None:
    """STOPGATE_TASK_DIR 环境变量优先（测试用覆盖）；否则走 common 解析。"""
    override = os.environ.get("STOPGATE_TASK_DIR")
    if override:
        p = override if os.path.isabs(override) else os.path.join(root, override)
        return p if os.path.isdir(p) else None
    try:
        sys.path.insert(0, os.path.join(root, ".trellis", "scripts"))
        from common.paths import get_current_task_abs  # noqa: PLC0415
        task_abs = get_current_task_abs(Path(root))
        return str(task_abs) if task_abs and task_abs.is_dir() else None
    except Exception:
        return None  # 解析失败静默放行——hook 不得因自身故障锁死会话


def _changed_lua(root: str) -> list[str]:
    """工作区改动 .lua：diff + cached 并集。

    注意：未跟踪（untracked）文件不在 diff 可见范围——需 git add 后才检测。
    """
    files: set[str] = set()
    for cmd in (["git", "diff", "--name-only"],
                ["git", "diff", "--cached", "--name-only"]):
        try:
            out = subprocess.run(cmd, capture_output=True, text=True,
                                 cwd=root, timeout=10)
            for line in out.stdout.splitlines():
                line = line.strip()
                if line.endswith(".lua"):
                    ap = os.path.normpath(os.path.join(root, line))
                    if os.path.isfile(ap):
                        files.add(ap)
        except Exception:
            pass
    return sorted(files)


def _drift_sentry(root: str, task_dir: str) -> str | None:
    """G4 漂移哨兵（批次8 S1）：与 task.py reconcile 同源函数静默核对。

    有漂移返回一行中文提醒（调用方挂到输出对象 systemMessage），无漂移
    返回 None。只提醒不 block。判定全部 import 自 common.gates——与
    cmd_reconcile 同一口径（baseline 脏名单过滤 + {TASK_DIR}/ 白名单豁免），
    禁止在此复制判定逻辑副本（两套口径 = 新的漂移源）。
    """
    # 幂等 sys.path 注入：不依赖 _resolve_task_dir :65 的注入——
    # STOPGATE_TASK_DIR 覆盖分支提前 return，不经过那条路径。
    scripts = os.path.join(root, ".trellis", "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from common.gates import (  # noqa: PLC0415
        _diff_since, _load_baseline, _numstat_since, _task_rel,
        collect_active_task_declared,
        parse_budget_lines, parse_change_list,
    )

    task_p = Path(task_dir)
    repo_p = Path(root)
    base, dirty, _err = _load_baseline(task_p)
    if base is None:
        return None  # 无基线 → 无对账基准，哨兵静默（reconcile 同样跳过）
    changed = _diff_since(base, repo_p)
    if changed is None:
        return None
    task_rel = _task_rel(task_p, repo_p)

    def _whitelisted(p: str) -> bool:
        return bool(task_rel) and (p == task_rel or p.startswith(task_rel + "/"))

    effective = {p for p in changed if p not in dirty and not _whitelisted(p)}
    impl_path = task_p / "implement.md"
    declared = parse_change_list(impl_path)
    # 多任务感知：拆 extra 为「未管理改动」与「并行任务 work」两类
    other_declared, _tasks_no_impl = collect_active_task_declared(repo_p, exclude=task_p)
    extra_self = sorted(effective - declared - other_declared)
    extra_other = sorted((effective - declared) & other_declared)

    parts: list[str] = []
    if extra_self:
        shown = ", ".join(extra_self[:5]) + ("…" if len(extra_self) > 5 else "")
        parts.append("未管理改动 %d 文件（%s）" % (len(extra_self), shown))
    if extra_other:
        parts.append("并行任务 work %d 文件（已忽略）" % len(extra_other))

    budget = parse_budget_lines(impl_path)
    if budget is None:
        parts.append("implement.md 缺「自报改动预算」节")
    else:
        stats = _numstat_since(base, repo_p)
        if stats is not None:
            # 同 reconcile 改法：declared 子集 ∩ 非dirty 非whitelisted（保留原过滤）。
            # 哨兵 _whitelisted 是本地重定义（非闭包）——保持现状。
            actual = sum(n for p, n in stats.items()
                         if p in declared
                         and p not in dirty
                         and not _whitelisted(p))
            if actual > budget * 1.5:
                parts.append("行数 %d > 预算 %d×1.5" % (actual, budget))

    if not parts:
        return None
    # 措辞：并行 task 改动不再触发「reconcile 将拦截」——仅未管理改动会拦截 reconcile
    return "漂移哨兵：" + "；".join(parts) + "——建议当轮处理（仅未管理改动会拦截 reconcile）"


def _wiki_overlap_reminder(root: str) -> str | None:
    """Wiki sources overlap 提醒（design D5，原 wiki-update-check.py 逻辑并入）。

    工作区改动与 .trellis/wiki/ 页面的 sources 字段重叠时，返回一行中文
    提醒（调用方挂到输出对象 systemMessage）；无重叠返回 None。
    fail-open：任何异常返回 None（hook 不得因自身故障锁死会话）。
    """
    try:
        import re as _re  # noqa: PLC0415
        wiki_dir = os.path.join(root, ".trellis", "wiki")
        if not os.path.isdir(wiki_dir):
            return None

        # Collect changed files (diff + cached)
        changed: set[str] = set()
        for cmd in (["git", "diff", "--name-only"],
                    ["git", "diff", "--cached", "--name-only"]):
            out = subprocess.run(cmd, capture_output=True, text=True,
                                 cwd=root, timeout=5)
            for line in out.stdout.splitlines():
                line = line.strip()
                if line:
                    changed.add(line.replace("\\", "/"))

        code_changes = {
            f for f in changed
            if not (f.startswith(".trellis/") or f.startswith(".claude/")
                    or f.startswith(".git/"))
        }
        if not code_changes:
            return None

        affected: list[str] = []
        for subdir in ("mechanics", "architecture", "debugging"):
            dirpath = os.path.join(wiki_dir, subdir)
            if not os.path.isdir(dirpath):
                continue
            for fname in os.listdir(dirpath):
                if not fname.endswith(".md"):
                    continue
                fpath = os.path.join(dirpath, fname)
                try:
                    with open(fpath, "r", encoding="utf-8") as f:
                        content_head = f.read(4096)
                except Exception:
                    continue
                m = _re.search(r"^---\s*\n(.*?)\n---", content_head, _re.DOTALL)
                if not m:
                    continue
                sources: list[str] = []
                in_sources = False
                for line in m.group(1).splitlines():
                    if line.startswith("sources:"):
                        in_sources = True
                        continue
                    if in_sources:
                        if line.startswith("  - "):
                            sources.append(line[4:].strip().replace("\\", "/"))
                        elif not line.startswith("  "):
                            break
                for src in sources:
                    src_norm = src.rstrip("/")
                    for cf in code_changes:
                        if cf == src_norm or cf.startswith(src_norm + "/"):
                            affected.append(f"{subdir}/{fname}")
                            break

        if not affected:
            return None
        pages = sorted(set(affected))
        page_list = ", ".join(pages)
        return (
            f"[Wiki 更新提醒] 本次修改的文件与以下 wiki 页面的 sources 重叠："
            f"{page_list}。建议提醒用户运行 `/wiki-ingest` 更新相关页面。"
        )
    except Exception:
        return None  # fail-open


def main() -> None:
    try:
        try:
            payload = json.load(sys.stdin)
        except Exception:
            payload = {}
        if payload.get("stop_hook_active"):
            return  # 本次继续已是 block 所致，直接放行防自循环

        out_obj: dict = {}
        if "TRELLIS_GATES_OFF" in os.environ:
            _append_system_message(out_obj, LEGACY_GATES_WARNING)

        root = _find_root()
        if not root:
            _emit_output(out_obj)
            return
        task_dir = _resolve_task_dir(root)
        if not task_dir:
            _emit_output(out_obj)
            return
        try:
            with open(os.path.join(task_dir, "task.json"), encoding="utf-8") as f:
                status = json.load(f).get("status")
        except Exception:
            _emit_output(out_obj)
            return
        # --- 规划期调研哨兵（批次10 R2）：planning 独立分支，design.md 已落盘
        # 但 research/ 无 *.md 凭证 → systemMessage 一行点名（不 block）；其余
        # planning 情形静默。独立 try/except fail-open，in_progress 链路零改动。
        if status == "planning":
            try:
                task_p = Path(task_dir)
                research_dir = task_p / "research"
                if (task_p / "design.md").is_file() and not (
                        research_dir.is_dir() and any(research_dir.glob("*.md"))):
                    _append_system_message(
                        out_obj,
                        "规划哨兵：design.md 已写但 research/ 无调研落盘"
                        "——G8 A2 将以'自读不算证据'裁 REVISE，建议先补调研",
                    )
            except Exception:
                pass
            _emit_output(out_obj)
            return
        if status != "in_progress":
            _emit_output(out_obj)
            return

        lua_files = _changed_lua(root)
        if lua_files:
            lint = os.path.join(root, "tools", "lua_contract_lint.py")
            if os.path.isfile(lint):
                r = subprocess.run([sys.executable, lint, *lua_files],
                                   capture_output=True, text=True, cwd=root, timeout=300,
                                   env=_lint_environment())
                if r.returncode != 0:
                    out = ((r.stdout or "") + ("\n" + r.stderr if r.stderr else "")).strip()
                    out_obj["decision"] = "block"
                    out_obj["reason"] = (
                        "lua_contract_lint E 级未过，修复后再收工：\n" + out[:2048]
                    )

        # --- 漂移哨兵（批次8 S1）：独立 try/except，自身故障静默跳过 ---
        try:
            _append_system_message(out_obj, _drift_sentry(root, task_dir))
        except Exception:
            pass

        # --- Wiki overlap 提醒（design D5）：独立 try/except fail-open ---
        # 与旧变量/漂移哨兵的 systemMessage 用 \n 拼接（同一输出对象）。
        try:
            _append_system_message(out_obj, _wiki_overlap_reminder(root))
        except Exception:
            pass

        _emit_output(out_obj)
    except Exception:
        return  # fail-open：任何异常静默放行


if __name__ == "__main__":
    main()
