#!/usr/bin/env python3
"""GMod deploy orchestrator — server-sync + hot-reload single-script orchestration.

把 server-sync operator 的多步 SSH 单操作(deploy/backup/restore/pull/sync)
收敛为「一条 python 命令 + 读一份 NDJSON/markdown 报告」(prd 目标)。

design.md §3 子命令与 stage 列表:
    deploy   — preflight → classify → [backup] → server_sync → hotreload_stage
               → [trigger_changenow] → [console_verify] → teardown_cleanup
    backup   — preflight → backup                 (批次 3 实现)
    restore  — preflight → restore                (批次 3 实现)
    pull     — preflight → pull                   (批次 3 实现)
    sync     — preflight → sync                   (批次 3 实现)

红线(dispatch_brief):
- test target: 全功能(deploy/backup/restore/pull/sync,apply + changeNow)
- prod target: **dry-run only** — deploy/restore/pull/sync 无 ``--apply`` 时放行(只读预览);
  ``--apply``(写 live) + backup(恒写) 仍硬挡,正式 apply 走 server-sync.py remote
- apply 默认 dry-run;``--apply`` opt-in + 强制 input() 确认门
  (除非 ``--non-interactive``/``--yes``)
- changeNow ``--trigger-changenow`` 仅 test 注册;prod 硬编码拒绝
- 路径分类器探针 = ``RemoteEngine._get_remote_case_map``(``remote.py:1592``);
  严禁 ``_remote_is_pure_plugin``/``_remote_gluapack_pack_state``
- ``RemoteEngine.deploy()`` 签名 = ``(apply=False, force=False, on_progress=None)``,
  无 ``include_paths`` 参数;``include_paths`` 是构造器参数(``remote.py:258``)
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# sys.path 注入(design.md §4):tools/cli + tools/server-sync + tools
# 类比 tools/cli/cli.py:18-21 模式。**入口首行**,在 import 项目模块之前。
# ---------------------------------------------------------------------------
_THIS = Path(__file__).resolve()
_TOOLS_DIR = _THIS.parent                  # tools/
_CLI_DIR = _TOOLS_DIR / "cli"              # tools/cli — 让 report.py 的 `from _events import emit_event` 成立
_SERVER_SYNC_DIR = _TOOLS_DIR / "server-sync"  # tools/server-sync — import RemoteEngine/policy
_HOTRELOAD_DIR = _TOOLS_DIR / "hotreload"      # tools/hotreload — import trigger 抽象(MapChangeTrigger)
for _p in (_CLI_DIR, _SERVER_SYNC_DIR, _HOTRELOAD_DIR, _TOOLS_DIR):
    _sp = str(_p)
    if _sp not in sys.path:
        sys.path.insert(0, _sp)

# 项目模块(必须在 sys.path 注入之后)
from policy import collect_include_paths, load_policy  # noqa: E402  — tools/server-sync/policy.py
from remote import RemoteEngine  # noqa: E402  — tools/server-sync/remote.py

from orchestration import Ctx, Pipeline, Report, Stage, StageResult  # noqa: E402
# mcp_ssh 三模块按需 import(preflight/console_verify/trigger 用)
from mcp_ssh.session_manager import SessionManager  # noqa: E402
from mcp_ssh.screen_helper import screen_list, screen_send  # noqa: E402
from mcp_ssh.console_reader import console_read  # noqa: E402
# 通用换图触发器(policy.Hotreload.trigger 选 daemon/shim/rcon/manual)
from trigger import MapChangeTrigger, TriggerCtx, make_trigger  # noqa: E402  — tools/hotreload/trigger.py


# Windows 控制台 UTF-8(同 stage.py / cli.py)
if sys.platform.startswith("win"):
    for _s in (sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            try:
                _s.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Deploy 上下文 + 常量
# ---------------------------------------------------------------------------

PROJECT_ROOT = _TOOLS_DIR.parent  # tools/ → repo

# test screen 名固定 ``gmod``(prd Q5:首版只 test,无需动态解析)
_SCREEN_TEST = "gmod"

# console_verify 等 hot-reload 完成信号的超时秒数(implement 风险点 #3)
_CONSOLE_VERIFY_TIMEOUT_S = 60.0

# 过滤的 console 噪音行:仅放真正项目无关的通用噪声。某 gamemode 的私有业务噪声
# (如内部模块的 WARN 输出)由该项目的 policy/console 配置处理,这里保持空,
# 避免把特定 gamemode 的私有噪声写死进通用工具。
_NOISE_PATTERNS: list[re.Pattern] = []

# Lua 错误签名(通用):触发即判 hot-reload 释放失败。
_LUA_ERROR_RE = re.compile(r"Lua Error|ERROR:\s*sv_|lua/errors|attempt to index")


@dataclass
class DeployCtx(Ctx):
    """deploy stage 序列共享上下文。"""
    target: str = "test"
    apply: bool = False
    trigger_changenow: bool = False
    summary: str | None = None
    non_interactive: bool = False
    # 跨 stage 共享状态
    session_id: str | None = None                 # mcp_ssh 会话(preflight 建,teardown 拆)
    session_mgr: SessionManager | None = None
    console_offset: int = 0                       # baseline console.log offset(preflight 记)
    changes: list[str] = field(default_factory=list)  # git status --short 输出路径
    case_map: dict[str, str] = field(default_factory=dict)  # 远程 addons/ mount 探针
    classification: dict[str, Any] = field(default_factory=dict)  # classify_changes 结果
    backup_dir: str | None = None
    files_written: int = 0
    staged_files: int = 0
    pack_relevant: bool = False
    pending_set: bool = False
    changenow_injected: bool = False
    pending_cleared: bool = False
    console_excerpt: str | None = None
    cli_override: list[str] = field(default_factory=list)
    # MapChangeTrigger 实例(由 make_trigger(policy) 在 deploy preflight 建);
    # None 时 fallback 到旧 hardcoded shim 行为(已被删除,所以 None 视为 manual)。
    trigger: Any = None
    # trigger.wait_release 在 ShimTrigger 下需要 screen_name(与 preflight 一致)
    screen_name: str = "gmod"


# ---------------------------------------------------------------------------
# 路径分类器(design.md §3.4)
# ---------------------------------------------------------------------------

# 二进制扩展名(SKILL.md restart-track):重启才能加载
_BINARY_EXTS = {".so", ".dll", ".gm9"}

# addon.json 变更(SKILL.md:45):新模块依赖,归 restart_track
_ADDON_JSON_RE = re.compile(r"(^|/)addons/[^/]+/addon\.json$")


def _is_deletion(change: str) -> bool:
    """change = ``git status --short`` 行(如 ``D path`` 或 `` D path``)。

    实际 dispatch_brief 验收签名是裸路径(``addons/<your_addon>/lua/sv_x.lua``),
    本函数容忍两种:带 git status 前缀 / 裸路径(裸路径恒非 deletion)。
    """
    s = change.lstrip()
    if s and s[0] in ("D",) and (len(s) == 1 or s[1] in (" ", "\t")):
        return True
    # `` R `` / `` M `` 等不算
    return False


def _strip_git_prefix(change: str) -> str:
    """剥 ``git status --short`` 前缀(``M `` / ``?? `` / `` D `` 等)+ 引号。

    容忍两种格式:
      - 标准 ``XY path``(XY = 2 char status + 1 space,git status --short 真实输出)
      - 非标准 ``X path``(单 char status + 1 space,agent 可能误传)
    例:``M addons/foo.lua`` → ``addons/foo.lua``;``"addons/with space.lua"`` → ``addons/with space.lua``。
    裸路径(``addons/foo.lua``)原样返回。
    """
    s = change.strip()
    # 标准 ``XY path``(status 2 char + space):前 2 字符是 status 集合,第 3 字符是 space/tab
    if len(s) >= 3 and s[0] in "MADRC?U!" and s[1] in " MADRC?U!" and s[2] in " \t":
        s = s[3:].lstrip()
    # 非标准 ``X path``(单 char status + space)
    elif len(s) >= 2 and s[0] in "MADRC?U!" and s[1] in " \t":
        s = s[2:].lstrip()
    # 去引号
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        s = s[1:-1]
    return s


def _extract_addon_dir(path: str) -> str | None:
    """从仓库相对路径提取 ``addons/<name>`` 段(case-insensitive 返回 lower)。

    ``addons/<your_addon>/lua/sv_x.lua`` → ``<your_addon>``
    ``gamemodes/<your_gamemode>/gamemode/init.lua`` → None(非 addon)
    """
    norm = path.replace("\\", "/")
    m = re.match(r"^addons/([^/]+)(?:/|$)", norm, re.IGNORECASE)
    if m:
        return m.group(1)
    return None


def _is_gamemode_lua(path: str) -> bool:
    """gamemode 目录下的 .lua(<gamemode>/gamemode/...)— hot-reload 可热更。"""
    norm = path.replace("\\", "/").lower()
    return norm.startswith("gamemodes/") and "/gamemode/" in norm and norm.endswith(".lua")


def _is_mounted_addon_file(path: str, case_map: dict[str, str]) -> bool:
    """已 mount 的 addon 目录内的 .lua 文件(case-insensitive 匹配 case_map)。

    ``case_map`` 来自 ``_get_remote_case_map``(``remote.py:1592``),形如
    ``{"<your_addon>": "<your_addon>", ...}``(key 已 lower)。
    新 addon 目录(路径 ``addons/<name>/`` 段不在 case_map keys)→ False(归 restart_track)。
    """
    addon = _extract_addon_dir(path)
    if addon is None:
        return False
    return addon.lower() in case_map


def _is_new_addon_dir(path: str, case_map: dict[str, str]) -> bool:
    """路径的 ``addons/<name>/`` 段不在 case_map keys(新 addon,未 mount)。

    新 addon 归 restart_track(不能 hot-reload:目标目录在远端不存在,
    stage.py shadow 无对应 mount 点)。
    """
    addon = _extract_addon_dir(path)
    if addon is None:
        return False
    return addon.lower() not in case_map


def _is_binary(path: str) -> bool:
    """二进制文件(.so/.dll/.gm9)— 重启才能加载。"""
    return Path(path).suffix.lower() in _BINARY_EXTS


def classify_changes(changes: list[str], case_map: dict[str, str] | None = None) -> dict[str, Any]:
    """路径分类器(design.md §3.4)。

    Args:
        changes: 仓库相对路径列表(可带 ``git status --short`` 前缀,如 ``M addons/...``);
                 也容忍裸路径(验收命令传裸路径)。
        case_map: ``_get_remote_case_map`` 的输出(live addons/ 目录名 case-insensitive 集合)。
                  ``None`` 或缺省视为空字典(所有 addon 视为新 → restart_track)。

    Returns:
        ``{"restart_track": [...], "hotreload_track": [...], "mixed": bool}``

    规则:
        - 新 addon 目录 / addon.json 变更 / 二进制 / 删除文件 → restart_track
        - gamemode lua / 已 mount addon 现有 .lua → hotreload_track
        - 三类矛盾 case(新 addon 内 autorun / addon.json / sandbox)归 restart_track
          (prd 自答清单「路径分类边界 case」行)
        - 既匹配 restart 又匹配 hotreload → restart_track 优先(新 addon 内 autorun 等)
    """
    cm = case_map or {}
    restart: list[str] = []
    hotreload: list[str] = []
    for raw in changes:
        path = _strip_git_prefix(raw)
        if not path:
            continue
        # 边界 case 优先判定(prd 自答清单「路径分类边界 case」行):
        #   ① 新 addon 目录内任何文件(含 autorun)→ restart_track(新 addon 未 mount,hotreload 无效)
        #   ② addon.json 变更(无论新旧 addon)→ restart_track(新模块依赖)
        if _is_new_addon_dir(path, cm) or _ADDON_JSON_RE.match(path):
            restart.append(path)
            continue
        if _is_binary(path) or _is_deletion(raw):
            restart.append(path)
            continue
        if _is_gamemode_lua(path) or _is_mounted_addon_file(path, cm):
            hotreload.append(path)
            continue
        # 未匹配规则(如 sandbox 子模式 / 顶层 .md 等):保守归 restart_track
        # (sandbox 子模式换图不介入 changeNow,首版只 test 可忽略;但保守归 restart 不丢变更)
        restart.append(path)
    return {
        "restart_track": restart,
        "hotreload_track": hotreload,
        "mixed": bool(restart) and bool(hotreload),
    }


# ---------------------------------------------------------------------------
# Deploy stage 实现(design.md §3.2)
# ---------------------------------------------------------------------------

def _stage_preflight(pipeline: Pipeline, ctx: DeployCtx) -> StageResult:
    """preflight:mcp_ssh 连接 + rsync + screen + console baseline + git status。

    design.md §3.2:SessionManager.connect(testserver) + screen_list 确认 ``gmod``
    + console_read 记 baseline offset + git status --short 写进 report.data.changes。
    """
    warnings: list[str] = []
    data: dict[str, Any] = {}

    # 1. mcp_ssh 连接(子系统 B 持久会话)
    assert ctx.session_mgr is not None, "SessionManager must be initialized before preflight"
    policy = load_policy()
    target_cfg = policy["RemoteTargets"][ctx.target]
    ssh_alias = target_cfg.get("SshAlias", ctx.target)
    sid = ctx.session_mgr.connect(ssh_alias)
    ctx.session_id = sid
    data["session_id"] = sid
    data["ssh_alias"] = ssh_alias

    # 2. 旧 check 契约中仍未被后续阶段覆盖的关键只读检查:rsync 可用性。
    rsync_probe = ctx.session_mgr.exec(sid, "command -v rsync 2>/dev/null || true")
    rsync_path = rsync_probe.get("stdout", "").strip()
    data["rsync_path"] = rsync_path or None
    if not rsync_path:
        warnings.append("remote rsync not found")

    # 3. screen 在场
    screens = screen_list(ctx.session_mgr, sid)
    screen_names = [s["name"] for s in screens]
    data["screens"] = screen_names
    if _SCREEN_TEST not in screen_names:
        warnings.append(f"screen '{_SCREEN_TEST}' not found in {screen_names}")
        # 不直接 fail:agent 可能想 stage 而不依赖 srcds;但 trigger_changenow 会 fail

    # 4. console baseline offset
    cr = console_read(ctx.session_mgr, sid, offset=0)
    ctx.console_offset = cr.get("new_offset", 0)
    data["console_offset"] = ctx.console_offset

    # 5. 变更列表:CLI 三参覆盖优先,否则 git status --short
    if ctx.cli_override:
        ctx.changes = list(ctx.cli_override)
        data["changes"] = ctx.changes
        data["changes_source"] = "cli_override"
    else:
        try:
            out = subprocess.run(
                ["git", "-C", str(PROJECT_ROOT), "status", "--short"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False,
            )
            git_lines = [ln for ln in out.stdout.splitlines() if ln.strip()]
            ctx.changes = git_lines
            data["changes"] = git_lines
            data["changes_source"] = "git_status"
        except Exception as e:  # noqa: BLE001
            warnings.append(f"git status failed: {e}")
            ctx.changes = []
            data["changes"] = []
            data["changes_source"] = "git_status"

    return StageResult(
        ok=bool(ctx.session_id),  # session 是 hard req;screen 缺只 warn
        name="preflight",
        duration_s=0.0,
        warnings=warnings,
        data=data,
    )


def _stage_classify(pipeline: Pipeline, ctx: DeployCtx) -> StageResult:
    """classify:从 RemoteEngine 拿 case_map(探针 = _get_remote_case_map),
    再分类 ctx.changes → restart_track / hotreload_track / mixed。

    dispatch_brief 红线:严禁 ``_remote_is_pure_plugin`` / ``_remote_gluapack_pack_state``。
    """
    # 用一个最小 RemoteEngine 实例拿 case_map(include_paths=[] 不影响 case_map 探针,
    # 它只 ls 远程 addons/)。复用 policy/project_root 已在 main() 备好。
    policy = pipeline.ctx_extra.get("policy") if hasattr(pipeline, "ctx_extra") else None
    if policy is None:
        # 兜底:直接 load_policy
        policy = load_policy()
    engine = RemoteEngine(
        policy,
        str(PROJECT_ROOT),
        target=ctx.target,
        include_paths=[],
    )
    case_map = engine._get_remote_case_map()  # 探针(remote.py:1592,ls 远程 addons/)
    ctx.case_map = case_map

    cls = classify_changes(ctx.changes, case_map)
    ctx.classification = cls
    return StageResult(
        ok=True,
        name="classify",
        duration_s=0.0,
        warnings=[],
        data={
            "restart_track": cls["restart_track"],
            "hotreload_track": cls["hotreload_track"],
            "mixed": cls["mixed"],
            "case_map_keys": list(case_map.keys()),
        },
    )


def _stage_backup(pipeline: Pipeline, ctx: DeployCtx) -> StageResult:
    """backup:``RemoteEngine.backup()``(--apply 时才注册此 stage)。

    design.md §3.2:always_teardown=False,失败让 pipeline 短路。
    """
    policy = load_policy()
    engine = RemoteEngine(
        policy, str(PROJECT_ROOT),
        target=ctx.target,
        include_paths=ctx.classification.get("restart_track", []),
        summary=ctx.summary,
        non_interactive=ctx.non_interactive,
    )
    backup_dir = engine.backup()
    ctx.backup_dir = str(backup_dir) if backup_dir else None
    return StageResult(
        ok=True,
        name="backup",
        duration_s=0.0,
        warnings=[] if backup_dir else ["backup() returned no dir"],
        data={"backup_dir": ctx.backup_dir},
    )


def _stage_server_sync(pipeline: Pipeline, ctx: DeployCtx) -> StageResult:
    """server_sync:对 restart_track 文件构造 RemoteEngine + deploy。

    dispatch_brief 红线:``include_paths`` 是构造器参数(remote.py:258),
    **非** deploy() 参数;deploy() 签名 = ``(apply=False, force=False, on_progress=None)``(remote.py:781)。
    """
    restart_paths = ctx.classification.get("restart_track", [])
    if not restart_paths:
        return StageResult(
            ok=True, name="server_sync", duration_s=0.0,
            warnings=[], data={"files_written": 0, "skipped": "no restart_track files"},
        )

    policy = load_policy()
    # include_paths 在构造器传入(remote.py:258);**严禁** deploy(include_paths=...)
    engine = RemoteEngine(
        policy, str(PROJECT_ROOT),
        target=ctx.target,
        include_paths=restart_paths,
        summary=ctx.summary,
        non_interactive=ctx.non_interactive,
    )
    # deploy() 签名 (apply, force, on_progress)(remote.py:781)
    engine.deploy(apply=ctx.apply, force=False)
    # RemoteEngine 内部打印 files_written,我们 best-effort 抓不到精确数,
    # 标记「已执行」即可(report 字段语义 = 文件已尝试写)
    ctx.files_written = len(restart_paths)
    return StageResult(
        ok=True,
        name="server_sync",
        duration_s=0.0,
        warnings=[],
        data={"files_written": ctx.files_written, "paths": restart_paths},
    )


def _stage_hotreload_stage(pipeline: Pipeline, ctx: DeployCtx) -> StageResult:
    """hotreload_stage:对 hotreload_track 文件 subprocess 调 stage.py。

    design.md §3.2:subprocess 调 ``stage.py --target test --path <each>``,
    读 manifest.json 拿 staged_files / pack_relevant / pending_set。
    """
    hotreload_paths = ctx.classification.get("hotreload_track", [])
    if not hotreload_paths:
        return StageResult(
            ok=True, name="hotreload_stage", duration_s=0.0,
            warnings=[], data={
                "staged_files": 0, "pack_relevant": False,
                "pending_set": False, "skipped": "no hotreload_track files",
            },
        )

    stage_py = _TOOLS_DIR / "hotreload" / "stage.py"
    cmd = [
        sys.executable, str(stage_py),
        "--target", ctx.target,
    ]
    for p in hotreload_paths:
        cmd += ["--path", p]
    if ctx.non_interactive:
        cmd.append("--non-interactive")
    if ctx.summary:
        cmd += ["--summary", ctx.summary]

    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    data: dict[str, Any] = {
        "returncode": proc.returncode,
        "stdout_tail": proc.stdout[-400:] if proc.stdout else "",
        "stderr_tail": proc.stderr[-400:] if proc.stderr else "",
    }
    if proc.returncode != 0:
        return StageResult(
            ok=False, name="hotreload_stage", duration_s=0.0,
            warnings=[f"stage.py exit {proc.returncode}: {proc.stderr[-200:]}"],
            data=data,
        )

    # best-effort 读 manifest.json 拿 staged_files / pack_relevant
    # (manifest 路径在 stage.py 内,我们通过 stdout 抓行;非关键)
    staged = 0
    pack_relevant = False
    pending_set = False
    if proc.stdout:
        if m := re.search(r"staged_files[^\d]*(\d+)", proc.stdout):
            staged = int(m.group(1))
        if "pack_relevant" in proc.stdout and "True" in proc.stdout:
            pack_relevant = True
        if "pending" in proc.stdout.lower():
            pending_set = True
    ctx.staged_files = staged
    ctx.pack_relevant = pack_relevant
    ctx.pending_set = pending_set
    data.update({"staged_files": staged, "pack_relevant": pack_relevant, "pending_set": pending_set})
    return StageResult(
        ok=True, name="hotreload_stage", duration_s=0.0,
        warnings=[], data=data,
    )


def _build_trigger_ctx(ctx: DeployCtx) -> "TriggerCtx":
    """Build a TriggerCtx from the orchestrator's DeployCtx."""
    return TriggerCtx(
        session_mgr=ctx.session_mgr,
        session_id=ctx.session_id,
        screen_name=ctx.screen_name,
        console_offset=ctx.console_offset,
        project_root=str(PROJECT_ROOT),
        target=ctx.target,
    )


