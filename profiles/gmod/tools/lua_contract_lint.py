#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lua_contract_lint.py — GMod Lua 契约静态检查（gmod-guardrails G2/G6/G9 配套工具）

Generic GMod edition. Project-specific paths/lists are configurable via env:

  GMOD_SCAN_DIRS      comma-separated dirs to index for definitions (default: gamemodes,addons)
  GMOD_REPORT_DIRS    comma-separated dirs to report issues in (default: gamemodes,addons)
  GMOD_ADDON_PREFIX   comma-separated addon-name prefixes you own (default: empty = all addons)
  GMOD_CORE_FILES     comma-separated repo-relative core-file list (default: standard gamemode core)
                      set to empty string to disable E4 core-touch checks

检查项（E = 错误，exit 1 阻断提交；W = 警告，仅打印）：
  E0 noluajit     --staged 模式下 luajit 不在 PATH（门禁拒绝静默放行；全量模式仅 W0）
  E1 syntax       GLua→Lua5.1 转换后 luajit loadfile 编译（不执行）
  E2 crossfile    跨文件调用 file-local 函数（运行时得 nil → attempt to call a nil value）
  E4 coretouch    --staged 模式下触碰 G1 核心文件名单（GMOD_ALLOW_CORE=1 降 W6）
  W1 hookadd      子模式目录（gamemodes/*/gamemodes/**）内裸 hook.Add（应 GM.HookGamemode）
  W2 nativetimer  gamemodes/** 内原生 timer.Simple/Create（应 GM:Timer*）
  W3 goto         goto / ::label::（LuaJIT 支持，MoonScript 产物存量豁免——项目约定禁用，仅警告）
  W5 nettrio      net.Start/net.Receive 频道名无对应 util.AddNetworkString（G2#8，全量视角）[DEPRECATED: 迁移到 glua_test net_unpaired,见 B5-3]
  W7 loadchain    子模式 shared.lua 含 AddCSLuaFile(cl_init) 却无客户端 include 路径
                  （AddCSLuaFile 在客户端是 no-op，cl_init 永不执行——gang-war P0 同类）
  W8 surfacelang  surface.DrawText/GetTextSize 直接喂 _T（_T 可能返 table，约定用 _C）

环境变量：TRELLIS_GATES_OFF=1 停用新增 E0/E4（降回 W 级）；GMOD_ALLOW_CORE=1 仅放行 G1 触碰（E4→W6）。

用法：
  python tools/lua_contract_lint.py                 # 全量扫描默认范围
  python tools/lua_contract_lint.py a.lua b.lua     # 只报告指定文件（E2 定义索引仍全量建）
  python tools/lua_contract_lint.py --staged        # 只报告 git 暂存区中的 .lua（pre-commit 用）
  python tools/lua_contract_lint.py --selftest      # 自检（构造跨文件 local 调用场景验证 E2）

注意：校验只用 loadfile 编译，严禁 luajit -b/-bl（会覆写源文件，见项目 memory）。
"""

import fnmatch
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _env_list(name, default):
    v = os.environ.get(name)
    if v is None:
        return list(default)
    return [p.strip() for p in v.split(",") if p.strip()]


# 定义索引范围：所有 Lua（含第三方 addon——它们定义的全局是我们调用的合法目标）
DEF_SCAN_DIRS = _env_list("GMOD_SCAN_DIRS", ["gamemodes", "addons"])
# 报告范围：只对我们维护的代码报告问题
REPORT_DIRS = _env_list("GMOD_REPORT_DIRS", ["gamemodes", "addons"])
REPORT_ADDON_PREFIX = tuple(_env_list("GMOD_ADDON_PREFIX", []))  # 空 = 所有 addon 均视为维护

# G1 核心文件保护名单（与 .trellis/spec/guides/gmod-guardrails.md G1 代码块逐字一致）
# --staged 模式下触碰 → E4 阻断；GMOD_ALLOW_CORE=1 / TRELLIS_GATES_OFF=1 → 降 W6
# 默认为标准 GMod gamemode 核心文件 glob（按你的 gamemode 目录调整，或设 GMOD_CORE_FILES）
_GMOD_CORE_DEFAULT = "gamemodes/*/gamemode/shared.lua,gamemodes/*/gamemode/init.lua,gamemodes/*/gamemode/cl_init.lua,gamemodes/*/gamemode/sv_hooks.lua"
G1_CORE_FILES = tuple(_env_list("GMOD_CORE_FILES", _GMOD_CORE_DEFAULT.split(",")))

# Lua 5.1 标准库 + GMod/GLua 常见全局（E2 永不标记这些名字）
BUILTINS = set("""
assert collectgarbage dofile error getfenv getmetatable ipairs load loadfile
loadstring module next pairs pcall print rawequal rawget rawset require select
setfenv setmetatable tonumber tostring type unpack xpcall
Vector Angle Color Matrix Entity Player IsValid IsEntity isfunction istable
isstring isnumber isbool isvector isangle ismatrix isentity ispanel IsColor
CurTime SysTime RealTime FrameTime UnPredictedCurTime
include AddCSLuaFile CompileString CompileFile RunString RunConsoleCommand
ErrorNoHalt ErrorNoHaltWithStack Error Msg MsgC MsgN PrintMessage PrintTable
SafeRemoveEntity SafeRemoveEntityDelayed SortedPairs SortedPairsByValue
SortedPairsByMemberValue RandomPairs table_Copy tobool Either Lerp LerpVector
LerpAngle TimedSin TimedCos math_Clamp ScrW ScrH ScreenScale LocalPlayer
GetConVar GetConVarNumber GetConVarString CreateConVar CreateClientConVar
GetGlobalBool GetGlobalString GetGlobalInt GetGlobalFloat GetGlobalEntity
SetGlobalBool SetGlobalString SetGlobalInt SetGlobalFloat SetGlobalEntity
hook net util table string math player team ents game timer file vgui draw
surface render cam derma Derma_Or DermaMenu Material ParticleEffect
EmitSound LocalToWorld WorldToLocal TraceLine FindMetaTable DamageInfo
EffectData ProtectedCall isnan
GetGMBool SetGMBool GetGMString SetGMString GetGMFloat SetGMFloat GetGMInt
SetGMInt GetGMEntity SetGMEntity LANG
""".split())


# ---------------------------------------------------------------- scanner ---

def scan(src):
    """单遍扫描 GLua 源码。

    返回 (stripped, converted):
      stripped  — 注释与字符串内容替换为空格（保留引号与换行），供正则分析
      converted — GLua 语法转换为标准 Lua 5.1（仅在代码态转换），供 luajit 编译
    """
    n = len(src)
    stripped = []
    converted = []
    i = 0
    CODE, LINEC, BLOCKC, SSTR, LSTR = 0, 1, 2, 3, 4
    state = CODE
    quote = ""      # 单行字符串的引号字符
    level = 0       # 长括号等号层级
    glua_block = False  # 当前块注释是 /* */ 形态

    def emit(s_ch, c_ch):
        stripped.append(s_ch)
        converted.append(c_ch)

    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""

        if state == CODE:
            if ch == "-" and nxt == "-":
                # 长注释 --[[ / --[=[
                m = re.match(r"--\[(=*)\[", src[i:])
                if m:
                    level = len(m.group(1))
                    state = BLOCKC
                    glua_block = False
                    pad = len(m.group(0))
                    emit(" " * pad, src[i:i + pad])
                    i += pad
                    continue
                state = LINEC
                emit("  ", "--")
                i += 2
                continue
            if ch == "/" and nxt == "/":           # GLua 行注释
                state = LINEC
                emit("  ", "--")
                i += 2
                continue
            if ch == "/" and nxt == "*":           # GLua 块注释
                state = BLOCKC
                glua_block = True
                emit("  ", "--[==========[")       # 罕见等号层级，避免与内容撞车
                i += 2
                continue
            if ch in "'\"":
                state = SSTR
                quote = ch
                emit(ch, ch)
                i += 1
                continue
            m = re.match(r"\[(=*)\[", src[i:]) if ch == "[" else None
            if m:
                level = len(m.group(1))
                state = LSTR
                pad = len(m.group(0))
                emit(src[i:i + pad], src[i:i + pad])
                i += pad
                continue
            # GLua 运算符转换（仅代码态）
            if ch == "!" and nxt == "=":
                stripped.append("~=")
                converted.append("~=")
                i += 2
                continue
            if ch == "!":
                stripped.append("! ")              # stripped 保字符数即可
                converted.append(" not ")
                i += 1
                continue
            if ch == "&" and nxt == "&":
                stripped.append("&&")
                converted.append(" and ")
                i += 2
                continue
            if ch == "|" and nxt == "|":
                stripped.append("||")
                converted.append(" or ")
                i += 2
                continue
            # GLua `continue` 关键字（标准 LuaJIT 无），仅为编译通过替换为空语句
            if (ch == "c" and src.startswith("continue", i)
                    and (i == 0 or not (src[i - 1].isalnum() or src[i - 1] == "_"))
                    and (i + 8 >= n or not (src[i + 8].isalnum() or src[i + 8] == "_"))):
                stripped.append("continue")
                converted.append("do end  ")
                i += 8
                continue
            emit(ch, ch)
            i += 1
            continue

        if state == LINEC:
            if ch == "\n":
                state = CODE
                emit("\n", "\n")
            else:
                emit(" ", ch)
            i += 1
            continue

        if state == BLOCKC:
            if glua_block:
                if ch == "*" and nxt == "/":
                    state = CODE
                    emit("  ", "]==========]")
                    i += 2
                    continue
            else:
                m = re.match(r"\](=*)\]", src[i:])
                if m and len(m.group(1)) == level:
                    state = CODE
                    pad = len(m.group(0))
                    emit(" " * pad, src[i:i + pad])
                    i += pad
                    continue
            emit("\n" if ch == "\n" else " ", ch)
            i += 1
            continue

        if state == SSTR:
            if ch == "\\":
                emit("  ", src[i:i + 2])
                i += 2
                continue
            if ch == quote:
                state = CODE
                emit(ch, ch)
            elif ch == "\n":                       # 容错：未闭合字符串
                state = CODE
                emit("\n", "\n")
            else:
                emit(" ", ch)
            i += 1
            continue

        if state == LSTR:
            m = re.match(r"\](=*)\]", src[i:])
            if m and len(m.group(1)) == level:
                state = CODE
                pad = len(m.group(0))
                emit(src[i:i + pad], src[i:i + pad])
                i += pad
                continue
            emit("\n" if ch == "\n" else " ", ch)
            i += 1
            continue

    return "".join(stripped), "".join(converted)


