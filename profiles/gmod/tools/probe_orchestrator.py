#!/usr/bin/env python3
"""Headless server probe orchestrator — L1 无头服务端自动化编排。

把 Phase 2.5 形态 C(真机 probe)的执行环节从「人工到 test 服跑」升级为
一键编排:部署 probe → 配置 test 服(sv_hibernate_think 等)→(可选) bot 傀儡
→ lua_openscript 执行 → console.log 增量拉取 → probe-collect 汇总报告。

design.md §1 L1 八 stage 契约。复用 `tools/orchestration/` stage 机(import 复用,
不修改框架源码;Pipeline/Stage/StageResult/Ctx/Report 同 deploy_orchestrator.py:57
模式)+ import mcp_ssh 三模块(session_manager/screen_helper/console_reader 纯 stdlib)。

红线(dispatch_brief):
- testserver-only,目标写死 testserver alias;**不提供 prod 参数**(误伤 prod 不可逆)。
- 不改 06-30 四件套契约(probe 末行协议 PROBE: PASS/FAIL / probe-collect / 决策树)。
- 不碰 G1 核心文件;不改 orchestration/ 框架源码。
- bot 只 Kick 不 Remove(官方禁 Entity:Remove)。
- 禁 git commit(主会话完成)。

batch 1(implement.md 1.1-1.8)只实现 `run` 子命令;`loop` 子命令留骨架占位(批次 4)。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# sys.path 注入:仅 _TOOLS_DIR 一条(让 import orchestration + mcp_ssh 成立)。
# json_mode=False 不需 _CLI_DIR(Report.emit 零 _events 耦合)。
# 对称 deploy_orchestrator.py:44-51 模式,但更短(1 条 vs 3 条)。
# ---------------------------------------------------------------------------
_THIS = Path(__file__).resolve()
_TOOLS_DIR = _THIS.parent  # tools/
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from orchestration import Ctx, Pipeline, Report, Stage, StageResult  # noqa: E402
from mcp_ssh.session_manager import SessionManager  # noqa: E402
from mcp_ssh.screen_helper import screen_list, screen_send  # noqa: E402
from mcp_ssh.console_reader import console_read  # noqa: E402
from probe_diagnose import diagnose  # noqa: E402  # Step1 诊断层(同 tools/ 目录)

# Windows 控制台 UTF-8(同 deploy_orchestrator.py:65-71)
if sys.platform.startswith("win"):
    for _s in (sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            try:
                _s.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

# ---------------------------------------------------------------------------
# 常量(design.md §1 + §3 实证)
# ---------------------------------------------------------------------------

PROJECT_ROOT = _TOOLS_DIR.parent  # tools/ → repo

# testserver 写死(prd S2:不提供 prod 参数)。screen 名固定 gmod(prd Q5)。
SCREEN_NAME = "gmod"
TESTSERVER_ALIAS = "testserver"

# 会话锁路径(本地,互斥同机多 probe 并发;R5 已决)
_LOCKFILE_DIR = _TOOLS_DIR / ".probe_orchestrator"
_LOCKFILE_PATH = _LOCKFILE_DIR / "probe.lock"

# testserver 公网地址(L2 客户端 connect 用;orchestrator 在 Windows 本地跑,
# testserver 在远端 Linux → 客户端需连公网 IP 而非 127.0.0.1)。
# 从 ~/.ssh/config HostName 提取(202.189.4.129);端口对齐 preflight 的 27018。
_TESTSERVER_PUBLIC_IP = "202.189.4.129"
_TESTSERVER_PORT = 27018

# GMod 客户端可执行名(taskkill /IM 用);Steam appid 4000。
_GMOD_EXE = "gmod.exe"
_STEAM_APPID_GMOD = 4000
# Steam 客户端 exe(steam.exe -applaunch 绕过 steam:// 确认弹窗;路径从注册表 HKCU\Valve\Steam\SteamPath)。
# 2026-07-15 真机实测:C:\Misaki\Software\Steam\steam.exe(本机非默认路径,硬编码 + 回退搜索)。
_STEAM_EXE = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam" / "steam.exe"
if not _STEAM_EXE.exists():
    for _candidate in (Path("C:/Misaki/Software/Steam/steam.exe"),
                       Path("E:/SteamLibrary/steam.exe"),
                       Path("F:/SteamLibrary/steam.exe"),
                       Path("C:/Program Files (x86)/Steam/steam.exe"),
                       Path("D:/Steam/steam.exe")):
        if _candidate.exists():
            _STEAM_EXE = _candidate
            break

# 超时配置表(design.md §1 默认值,首跑校准回填)
TIMEOUTS: dict[str, int] = {
    "ssh_connect": 8,
    "status_answer": 5,
    "map_change_boot": 120,
    "probe_final": 60,
    # L2 客户端自动化(implement.md 3.1)
    "join_gate": 300,     # 客户端冷启动+连服+加载完成(InitPostEntity→net 回报);137 addon 资源加载需 3-5min
    "client_launch": 15,  # steam:// 拉起等待(Steam 协议处理器响应)
}

# console.log marker 过滤前缀(design §1 [6 collect] + D1:严格按 marker 过滤避开高噪)
# G4:加 BLUEPRINT_PROBE(U轨第三轨 marker),与 run_tests.py probe-collect 三轨制同步
_PROBE_MARKERS = ("PROBE:", "PROBE_STACK:", "[probe]", "PROBE_STATE:", "BLUEPRINT_PROBE:")

# 终局行正则(probe 末行协议,06-30 契约)
# G4:负向断言 (?<![A-Z_]) 避免 BLUEPRINT_PROBE: PASS 被子串误中为 PROBE: PASS
_PROBE_FINAL_RE = re.compile(r"(?<![A-Z_])PROBE:\s*(PASS|FAIL)")

# status 输出 humans 计数正则(batch0 实证:``players : N humans, M bots``)
_STATUS_HUMANS_RE = re.compile(r"players\s*:\s*(\d+)\s+humans?", re.IGNORECASE)

# L2 join-gate:addon sv_probe_client.lua:25 打 ``PROBE_STATE: client_ready <STEAMID>``。
# 设计与实证见 .trellis/tasks/07-04-probe-orchestrator/research/gmod-official-verification.md #3
# (PlayerInitialSpawn 时客户端未加载完,改用 InitPostEntity→net 回报)。
_CLIENT_READY_RE = re.compile(r"PROBE_STATE:\s*client_ready\s+(\S+)")

# run_tests.py probe-collect 子命令路径
_RUN_TESTS = _TOOLS_DIR / "run_tests.py"

# 远端 probe 落点根(policy.yaml:34,Root = /data/testserver/servers/gmod/garrysmod)
_REMOTE_ROOT = "/data/testserver/servers/gmod/garrysmod"
_REMOTE_PROBE_DIR = f"{_REMOTE_ROOT}/lua/tests"
_REMOTE_CONSOLE_LOG = f"{_REMOTE_ROOT}/console.log"


# ---------------------------------------------------------------------------
# ProbeCtx(Ctx) 子类化(design §3 + 评估 §3)
# 对称 deploy_orchestrator.py:104-127 DeployCtx 模式。
# ---------------------------------------------------------------------------


@dataclass
class ProbeCtx(Ctx):
    """probe L1 stage 序列共享上下文。"""

    # 入参(args 填装)
    probe_file: str = ""               # 本地 probe 文件仓库相对路径(如 tests/foo_probe.lua)
    actors: bool = False               # actors feature-flag(R4 校准,默认关)
    timeout_override: dict[str, int] = field(default_factory=dict)

    # 跨 stage 共享状态(preflight → teardown 流转)
    session_id: str | None = None
    session_mgr: SessionManager | None = None
    screen: str = SCREEN_NAME
    console_offset: int = 0            # console.log 基线 offset(preflight 记,collect 增量自此)
    bot_list: list[str] = field(default_factory=list)        # actors 创建的 bot 名(供 teardown Kick)
    temp_password: str | None = None   # configure 设的临时 sv_password(teardown 复原)
    lockfile: Path = _LOCKFILE_PATH    # 本地会话锁(preflight 占,teardown 释放)
    cvar_origins: dict[str, str] = field(default_factory=dict)  # cvar → 原值(configure 记,teardown 回写)
    probe_path: str = ""               # 被测 probe 远端路径(deploy 算,execute 用)
    marker_lines: list[str] = field(default_factory=list)      # collect 过滤出的 marker 行(report 用)
    restart_detected: bool = False     # collect 检测到 console.log 变短(srcds 重启信号)
    has_client_section: bool = False   # G7:probe 含 --=== CLIENT === 区(deploy 检测,collect 据此等 client marker)

    # L2 客户端自动化(implement.md 3.1:4b/4c/7b 共享状态)
    client_launched: bool = False        # launch 是否执行过(teardown 判断要不要 kill)
    client_ready_steamid: str = ""       # join-gate 检测到的客户端 SteamID(teardown Kick 用)
    client_pid: int | None = None        # GMod 客户端进程 PID(taskkill 兜底用;launch 尽力填)


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _effective_timeout(ctx: ProbeCtx, key: str) -> int:
    """取 timeout_override 优先,否则 TIMEOUTS 默认。"""
    if key in ctx.timeout_override:
        return ctx.timeout_override[key]
    return TIMEOUTS.get(key, 30)


def _probe_basename(ctx: ProbeCtx) -> str:
    """被测 probe 的远端文件名(execute 的 openscript 参数)。"""
    return Path(ctx.probe_file).name


# ---------------------------------------------------------------------------
# L1 stage 实现(design.md §1 + implement.md 1.2-1.7)
# run 签名 ``(pipeline, ctx) -> StageResult``;teardown 签名 ``(pipeline, ctx, StageResult) -> None``。
# ---------------------------------------------------------------------------


def _stage_preflight(pipeline: Pipeline, ctx: ProbeCtx) -> StageResult:
    """preflight(implement 1.2):SSH 连 testserver + screen gmod 在场 + status 真人检查
    (>0 拒跑,R5)+ 本地会话锁 + 记 console.log 基线 offset。

    对称 deploy_orchestrator.py:277-332 _stage_preflight。
    """
    warnings: list[str] = []
    data: dict[str, Any] = {}

    # 1. SSH 连接(SessionManager.connect,timeout 取 ssh_connect)
    assert ctx.session_mgr is not None, "SessionManager must be initialized before preflight"
    sid = ctx.session_mgr.connect(
        TESTSERVER_ALIAS, timeout=_effective_timeout(ctx, "ssh_connect"),
    )
    ctx.session_id = sid
    data["session_id"] = sid

    # 2. screen gmod 在场(screen_list)
    screens = screen_list(ctx.session_mgr, sid)
    screen_names = [s["name"] for s in screens]
    data["screens"] = screen_names
    if SCREEN_NAME not in screen_names:
        warnings.append(f"screen '{SCREEN_NAME}' not found in {screen_names}")
        # screen 缺 → 拒跑(srcds 必须在跑才能注入 probe)

        return StageResult(
            ok=False, name="preflight", duration_s=0.0,
            warnings=warnings, data=data,
        )

    # 3. status 真人检查(R5:>0 humans 拒跑)
    # screen_send ``status`` → console.log 出 ``players : N humans, M bots``
    # 等 status_answer 秒让 srcds 把输出刷进 console.log,再读尾部最新的 status 行。
    # 注意:console.log 累积全量,offset=0 + max_bytes 截断会读到旧的 status 行;
    # 先查文件大小,从尾部往前读一段(max_bytes 范围)确保拿到最新的 status 输出。
    screen_send(ctx.session_mgr, sid, "status", screen_name=SCREEN_NAME)
    time.sleep(_effective_timeout(ctx, "status_answer"))
    # 查 console.log 文件大小,从尾部读最后 65536 字节
    size_res = ctx.session_mgr.exec(sid, f"stat -c %s {_REMOTE_CONSOLE_LOG}", timeout=10)
    try:
        fsize = int(size_res.get("stdout", "0").strip())
    except ValueError:
        fsize = 0
    tail_offset = max(0, fsize - 65536)
    cr = console_read(ctx.session_mgr, sid, offset=tail_offset)
    humans = _parse_humans(cr.get("content", ""))
    data["humans"] = humans
    if humans is not None and humans > 0:
        # 真人在线 → 拒跑(R5 门禁)
        warnings.append(f"{humans} humans online — abort to avoid disturbing real players")

        return StageResult(
            ok=False, name="preflight", duration_s=0.0,
            warnings=warnings, data=data,
        )

    # 4. 本地会话锁(R5:互斥同机多 probe 并发)
    _LOCKFILE_DIR.mkdir(parents=True, exist_ok=True)
    if ctx.lockfile.exists():
        warnings.append(f"lockfile {ctx.lockfile} exists — another probe in progress")

        return StageResult(
            ok=False, name="preflight", duration_s=0.0,
            warnings=warnings, data=data,
        )
    ctx.lockfile.write_text(
        f"probe_orchestrator pid={__import__('os').getpid()} ts={time.time()}\n",
        encoding="utf-8",
    )
    data["lockfile"] = str(ctx.lockfile)

    # 5. 记 console.log 基线 offset(collect 增量自此;对称 deploy preflight :301-303)
    cr2 = console_read(ctx.session_mgr, sid, offset=0)
    ctx.console_offset = cr2.get("new_offset", 0)
    data["console_offset"] = ctx.console_offset

    return StageResult(
        ok=True, name="preflight", duration_s=0.0,
        warnings=warnings, data=data,
    )


def _parse_humans(content: str) -> int | None:
    """从 console.log content 解析 ``players : N humans`` 的 N。无匹配返回 None。
    取最后一个匹配(console.log 累积全量,旧 status 行会残留;最后一次 status 才是当前人数)。"""
    matches = _STATUS_HUMANS_RE.findall(content)
    if matches:
        return int(matches[-1])
    return None


def _stage_deploy(pipeline: Pipeline, ctx: ProbeCtx) -> StageResult:
    """deploy(implement 1.3):上传 probe 到 ``<Root>/lua/tests/``。

    design §1 [2]:落点 ``<Root>/lua/tests/``(R2 实证:不存在则建目录);
    Root = policy.yaml:34 = /data/testserver/servers/gmod/garrysmod。
    用 SessionManager.exec mkdir -p + scp 上传(scp 经 SessionManager 建立的连接)。
    """
    assert ctx.session_mgr is not None and ctx.session_id is not None, "session required"
    local_probe = PROJECT_ROOT / ctx.probe_file
    if not local_probe.is_file():
        return StageResult(
            ok=False, name="deploy", duration_s=0.0,
            warnings=[f"local probe file not found: {local_probe}"],
            data={"probe_file": ctx.probe_file},
        )

    basename = local_probe.name
    ctx.probe_path = f"{_REMOTE_PROBE_DIR}/{basename}"

    # mkdir -p 远端目录(R2:lua/tests/ 不存在 → 建)
    mkdir_res = ctx.session_mgr.exec(
        ctx.session_id, f"mkdir -p '{_REMOTE_PROBE_DIR}' && echo ok",
        timeout=15,
    )
    if "ok" not in mkdir_res.get("stdout", ""):
        return StageResult(
            ok=False, name="deploy", duration_s=0.0,
            warnings=[f"mkdir failed: {mkdir_res.get('stderr', '')[:200]}"],
            data={"remote_dir": _REMOTE_PROBE_DIR},
        )

    # G7 双区:若 probe 含 --=== CLIENT === 区,服务端 deploy 上传剔除 CLIENT 区的版本
    # (服务端 lua_run include 不该执行客户端代码——JBPS.ReportResult 等是客户端函数,服务端 nil 报错)。
    # deploy_client stage 负责上传纯 CLIENT 区。无 CLIENT 区的 probe 原样上传(向后兼容)。
    probe_text = local_probe.read_text(encoding="utf-8")
    client_idx = probe_text.find(_CLIENT_SECTION_MARKER)
    if client_idx >= 0:
        ctx.has_client_section = True
        server_text = probe_text[:client_idx].rstrip() + "\n"
        local_server = PROJECT_ROOT / f".tmp_{basename}.server.lua"
        try:
            local_server.write_text(server_text, encoding="utf-8")
            uploaded = _sftp_upload(ctx.session_mgr, ctx.session_id, str(local_server), ctx.probe_path)
        except Exception as e:  # noqa: BLE001
            return StageResult(
                ok=False, name="deploy", duration_s=0.0,
                warnings=[f"server-section upload failed: {e}"],
                data={"probe_path": ctx.probe_path},
            )
        finally:
            try:
                local_server.unlink(missing_ok=True)
            except OSError:
                pass
        return StageResult(
            ok=uploaded, name="deploy", duration_s=0.0,
            warnings=[] if uploaded else ["upload returned False"],
            data={"probe_path": ctx.probe_path, "local": str(local_probe), "stripped_client": True},
        )

    # SFTP 上传(经 SessionManager 已建立的 paramiko client)。
    # file_transfer.upload_file 依赖 ControlPath socket,paramiko 后端无 socket → 不可用
    # (session_manager.py SessionInfo docstring 明示 file_transfer 出 paramiko rewrite 范围)。
    # 首跑校准项:访问 session_mgr._sessions/_alias_clients 两个私有字段拿 underlying client;
    # SessionManager 无公共 SFTP 接口,改它不在批次 1 清单——校准时确认或提公共方法。
    try:
        uploaded = _sftp_upload(ctx.session_mgr, ctx.session_id, str(local_probe), ctx.probe_path)
    except Exception as e:  # noqa: BLE001
        return StageResult(
            ok=False, name="deploy", duration_s=0.0,
            warnings=[f"upload failed: {e}"],
            data={"probe_path": ctx.probe_path},
        )
    return StageResult(
        ok=uploaded, name="deploy", duration_s=0.0,
        warnings=[] if uploaded else ["upload returned False"],
        data={"probe_path": ctx.probe_path, "local": str(local_probe)},
    )


def _stage_deploy_client(pipeline: Pipeline, ctx: ProbeCtx) -> StageResult:
    """deploy_client(G7):若 probe 含客户端区,提取并上传为 <probe>.client.lua。
    供 client_execute stage 用 file.Read + RunClientProbe 下发(避免 lua_run 长度限制)。
    无客户端区 → skip。
    """
    assert ctx.session_mgr is not None and ctx.session_id is not None, "session required"
    local_probe = PROJECT_ROOT / ctx.probe_file
    try:
        probe_text = local_probe.read_text(encoding="utf-8")
    except OSError:
        return StageResult(ok=True, name="deploy_client", duration_s=0.0,
                           warnings=["cannot read probe, skip client deploy"], data={})
    client_code = _extract_client_section(probe_text)
    if not client_code:
        return StageResult(ok=True, name="deploy_client", duration_s=0.0,
                           warnings=["no CLIENT section, skip"], data={})
    # 写本地临时文件 → SFTP 上传
    basename = local_probe.name
    local_client = PROJECT_ROOT / f".tmp_{basename}.client.lua"
    remote_client = f"{_REMOTE_PROBE_DIR}/{basename}.client.lua"
    # G7:同时上传 runner wrapper(lua_run include 触发,避免长 lua_run 命令截断)。
    # runner 动态找第一个 human 玩器(join-gate 后只有 orchestrator 拉的客户端 1 人)。
    runner_code = (
        f'local _ply = player.GetHumans()[1]\n'
        f'if IsValid(_ply) then\n'
        f'  JBPS.RunClientProbe(_ply, file.Read("tests/{basename}.client.lua", "LUA"))\n'
        f'else\n'
        f'  print("PROBE: FAIL client: no human player for runner")\n'
        f'end\n'
    )
    local_runner = PROJECT_ROOT / f".tmp_{basename}.client_runner.lua"
    remote_runner = f"{_REMOTE_PROBE_DIR}/{basename}.client_runner.lua"
    try:
        local_client.write_text(client_code, encoding="utf-8")
        local_runner.write_text(runner_code, encoding="utf-8")
        uploaded = _sftp_upload(ctx.session_mgr, ctx.session_id, str(local_client), remote_client)
        uploaded_runner = _sftp_upload(ctx.session_mgr, ctx.session_id, str(local_runner), remote_runner)
        uploaded = uploaded and uploaded_runner
    except Exception as e:  # noqa: BLE001
        return StageResult(ok=False, name="deploy_client", duration_s=0.0,
                           warnings=[f"client upload failed: {e}"], data={})
    finally:
        try:
            local_client.unlink(missing_ok=True)
            local_runner.unlink(missing_ok=True)
        except OSError:
            pass
    return StageResult(
        ok=uploaded, name="deploy_client", duration_s=0.0,
        warnings=[] if uploaded else ["client upload returned False"],
        data={"client_remote": remote_client, "runner_remote": remote_runner},
    )


def _sftp_upload(session_mgr: SessionManager, session_id: str,
                 local_path: str, remote_path: str) -> bool:
    """经 paramiko SFTP 上传单个文件。

    复用 SessionManager 已建立的 paramiko client(其 _alias_clients 缓存)。
    不走 file_transfer.py(它依赖 ControlPath socket,paramiko 后端无 socket)。
    """
    # 拿 underlying paramiko client(经 _alias_clients 缓存)
    info = session_mgr._sessions[session_id]  # noqa: SLF001 — 同进程内访问
    alias = info.alias
    entry = session_mgr._alias_clients.get(alias)  # noqa: SLF001
    if entry is None:
        raise RuntimeError(f"no paramiko client for alias {alias}")
    client = entry["client"]
    sftp = client.open_sftp()
    try:
        sftp.put(local_path, remote_path)
    finally:
        sftp.close()
    return True


def _stage_configure(pipeline: Pipeline, ctx: ProbeCtx) -> StageResult:
    """configure(implement 1.4):记录 cvar 原值 → 设 sv_hibernate_think 1 + 临时随机 sv_password。

    design §1 [3]:sv_hibernate_think 1(官方证实:空服 timer 继续);
    临时 sv_password(R5:隔离真人误入,teardown 复原)。
    cvar 原值用 ``sv_hibernate_think`` / ``sv_password`` 回显(console ``<cvar>`` 无参 → print 当前值)。
    """
    assert ctx.session_mgr is not None and ctx.session_id is not None, "session required"
    warnings: list[str] = []
    data: dict[str, Any] = {}

    # 记录原值:console 打 cvar 回显当前值(srcds 无参 cvar → 输出 '"cvar" "value"' 行)
    # 含 sv_timeout(L2 需调大,客户端冷启动加载 137 addon 远超默认 180s)
    for cvar in ("sv_hibernate_think", "sv_password", "sv_timeout"):
        screen_send(ctx.session_mgr, ctx.session_id, cvar, screen_name=ctx.screen)
    time.sleep(_effective_timeout(ctx, "status_answer"))
    cr = console_read(ctx.session_mgr, ctx.session_id, offset=ctx.console_offset)
    ctx.console_offset = cr.get("new_offset", ctx.console_offset)
    for cvar in ("sv_hibernate_think", "sv_password", "sv_timeout"):
        ctx.cvar_origins[cvar] = _parse_cvar_value(cr.get("content", ""), cvar)
    data["cvar_origins"] = dict(ctx.cvar_origins)

    # 设 sv_hibernate_think 1(空服 timer 继续走)
    screen_send(ctx.session_mgr, ctx.session_id, "sv_hibernate_think 1", screen_name=ctx.screen)
    # 临时随机 sv_password(每次运行生成;teardown 回写原值)
    ctx.temp_password = secrets.token_urlsafe(12)
    screen_send(
        ctx.session_mgr, ctx.session_id,
        f"sv_password {ctx.temp_password}", screen_name=ctx.screen,
    )
    # L2:调大 sv_timeout(客户端冷启动+远程资源加载需 >5min;teardown 复原)
    screen_send(ctx.session_mgr, ctx.session_id, "sv_timeout 600", screen_name=ctx.screen)
    data["temp_password_set"] = True
    if not ctx.cvar_origins:
        warnings.append("no cvar values captured (console may be silent)")
    return StageResult(
        ok=True, name="configure", duration_s=0.0,
        warnings=warnings, data=data,
    )


def _parse_cvar_value(content: str, cvar: str) -> str:
    """从 console 输出解析 ``"<cvar>" "<value>"`` 格式的当前值。

    srcds 无参 cvar 回显形如:``"sv_hibernate_think" = "0"`` 或 ``sv_hibernate_think = "0"``。
    无匹配返回空串(teardown 见空串视为 unset,跳过回写)。
    """
    pat = re.compile(re.escape(cvar) + r'"\s*=\s*"([^"]*)"|' + re.escape(cvar) + r'\s*=\s*"([^"]*)"')
    m = pat.search(content)
    if m:
        return m.group(1) or m.group(2) or ""
    return ""


def _stage_actors(pipeline: Pipeline, ctx: ProbeCtx) -> StageResult:
    """actors(implement 1.5,feature-flag 默认关):CreateNextBot 傀儡 + 记 bot_list。

    design §1 [4] + R4 校准:用裸 ``lua_run player.CreateNextBot(...)``,
    **不依赖批次 2 addon**(implement 1.8 显式)。flag 关 → no-op StageResult(ok=True)。
    官方证实(CreateNextBot 占位/单人不可用/StartCommand 控制/Kick 移除)。
    """
    if not ctx.actors:
        return StageResult(
            ok=True, name="actors", duration_s=0.0,
            warnings=[], data={"enabled": False},
        )
    assert ctx.session_mgr is not None and ctx.session_id is not None, "session required"
    # 裸 lua_run 创建 1 个 bot(名 probe_bot_0);teardown 用 player.GetBots() 全 Kick,
    # 但记 bot_list 便于报告。implement 1.8 校准步:JB 分队/回合行为不过则 flag 保持关。
    bot_name = "probe_bot_0"
    screen_send(
        ctx.session_mgr, ctx.session_id,
        f'lua_run player.CreateNextBot("{bot_name}")',
        screen_name=ctx.screen,
    )
    ctx.bot_list.append(bot_name)
    return StageResult(
        ok=True, name="actors", duration_s=0.0,
        warnings=[], data={"enabled": True, "bot_list": list(ctx.bot_list)},
    )


def _stage_execute(pipeline: Pipeline, ctx: ProbeCtx) -> StageResult:
    """execute(implement 1.5):screen_send ``lua_openscript tests/<probe 文件名>``。

    design §1 [5]:官方封禁名单反向背书(仅控制台可执行 lua_openscript);
    openscript root 语义:``tests/<name>`` 相对 garrysmod/(R2 首跑 marker 校验)。
    """
    assert ctx.session_mgr is not None and ctx.session_id is not None, "session required"
    if not ctx.probe_path:
        return StageResult(
            ok=False, name="execute", duration_s=0.0,
            warnings=["probe_path empty (deploy did not run?)"],
            data={},
        )
    # 首跑校准(2026-07-15 真机实证):``lua_openscript`` 对运行时新增的 lua/tests/ 文件
    # 报 "Couldn't include file - File not found (<nowhere>)",即使 file.Find 能看到。
    # 改用 ``lua_run include("tests/<name>")`` —— include() 走 Lua 虚拟机文件系统(实时),
    # 路径相对 lua/ 目录(不带 lua/ 前缀);lua_openscript 走引擎文件系统(有缓存)。
    # 实测对比:openscript 失败、include("tests/xxx") 成功执行到 PROBE: PASS。
    basename = Path(ctx.probe_path).name
    # include 路径 = tests/<name>(probe 必在 lua/tests/ 下)
    if "/lua/tests/" in ctx.probe_path or ctx.probe_path.endswith(basename):
        inc_path = f"tests/{basename}"
    else:
        inc_path = ctx.probe_path.split("/garrysmod/lua/", 1)[-1] if "/garrysmod/lua/" in ctx.probe_path else f"tests/{basename}"
    cmd = f'lua_run include("{inc_path}")'
    screen_send(ctx.session_mgr, ctx.session_id, cmd, screen_name=ctx.screen)
    return StageResult(
        ok=True, name="execute", duration_s=0.0,
        warnings=[], data={"cmd": cmd, "probe_path": ctx.probe_path},
    )


def _stage_collect(pipeline: Pipeline, ctx: ProbeCtx) -> StageResult:
    """collect(implement 1.6):console_read 增量自 console_offset;文件变短 = 重启信号;
    marker 过滤;等终局行(PROBE: PASS/FAIL)或超时。

    design §1 [6]:``-conclearlog`` 实证:重启即清空,无 logrotate → offset > 新长度 = 重启;
    严格按 PROBE:/PROBE_STACK:/[probe]/PROBE_STATE: marker 过滤(避开高噪)。
    """
    assert ctx.session_mgr is not None and ctx.session_id is not None, "session required"
    deadline = time.monotonic() + _effective_timeout(ctx, "probe_final")
    markers: list[str] = []
    final_seen: str | None = None
    baseline = ctx.console_offset

    while time.monotonic() < deadline:
        time.sleep(2.0)
        cr = console_read(ctx.session_mgr, ctx.session_id, offset=baseline)
        content = cr.get("content", "")
        new_off = cr.get("new_offset", baseline)
        # 文件变短 = srcds 重启信号(-conclearlog 清空,R8)
        if new_off < baseline:
            ctx.restart_detected = True
            # 重新从 0 读(重启后 log 重置)

            baseline = 0
            cr2 = console_read(ctx.session_mgr, ctx.session_id, offset=0)
            content = cr2.get("content", "")
            new_off = cr2.get("new_offset", 0)
        baseline = new_off
        for ln in content.splitlines():
            stripped = ln.strip()
            if not stripped:
                continue
            if any(stripped.startswith(m) or m in stripped for m in _PROBE_MARKERS):
                if stripped not in markers:
                    markers.append(stripped)
            m = _PROBE_FINAL_RE.search(stripped)
            if m and final_seen is None:
                # G7 双区:若 probe 含 CLIENT 区,服务端 PROBE: PASS 不是终局——
                # 须等客户端 PROBE: PASS/FAIL client: 回传(sv_probe_client.lua 统一打此行)。
                if ctx.has_client_section and "client:" not in stripped:
                    pass  # 服务端 PROBE: PASS,非终局,继续等 client marker
                else:
                    final_seen = m.group(1)
        if final_seen:
            break

    ctx.console_offset = baseline
    ctx.marker_lines = list(markers)
    warnings: list[str] = []
    if ctx.restart_detected:
        warnings.append("console.log truncated mid-probe (srcds restart suspected)")
    if final_seen is None:
        warnings.append(
            f"no PROBE: PASS/FAIL final line within {_effective_timeout(ctx, 'probe_final')}s"
        )
    ok = final_seen == "PASS"
    return StageResult(
        ok=ok, name="collect", duration_s=0.0,
        warnings=warnings,
        data={
            "markers": markers, "final": final_seen,
            "restart_detected": ctx.restart_detected,
        },
    )


def _stage_teardown(pipeline: Pipeline, ctx: ProbeCtx, sr: StageResult) -> None:
    """teardown(implement 1.7,always_teardown=True):幂等 cvar 复原 + bot 全 Kick + 删 lockfile。

    design §1 [7]:幂等 cvar 复原(cvar_origins 回写)+ bot 全 Kick
    (官方禁 Entity:Remove;用 ``player.GetBots()`` 遍历 Kick)。
    对称 deploy_orchestrator.py:564-603 _stage_teardown_cleanup 回调范式。
    """
    # cvar 复原(幂等:原值空串 → 视为 unset,跳过)
    if ctx.session_mgr and ctx.session_id:
        for cvar, orig in ctx.cvar_origins.items():
            try:
                # 原值空 → 设空串(等效 unset);否则回写原值
                screen_send(
                    ctx.session_mgr, ctx.session_id,
                    f"{cvar} {orig}", screen_name=ctx.screen,
                )
            except Exception as te:  # noqa: BLE001
                pipeline.report.warn(f"teardown: restore {cvar} failed: {te}")
        # bot 全 Kick(官方:禁 Entity:Remove,必须 Kick)
        try:
            screen_send(
                ctx.session_mgr, ctx.session_id,
                'lua_run for k,v in pairs(player.GetBots()) do v:Kick("probe cleanup") end',
                screen_name=ctx.screen,
            )
        except Exception as te:  # noqa: BLE001
            pipeline.report.warn(f"teardown: bot kick failed: {te}")
    # 删 lockfile(幂等:不存在不报错)
    try:
        if ctx.lockfile.exists():
            ctx.lockfile.unlink()
    except Exception as te:  # noqa: BLE001
        pipeline.report.warn(f"teardown: unlink lockfile failed: {te}")

    # client-teardown(7b,implement.md 3.1):launch 过才清理(幂等)。
    # design §1 [7b]:ply:Kick() → taskkill /IM gmod.exe /F 兜底。
    # 门禁语义决定:launch 前 0 真人,launch 后 humans==1 为自有客户端 → teardown 必清理。
    if ctx.client_launched:
        # 1. 服务端 Kick 客户端玩家(按 join-gate 记到的 SteamID)
        if ctx.client_ready_steamid and ctx.session_mgr and ctx.session_id:
            try:
                screen_send(
                    ctx.session_mgr, ctx.session_id,
                    f'lua_run for k,v in pairs(player.GetAll()) do '
                    f'if v:SteamID()=="{ctx.client_ready_steamid}" then '
                    f'v:Kick("probe cleanup") end end',
                    screen_name=ctx.screen,
                )
            except Exception as te:  # noqa: BLE001
                pipeline.report.warn(f"teardown: client Kick failed: {te}")
        # 2. taskkill 兜底(Windows 本机杀 gmod.exe;客户端可能在 Kick 后已退出)
        try:
            subprocess.run(
                ["taskkill", "/IM", _GMOD_EXE, "/F"],
                capture_output=True,
            )
        except Exception as te:  # noqa: BLE001
            pipeline.report.warn(f"teardown: taskkill gmod.exe failed: {te}")


def _stage_report(pipeline: Pipeline, ctx: ProbeCtx) -> StageResult:
    """report(implement 1.6/1.8):调 run_tests probe-collect 汇总;FAIL → 整体 FAIL。

    design §1 [8] + S3:复用 run_tests.py probe-collect,不造第二套报告。
    marker_lines 里有 ``PROBE: FAIL`` → 整体 FAIL。
    """
    warnings: list[str] = []
    data: dict[str, Any] = {"markers_count": len(ctx.marker_lines)}

    # marker_lines 拼成字符串喂 probe-collect(它接受末行字符串或文件路径)
    content = "\n".join(ctx.marker_lines)
    if not content.strip():
        warnings.append("no marker lines collected — probe-collect skipped")
        data["probe_collect_rc"] = None
        return StageResult(
            ok=False, name="report", duration_s=0.0,
            warnings=warnings, data=data,
        )
    try:
        proc = subprocess.run(
            [sys.executable, str(_RUN_TESTS), "probe-collect", content],
            capture_output=True, text=True, timeout=30, check=False,
        )
        data["probe_collect_rc"] = proc.returncode
        data["probe_collect_stdout_tail"] = proc.stdout[-400:]
        # probe-collect exit 0 = all PASS, 1 = any FAIL
        ok = proc.returncode == 0
    except Exception as e:  # noqa: BLE001
        warnings.append(f"probe-collect subprocess failed: {e}")
        data["probe_collect_rc"] = None
        ok = False
    return StageResult(
        ok=ok, name="report", duration_s=0.0,
        warnings=warnings, data=data,
    )


# ---------------------------------------------------------------------------
# L2 stage 实现(design.md §1 4b/4c/7b + implement.md 3.1)
# ---------------------------------------------------------------------------


def _stage_client_launch(pipeline: Pipeline, ctx: ProbeCtx) -> StageResult:
    """client_launch(4b):本机 cmd.exe → ``steam://run/4000//+connect <ip>:<port> +password <pw>``。

    design §1 [4b]+门禁语义:launch 前已由 preflight 验 0 真人;launch 后预期 humans=1
    (自有客户端);join-gate 会复检 humans>1 中止(陌生人误入)。
    password 用 configure stage 生成的 ctx.temp_password(R5:每次运行随机)。
    ``subprocess.Popen`` 启动(非阻塞,不等客户端退出);等 client_launch 秒让协议处理器拉起。
    """
    warnings: list[str] = []
    data: dict[str, Any] = {}

    if not ctx.temp_password:
        return StageResult(
            ok=False, name="client_launch", duration_s=0.0,
            warnings=["temp_password empty (configure did not set it?)"],
            data=data,
        )

    # steam.exe -applaunch 绕过 steam:// 协议确认弹窗(2026-07-15 真机实测:
    # steam://run/4000//+connect 带 args 必弹"允许游戏启动"框;steam.exe -applaunch 4000
    # 走 exe 命令行不经协议处理器 → 不弹框直接启动。调研见 research/steam-launch-dialog-bypass.md)
    connect_str = f"{_TESTSERVER_PUBLIC_IP}:{_TESTSERVER_PORT}"
    data["connect"] = connect_str

    if not _STEAM_EXE.exists():
        return StageResult(
            ok=False, name="client_launch", duration_s=0.0,
            warnings=[f"steam.exe not found at {_STEAM_EXE}"],
            data=data,
        )

    # steam.exe -applaunch <appid> -novid +connect <ip:port> +password <pw>
    # Popen 非阻塞;steam.exe 立即返回(exit 0),GMod 由 Steam 客户端异步拉起
    try:
        proc = subprocess.Popen(
            [str(_STEAM_EXE), "-applaunch", str(_STEAM_APPID_GMOD),
             "-novid", f"+connect {connect_str}", f"+password {ctx.temp_password}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        ctx.client_pid = proc.pid
        data["launch_pid"] = proc.pid
        data["launch_method"] = "steam.exe -applaunch (no dialog)"
    except Exception as e:  # noqa: BLE001
        return StageResult(
            ok=False, name="client_launch", duration_s=0.0,
            warnings=[f"steam.exe -applaunch failed: {e}"],
            data=data,
        )

    ctx.client_launched = True
    # 等协议处理器拉起 Steam + 开始加载(implement.md 3.1:client_launch 默认 10s)
    time.sleep(_effective_timeout(ctx, "client_launch"))
    return StageResult(
        ok=True, name="client_launch", duration_s=0.0,
        warnings=warnings, data=data,
    )


def _stage_client_join_gate(pipeline: Pipeline, ctx: ProbeCtx) -> StageResult:
    """client_join_gate(4c):轮询 console.log 等 ``PROBE_STATE: client_ready <steamid>`` marker。

    design §1 [4c]+门禁语义:addon sv_probe_client.lua 在客户端 InitPostEntity 回报时打此行
    (官方 workaround;PlayerInitialSpawn 时客户端未加载完)。超时=join_gate 配置项(默认 90s)。
    检测到 marker → 记 ctx.client_ready_steamid + 更新 console_offset。
    同时查 status:humans > 1 → 中止(陌生人误入);humans == 1 → 正常(自有客户端)。
    """
    assert ctx.session_mgr is not None and ctx.session_id is not None, "session required"
    warnings: list[str] = []
    data: dict[str, Any] = {}
    deadline = time.monotonic() + _effective_timeout(ctx, "join_gate")
    baseline = ctx.console_offset
    ready_steamid: str = ""

    while time.monotonic() < deadline:
        time.sleep(2.0)
        cr = console_read(ctx.session_mgr, ctx.session_id, offset=baseline)
        content = cr.get("content", "")
        new_off = cr.get("new_offset", baseline)
        # 文件变短 = srcds 重启信号(collect 同款处理;join-gate 期间重启少见但保留)
        if new_off < baseline:
            baseline = 0
            cr2 = console_read(ctx.session_mgr, ctx.session_id, offset=0)
            content = cr2.get("content", "")
            new_off = cr2.get("new_offset", 0)
        baseline = new_off
        m = _CLIENT_READY_RE.search(content)
        if m:
            ready_steamid = m.group(1)
            break

    ctx.console_offset = baseline
    data["ready_steamid"] = ready_steamid

    if not ready_steamid:
        warnings.append(
            f"no PROBE_STATE: client_ready marker within "
            f"{_effective_timeout(ctx, 'join_gate')}s"
        )
        return StageResult(
            ok=False, name="client_join_gate", duration_s=0.0,
            warnings=warnings, data=data,
        )

    ctx.client_ready_steamid = ready_steamid

    # 门禁复检(design §1 内联终审):查 status humans 计数。
    # launch 前已 0 真人(preflight);launch 后 humans==1 = 自有客户端(正常),>1 = 陌生人误入(中止)。
    try:
        screen_send(ctx.session_mgr, ctx.session_id, "status", screen_name=ctx.screen)
        time.sleep(_effective_timeout(ctx, "status_answer"))
        cr3 = console_read(ctx.session_mgr, ctx.session_id, offset=ctx.console_offset)
        ctx.console_offset = cr3.get("new_offset", ctx.console_offset)
        humans = _parse_humans(cr3.get("content", ""))
        data["humans_at_ready"] = humans
        if humans is not None and humans > 1:
            warnings.append(
                f"{humans} humans online after client join — abort "
                f"(stranger joined despite sv_password)"
            )
            return StageResult(
                ok=False, name="client_join_gate", duration_s=0.0,
                warnings=warnings, data=data,
            )
    except Exception as e:  # noqa: BLE001
        warnings.append(f"status recheck failed: {e}")

    return StageResult(
        ok=True, name="client_join_gate", duration_s=0.0,
        warnings=warnings, data=data,
    )


# ---------------------------------------------------------------------------
# G7: client_execute stage — L2 客户端 VGUI probe 下发(设计见 task③ design.md)
# ---------------------------------------------------------------------------

# probe 双区分隔标记:--=== CLIENT === 之上的代码在服务端 execute 执行,
# 之下的代码经 JBPS.RunClientProbe 下发到客户端(G6 异步 ReportResult 回传)。
_CLIENT_SECTION_MARKER = "--=== CLIENT ==="


def _extract_client_section(probe_text: str) -> str:
    """从 probe 文件文本拆出客户端区(--=== CLIENT === 标记之后的代码)。
    无标记 → 返回 None(该 probe 无客户端部分,client_execute skip)。
    """
    idx = probe_text.find(_CLIENT_SECTION_MARKER)
    if idx < 0:
        return None
    return probe_text[idx + len(_CLIENT_SECTION_MARKER):]


def _stage_client_execute(pipeline: Pipeline, ctx: ProbeCtx) -> StageResult:
    """client_execute(G7):L2 join-gate 后,若 probe 含客户端区,
    读已上传的 <probe>_client.lua → lua_run JBPS.RunClientProbe(ply, file.Read(...))
    → collect 阶段等 PROBE: ... client: marker 回传。

    无客户端区 → skip(ok=True + warning)。
    """
    assert ctx.session_mgr is not None and ctx.session_id is not None, "session required"

    # 读本地 probe 文件判断是否有客户端区
    local_probe = PROJECT_ROOT / ctx.probe_file
    try:
        probe_text = local_probe.read_text(encoding="utf-8")
    except OSError as e:
        return StageResult(
            ok=False, name="client_execute", duration_s=0.0,
            warnings=[f"cannot read probe for client section: {e}"], data={},
        )
    client_code = _extract_client_section(probe_text)
    if not client_code:
        return StageResult(
            ok=True, name="client_execute", duration_s=0.0,
            warnings=["no CLIENT section in probe, skip client_execute"], data={},
        )

    # 客户端 probe 代码已由 deploy_client stage 上传为 <probe>.client.lua。
    # 不能用长 lua_run 命令(srcds 控制台按换行/宽度截断 → 路径断行 → Unknown command)。
    # 改:写一个短 wrapper Lua 文件(含 RunClientProbe 调用)→ deploy_client 已上传 →
    # client_execute 只发短 lua_run include("tests/<probe>.client_runner.lua")。
    basename = local_probe.name
    runner_basename = f"{basename}.client_runner.lua"
    client_remote = f"{_REMOTE_PROBE_DIR}/{basename}.client.lua"
    steamid = ctx.client_ready_steamid or ""
    # wrapper 内容(短文件,deploy_client 上传)
    # include 路径相对 lua/(不带 lua/ 前缀)
    inc_runner = f"tests/{runner_basename}"
    cmd = f'lua_run include("{inc_runner}")'
    screen_send(ctx.session_mgr, ctx.session_id, cmd, screen_name=ctx.screen)
    return StageResult(
        ok=True, name="client_execute", duration_s=0.0,
        warnings=[], data={"client_remote": client_remote, "steamid": steamid, "runner": inc_runner, "cmd_len": len(cmd)},
    )


def build_l1_stages(ctx: ProbeCtx, args: argparse.Namespace) -> list[Stage]:
    """构建 L1 八 stage 列表。

    actors feature-flag 默认关(args.actors=False 时仍 append stage,
    但 stage 内部 no-op 返回 ok=True;对称 deploy 的条件 append 但语义不同——
    probe 的 actors 总在序列里,靠 flag 控制 stage 内行为)。
    teardown 用 always_teardown=True(短路也跑,保证清理不漏)。
    """
    stages: list[Stage] = [
        Stage(name="preflight", run=_stage_preflight),
        Stage(name="deploy", run=_stage_deploy),
        Stage(name="deploy_client", run=_stage_deploy_client),
        Stage(name="configure", run=_stage_configure),
        Stage(name="actors", run=_stage_actors),
        Stage(name="execute", run=_stage_execute),
        Stage(name="collect", run=_stage_collect),
        Stage(name="report", run=_stage_report),
        # teardown 永远注册(always_teardown=True,即使 preflight 失败也跑幂等清理)
        Stage(
            name="teardown",
            run=lambda p, c: StageResult(
                ok=True, name="teardown", duration_s=0.0,
                data={"cleanup": "deferred"},
            ),
            teardown=_stage_teardown, always_teardown=True,
        ),
    ]
    return stages


def build_l2_stages(ctx: ProbeCtx, args: argparse.Namespace) -> list[Stage]:
    """构建 L2 stage 序列(design.md §1 L2 + implement.md 3.1)。

    L2 = L1 八 stage 基础上,在 actors 之后、execute 之前插入 launch + join-gate;
    G7:join-gate 后插入 client_execute(客户端 VGUI probe 下发)。
    teardown 扩展(client-teardown)已内置在 _stage_teardown 里(按 ctx.client_launched 门控)。
    门禁语义:launch 前 preflight 已验 0 真人;join-gate 复检 humans>1 中止。
    """
    stages = build_l1_stages(ctx, args)
    result = []
    for s in stages:
        if s.name == "execute":
            result.append(Stage(name="client_launch", run=_stage_client_launch))
            result.append(Stage(name="client_join_gate", run=_stage_client_join_gate))
            result.append(Stage(name="client_execute", run=_stage_client_execute))
        result.append(s)
    return result


# ---------------------------------------------------------------------------
# run 子命令入口(implement 1.1)
# ---------------------------------------------------------------------------


def cmd_run(args: argparse.Namespace) -> int:
    """run 子命令:构造 ProbeCtx + stages → Pipeline.execute() → Report.finalize()。"""
    report = Report(
        op="probe", server="test", mode="",
        json_mode=False, markdown_path=None,
    )
    ctx = ProbeCtx(
        probe_file=args.probe_file,
        actors=bool(args.actors),
        timeout_override=dict(args.timeout_override or {}),
        session_mgr=SessionManager(),
    )
    if getattr(args, "level", "L1") == "L2":
        stages = build_l2_stages(ctx, args)
    else:
        stages = build_l1_stages(ctx, args)
    pipeline = Pipeline(stages=stages, ctx=ctx, report=report)
    ok = pipeline.execute()
    summary = report.finalize(ok, console_excerpt="\n".join(ctx.marker_lines[-50:]))

    verdict = "OK" if ok else "FAIL"
    print()
    print(f"== probe run test [{verdict}] ==")
    print(f"  probe_file: {ctx.probe_file}")
    if ctx.marker_lines:
        print(f"  markers ({len(ctx.marker_lines)}):")
        for ln in ctx.marker_lines[-10:]:
            print(f"    {ln}")
    if ctx.restart_detected:
        print(f"  restart_detected: True")
    return 0 if ok else 1


def cmd_loop(args: argparse.Namespace) -> int:
    """loop 子命令(批次 4):L3 混合管道闭环(manual 默认)。

    design §1 L3 + dispatch_brief Step2-5:
      FAIL → probe_diagnose.diagnose(markers) → 写 .loop_signal.json(含 diagnosis)
           → 主会话 AI 读信号改码 → loop 检测 git 变化重跑 → PASS 止环。
      + D2 慢通道换图(addon 修复 deploy+换图)+ D4 止损(同类 kind 连续 N=3)
      + lint 门禁(E1-E4 阻断,E0 降级)+ git 无变化计失败(A7)。

    人机混合环:orchestrator 每轮:
      1. 检测 git 是否有新改动(AI 在会话内改码后 commit/编辑)
      2. lint 门禁(代码改动时)+ D2 慢通道 deploy(addon 改动时)
      3. 执行+采集(跑 probe)
      4. PASS→写信号止环 exit 0;FAIL→diagnose+写信号+D4 止损
    """
    probe_file = args.probe_file
    max_rounds = args.max_rounds
    round_interval = getattr(args, "round_interval", 15)
    level = getattr(args, "level", "L1")
    same_fail_limit = getattr(args, "same_fail_limit", 3)

    # git 快照基线(首轮前的工作树状态;每轮记录 diff 供回退审计)
    baseline_sha = _git_current_sha()
    print(f"[loop] L3 混合管道闭环启动 — probe={probe_file} max-rounds={max_rounds} "
          f"same-fail-limit={same_fail_limit} baseline={baseline_sha[:8]}")

    # 上一轮 probe 结果(PASS/FAIL/未跑)+ D4 止损状态
    last_verdict: str | None = None
    last_markers: list[str] = []
    last_diagnosis: list[dict] = []
    last_probe_git_hash = _git_file_hash(probe_file)
    same_fail_count = 0
    last_fail_kinds: frozenset[str] | None = None

    for round_num in range(1, max_rounds + 1):
        print(f"\n[loop] === round {round_num}/{max_rounds} ===")

        # w1 等改码:检测 probe 文件或游戏代码是否有新 git 改动
        current_probe_hash = _git_file_hash(probe_file)
        current_sha = _git_current_sha()
        code_changed = current_sha != baseline_sha
        probe_changed = current_probe_hash != last_probe_git_hash

        # 无改动(A7:计 1 轮失败,不直停;达 N 再停)
        if round_num > 1 and not probe_changed and not code_changed:
            print(f"[loop] no git changes since last round (AI 未改码) — counting as failed round "
                  f"({same_fail_count + 1}/{same_fail_limit})")
            signal = {
                "status": "FAIL",
                "round": round_num,
                "probe_file": probe_file,
                "markers": last_markers[-10:],
                "diagnosis": last_diagnosis,
                "verdict": last_verdict or "NO_CHANGE",
                "baseline_sha": baseline_sha,
                "note": "git 无变化(A7):AI 未成功改码,计 1 轮失败",
            }
            _write_loop_signal(signal)
            cur_kinds = (last_fail_kinds if last_fail_kinds is not None
                         else frozenset({"__no_change__"}))
            same_fail_count, stop = _track_same_fail(
                same_fail_count, last_fail_kinds, cur_kinds, same_fail_limit)
            last_fail_kinds = cur_kinds
            print(f"[loop] signal written → {_loop_signal_path()} (主会话 AI 读信号改码)")
            if stop:
                print(f"\n[loop] === STOP: same-fail limit {same_fail_limit} reached "
                      f"(无变化/同类 FAIL 持续 {same_fail_count} 轮) ===")
                print(f"[loop] baseline={baseline_sha[:8]} final={_git_current_sha()[:8]}")
                return 1
            time.sleep(round_interval)
            continue

        last_probe_git_hash = current_probe_hash

        # lint 门禁 + D2 慢通道(仅 code_changed 时:AI 改了代码)
        if code_changed:
            # lint 门禁:auto_fix 改码后、redeploy 前(lua_contract_lint.py --staged)
            lint_ok, e0_only, lint_out = _run_lint_gate()
            if not lint_ok and not e0_only:
                # E1-E4 真违规 → 阻断 redeploy(P2:计 1 轮失败)
                print(f"[loop] LINT_FAIL — E 级违规阻断 redeploy:\n{lint_out[-800:]}")
                signal = {
                    "status": "FAIL",
                    "round": round_num,
                    "probe_file": probe_file,
                    "markers": [],
                    "diagnosis": [],
                    "verdict": "LINT_FAIL",
                    "baseline_sha": baseline_sha,
                    "lint_output": lint_out[-2000:],
                    "note": "lint E1-E4 违规阻断 redeploy,须先修 lint 再进下一轮",
                }
                _write_loop_signal(signal)
                cur_kinds = frozenset({"LINT_FAIL"})
                same_fail_count, stop = _track_same_fail(
                    same_fail_count, last_fail_kinds, cur_kinds, same_fail_limit)
                last_fail_kinds = cur_kinds
                if stop:
                    print(f"\n[loop] === STOP: same-fail limit {same_fail_limit} (LINT_FAIL) ===")
                    return 1
                if round_num < max_rounds:
                    time.sleep(round_interval)
                continue
            elif not lint_ok and e0_only:
                # E0(luajit 不在 PATH)降级跳过:Windows 无 luajit 机器非真违规
                print(f"[loop] lint E0(luajit 不在 PATH)→ 降级跳过(环境缺失,非真违规)")

            # D2 慢通道:addon 类改动(非 probe-only)→ deploy + 换图
            changed_files = _loop_changed_files(baseline_sha, current_sha)
            if _loop_is_slow_path(changed_files, probe_file):
                addon_files = [f for f in changed_files
                               if os.path.normpath(f) != os.path.normpath(probe_file)]
                print(f"[loop] addon code changed ({len(addon_files)} file(s): "
                      f"{', '.join(addon_files[:3])}), D2 慢通道:redeploy+换图")
                dep_ok, dep_out = _loop_deploy_and_changelevel("test")
                if not dep_ok:
                    # verdict=ERROR(基础设施故障)→ 不计同类 FAIL(P3),写信号供人介入
                    print(f"[loop] deploy 失败 — verdict=ERROR,写信号供人介入(不计同类计数)")
                    signal = {
                        "status": "FAIL",
                        "round": round_num,
                        "probe_file": probe_file,
                        "markers": [],
                        "diagnosis": [],
                        "verdict": "ERROR",
                        "baseline_sha": baseline_sha,
                        "note": "D2 慢通道 deploy 失败(基础设施故障,不计同类计数)",
                        "deploy_output": dep_out[-2000:],
                    }
                    _write_loop_signal(signal)
                    if round_num < max_rounds:
                        time.sleep(round_interval)
                    continue
            else:
                print(f"[loop] probe-only change, fast path (no 换图)")
        else:
            print(f"[loop] probe-only change, fast path (no 换图)")

        # w2-w3:执行+采集(复用 L1/L2 run 子命令逻辑)
        run_args = argparse.Namespace(
            probe_file=probe_file,
            actors=getattr(args, "actors", False),
            timeout_override=getattr(args, "timeout_override", []),
            level=level,
        )
        verdict, markers = _loop_run_single_round(run_args, round_num)

        # w4 反馈
        last_verdict = verdict
        last_markers = markers
        print(f"[loop] round {round_num} verdict: {verdict}")
        if markers:
            print(f"[loop] markers ({len(markers)}):")
            for ln in markers[-10:]:
                print(f"  {ln}")

        # PASS → 写信号止环 exit 0
        if verdict == "PASS":
            signal = {
                "status": "PASS",
                "round": round_num,
                "probe_file": probe_file,
                "baseline_sha": baseline_sha,
            }
            _write_loop_signal(signal)
            print(f"\n[loop] === PASS at round {round_num}/{max_rounds} ===")
            print(f"[loop] baseline={baseline_sha[:8]} final={_git_current_sha()[:8]}")
            print(f"[loop] signal written → {_loop_signal_path()}")
            return 0

        # FAIL → diagnose(markers) + 写信号 + D4 止损
        diagnosis = diagnose(markers)
        last_diagnosis = diagnosis
        signal = {
            "status": "FAIL",
            "round": round_num,
            "probe_file": probe_file,
            "markers": markers[-10:],
            "diagnosis": diagnosis,
            "verdict": verdict,
            "baseline_sha": baseline_sha,
        }
        _write_loop_signal(signal)
        print(f"[loop] FAIL — diagnosis ({len(diagnosis)} item(s)) written to {_loop_signal_path()}")
        if diagnosis:
            for d in diagnosis:
                print(f"  [{d['severity']}] {d['kind']}/{d['id']}: {d['direction']}")

        # D4 止损:连续 N 轮同类 anomaly kind 集合
        cur_kinds = (frozenset(d["kind"] for d in diagnosis)
                     if diagnosis else frozenset({"__no_diagnosis__"}))
        same_fail_count, stop = _track_same_fail(
            same_fail_count, last_fail_kinds, cur_kinds, same_fail_limit)
        last_fail_kinds = cur_kinds
        if stop:
            print(f"\n[loop] === STOP: same-fail limit {same_fail_limit} reached "
                  f"(same kind set {sorted(cur_kinds)} for {same_fail_count} rounds) ===")
            print(f"[loop] baseline={baseline_sha[:8]} final={_git_current_sha()[:8]}")
            return 1

        print(f"[loop] AI should edit {probe_file} (or game code) before next round. "
              f"same-fail {same_fail_count}/{same_fail_limit}")
        if round_num < max_rounds:
            print(f"[loop] waiting {round_interval}s for code edits before round {round_num + 1}...")
            time.sleep(round_interval)

    # max-rounds 用尽
    print(f"\n[loop] === STOP at max-rounds={max_rounds} (last verdict: {last_verdict}) ===")
    print(f"[loop] baseline={baseline_sha[:8]} final={_git_current_sha()[:8]}")
    if last_markers:
        print(f"[loop] last markers ({len(last_markers)}):")
        for ln in last_markers[-10:]:
            print(f"  {ln}")
    return 1


def _loop_run_single_round(args: argparse.Namespace, round_num: int) -> tuple[str, list[str]]:
    """跑一轮 L1/L2 execute+collect,返回 (verdict, markers)。

    verdict = "PASS" / "FAIL" / "ERROR"(orchestrator 自身故障如 SSH 断)。
    复用 cmd_run 的 stage 构造逻辑,但不 sys.exit——返回结果供 loop 控制。
    """
    report = Report(op="probe", server="test", mode=f"loop-r{round_num}",
                    json_mode=False, markdown_path=None)
    ctx = ProbeCtx(
        probe_file=args.probe_file,
        actors=bool(args.actors),
        timeout_override=dict(args.timeout_override or []),
        session_mgr=SessionManager(),
    )

    if args.level == "L2":
        stages = build_l2_stages(ctx, args)
    else:
        stages = build_l1_stages(ctx, args)

    pipeline = Pipeline(stages=stages, ctx=ctx, report=report)
    ok = pipeline.execute()

    # 判定 verdict:看 marker 里有没有 PROBE: PASS/FAIL
    markers = list(ctx.marker_lines)
    verdict = "ERROR"
    for ln in reversed(markers):
        m = _PROBE_FINAL_RE.search(ln)
        if m:
            verdict = m.group(1)  # PASS or FAIL
            break
    if verdict == "ERROR" and not ok:
        verdict = "FAIL"

    return verdict, markers


def _git_current_sha() -> str:
    """当前 git HEAD SHA(loop 基线/快照用)。git 不可用时返回空串。"""
    try:
        r = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=5,
            cwd=str(PROJECT_ROOT),
        )
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


def _git_file_hash(filepath: str) -> str:
    """文件的 git blob hash(检测 probe 文件是否改动)。git 不可用或文件未跟踪返回空串。"""
    try:
        r = subprocess.run(
            ["git", "hash-object", filepath],
            capture_output=True, text=True, timeout=5,
            cwd=str(PROJECT_ROOT),
        )
        return r.stdout.strip() if r.returncode == 0 else ""
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------------------
# loop 闭环辅助:信号文件 / lint 门禁 / D2 慢通道 deploy / D4 止损
# (Step2-5, dispatch_brief 改动项 #1)
# ---------------------------------------------------------------------------

def _loop_signal_path() -> Path:
    """``.loop_signal.json`` 路径(PROJECT_ROOT,运行时产物,.gitignore 排除)。

    主会话 AI 每轮读此文件:status=FAIL→按 diagnosis 改码;status=PASS→闭环完成。
    """
    return PROJECT_ROOT / ".loop_signal.json"


def _write_loop_signal(payload: dict) -> Path:
    """写 ``.loop_signal.json``(D1 信号文件,纯函数便于单测)。

    payload 即完整 schema:
    ``{status, round, probe_file, markers[-10:], diagnosis, verdict, baseline_sha}``。
    """
    path = _loop_signal_path()
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _run_lint_gate() -> tuple[bool, bool, str]:
    """lint 门禁:跑 ``lua_contract_lint.py --staged``(E1-E4 阻断,E0 降级)。

    返回 ``(passed, e0_only, output)``:
    - passed:lint 通过(exit 0)。
    - e0_only:失败但全部为 E0(luajit 不在 PATH,环境缺失→降级跳过不阻断)。
    - output:原始 stdout+stderr(含 ``[E0]``/``[E1]``/.. 行,供信号记录)。

    Windows 无 luajit 机器不能每轮假阳性:用 ``[E0]`` 标签区分环境缺失 vs 真违规
    (lua_contract_lint.py:5-17 契约;E0=W0 升级,见 escalate_w0_staged :329-340)。
    """
    lint_script = _TOOLS_DIR / "lua_contract_lint.py"
    try:
        r = subprocess.run(
            [sys.executable, str(lint_script), "--staged"],
            capture_output=True, text=True, timeout=60,
            cwd=str(PROJECT_ROOT),
        )
    except Exception:  # noqa: BLE001 — 门禁自身故障,保守阻断
        return False, False, ""
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode == 0:
        return True, False, out
    # 解析 E 级 finding 区分 E0(环境) vs E1-E4(真违规)
    e_tags = re.findall(r"\[E\d\]", out)
    has_e0 = "[E0]" in e_tags
    has_real_e = any(t != "[E0]" for t in e_tags)
    return False, (has_e0 and not has_real_e), out


def _loop_changed_files(baseline_sha: str, current_sha: str) -> list[str]:
    """git diff --name-only baseline..current(检测 addon 类改动)。git 不可用返空。"""
    if not baseline_sha or not current_sha or baseline_sha == current_sha:
        return []
    try:
        r = subprocess.run(
            ["git", "diff", "--name-only", f"{baseline_sha}..{current_sha}"],
            capture_output=True, text=True, timeout=10,
            cwd=str(PROJECT_ROOT),
        )
    except Exception:  # noqa: BLE001
        return []
    if r.returncode != 0:
        return []
    return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]


def _loop_is_slow_path(changed_files: list[str], probe_file: str) -> bool:
    """D2:判定慢通道(改了 addon/游戏代码,非 probe-only)。"""
    probe_norm = os.path.normpath(probe_file)
    return any(os.path.normpath(f) != probe_norm for f in changed_files)


def _loop_deploy_and_changelevel(target: str = "test") -> tuple[bool, str]:
    """D2 慢通道:subprocess 调 ``deploy_orchestrator.py deploy``(换图默认行为 :104)。

    testserver-only(target 写死 test);deploy_orchestrator 自带安全门(prod dry-run-only 硬挡)。
    返回 ``(ok, output)``。
    """
    orch = _TOOLS_DIR / "deploy_orchestrator.py"
    cmd = [sys.executable, str(orch), "deploy",
           "--target", target, "--apply", "--yes", "--json"]
    print(f"[loop] D2 慢通道 redeploy+换图: {' '.join(cmd)}")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                           cwd=str(PROJECT_ROOT))
    except Exception as e:  # noqa: BLE001
        return False, f"deploy_orchestrator 异常: {e}"
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        print(f"[loop] deploy_orchestrator FAILED (exit {r.returncode}):\n{out[-500:]}")
    return r.returncode == 0, out


def _track_same_fail(count: int, prev_kinds, cur_kinds, limit: int) -> tuple[int, bool]:
    """D4 止损:连续同类 anomaly kind 集合计数。

    prev_kinds/cur_kinds 为 ``frozenset[str]``(kind 集合)。prev 为 None(首轮/类型变化)
    → 重置为 1;与 prev 相同 → 递增;达 limit → should_stop=True。
    """
    if prev_kinds is not None and cur_kinds == prev_kinds:
        new_count = count + 1
    else:
        new_count = 1
    return new_count, new_count >= limit


# ---------------------------------------------------------------------------
# argparse 主入口
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """构建 ``run``/``loop`` 子命令 argparse。"""
    parser = argparse.ArgumentParser(
        prog="python tools/probe_orchestrator.py",
        description="Headless server probe orchestrator — L1 无头服务端 probe 一键编排(testserver-only)",
    )
    sub = parser.add_subparsers(dest="command", help="子命令")

    # ---- run ----
    run = sub.add_parser("run", help="一键跑 L1 probe(部署→配置→执行→采集→报告)")
    run.add_argument("probe_file", help='本地 probe 文件仓库相对路径(如 "tests/foo_probe.lua")')
    run.add_argument("--level", choices=["L1", "L2"], default="L1",
                     help="测试级别: L1=无头服务端(默认) / L2=自动拉客户端(launch+join-gate)")
    run.add_argument("--actors", action="store_true",
                     help="开启 actors feature-flag(CreateNextBot 傀儡;默认关,R4 校准)")
    run.add_argument("--timeout-override", action="append", default=[],
                     metavar="KEY=SEC",
                     help="覆盖超时配置(如 ssh_connect=10;可重复)")
    run.set_defaults(func=cmd_run)

    # ---- loop(批次 4:L3 闭环)----
    lp = sub.add_parser("loop", help="L3 probe 闭环 loop(人机混合:AI改码→部署→执行→反馈→循环)")
    lp.add_argument("probe_file", help="本地 probe 文件仓库相对路径")
    lp.add_argument("--max-rounds", type=int, default=5, dest="max_rounds",
                    help="最大循环轮数(默认 5)")
    lp.add_argument("--level", choices=["L1", "L2"], default="L1",
                    help="测试级别: L1=无头(默认) / L2=自动拉客户端")
    lp.add_argument("--round-interval", type=int, default=15, dest="round_interval",
                    help="轮间等待秒数(等 AI 改码;默认 15)")
    lp.add_argument("--same-fail-limit", type=int, default=3, dest="same_fail_limit",
                    help="D4 止损:同类 anomaly kind 集合连续 N 轮停环(默认 3)")
    lp.add_argument("--actors", action="store_true",
                    help="开启 actors feature-flag")
    lp.add_argument("--timeout-override", action="append", default=[],
                    metavar="KEY=SEC", help="覆盖超时配置(可重复)")
    lp.set_defaults(func=cmd_loop)

    return parser


def _parse_timeout_overrides(raw: list[str]) -> dict[str, int]:
    """把 ``["ssh_connect=10", "probe_final=90"]`` 解析为 dict。"""
    out: dict[str, int] = {}
    for item in raw:
        if "=" not in item:
            continue
        k, v = item.split("=", 1)
        try:
            out[k.strip()] = int(v.strip())
        except ValueError:
            continue
    return out


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if not getattr(args, "command", None):
        parser.print_help()
        return 2
    # timeout_override list → dict(在 cmd_run 之前规范化)
    if hasattr(args, "timeout_override") and isinstance(args.timeout_override, list):
        args.timeout_override = _parse_timeout_overrides(args.timeout_override)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