def _resolve_trigger(ctx: DeployCtx):
    """Resolve the MapChangeTrigger for this deploy (lazy build, cached on ctx).

    Defaults to ``shim`` strategy for backwards-compatible test behaviour
    (the historical hardcoded shim path). AI installs that
    ship stage.py + apply_daemon.py should set ``Hotreload.trigger: daemon``
    in policy.yaml to use the daemon strategy instead.
    """
    if ctx.trigger is not None:
        return ctx.trigger
    try:
        policy = load_policy()
    except Exception:  # noqa: BLE001 — no policy → manual (safe default)
        policy = {}
    ctx.trigger = make_trigger(policy)
    return ctx.trigger


def _stage_trigger_changenow(pipeline: Pipeline, ctx: DeployCtx) -> StageResult:
    """trigger_changenow(test & --trigger-changenow & --apply)。

    dispatch_brief 红线:prod 硬编码拒绝(不注册此 stage);仅 test。
    实现走通用 MapChangeTrigger(policy.Hotreload.trigger 选择),不再硬编码
    具体 gamemode 的 shim 命令。
    """
    assert ctx.target == "test", "trigger_changenow only registered for test"
    assert ctx.session_mgr is not None and ctx.session_id is not None, "session required"
    trigger = _resolve_trigger(ctx)
    tctx = _build_trigger_ctx(ctx)
    trigger.trigger(tctx)
    ctx.changenow_injected = True
    # 把 trigger 改后的 ctx 状态(console_offset/current_map)回写 DeployCtx
    ctx.console_offset = tctx.console_offset
    return StageResult(
        ok=True, name="trigger_changenow", duration_s=0.0,
        warnings=[], data={"injected": True, "trigger": getattr(trigger, "name", "?")},
    )