# ------------------------------------------------------------- E2 索引层 ---

RE_LOCAL_FUNC = re.compile(r"\blocal\s+function\s+([A-Za-z_]\w*)")
RE_LOCAL_DECL = re.compile(r"\blocal\s+([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*)")
RE_GLOBAL_FUNC = re.compile(r"(?<![\w.:])function\s+([A-Za-z_]\w*)\s*\(")
RE_ASSIGN = re.compile(r"(?:^|[^\w.:\]])([A-Za-z_]\w*)\s*=(?![=>])", re.M)
RE_ASSIGN_FUNC = re.compile(r"(?:^|[^\w.:\]])([A-Za-z_]\w*)\s*=\s*function\b", re.M)
RE_SELF_CACHE = re.compile(r"\blocal\s+([A-Za-z_]\w*)\s*=\s*\1\b")
RE_CALL = re.compile(r"(?<![\w.:'\"\]])([A-Za-z_]\w*)\s*\(")


def index_file(stripped):
    """提取单文件的 local 名、file-local 函数定义、全局定义、自缓存名。"""
    local_names = set()
    for m in RE_LOCAL_DECL.finditer(stripped):
        for name in re.split(r"\s*,\s*", m.group(1)):
            if name != "function":      # `local function X` 由 RE_LOCAL_FUNC 处理
                local_names.add(name)
    local_funcs = set(RE_LOCAL_FUNC.findall(stripped))
    local_names |= local_funcs
    assigned_funcs = set(RE_ASSIGN_FUNC.findall(stripped))
    # file-local 函数：local function X，或 local 前置声明 + 本文件内 X = function
    file_local_funcs = local_funcs | (local_names & assigned_funcs)

    global_defs = set()
    for m in RE_GLOBAL_FUNC.finditer(stripped):
        name = m.group(1)
        # `local function X(` 的 X 也会被 RE_GLOBAL_FUNC 捕到，排除
        if name not in local_funcs:
            global_defs.add(name)
    for m in RE_ASSIGN.finditer(stripped):
        name = m.group(1)
        if name not in local_names:
            global_defs.add(name)

    self_cache = set(RE_SELF_CACHE.findall(stripped))
    return local_names, file_local_funcs, global_defs, self_cache