def _stage_console_verify(pipeline: Pipeline, ctx: DeployCtx) -> StageResult:
    """console_verify(test & trigger_changenow & apply):等 hot-reload 释放信号。

    委托给通用 MapChangeTrigger.wait_release(policy.Hotreload.trigger 选择)。
    ShimTrigger 仍读 console.log 找 ok/fail marker;DaemonTrigger 轮询
    done.txt/HOLD_TIMEOUT;Rcon/Manual 各自有自己的判定。
    """
    assert ctx.session_mgr is not None and ctx.session_id is not None, "session required"
    trigger = _resolve_trigger(ctx)
    tctx = _build_trigger_ctx(ctx)
    released = bool(trigger.wait_release(tctx, _CONSOLE_VERIFY_TIMEOUT_S))
    # 回写 trigger 侧推进过的 console_offset(ShimTrigger 会更新)
    ctx.console_offset = tctx.console_offset

    warnings: list[str] = []
    if not released:
        warnings.append(
            f"hot-reload not released within {_CONSOLE_VERIFY_TIMEOUT_S}s "
            f"(trigger={getattr(trigger, 'name', '?')})"
        )
    return StageResult(
        ok=released, name="console_verify", duration_s=0.0,
        warnings=warnings,
        data={
            "trigger": getattr(trigger, "name", "?"),
            "released": released,
            "console_excerpt": ctx.console_excerpt or "",
        },
    )


def _stage_teardown_cleanup(pipeline: Pipeline, ctx: DeployCtx, sr: StageResult) -> None:
    """teardown_cleanup(always_teardown=True):失败时删 pending.txt + disconnect。

    design.md §3.2 / prd Q9:teardown 清 pending.txt(防下次自然换图踩半成品);
    不清 shadow(stage.py 下次覆盖,残留无害)。
    """
    # 1. 若任一 stage 失败:删 pending.txt(Q9)
    failed = [r.name for r in pipeline.results if not r.ok]
    if failed and ctx.session_id and ctx.session_mgr:
        try:
            # pending.txt 路径在 remote staging 下(stage.py 写);通过 SSH 删
            # 保守:只在 hotreload_stage 跑过(pending 可能被置)才删
            if ctx.pending_set or any(r.name == "hotreload_stage" for r in pipeline.results):
                # pending 标志路径在 stage.py 的 HotreloadShadow 下;具体路径依赖 policy。
                # 用 RemoteEngine 拿 staging 路径(best-effort,失败只 warn)
                try:
                    policy = load_policy()
                    eng = RemoteEngine(
                        policy, str(PROJECT_ROOT),
                        target=ctx.target, include_paths=[],
                    )
                    # pending 标志目录与 stage.py / apply_daemon.py 对齐(通用 data/hotreload,
                    # 由 ST4 参数化;Hotreload.shim.flag_subdir 覆盖 daemon/shim 共用)。
                    try:
                        flag_subdir = str(
                            (policy.get("Hotreload") or {}).get("shim", {}).get(
                                "flag_subdir", "data/hotreload"
                            )
                        ).strip("/")
                    except Exception:  # noqa: BLE001
                        flag_subdir = "data/hotreload"
                    flag_remote = f"{eng.remote_stage}/{flag_subdir}/pending.txt"
                    ctx.session_mgr.exec(
                        ctx.session_id,
                        f"rm -f '{flag_remote}' && echo cleared || echo noclear",
                        timeout=15,
                    )
                    ctx.pending_cleared = True
                except Exception as te:  # noqa: BLE001
                    pipeline.report.warn(f"teardown: clear pending failed: {te}")
        except Exception as te:  # noqa: BLE001
            pipeline.report.warn(f"teardown: pending cleanup exception: {te}")

    # 2. disconnect mcp_ssh 会话(无论成败)
    if ctx.session_id and ctx.session_mgr:
        try:
            ctx.session_mgr.disconnect(ctx.session_id)
            ctx.session_id = None
        except Exception as te:  # noqa: BLE001
            pipeline.report.warn(f"teardown: disconnect failed: {te}")


# ---------------------------------------------------------------------------
# apply 安全门(design.md §3.3 / prd「apply 安全门澄清」段)
# ---------------------------------------------------------------------------