# --------------------------------------------------------------- 检查实现 ---

def check_syntax(path, converted, findings):
    """E1: luajit 编译（loadfile，不执行；严禁 -b）。"""
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(suffix=".lua")
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(converted)
        tmp_lua = tmp.replace("\\", "/")
        r = subprocess.run(
            ["luajit", "-e",
             "local ok,err=loadfile('%s') "
             "if ok then os.exit(0) else io.stderr:write(tostring(err)) os.exit(1) end" % tmp_lua],
            capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            msg = (r.stderr or r.stdout or "").strip().replace(tmp_lua, path)
            findings.append(("E1", path, 0, "语法错误: %s" % msg))
    except FileNotFoundError:
        findings.append(("W0", path, 0, "luajit 不在 PATH，跳过语法检查"))
    except Exception as e:  # noqa: BLE001 — 门禁工具自身不许炸
        findings.append(("W0", path, 0, "语法检查异常: %s" % e))
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


def check_goto(path, stripped, findings):
    """W3: goto——LuaJIT 能跑，但 CLAUDE.md 约定禁用（可读性/可移植性）。"""
    for m in re.finditer(r"\bgoto\s+[A-Za-z_]", stripped):
        line = stripped.count("\n", 0, m.start()) + 1
        findings.append(("W3", path, line, "goto——项目约定禁用（CLAUDE.md Lua 版本约束）"))


def check_conventions(path, stripped, findings):
    rel = path.replace("\\", "/")
    if "/gamemode/gamemodes/" in rel:
        for m in re.finditer(r"\bhook\.Add\s*\(", stripped):
            line = stripped.count("\n", 0, m.start()) + 1
            findings.append(("W1", path, line,
                             "子模式内裸 hook.Add——切模式后泄漏，应使用 GM.HookGamemode（G2#1）"))
    if "/gamemode/" in rel:
        for m in re.finditer(r"\btimer\.(Simple|Create)\s*\(", stripped):
            line = stripped.count("\n", 0, m.start()) + 1
            findings.append(("W2", path, line,
                             "gamemode 内原生 timer.%s——跨回合存活，应使用 GM:Timer/GM:TimerSimple（G2#2）"
                             % m.group(1)))


def escalate_w0_staged(findings):
    """E0: --staged 模式下 luajit 缺失（W0）升级为 E0，拒绝静默放行。

    全量模式维持 W0 仅警告；TRELLIS_GATES_OFF=1 时豁免（降回 W0）。
    """
    if os.environ.get("TRELLIS_GATES_OFF") == "1":
        return
    for sev, path, _line, msg in list(findings):
        if sev == "W0" and msg.startswith("luajit 不在 PATH"):
            findings.append(("E0", path, 0,
                             "luajit 不在 PATH，staged 门禁拒绝放行（全量模式仅警告）"))
            return


def check_g1_touch(staged_paths, findings):
    """E4: --staged 模式下触碰 G1 核心文件名单（gmod-guardrails G1，默认禁改）。

    GMOD_ALLOW_CORE=1 或 TRELLIS_GATES_OFF=1 → 降 W6 并提示触碰声明义务。
    仅 --staged 模式调用（全量扫描时名单文件必然在报告集，会永远报错）。

    G1_CORE_FILES 支持字面路径与 fnmatch glob（如 gamemodes/*/gamemode/shared.lua）。
    """
    allow = (os.environ.get("GMOD_ALLOW_CORE") == "1"
             or os.environ.get("TRELLIS_GATES_OFF") == "1")
    for p in staged_paths:
        try:
            rel = os.path.relpath(p, ROOT).replace("\\", "/")
        except ValueError:  # Windows: 不同盘符（如 selftest 临时目录）
            continue
        if any(fnmatch.fnmatch(rel, pat) for pat in G1_CORE_FILES):
            if allow:
                findings.append(("W6", p, 0,
                                 "触碰 G1 核心文件（已放行）——implement.md 须含「核心文件触碰声明」"
                                 "（gmod-guardrails G1）"))
            else:
                findings.append(("E4", p, 0,
                                 "触碰 G1 核心文件名单——默认禁改；确需修改：implement.md 写"
                                 "「核心文件触碰声明」后 GMOD_ALLOW_CORE=1 放行（gmod-guardrails G1）"))


RE_W7_ADDCS = re.compile(r"AddCSLuaFile\([^)]*cl_init")
RE_W7_CLIENT = re.compile(r"(?:AddCLLuaFile|include)\([^)]*cl_init")


def check_submode_loadchain(path, src, findings):
    """W7: 子模式 shared.lua 加载链（批次8 S3）——AddCSLuaFile 只把文件下发到
    客户端，在客户端执行流里是 no-op；若全文无客户端 include 路径，cl_init
    永不执行（gang-war P0 事故同类）。W 级观察期，不改 exit code。

    正确范例：normal/shared.lua:29 ``AddCLLuaFile("cl_init.lua")``（封装见
    gamemode/shared.lua:171/:174——服务端=AddCSLuaFile、客户端=include）；
    或 zombiefd/shared.lua:11 ``include((SERVER and "init" or "cl_init")..".lua")``
    三元拼接。必须扫原始 src（stripped 已把字符串内容抹空，路径是字面量）。
    """
    rel = path.replace("\\", "/")
    if not re.search(r"gamemode/gamemodes/[^/]+/shared\.lua$", rel):
        return
    m = RE_W7_ADDCS.search(src)
    if not m:
        return
    if RE_W7_CLIENT.search(src):
        return
    line = src.count("\n", 0, m.start()) + 1
    findings.append(("W7", path, line,
                     "AddCSLuaFile(cl_init) 无客户端 include 路径——AddCSLuaFile 在客户端是 "
                     "no-op，cl_init 永不执行；正确写法：AddCLLuaFile(\"cl_init.lua\")"
                     "（normal/shared.lua:29）或三元 include（zombiefd/shared.lua:11）"))


RE_W8_SURFACE_T = re.compile(r"surface\.(DrawText|GetTextSize)\(\s*_T\s*\(")


def check_surface_lang(path, stripped, findings):
    """W8: surface 文本 API 直接喂 _T（批次12，R6 Bug8 同类）。

    _T 服务端必返 table（sh_lang.lua:85 延迟翻译载体）；客户端随条目形态——
    纯字符串条目 :43 返 string，含 Color/表条目 :39-41/:46-80 返 table，
    返回类型不可依赖。surface.DrawText/GetTextSize 需要 string，约定一律用
    _C（:93-102 恒返 string）。契约见 wiki [[lang-system]]。

    扫 stripped：W8 目标全是代码 token（字符串内容已抹空、注释已抹空，零误报源）；
    扫原始 src 反而把注释掉的代码报出来——坑 4"扫 src"教训只适用于 W5/W7 那种
    目标在字符串字面量**内**的检查。W 级不阻断，不改 exit code。
    """
    for m in RE_W8_SURFACE_T.finditer(stripped):
        line = stripped.count("\n", 0, m.start()) + 1
        findings.append(("W8", path, line,
                         "surface.%s 直接喂 _T——_T 服务端必返 table（sh_lang.lua:85），"
                         "客户端随条目形态可能返 table（:39-41/:46-80）；surface 需 string，"
                         "约定一律用 _C。契约见 wiki [[lang-system]]" % m.group(1)))


RE_NET_ADD = re.compile(r"""util\.AddNetworkString\(\s*["']([^"']+)""")
RE_NET_START = re.compile(r"""net\.Start\(\s*["']([^"']+)""")
RE_NET_RECEIVE = re.compile(r"""net\.Receive\(\s*["']([^"']+)""")


def check_net_trio(file_srcs, report_files, findings):
    """W5: net 三件套比对（G2#8）——net.Start / net.Receive 的频道名
    必须有对应 util.AddNetworkString。W 级不阻断（先观察误报率）。

    模式同 check_crossfile：AddNetworkString 全量索引（别的文件注册的频道
    是合法目标），但只对 report_files 内的 Start/Receive 出现点报告。
    必须扫原始 src：stripped 已把字符串内容抹成空格，频道名是字符串字面量。

    DEPRECATED (B5-3, task 07-16-glua-sim-engine): net 配对检查已迁移到 glua_test
    (tools/glua_test, anomaly type `net_unpaired`)。glua_test 能看到真实 net 调用流
    (Start/Receive/AddNetworkString + realm),比本静态 regex 规则更准。本函数保留供
    双跑期对照,新代码应消费 glua_sim_runner.run_glua_sim() 的 report;待 glua_test
    在 trellis-check 稳定后,本 W5 规则将被移除。迁移依据见
    .trellis/tasks/07-16-glua-sim-engine/research/evidence-pack.md。
    """
    report_set = set(report_files)
    adds, starts, receives = {}, {}, {}
    for path, src in file_srcs.items():
        for regex, bucket in ((RE_NET_ADD, adds), (RE_NET_START, starts),
                              (RE_NET_RECEIVE, receives)):
            for m in regex.finditer(src):
                bucket.setdefault(m.group(1), []).append(path)
    for label, bucket in (("net.Start", starts), ("net.Receive", receives)):
        for name in sorted(set(bucket) - set(adds)):
            hit = [p for p in bucket[name] if p in report_set]
            if hit:
                findings.append(("W5", hit[0], 0,
                                 "%s(\"%s\") 无对应 util.AddNetworkString——G2#8 net 三件套不齐"
                                 % (label, name)))


def check_crossfile(report_files, indexes, findings):
    """E2: 调用点的名字，在全仓只存在别的文件里的 file-local 函数定义。"""
    all_global_defs = set(BUILTINS)
    all_self_cache = set()
    local_func_owners = {}  # name -> [files]
    for path, entry in indexes.items():
        if path.endswith("::stripped"):
            continue
        _, flf, gdefs, cache = entry
        all_global_defs |= gdefs
        all_self_cache |= cache
        for name in flf:
            local_func_owners.setdefault(name, []).append(path)

    for path in report_files:
        if path not in indexes:
            continue
        local_names, own_flf, _, _ = indexes[path]
        stripped = indexes[path + "::stripped"]
        for m in RE_CALL.finditer(stripped):
            name = m.group(1)
            if (name in local_names or name in own_flf
                    or name in all_global_defs or name in all_self_cache):
                continue
            # 排除 function 定义处：`function X(`
            head = stripped[max(0, m.start() - 12):m.start()]
            if re.search(r"\bfunction\s*$", head):
                continue
            owners = [f for f in local_func_owners.get(name, []) if f != path]
            if owners:
                line = stripped.count("\n", 0, m.start()) + 1
                def _rel(f):
                    try:
                        return os.path.relpath(f, ROOT)
                    except ValueError:
                        return f
                rels = sorted(set(_rel(f) for f in owners))
                # 调用点前两行内存在 `if NAME` / `NAME and` 守卫 → 不会崩,
                # 但 then 分支是永远走不到的死代码,降级为警告
                lines_arr = stripped.split("\n")
                ctx = "\n".join(lines_arr[max(0, line - 3):line])
                guarded = re.search(r"\bif\s+%s\b|\b%s\s+(and|then)\b" % (name, name), ctx)
                sev = "W4" if guarded else "E2"
                extra = "（有 nil 守卫不会崩，但该分支永远不执行）" if guarded else ""
                findings.append((sev, path, line,
                                 "调用 %s() —— 该函数仅以 file-local 形式定义于 %s，跨文件取到 nil%s"
                                 % (name, ", ".join(rels), extra)))


# ------------------------------------------------------------------- 驱动 ---

def collect_lua(dirs):
    out = []
    seen = set()
    for d in dirs:
        base = os.path.join(ROOT, d)
        for dirpath, _, names in os.walk(base):
            for fn in names:
                if fn.endswith(".lua"):
                    p = os.path.normpath(os.path.join(dirpath, fn))
                    if p not in seen:
                        seen.add(p)
                        out.append(p)
    return out


def is_ours(path):
    rel = os.path.relpath(path, ROOT).replace("\\", "/")
    if rel.startswith("gamemodes/"):
        return True
    if rel.startswith("addons/"):
        sub = rel.split("/", 2)[1].lower()
        return sub.startswith(REPORT_ADDON_PREFIX)
    return False


def staged_files():
    r = subprocess.run(["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"],
                       capture_output=True, text=True, cwd=ROOT)
    return [os.path.normpath(os.path.join(ROOT, p)) for p in r.stdout.splitlines()
            if p.endswith(".lua") and os.path.exists(os.path.join(ROOT, p))]


def selftest():
    with tempfile.TemporaryDirectory() as td:
        a = os.path.join(td, "a.lua")
        b = os.path.join(td, "b.lua")
        with open(a, "w", encoding="utf-8") as f:
            f.write("local Hidden\nlocal function Secret() end\n"
                    "Hidden = function() end\nGlobalOk = function() end\n"
                    "local IsValid = IsValid\n")
        with open(b, "w", encoding="utf-8") as f:
            f.write("Secret()\nHidden()\nGlobalOk()\nIsValid(nil)\n"
                    "// glua comment\nlocal x = 1 != 2 && true || false\n"
                    "local s = \"Secret() in string\"\n")
        idx = {}
        for p in (a, b):
            src = open(p, encoding="utf-8").read()
            stripped, converted = scan(src)
            idx[p] = index_file(stripped)
            idx[p + "::stripped"] = stripped
        findings = []
        check_crossfile([a, b], idx, findings)
        names = sorted(set(f[3].split("(")[0].split()[-1] for f in findings if f[0] == "E2"))
        assert any("Secret" in f[3] for f in findings), "应检出 Secret"
        assert any("Hidden" in f[3] for f in findings), "应检出 Hidden（前置声明形态）"
        assert not any("GlobalOk" in f[3] for f in findings), "全局函数误报"
        assert not any("IsValid" in f[3] for f in findings), "自缓存/内建误报"
        assert not any("in string" in f[3] for f in findings), "字符串内容误报"
        src_b = open(b, encoding="utf-8").read()
        _, conv = scan(src_b)
        assert "not " not in conv.split("\n")[0], "注释行不应被转换"
        assert "~=" in conv and " and " in conv and " or " in conv, "GLua 运算符转换失败"

        # --- G1 触碰（E4 / GMOD_ALLOW_CORE 降级 W6）+ E0 staged luajit 缺失 ---
        saved = {k: os.environ.pop(k, None)
                 for k in ("GMOD_ALLOW_CORE", "TRELLIS_GATES_OFF")}
        try:
            # 用 G1_CORE_FILES 里的第一条构造一个匹配核心文件名的测试路径。
            # G1 列表可能含 glob（gamemodes/*/gamemode/shared.lua），把 * 替换为具体占位。
            _core_rel = G1_CORE_FILES[0] if G1_CORE_FILES else "gamemodes/_selftest/gamemode/shared.lua"
            _core_rel = _core_rel.replace("*", "_selftest")
            g1_path = os.path.normpath(os.path.join(ROOT, _core_rel))
            os.makedirs(os.path.dirname(g1_path), exist_ok=True)
            with open(g1_path, "w", encoding="utf-8") as _fh:
                _fh.write("-- selftest g1 touch\n")
            fg = []
            check_g1_touch([g1_path], fg)
            assert any(x[0] == "E4" for x in fg), "G1 触碰应报 E4"
            os.environ["GMOD_ALLOW_CORE"] = "1"
            fg = []
            check_g1_touch([g1_path], fg)
            assert any(x[0] == "W6" for x in fg), "GMOD_ALLOW_CORE=1 应降 W6"
            assert not any(x[0] == "E4" for x in fg), "GMOD_ALLOW_CORE=1 不应再报 E4"
            os.environ.pop("GMOD_ALLOW_CORE", None)
            fg = []
            check_g1_touch([a], fg)
            assert not fg, "非 G1 文件误报"

            # E0：staged 模式 luajit 缺失升级（直接喂 W0 finding，免 monkeypatch PATH）
            fe = [("W0", "x.lua", 0, "luajit 不在 PATH，跳过语法检查")]
            escalate_w0_staged(fe)
            assert any(x[0] == "E0" for x in fe), "staged + 无 luajit 应升 E0"
            os.environ["TRELLIS_GATES_OFF"] = "1"
            fe = [("W0", "x.lua", 0, "luajit 不在 PATH，跳过语法检查")]
            escalate_w0_staged(fe)
            assert not any(x[0] == "E0" for x in fe), "TRELLIS_GATES_OFF=1 应维持 W0"
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v
                else:
                    os.environ.pop(k, None)
            # 清理 selftest 临时核心文件
            try:
                os.remove(g1_path)
            except OSError:
                pass

        # --- W5 net 三件套 ---
        net_srcs = {
            "f1.lua": 'util.AddNetworkString("Chan")\nnet.Start("Chan")\n',
            "f2.lua": 'net.Start("Orphan")\nnet.Receive("Lonely", function() end)\n',
        }
        fn = []
        check_net_trio(net_srcs, list(net_srcs), fn)
        assert any(x[0] == "W5" and "Orphan" in x[3] for x in fn), "net.Start 缺角应报 W5"
        assert any(x[0] == "W5" and "Lonely" in x[3] for x in fn), "net.Receive 缺角应报 W5"
        assert not any('"Chan"' in x[3] for x in fn), "齐套 net 误报"
        fn2 = []
        check_net_trio(net_srcs, ["f1.lua"], fn2)
        assert not fn2, "report 范围外的缺角不应报告（全量索引、report 范围报告）"

        # --- W8 surface×_T（批次12，扫 stripped）---
        w8_src = ('surface.DrawText(_T("x"))\n'
                  'surface.GetTextSize( _T ("y") )\n'
                  'surface.DrawText(_C("ok"))\n'
                  '-- surface.DrawText(_T("commented"))\n'
                  'local s = "surface.DrawText(_T(\'instring\'))"\n')
        w8_stripped, _ = scan(w8_src)
        fw8 = []
        check_surface_lang("w8.lua", w8_stripped, fw8)
        w8_hits = [x for x in fw8 if x[0] == "W8"]
        assert len(w8_hits) == 2, "W8 应恰命中 2 处（DrawText + GetTextSize），实得 %d" % len(w8_hits)
        assert sorted(x[2] for x in w8_hits) == [1, 2], "W8 行号应为 1/2（_C/注释/字符串内不命中）"

        print("selftest: ok (E2 检出 %d 处: %s; G1/E0/W5/W8 断言通过)"
              % (len(findings), ", ".join(names)))
    return 0


def main(argv):
    if "--selftest" in argv:
        return selftest()

    staged_mode = "--staged" in argv
    if staged_mode:
        report = [p for p in staged_files() if is_ours(p)]
        if not report:
            print("lua_contract_lint: 暂存区无需检查的 .lua")
            return 0
    else:
        args = [a for a in argv if not a.startswith("--")]
        if args:
            report = [os.path.normpath(os.path.abspath(a)) for a in args]
        else:
            report = [p for p in collect_lua(REPORT_DIRS) if is_ours(p)]

    # 定义索引永远全量建（E2 需要知道"全仓是否存在全局定义"）
    # file_srcs 留原始文本供 W5 net 三件套比对（stripped 字符串已抹空，不可用）
    indexes = {}
    file_srcs = {}
    for p in collect_lua(DEF_SCAN_DIRS):
        try:
            src = open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        stripped, _ = scan(src)
        indexes[p] = index_file(stripped)
        indexes[p + "::stripped"] = stripped
        file_srcs[p] = src

    findings = []
    for p in report:
        try:
            src = open(p, encoding="utf-8", errors="replace").read()
        except OSError:
            continue
        stripped, converted = scan(src)
        if p not in indexes:
            indexes[p] = index_file(stripped)
            indexes[p + "::stripped"] = stripped
            file_srcs[p] = src
        check_syntax(p, converted, findings)
        check_goto(p, stripped, findings)
        check_conventions(p, stripped, findings)
        check_submode_loadchain(p, src, findings)
        check_surface_lang(p, stripped, findings)
    check_crossfile(report, indexes, findings)
    check_net_trio(file_srcs, report, findings)
    if staged_mode:
        check_g1_touch(report, findings)
        escalate_w0_staged(findings)

    errors = [f for f in findings if f[0].startswith("E")]
    warns = [f for f in findings if f[0].startswith("W")]
    for sev, path, line, msg in sorted(findings, key=lambda f: (f[1], f[2])):
        rel = os.path.relpath(path, ROOT)
        print("[%s] %s:%d  %s" % (sev, rel, line, msg))
    print("lua_contract_lint: %d 文件, %d 错误, %d 警告"
          % (len(report), len(errors), len(warns)))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