def _confirm_apply(target: str, non_interactive: bool) -> bool:
    """``--apply`` 触发时强制确认门。

    design.md §3.3:交互式 ``input(f"将向 {target} 写 live + 触发换图,确认? [y/N] ")``;
    非交互(``--non-interactive`` / ``--yes``)跳过(供 GUI/CI/明确授权)。
    """
    if non_interactive:
        return True
    try:
        ans = input(f"将向 {target} 写 live + 触发换图,确认? [y/N] ").strip().lower()
    except EOFError:
        return False
    return ans in ("y", "yes")


def _guard_prod_dryrun_only(target: str, apply: bool, *, write_only_op: bool = False) -> int | None:
    """prod 守卫:仅允许 dry-run;``--apply`` 或恒写操作一律硬挡。

    背景:原首版硬编码 prod 全拒绝(``SystemExit``)。现放宽为 prod **dry-run only**——
    deploy/restore/pull/sync 在无 ``--apply`` 时对 prod 放行(只读预览),
    任何写 live(``--apply``)或恒写操作(backup)仍硬挡。

    Args:
        target: ``test`` / ``prod``。
        apply: 是否带 ``--apply``(写 live)。
        write_only_op: 操作本身恒写、无 dry-run 概念(目前仅 backup)。
    Returns:
        ``None`` = 放行;``int`` = 拦截退出码(调用方直接 return)。
    """
    if target != "prod":
        return None  # test 不受限
    if write_only_op:
        print("ERROR: prod 暂不支持 backup(恒写操作,无 dry-run 概念);"
              "请用 server-sync.py remote --target prod --backup", file=sys.stderr)
        return 2
    if apply:
        print("ERROR: prod 仅支持 dry-run(无 --apply);"
              "正式 apply 请用 server-sync.py remote --target prod --apply", file=sys.stderr)
        return 2
    return None  # prod + dry-run → 放行


# ---------------------------------------------------------------------------
# deploy 子命令入口
# ---------------------------------------------------------------------------

def cmd_deploy(args: argparse.Namespace) -> int:
    """deploy 子命令:7-stage 序列(design.md §3.2)。"""
    # prod 守卫:仅允许 dry-run(deploy --target prod 不带 --apply);
    # apply 写 live 仍硬挡(changeNow 触发逻辑下方 self-guard:test-only)
    rc = _guard_prod_dryrun_only(args.target, bool(args.apply))
    if rc is not None:
        return rc

    # apply 安全门
    apply = bool(args.apply)
    if apply and not _confirm_apply(args.target, args.non_interactive or args.yes):
        print("aborted: apply not confirmed", file=sys.stderr)
        return 1

    # changeNow 触发条件(test & --trigger-changenow 默认 test 开,prod 永不开)
    # ``--trigger-changenow`` 默认 None → test 时默认开;prod 永远 False(但 prod 已被上面挡)
    if args.trigger_changenow is None:
        trigger = (args.target == "test") and apply
    else:
        trigger = args.trigger_changenow and apply  # apply=False 时无意义

    # Report 设置
    mode = "live" if apply else "dry-run"
    markdown_path = None
    if args.report_dir:
        ts = time.strftime("%Y%m%d-%H%M%S")
        rd = Path(args.report_dir)
        markdown_path = rd / f"{ts}_{mode}_{args.target}" / "report.md"
    report = Report(
        op="deploy", server=args.target, mode=mode,
        json_mode=bool(args.json), markdown_path=markdown_path,
    )

    # 收集 CLI 显式路径(--file/--sync-md/--path);全空 → cli_override=[] → preflight 走 git status
    # --file 不存在/传目录 → ValueError → 友好退出(对齐 remote_cmd.py:79-86),不抛 traceback
    try:
        cli_paths = collect_include_paths(
            path_args=args.path,
            file_args=getattr(args, "file", None),
            sync_md_args=getattr(args, "sync_md", None),
            project_root=PROJECT_ROOT,
        )
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1

    # 上下文(cli_override 供 preflight 覆盖 git status;勿在此写 ctx.changes)
    ctx = DeployCtx(
        target=args.target, apply=apply, trigger_changenow=trigger,
        summary=args.summary, non_interactive=args.non_interactive,
        session_mgr=SessionManager(),
        cli_override=cli_paths,
    )

    # 构建 stage 序列(design.md §3.2)
    stages: list[Stage] = [
        Stage(name="preflight", run=_stage_preflight),
        Stage(name="classify", run=_stage_classify),
    ]
    if apply:
        stages.append(Stage(name="backup", run=_stage_backup))
        stages.append(Stage(name="server_sync", run=_stage_server_sync))
        stages.append(Stage(name="hotreload_stage", run=_stage_hotreload_stage))
        if trigger and args.target == "test":
            stages.append(Stage(name="trigger_changenow", run=_stage_trigger_changenow))
            stages.append(Stage(name="console_verify", run=_stage_console_verify))
    # teardown 永远注册(always_teardown=True,即使 dry-run 也 disconnect session)
    stages.append(Stage(
        name="teardown_cleanup", run=lambda p, c: StageResult(
            ok=True, name="teardown_cleanup", duration_s=0.0,
            data={"pending_cleared": False},
        ),
        teardown=_stage_teardown_cleanup, always_teardown=True,
    ))

    pipeline = Pipeline(stages=stages, ctx=ctx, report=report)
    ok = pipeline.execute()
    summary = report.finalize(ok, console_excerpt=ctx.console_excerpt)

    # 非 json 模式:打印最终汇总摘要(json 模式由 emit_event 已经流式输出 ok/fail)
    if not args.json:
        verdict = "OK" if ok else "FAIL"
        print()
        print(f"== deploy {args.target} [{verdict}] (mode={mode}) ==")
        cls = ctx.classification
        if cls:
            print(f"  restart_track ({len(cls['restart_track'])}): "
                  f"{', '.join(cls['restart_track'][:5]) or '(none)'}")
            print(f"  hotreload_track ({len(cls['hotreload_track'])}): "
                  f"{', '.join(cls['hotreload_track'][:5]) or '(none)'}")
            print(f"  mixed: {cls['mixed']}")
        if ctx.console_excerpt:
            print("  console_excerpt (tail):")
            for ln in ctx.console_excerpt.splitlines()[-5:]:
                print(f"    {ln}")
        if markdown_path:
            print(f"  report: {markdown_path}")

    return 0 if ok else 1


# ---------------------------------------------------------------------------
# 共享 preflight(批次 3:backup/restore/pull/sync 复用)
# ---------------------------------------------------------------------------
# design.md §3.2 + dispatch_brief「共用 preflight stage」:
#   read-only 子命令(pull/sync)不需 console baseline offset(无 console_verify);
#   backup/restore 也不做 console 验证(只做 session+screen 在场 + git status)。
# deploy 已有自己的 _stage_preflight(带 console baseline);此处独立实现简化版,
# 不重构 deploy stage(避免触碰批次 2 已完成代码)。

# test screen 名固定(同 _SCREEN_TEST,这里重复定义以免循环引用)
_SCREEN_NAME = "gmod"


@dataclass
class SimpleCtx(Ctx):
    """backup/restore/pull/sync 4 子命令共享上下文。

    比 DeployCtx 精简:无 classification / staged_files 等字段。
    """
    target: str = "test"
    apply: bool = False
    summary: str | None = None
    non_interactive: bool = False
    from_dir: str | None = None           # restore 专用
    # 跨 stage 共享状态
    session_id: str | None = None
    session_mgr: SessionManager | None = None
    changes: list[str] = field(default_factory=list)
    # 各 stage 自由填装结果数据(backup_dir / pull_summary / sync_result / restore_apply)
    result_data: dict[str, Any] = field(default_factory=dict)


def _stage_preflight_simple(pipeline: Pipeline, ctx: "SimpleCtx") -> StageResult:
    """4 子命令共享的简化 preflight。

    与 deploy 的 _stage_preflight 区别:不记 console baseline offset(无 console_verify)。
    仍做:SessionManager.connect + rsync 检查 + screen 在场确认 + git status --short。
    """
    warnings: list[str] = []
    data: dict[str, Any] = {}

    assert ctx.session_mgr is not None, "SessionManager must be initialized before preflight"
    policy = load_policy()
    target_cfg = policy["RemoteTargets"][ctx.target]
    ssh_alias = target_cfg.get("SshAlias", ctx.target)
    sid = ctx.session_mgr.connect(ssh_alias)
    ctx.session_id = sid
    data["session_id"] = sid
    data["ssh_alias"] = ssh_alias

    rsync_probe = ctx.session_mgr.exec(sid, "command -v rsync 2>/dev/null || true")
    rsync_path = rsync_probe.get("stdout", "").strip()
    data["rsync_path"] = rsync_path or None
    if not rsync_path:
        warnings.append("remote rsync not found")

    screens = screen_list(ctx.session_mgr, sid)
    screen_names = [s["name"] for s in screens]
    data["screens"] = screen_names
    if _SCREEN_NAME not in screen_names:
        warnings.append(f"screen '{_SCREEN_NAME}' not found in {screen_names}")

    try:
        out = subprocess.run(
            ["git", "-C", str(PROJECT_ROOT), "status", "--short"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False,
        )
        git_lines = [ln for ln in out.stdout.splitlines() if ln.strip()]
        ctx.changes = git_lines
        data["changes"] = git_lines
    except Exception as e:  # noqa: BLE001
        warnings.append(f"git status failed: {e}")
        ctx.changes = []
        data["changes"] = []

    return StageResult(
        ok=bool(ctx.session_id),
        name="preflight",
        duration_s=0.0,
        warnings=warnings,
        data=data,
    )


def _stage_teardown_simple(pipeline: Pipeline, ctx: "SimpleCtx", sr: StageResult) -> None:
    """4 子命令共享 teardown:disconnect mcp_ssh 会话(无论成败,幂等)。"""
    if ctx.session_id and ctx.session_mgr:
        try:
            ctx.session_mgr.disconnect(ctx.session_id)
            ctx.session_id = None
        except Exception as te:  # noqa: BLE001
            pipeline.report.warn(f"teardown: disconnect failed: {te}")


# ---------------------------------------------------------------------------
# backup 子命令 stages
# ---------------------------------------------------------------------------

def _stage_backup_run(pipeline: Pipeline, ctx: "SimpleCtx") -> StageResult:
    """backup:``RemoteEngine.backup()``(remote.py:692,签名 backup(on_progress=None) -> str)。

    backup 本身写本地 backup 目录(不碰 remote live),无需 --apply 安全门。
    """
    policy = load_policy()
    # backup 不需 include_paths(全量备份);传 [] 让 RemoteEngine 走默认全量
    engine = RemoteEngine(
        policy, str(PROJECT_ROOT),
        target=ctx.target,
        include_paths=[],
        summary=ctx.summary,
        non_interactive=ctx.non_interactive,
    )
    backup_dir = engine.backup()  # on_progress 默认 None(RemoteEngine 文本输出不变)
    backup_dir_s = str(backup_dir) if backup_dir else None
    ctx.result_data["backup_dir"] = backup_dir_s
    return StageResult(
        ok=True,
        name="backup",
        duration_s=0.0,
        warnings=[] if backup_dir else ["backup() returned empty dir"],
        data={"backup_dir": backup_dir_s},
    )


def cmd_backup(args: argparse.Namespace) -> int:
    """backup 子命令:preflight → backup(design.md §3.1)。"""
    # backup 恒写(无 dry-run 概念),prod 全挡
    rc = _guard_prod_dryrun_only(args.target, apply=True, write_only_op=True)
    if rc is not None:
        return rc

    mode = "live"  # backup 本身就是写操作(写 backup 目录),无 dry-run 概念
    markdown_path = None
    if args.report_dir:
        ts = time.strftime("%Y%m%d-%H%M%S")
        rd = Path(args.report_dir)
        markdown_path = rd / f"{ts}_{mode}_{args.target}" / "report.md"
    report = Report(
        op="backup", server=args.target, mode=mode,
        json_mode=bool(args.json), markdown_path=markdown_path,
    )
    ctx = SimpleCtx(
        target=args.target, summary=args.summary,
        non_interactive=args.non_interactive,
        session_mgr=SessionManager(),
    )
    stages: list[Stage] = [
        Stage(name="preflight", run=_stage_preflight_simple),
        Stage(name="backup", run=_stage_backup_run),
        Stage(
            name="teardown_cleanup",
            run=lambda p, c: StageResult(
                ok=True, name="teardown_cleanup", duration_s=0.0, data={},
            ),
            teardown=_stage_teardown_simple, always_teardown=True,
        ),
    ]
    pipeline = Pipeline(stages=stages, ctx=ctx, report=report)
    ok = pipeline.execute()
    report.finalize(ok)
    if not args.json:
        verdict = "OK" if ok else "FAIL"
        print()
        print(f"== backup {args.target} [{verdict}] ==")
        if ctx.result_data.get("backup_dir"):
            print(f"  backup_dir: {ctx.result_data['backup_dir']}")
        if markdown_path:
            print(f"  report: {markdown_path}")
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# restore 子命令 stages
# ---------------------------------------------------------------------------

def _stage_restore_run(pipeline: Pipeline, ctx: "SimpleCtx") -> StageResult:
    """restore:``RemoteEngine.restore(dir, apply=...)``
    (remote.py:710,签名 restore(backup_dir, apply=False, on_progress=None) -> None)。

    apply=False → dry-run(只预览);apply=True → 写 live(已有 _confirm_apply 安全门)。
    """
    assert ctx.from_dir, "restore requires --from <dir>"
    policy = load_policy()
    engine = RemoteEngine(
        policy, str(PROJECT_ROOT),
        target=ctx.target,
        include_paths=[],  # restore 不依赖 include_paths
        summary=ctx.summary,
        non_interactive=ctx.non_interactive,
    )
    # restore() 内部已有 dry-run/apply 文本输出 + (prod+apply) _prod_confirm
    engine.restore(ctx.from_dir, apply=ctx.apply)
    ctx.result_data["restore_apply"] = ctx.apply
    ctx.result_data["restore_from"] = ctx.from_dir
    return StageResult(
        ok=True,
        name="restore",
        duration_s=0.0,
        warnings=[],
        data={"apply": ctx.apply, "from_dir": ctx.from_dir},
    )


def cmd_restore(args: argparse.Namespace) -> int:
    """restore 子命令:preflight → restore(design.md §3.1)。"""
    rc = _guard_prod_dryrun_only(args.target, bool(args.apply))
    if rc is not None:
        return rc
    if not args.from_dir:
        print("ERROR: restore requires --from <backup_dir>", file=sys.stderr)
        return 2

    apply = bool(args.apply)
    if apply and not _confirm_apply(args.target, args.non_interactive or args.yes):
        print("aborted: apply not confirmed", file=sys.stderr)
        return 1

    mode = "live" if apply else "dry-run"
    markdown_path = None
    if args.report_dir:
        ts = time.strftime("%Y%m%d-%H%M%S")
        rd = Path(args.report_dir)
        markdown_path = rd / f"{ts}_{mode}_{args.target}" / "report.md"
    report = Report(
        op="restore", server=args.target, mode=mode,
        json_mode=bool(args.json), markdown_path=markdown_path,
    )
    ctx = SimpleCtx(
        target=args.target, apply=apply,
        summary=args.summary,
        non_interactive=args.non_interactive or args.yes,
        from_dir=args.from_dir,
        session_mgr=SessionManager(),
    )
    stages: list[Stage] = [
        Stage(name="preflight", run=_stage_preflight_simple),
        Stage(name="restore", run=_stage_restore_run),
        Stage(
            name="teardown_cleanup",
            run=lambda p, c: StageResult(
                ok=True, name="teardown_cleanup", duration_s=0.0, data={},
            ),
            teardown=_stage_teardown_simple, always_teardown=True,
        ),
    ]
    pipeline = Pipeline(stages=stages, ctx=ctx, report=report)
    ok = pipeline.execute()
    report.finalize(ok)
    if not args.json:
        verdict = "OK" if ok else "FAIL"
        print()
        print(f"== restore {args.target} [{verdict}] (mode={mode}) ==")
        print(f"  from: {args.from_dir}")
        if markdown_path:
            print(f"  report: {markdown_path}")
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# pull 子命令 stages
# ---------------------------------------------------------------------------

def _stage_pull_run(pipeline: Pipeline, ctx: "SimpleCtx") -> StageResult:
    """pull:``RemoteEngine.pull()``
    (remote.py:1433,签名 pull(on_progress=None) -> None,read-only hotfix 检测)。

    read-only:无 --apply;pull 不写 live,只检测远端 hotfix 偏离。
    """
    policy = load_policy()
    engine = RemoteEngine(
        policy, str(PROJECT_ROOT),
        target=ctx.target,
        include_paths=[],  # pull 全量扫描
        summary=ctx.summary,
        non_interactive=ctx.non_interactive,
    )
    engine.pull()  # read-only,内部已有文本输出
    ctx.result_data["pull_done"] = True
    return StageResult(
        ok=True,
        name="pull",
        duration_s=0.0,
        warnings=[],
        data={"read_only": True},
    )


def cmd_pull(args: argparse.Namespace) -> int:
    """pull 子命令:preflight → pull(read-only,design.md §3.1)。"""
    # pull 恒只读,prod dry-run 放行(apply=False)
    rc = _guard_prod_dryrun_only(args.target, apply=False)
    if rc is not None:
        return rc

    mode = "dry-run"  # read-only,恒 dry-run
    markdown_path = None
    if args.report_dir:
        ts = time.strftime("%Y%m%d-%H%M%S")
        rd = Path(args.report_dir)
        markdown_path = rd / f"{ts}_{mode}_{args.target}" / "report.md"
    report = Report(
        op="pull", server=args.target, mode=mode,
        json_mode=bool(args.json), markdown_path=markdown_path,
    )
    ctx = SimpleCtx(
        target=args.target, summary=args.summary,
        non_interactive=args.non_interactive,
        session_mgr=SessionManager(),
    )
    stages: list[Stage] = [
        Stage(name="preflight", run=_stage_preflight_simple),
        Stage(name="pull", run=_stage_pull_run),
        Stage(
            name="teardown_cleanup",
            run=lambda p, c: StageResult(
                ok=True, name="teardown_cleanup", duration_s=0.0, data={},
            ),
            teardown=_stage_teardown_simple, always_teardown=True,
        ),
    ]
    pipeline = Pipeline(stages=stages, ctx=ctx, report=report)
    ok = pipeline.execute()
    report.finalize(ok)
    if not args.json:
        verdict = "OK" if ok else "FAIL"
        print()
        print(f"== pull {args.target} [{verdict}] (read-only) ==")
        if markdown_path:
            print(f"  report: {markdown_path}")
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# sync 子命令 stages(server→repo 反向,用 SyncEngine 而非 RemoteEngine)
# ---------------------------------------------------------------------------

def _stage_sync_run(pipeline: Pipeline, ctx: "SimpleCtx") -> StageResult:
    """sync:``SyncEngine(policy, paths).run(apply=..., report_path=...)``
    (sync.py:93,签名 run(apply=False, report_path=None, on_progress=None) -> dict)。

    apply=False → dry-run(预览);apply=True → 写 repo(已有 _confirm_apply 安全门)。
    """
    from policy import get_paths  # tools/server-sync/policy.py(get_paths 已在 sys.path)
    from sync import SyncEngine   # tools/server-sync/sync.py

    policy = load_policy()
    paths = get_paths(policy, project_root=str(PROJECT_ROOT))
    engine = SyncEngine(policy, paths)

    report_path = None
    if hasattr(ctx, "result_data") and ctx.result_data.get("report_path"):
        report_path = ctx.result_data["report_path"]

    result = engine.run(apply=ctx.apply, report_path=report_path)
    stats = result.get("stats", {}) if isinstance(result, dict) else {}
    ctx.result_data["sync_stats"] = stats
    ctx.result_data["sync_apply"] = ctx.apply
    return StageResult(
        ok=True,
        name="sync",
        duration_s=0.0,
        warnings=[],
        data={
            "apply": ctx.apply,
            "sync_total": stats.get("sync_total", 0),
            "needs_review": len(result.get("needs_review", [])) if isinstance(result, dict) else 0,
        },
    )


def cmd_sync(args: argparse.Namespace) -> int:
    """sync 子命令:preflight → sync(server→repo,design.md §3.1)。"""
    rc = _guard_prod_dryrun_only(args.target, bool(args.apply))
    if rc is not None:
        return rc

    apply = bool(args.apply)
    if apply and not _confirm_apply(args.target, args.non_interactive or args.yes):
        print("aborted: apply not confirmed", file=sys.stderr)
        return 1

    mode = "live" if apply else "dry-run"
    markdown_path = None
    if args.report_dir:
        ts = time.strftime("%Y%m%d-%H%M%S")
        rd = Path(args.report_dir)
        markdown_path = rd / f"{ts}_{mode}_{args.target}" / "report.md"
    report = Report(
        op="sync", server=args.target, mode=mode,
        json_mode=bool(args.json), markdown_path=markdown_path,
    )
    ctx = SimpleCtx(
        target=args.target, apply=apply,
        summary=args.summary,
        non_interactive=args.non_interactive or args.yes,
        session_mgr=SessionManager(),
    )
    # SyncEngine.run 接 report_path 写 markdown(它内部格式);
    # 若用户传 --report-dir,把 markdown 路径喂给 SyncEngine.run(report_path)
    if markdown_path:
        ctx.result_data["report_path"] = str(markdown_path)
    stages: list[Stage] = [
        Stage(name="preflight", run=_stage_preflight_simple),
        Stage(name="sync", run=_stage_sync_run),
        Stage(
            name="teardown_cleanup",
            run=lambda p, c: StageResult(
                ok=True, name="teardown_cleanup", duration_s=0.0, data={},
            ),
            teardown=_stage_teardown_simple, always_teardown=True,
        ),
    ]
    pipeline = Pipeline(stages=stages, ctx=ctx, report=report)
    ok = pipeline.execute()
    report.finalize(ok)
    if not args.json:
        verdict = "OK" if ok else "FAIL"
        print()
        print(f"== sync {args.target} [{verdict}] (mode={mode}) ==")
        stats = ctx.result_data.get("sync_stats", {})
        if stats:
            print(f"  sync_total: {stats.get('sync_total', '?')}")
            print(f"  needs_review: {stats.get('needs_review', '?')}")
        if markdown_path:
            print(f"  report: {markdown_path}")
    return 0 if ok else 1


# ---------------------------------------------------------------------------
# argparse 主入口
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    """构建 5 子命令 argparse(deploy/backup/restore/pull/sync)。"""
    parser = argparse.ArgumentParser(
        prog="python tools/deploy_orchestrator.py",
        description="GMod deploy orchestrator(server-sync + hot-reload single-script)",
    )
    sub = parser.add_subparsers(dest="command", help="子命令")

    # ---- deploy ----
    dep = sub.add_parser("deploy", help="部署 + 可选热更 + 可选 changeNow(test)")
    dep.add_argument("--target", choices=["test", "prod"], default="test",
                     help="目标(首版只 test;prod 报错)")
    dep.add_argument("--apply", action="store_true",
                     help="写 live(默认 dry-run,opt-in)")
    dep.add_argument("--trigger-changenow", dest="trigger_changenow",
                     action="store_true", default=None,
                     help="test 强制触发 changeNow(默认 test+apply 时开)")
    dep.add_argument("--no-trigger-changenow", dest="trigger_changenow",
                     action="store_false",
                     help="关闭 changeNow(等自然换图)")
    dep.add_argument("--path", action="append", default=[],
                     help="只部署指定仓库相对路径;可重复")
    dep.add_argument("--file", action="append", default=[],
                     help="精确仓库相对单文件(须存在);可重复")
    dep.add_argument("--sync-md", action="append", default=[], dest="sync_md",
                     help="从 task sync.md 表格读取文件清单;可重复")
    dep.add_argument("--summary", default=None, help="操作内容简述")
    dep.add_argument("--json", action="store_true",
                     help="NDJSON 事件流输出(供 GUI/agent 解析)")
    dep.add_argument("--non-interactive", action="store_true",
                     help="跳过 apply 确认门(由调用方已确认)")
    dep.add_argument("--yes", action="store_true",
                     help="同 --non-interactive(明确授权语义)")
    dep.add_argument("--report-dir", default=None,
                     help="markdown 报告输出目录")
    dep.set_defaults(func=cmd_deploy)

    # ---- backup ----
    bk = sub.add_parser("backup", help="远程备份(写本地 backup 目录,不碰 live)")
    bk.add_argument("--target", choices=["test", "prod"], default="test",
                    help="目标(首版只 test;prod 报错)")
    bk.add_argument("--summary", default=None, help="操作内容简述")
    bk.add_argument("--json", action="store_true",
                    help="NDJSON 事件流输出(供 GUI/agent 解析)")
    bk.add_argument("--non-interactive", action="store_true",
                    help="跳过交互确认门(由调用方已确认)")
    bk.add_argument("--yes", action="store_true",
                    help="同 --non-interactive(明确授权语义)")
    bk.add_argument("--report-dir", default=None,
                    help="markdown 报告输出目录")
    bk.set_defaults(func=cmd_backup)

    # ---- restore ----
    rs = sub.add_parser("restore", help="从备份恢复到远程 live(可选 --apply)")
    rs.add_argument("--target", choices=["test", "prod"], default="test",
                    help="目标(首版只 test;prod 报错)")
    rs.add_argument("--from", dest="from_dir", default=None, required=True,
                    help="备份目录(必填)")
    rs.add_argument("--apply", action="store_true",
                    help="写 live(默认 dry-run,opt-in)")
    rs.add_argument("--summary", default=None, help="操作内容简述")
    rs.add_argument("--json", action="store_true",
                    help="NDJSON 事件流输出(供 GUI/agent 解析)")
    rs.add_argument("--non-interactive", action="store_true",
                    help="跳过 apply 确认门(由调用方已确认)")
    rs.add_argument("--yes", action="store_true",
                    help="同 --non-interactive(明确授权语义)")
    rs.add_argument("--report-dir", default=None,
                    help="markdown 报告输出目录")
    rs.set_defaults(func=cmd_restore)

    # ---- pull ----
    pl = sub.add_parser("pull", help="hotfix 检测(read-only,无 --apply)")
    pl.add_argument("--target", choices=["test", "prod"], default="test",
                    help="目标(首版只 test;prod 报错)")
    pl.add_argument("--summary", default=None, help="操作内容简述")
    pl.add_argument("--json", action="store_true",
                    help="NDJSON 事件流输出(供 GUI/agent 解析)")
    pl.add_argument("--non-interactive", action="store_true",
                    help="跳过交互确认门(由调用方已确认)")
    pl.add_argument("--yes", action="store_true",
                    help="同 --non-interactive(明确授权语义)")
    pl.add_argument("--report-dir", default=None,
                    help="markdown 报告输出目录")
    pl.set_defaults(func=cmd_pull)

    # ---- sync ----
    sy = sub.add_parser("sync", help="server→repo 反向同步(可选 --apply)")
    sy.add_argument("--target", choices=["test", "prod"], default="test",
                    help="目标(首版只 test;prod 报错)")
    sy.add_argument("--apply", action="store_true",
                    help="写 repo(默认 dry-run,opt-in)")
    sy.add_argument("--summary", default=None, help="操作内容简述")
    sy.add_argument("--json", action="store_true",
                    help="NDJSON 事件流输出(供 GUI/agent 解析)")
    sy.add_argument("--non-interactive", action="store_true",
                    help="跳过 apply 确认门(由调用方已确认)")
    sy.add_argument("--yes", action="store_true",
                    help="同 --non-interactive(明确授权语义)")
    sy.add_argument("--report-dir", default=None,
                    help="markdown 报告输出目录")
    sy.set_defaults(func=cmd_sync)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not getattr(args, "command", None):
        parser.print_help()
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
