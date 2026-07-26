# Testing Guide(Phase 2.5 测试阶段)

> 测试流程的**唯一定义处**。在 Trellis workflow 的 Phase 2(实施)和 Phase 3(收尾)之间,
> Phase 2.5「自动化测试」是 required 阶段。本 guide 定义何时写、写哪种、放哪、怎么跑、怎么判。
>
> **验证分层体系**: L1(静态+模拟) / L2(隔离运行时) / L3(生产环境) 见 [testing-layers.md](./testing-layers.md)。
> 本文档的 L1/L2/L3(如出现在 probe 编排段落)指 **probe 运行级别**,不是验证层;
> 为消除歧义,probe 级别用文字描述(无头/客户端/闭环),不用数字。

## 核心信条(为什么没有 mock 形态)

> **mock 假环境与真机 GMod 行为不一致 → 测了不可信 → 凡沾 GMod 的一律真机。**

- 沾 GMod 的逻辑(Player/hook/timer/net/render/实体/CurTime...)→ **真机 probe**(形态 C)
- 零 GMod 依赖的纯函数(阈值判定/权重计算/文本截断)→ **本地 LuaJIT spec**(形态 A)

形态 A 可靠的原因:纯函数用 **GMod 同款 LuaJIT** 跑(非模拟,是真跑代码),零依赖时 `if/else/比较` 是 Lua 语言行为,与进程无关。已实测项目的纯逻辑 spec(如 `tests/<plugin>_logic_spec.lua`)本地 = 真机。

## 五层验证矩阵

Phase 2.5 的三轨(A/C/M)对应验证层体系的映射关系:

| 验证层 | 对应轨 | 工具 | 适用场景 | 门禁 | 在哪个 Phase |
|---|---|---|---|---|---|
| **L1a LuaLS** | (A 轨静态层) | `tools/luals_check.py` | 跨文件符号/类型/undefined-global | 软引导(观察期) | 2.2 quality check |
| **L1b Rust 引擎** | (A 轨行为层) | `tools/glua_sim_runner.py` | 行为契约违反(dead_handler/net未配对/timer泄漏) | 硬阻塞(high anomaly) | 2.2 quality check |
| **L1c 纯函数测试** | = 形态 A | `luajit tests/x.lua` | 框架核心决策逻辑全分支断言 | 软引导 | 2.5 |
| **L1d lint** | (2.2 已有) | `tools/lua_contract_lint.py` | 项目约定(G1文件保护/hook/timer命名) | 硬阻塞(E级) | 2.2 + pre-commit |
| **L2 GLuaTest** | (A↔C 之间) | 本机 srcds + GLuaTest | 模块化插件逻辑验证(不需多人交互) | 硬阻塞(FAIL=真bug) | 2.5 |
| **L3 probe** | = 形态 C | `tools/probe_orchestrator.py` | 沾 GMod 的所有逻辑+真机行为 | 硬阻塞 | 2.5 |

> 总原则: **L1 全部不需要 srcds**(ms 级);**L2 需要本机 srcds**(分钟级);**L3 需要远程 testserver**(秒级,和 prod 同构)。
> 详见 [testing-layers.md](./testing-layers.md)。

## 何时写测试(决策树)

```
改了什么?
├─ 文档/注释/README               → 豁免(无行为变化)
├─ 配置/版本号/依赖升级           → 豁免
├─ 紧急热修(hotfix)              → 豁免(事后补测)
└─ Lua逻辑/技能/游戏行为改动      → 进选型决策树:
      │
      沾 GMod 吗?(见下方"白名单")
      ├─ 否(grep 守门通过) → 形态 A: cp tests/_template/lua_spec/
      └─ 是                  → 形态 C: cp tests/_template/in_game_probe/
      │
      改了声明式 UI 框架的面板吗?(schema/source/render/layout/cl_validate 改动)
      └─ 是 → 形态 U(UI 测试流程,见下方「UI 专项测试流程」节)
             ① 声明式 UI 框架的验证管道(若项目提供,自动 5 层 + 6 不变量)
             ② 声明式 UI 框架的 test_suite 回归(若项目提供,改了 pipeline 时跑)
             ③ 消费者 UI 几何 probe(改了消费者 UI 时跑)
             (前置: A/C 全绿; U FAIL 硬阻塞,同 C轨)
      │
      有主观判断类验收项吗?(UI 像素视觉/布局/手感/音效)
      └─ 是 → 形态 M: cp tests/_template/manual_check/  (前置: A/C/U 全绿)
```

## 四形态速查表

| | 形态 A:纯 Lua spec | 形态 C:真机 probe | 形态 U:UI 几何 probe | 形态 M:人工验收 |
|---|---|---|---|---|
| 适用 | 零 GMod 依赖纯函数 | 所有沾 GMod 的逻辑 | 声明式 UI 框架(若有)渲染几何 | 主观判断类(UI像素视觉/手感/音效) |
| 机制 | `dofile` + `assert`,本地 LuaJIT | `_probe.lua` 内嵌断言,真机 `lua_openscript` | 双区 probe,客户端 VGUI 断言,orchestrator L2 | checklist 逐项人工验收 |
| 目录 | `tests/<plugin>_<topic>_spec.lua` | `tests/<plugin>_<topic>_probe.lua` | `tests/<plugin>_<topic>_<ui_framework>_probe.lua`(声明式 UI 框架,若有) | `tests/<plugin>_<topic>_manual.md` |
| 运行 | `luajit tests/x.lua` 或 `run_tests.py` | 人工 test 服(经 mcp_ssh 或控制台) | `probe_orchestrator.py run <probe> --level L2` | 人工 test 服逐项操作 |
| 判定 | 末行 `<name>: ok` | 末行 `PROBE: PASS/FAIL` | `PROBE: PASS` + `PROBE: PASS client:` | `MANUAL: PASS/FAIL <item>` |
| 门禁 | **软引导**(跑完记录即可) | **硬阻塞**(FAIL 必须修才推进 Phase 3) | **硬阻塞**(同 C轨) | **硬阻塞** + **前置门禁**(A/C/U 全绿才启动) |
| 模板 | `tests/_template/lua_spec/` | `tests/_template/in_game_probe/` | `tests/_template/<ui_framework>_consumer_probe/`(声明式 UI 框架,若有) | `tests/_template/manual_check/` |

## "伪纯函数"陷阱与 grep 守门

**陷阱**:看起来是纯函数,其实悄悄调了 `IsValid(ply)`/`ply:IsPlayer()`/`CurTime()` → 本地会 nil 报错或结果不符。

**守门**:`run_tests` 跑 spec 前 grep GMod 全局:
- **spec 自身**命中(除 `Color/color_white/math.*` 纯数据 stub)→ 拒跑 + 提示转 probe
- **被测模块**(你 dofile 的文件)命中 → **WARN 不拒**(文件级无法区分被测函数纯/不纯)

被测模块 WARN 时,**只有你确认"被测函数本身不碰这些 GMod 全局"才信任结果**。先例:项目 UI 组件库(若有)的 `draw.lua` 含 105 处 GMod 调用,但被测的 `TruncateText`/`ProgressWidth` 两函数本身纯 → 合法。

**GMod 全局白名单**(命中即视为依赖):
`Player\(|hook\.|timer\.|net\.|IsValid|SERVER|CLIENT|util\.|surface\.|draw\.|team\.|ents\.|concommand\.|cvars\.|engine\.|game\.|Color\(|color_white|Angle\(|Vector\(|Material\(|sound\.|Sound\(|CurTime|RealTime|FrameTime|resource\.|file\.|sql\.|gui\.|input\.|vgui\.|render\.|cam\.|PrintMessage|notification`

## 运行命令

```bash
python tools/run_tests.py                      # 默认: 跑零依赖 lua spec (grep 守门后)
python tools/run_tests.py probe-collect "PROBE: PASS"     # 登记 probe 结果
python tools/run_tests.py probe-collect <含 PROBE: 行的 console.log 文件>
python tools/run_tests.py --legacy-mock        # 显式跑历史 mock 测试(默认跳过)

# probe orchestrator(自动化编排,见下方「自动化编排」节)
python tools/probe_orchestrator.py run tests/xxx_probe.lua           # 无头:一键部署→执行→采集→报告
python tools/probe_orchestrator.py run tests/xxx_probe.lua --level L2 # 客户端:自动拉客户端测 client 逻辑
python tools/probe_orchestrator.py loop tests/xxx_probe.lua           # 闭环:人机混合(红→改→绿)
```

## in-game probe 标准流程

### 四个 Debug 通道(经官方文档查证,别混淆)

| 通道 | 是什么 | probe 怎么用 |
|---|---|---|
| ① Lua 执行命令 | `lua_openscript`(sv)/`lua_openscript_cl`(cl)/`lua_run`/`lua_refresh_file`;受 `sv_allowcslua` 控 | **跑 probe 文件** |
| ② Lua 错误捕获 | `GM:OnLuaError`(error/realm/**stack**/name/id)、`GM:OnClientLuaError`、`debug.traceback()` | **拿调用栈**(probe 挂 hook 取 stack) |
| ③ developer + debugoverlay | `developer` cvar 控 `DevMsg()` 可见性;`debugoverlay` 画 3D 图形(仅 developer≠0) | **不用于自动判定**;`developer 1` 仅辅助人工观察 |
| ④ 日志落地 | `-condebug` 写 console.txt;`sv_logfile` 等;经 mcp_ssh `console_read` 增量读 | **事后分析** |

> **核心纠正**:调用栈来自 `OnLuaError.stack`,**不来自 developer cvar**;变量靠 `print()` 主动埋点,developer 不替你打。

### 执行步骤

```
1. ssh_connect(alias="testserver")
2. screen_send(command="lua_openscript tests/<name>_probe.lua")
3. screen_buffer() 或 console_read(alias="testserver") 读输出
4. 看 PROBE: 末行 → PASS / FAIL(<reason>) / 挂前面(失败)
5. python tools/run_tests.py probe-collect "<PROBE: 行或日志文件>"
```

### console.log 读取纪律(token 节约)

**禁止手动 `console_read(offset=0)` 读全量 console.log**——单次 ~56KB = ~14000 token,且大部分是 gluapack `(null)` 噪音。正确做法:

| 场景 | 工具 | token 消耗 |
|---|---|---|
| orchestrator 跑完看结果 | **只看 orchestrator 报告的 `markers` 字段**(已过滤) | ~0(报告内联) |
| 手动查 probe 结果 | `python tools/console_probe_summary.py`(远程 grep + 分类摘要) | ~150 token |
| 手动诊断特定问题 | `console_read(offset=<增量>, max_bytes=4096)`(只读增量小段) | ~1000 token |
| 绝对禁止 | `console_read(offset=0)`(全量,56KB 噪音) | ~14000 token |

`console_probe_summary.py` 远程 grep 只回传 probe 相关行(PROBE:/UI_PROBE:/[probe]/PROBE_STATE/Lua error),按 `=== PROBE_RUN_START ===` 分段,分类 verdict/fail_detail/stack/error 输出紧凑 markdown。 orchestrator preflight 已自动打 `PROBE_RUN_START` 时间戳标记供分段。

### probe 标准范式(见 tests/_template/in_game_probe/_template_probe.lua)

```lua
hook.Add("OnLuaError", "probe_capture", function(errStr, realm, stack, name, id)
    print("PROBE: FAIL Lua error: " .. tostring(errStr))
    print("PROBE_STACK: " .. util.TableToJSON(stack))   -- ★ 调用栈
end)
local function probeAssert(cond, msg)
    if not cond then
        print("PROBE: FAIL " .. msg)             -- 机器可解析
        error(debug.traceback(msg, 2), 2)        -- 带栈, 触发 hook
    end
end
print("[probe] key=" .. val)  -- 主动埋点(developer 不替你打)
-- ... 测试逻辑 ...
print("PROBE: PASS")          -- 全过才到这
```

### 失败时 log 分析

1. `console_read` 拉失败时刻 console.log 片段
2. 找三类:`PROBE: FAIL <msg>`(原因)+ `PROBE_STACK:`(调用栈)+ `[probe] key=val`(中间变量)
3. 改代码重跑,直到 `PROBE: PASS`

console.log 路径(实测 `tools/mcp_ssh/console_reader.py`):test=`<local_test_root>/servers/gmod/garrysmod/console.log`,prod=`<local_prod_root>/servers/gmod/garrysmod/console.log`

### 自动化编排(probe orchestrator)

手动 `ssh_connect → screen_send lua_openscript → console_read → probe-collect` 是五步手动流程。`tools/probe_orchestrator.py` 把它收敛为一条命令,分三个级别:

| 级别 | 命令 | 做什么 | 人需介入 |
|---|---|---|---|
| **无头(headless)** | `run <probe> ` | 部署 probe → 配置 cvar → 执行 → 采集 marker → 报告(exit 0/1) | 无 |
| **客户端(client)** | `run <probe> --level L2` | 无头 + 自动拉 GMod 客户端连入 → join-gate 等客户端 ready → probe 可用 probe 支持库(若有)的 `RunClientProbe` 测 client 逻辑 | 无(Steam 不弹确认框) |
| **闭环(loop)** | `loop <probe> --max-rounds N` | 循环:跑 probe → FAIL 提示改码 → 检测改动 → 重跑 → PASS 止环 | 人/AI 改码 |

**无头八 stage**:`preflight`(0真人检查+会话锁)→`deploy`(上传 probe)→`configure`(sv_hibernate_think+sv_password+sv_timeout)→`actors`(可选 bot)→`execute`(`lua_run include`)→`collect`(console.log marker 采集)→`report`(probe-collect)→`teardown`(cvar复原+bot Kick)。

**客户端追加**:`client_launch`(steam.exe -applaunch 拉客户端)→`client_join_gate`(轮询 `PROBE_STATE: client_ready`)。客户端需装 probe 支持 addon(提供 InitPostEntity 回报 + RunClientProbe 中继)。

**闭环 loop**:人机混合环。orchestrator 每轮自动跑 probe + 采集反馈;AI/人在轮间窗口改码;orchestrator 检测到 git 改动后自动重跑;PASS 止环。快通道:只改 probe 文件→不换图(秒级轮);改了游戏代码→换图(状态隔离)。

### 闭环 loop 的 AI 参与标准流程

AI 在 loop 模式中的 7 步循环:

```
1. orchestrator 跑 probe → 输出 FAIL + 反馈(PROBE: FAIL <msg> / PROBE_STACK: <json>)
2. AI 读 FAIL 原因 + 调用栈
3. AI 定位 bug(读源码 + 上下文,用 Active task 的 prd/design 确认预期行为)
4. AI 改码(在轮间窗口内,遵守 G7 清单红线)
5. AI 保存文件(git add 但不 commit — loop 轮间不 commit)
6. orchestrator 检测 git 改动 → 自动重跑 probe
   ├─ 快通道: 只改 probe 文件 → 不换图(秒级轮)
   └─ 慢通道: 改了游戏代码 → 换图(状态隔离,分钟级)
7. PASS → 止环; FAIL → 回到步骤 2
```

**max-rounds 约束**: 默认 `--max-rounds 5`。超过 5 轮未 PASS → orchestrator 停环,报告失败摘要。AI 每轮应在 commit message 或 task implement.md 记录:改了什么 + 为什么 + 第几轮。

**AI 改码纪律**:
- 只改 FAIL 相关的代码,不顺手重构(G7)
- 改码前先读 probe 的 PROBE_STACK 确认调用路径
- 如果 3 轮仍未 PASS,考虑退回 L1 验证(纯函数提取)或请求人工介入

**主会话消费 `.loop_signal.json` 约定**（D1 信号文件解耦）:

`python tools/probe_orchestrator.py loop <probe> --auto-fix manual`（默认）运行后:
- FAIL 轮: loop 写 `.loop_signal.json`（PROJECT_ROOT, `.gitignore` 排除）, 含 `status:"FAIL"`, `round`, `markers`, `diagnosis`, `verdict` 等字段。
- 主会话 AI（每轮开始前）读取该文件:
  - `status: "FAIL"` → 读 `diagnosis`（结构化检查方向建议）+ `markers`（原始 FAIL 反馈）→ 改码 → 回复"已修复"。
  - `status: "PASS"` → 闭环完成,停止改码。
  - `verdict: "LINT_FAIL"` → lint E1-E4 违规阻断 redeploy,须先修 lint 再进下一轮。
- loop 检测 git 变化 → 重跑 → 再次写 `.loop_signal.json` → 循环直到 PASS 或触发止损（同类 kind 连续 3 轮 / max-rounds 5 轮）。

**完整契约**（7 节）: 见 `spec/tools/probe-loop-protocol.md`。关键点:
- `diagnose(markers)` 从 `PROBE: FAIL client:` 行尾部解析 SerializeReport anomaly kind（INVALID/ZERO/OVERFLOW/DRIFT/CUTOFF/SCROLL/CLIPPED/SCHEMA_FAIL/LAYOUT_FAIL/RENDER_FAIL）。
- 诊断源是单一生产方 `Validate.CheckInvariants`（cl_validate.lua:31-314）,diagnose（probe_diagnose.py）和 debug overlay（cl_debug.lua:52）是两个消费方,不重复实现诊断逻辑。
- lint 门禁: E1-E4 真违规阻断 redeploy; E0（luajit 不在 PATH）降级跳过（环境缺失,非真违规）。
- D2 慢通道: 改了 addon 代码 → `deploy_orchestrator.py deploy --target test --apply`（换图）。
- D4 止损: 同类 kind 连续 3 轮（`--same-fail-limit` 可调）→ exit 1; max-rounds(5) 兜底。

> **重要**:`lua_openscript` 对运行时新增的 lua/tests/ 文件不可靠(引擎 FS 缓存,报 "Couldn't include file (<nowhere>)")。orchestrator 用 `lua_run include("tests/xxx")` 替代(Lua 虚拟机实时加载,实测可靠)。

> **steam 弹窗**:`steam://` 协议带参数启动必弹"允许游戏启动"框;orchestrator 用 `steam.exe -applaunch 4000` 走 exe 命令行绕过(真机实测不弹框)。详见 `research/steam-launch-dialog-bypass.md`。

## L2 隔离运行时验证(GLuaTest 本机直跑)

L2 介于 L1(静态+模拟)和 L3(生产环境)之间:用本机 Windows srcds 跑 GLuaTest,
验证模块化插件的真实运行时行为,不需要远程 testserver。

### 运行配方

```bash
# 前置(一次性):
# 1. GLuaTest addon 在 <local_srcds>\garrysmod\addons\gluatest\
# 2. 若项目 map-compat / autotest 模块(若有)有 gluatest_disable_autotest marker gate,同样需置 marker
# 3. gluatest/runner.lua 同步执行 patch(替代 timer.Simple(0))
# 4. 测试文件在 lua/tests/<your_gamemode>/*.lua

# 每次跑:
echo "1" > <local_srcds>\garrysmod\data\gluatest_disable_autotest
cd <local_srcds>
srcds.exe -console -game garrysmod \
  +gamemode <your_gamemode> +map <test_map> +maxplayers 2 \
  +sv_lan 1 -nocrashdialog -condebug \
  +gluatest_server_enable 1 +bot
# 等 ~60s, 读 console.log 的 [GLuaTest] PASS/FAIL
```

### 三个必须的 patch

| Patch | 原因 |
|---|---|
| `+bot` 启动参数 | 0 玩家时 srcds hibernate,Tick/timer 不触发,GLuaTest 无法执行 |
| `data/gluatest_disable_autotest` marker file | 若项目的 map-compat / autotest 模块(若有)在 8s 后自动 `quit`,会杀死 GLuaTest;置 marker 禁用它 |
| runner.lua 同步执行 | `timer.Simple(0)` 异步链在 srcds 被 timeout 杀掉前来不及跑 |

### GLuaTest expect API 语法

```lua
-- 正确(CamelCase, 无中间 .be.):
expect( GAMEMODE ).to.exist()
expect( GAMEMODE.Name ).to.beA( "string" )
expect( #GAMEMODE.SkillOrder ).to.beGreaterThan( 10 )  -- 示例:替换为项目框架系统(若有)的实际表

-- 错误(会报 attempt to index field 'be'):
expect( GAMEMODE.Name ).to.be.a( "string" )  -- 不行
```

### 适用场景

- 模块化插件逻辑验证(不需要多人交互)
- 框架核心系统加载验证(项目框架系统,若有——示例:`gamemode/<your_framework>/init.lua` 全栈 init)
- L1 mock 无法覆盖的 C++ 实体交互(map 实体依赖)

### 不适用

- 多人实时交互(走 L3 testserver)
- UI 渲染验证(走 L3 probe 或形态 M)
- 纯函数逻辑(走 L1c,更快)

## 非自动化人工验收轨 M

### 何时用 M

仅限**主观判断类**验收项——自动化测不了、只能人判的:UI 视觉(颜色/对齐/层次)、布局响应(不同分辨率塌/挤/错位)、交互手感(反馈/动画/拖拽)、音效(时机/音量)。

### 前置门禁(关键)

M **仅在自动化管线全绿后启动**:2.5.2(本地 spec)全绿 + 2.5.3(probe)全绿。在坏构建上做主观验收 = 浪费(checklist 顶部强制勾选前置声明)。

### 流程

```
cp tests/_template/manual_check/_template_manual.md tests/<plugin>_<topic>_manual.md
# 填改动点/环境/前置声明/逐项 checklist → 到 test 服逐项验收
# 每项记录一行: MANUAL: PASS <item> / MANUAL: FAIL <item> <原因>
python tools/run_tests.py probe-collect tests/<plugin>_<topic>_manual.md
```

`probe-collect` 统一解析 `PROBE:`/`MANUAL:` 行,分轨计数(两轨一份报表)。

### MANUAL FAIL = 硬阻塞

MANUAL FAIL 与 probe FAIL **同级硬阻塞**——带病 UI 上线与带病逻辑上线等价。用户明示接受的残留项在「豁免记录」节写 `WAIVED: <item> <日期> <理由>`(不以 MANUAL: 开头,不参与计数)。

### 防误计数

模板示例行带 `>` 前缀(如 `> MANUAL: PASS ...`),防 checklist 文件直接喂 probe-collect 时示例行被计数。真实记录行**顶格书写**。

## 红-绿-重构 in GMod(TDD 适配)

TDD 在 GMod 分两层落地:

- **A 层 test-first**:纯函数先写 spec(红)→ 实现(绿)→ 重构。本地 LuaJIT 秒级反馈,毫秒级迭代。
- **C 层 probe-first(ATDD)**:沾 GMod 的逻辑先写 probe 断言预期行为(红)→ 实现(绿)。probe 跑真机,分钟级反馈。
- **hotreload × probe 迭代循环**:改代码 → hotreload 换图(秒级,不掉线)→ 跑 probe → 看 PASS/FAIL → 再改。实测约 1 分钟一轮,接近本地 TDD 体验。
- **双轨时序**:A/C 自动化先全绿 → M 人工主观验收后启动。自动化挡逻辑/语法错,M 挡主观体验缺陷。

## 软/硬分层(含 M 轨)

| 维度 | 门禁 | 理由 |
|---|---|---|
| 纯函数 spec(A)+ 静态门控(Phase 2.2) | 软引导 | 零依赖秒跑可重复;lint 已硬门;测试是加分项 |
| in-game probe(C) | 硬阻塞 | 验证真实游戏行为;FAIL 即真 bug |
| UI 几何 probe(U) | 硬阻塞 | 声明式 UI 框架(若有)渲染缺陷(塌 0/溢出/containment)= 可感知体验缺陷;与 C 同级 |
| 人工验收(M) | 硬阻塞 + 前置门禁 | 主观缺陷只能人判;在坏构建上做主观判断是浪费;MANUAL FAIL = 可感知体验缺陷 |

## 场景实战(各类走哪条)

| 场景 | 主形态 | 关键原则 |
|---|---|---|
| 纯功能 addon(项目 hotreload/feedback 等插件,若有) | C | 副作用真机验;能抽纯函数的部分用 A |
| gamemode 纯逻辑(`*_logic.lua` 等) | **A 首选** | 抽 `*_logic.lua` 无依赖纯函数,dofile 测边界 |
| 多阵营/子模式 | **A+C 全用** | 阵营分配算法(A)+ 阶段流转/真机交互(C,硬阻塞) |
| UI(声明式 UI 框架:admin 面板/项目 UI 组件库,若有) | **U轨**(形态 U) | 见下方「UI 测试策略」节;几何断言自动化(L2 客户端 probe) |
| HUD/cam.Start3D2D 渲染 | **C-render**(规划中) | 渲染 hook 内覆盖 surface/draw 调用序列断言;见下方 |
| 像素级视觉(颜色/字体/跨分辨率) | **M 人工** | 自动化不可靠(render.Capture 限制),只能人判 |

总原则:**能纯函数化就抽出来用 A;沾 GMod 就 C probe;声明式 UI 框架(若有)的 UI 用 U轨;像素视觉用 M**。

## UI 测试策略

UI 测试分三个层面,取决于 UI 是否由声明式 UI 框架(若有)生成 + 验收维度:

### U轨:声明式 UI 框架(若有)管辖的 UI 几何(admin 配置面板/项目 UI 组件库组件页)

用 **形态 U(UI 几何 probe)**。声明式 UI 框架(若有)的 `cl_probe.lua` 实现 **runtime geometry assertion**(经 `Probe.RunHandle`)——不验像素,而是验面板树的实际几何属性:

| 断言类 | 检查什么 | 捕获的 bug 类型 |
|---|---|---|
| containment | 子面板不越出父面板 | 布局溢出 |
| intrinsic_width/height | 面板实际尺寸 >= measure 需求尺寸 | 内容截断/塌 0 |
| centerline | 横排 label 和 control 垂直居中对齐误差 <= 2px | 对齐错位 |
| control_alignment/width_policy | fixed control 右对齐 + 宽度策略遵守 | 尺寸策略违规 |
| text_content_width/height | 文本实际渲染区 >= 内容需求区 | 文字截断 |
| option_count/bounds | single_choice 选项数量 + 几何正确 | 选项缺失 |
| surface | 声明的 surface 策略被遵守 | 阴影/玻璃层级错误 |

**自动化路径(L2 客户端 probe)**:`probe_orchestrator.py run <probe> --level L2`。probe 双区格式:服务端区 setup + `--=== CLIENT ===` 客户端区跑 `Probe.RunHandle(handle)` 或直接 `GetSize` 断言,`timer.Simple(0.3)` 等 PerformLayout 后 probe 支持库(若有)的 `ReportResult(ok, msg)` 回传。模板 `tests/_template/<ui_framework>_consumer_probe/`(声明式 UI 框架,若有)。

**消费者验收规约**:每迁移一个声明式 UI 框架(若有)的面板(T1-T4),任务必含 `*_<ui_framework>_probe.lua` 且 `PROBE: PASS client:` 是硬阻塞(纳入 Phase 2.5 门禁)。消费者调 `Renderer.Render` 时须传 `actualW/actualH` 使 `plan.evidence=LIVE`。

### 非 声明式 UI 框架(若有) 管辖的 HUD/渲染(HUDPaint/cam.Start3D2D/自定义 draw)

用 **C-render**(C 形态子类,规划中)。在渲染 hook 内覆盖 `surface.*`/`draw.*`/`cam.*` 记录调用序列+参数,断言预期绘制命令触发。可行性已通过 L2 evidence-research 论证(见 `07-15-render-visual-entity-test-research/research/evidence-packs/`),校准 probe 待真机验证后模板化。

> **注意**:U轨 和 C-render 不重叠——声明式 UI 框架(若有)管辖的 UI 不用 C-render(U轨已覆盖几何断言);非该框架渲染不用 U轨(不在其管辖范围)。

### 像素级视觉(形态 M)

只能 **M 人工**。`render.Capture` 在 PostRender 外不可靠 + GPU/驱动差异击败基线(L2 evidence-research 结论)。颜色保真/字体渲染/抗锯齿/跨分辨率感知布局只能人判。U轨 验几何(尺寸/containment),M轨 验像素(颜色/视觉),同一面板两者都跑。

### UI 专项测试流程(Phase 2.5 触发条件:改了 声明式 UI 框架(若有) 的 UI)

改动涉及以下任一 → 必须走 UI 专项测试:
- 声明式 UI 框架(若有)pipeline(schema/layout/render/probe/validate 的 `.lua` 改动)
- 消费者声明式 UI 框架(若有)source(项目各模块的 UI source 改动)
- 项目 UI 组件库(若有)组件(被声明式 UI 框架 render 映射的组件改动)

**三层 UI 测试(按改动范围选):**

| 层 | 何时跑 | 命令 | 判定 |
|---|---|---|---|
| ① cl_validate 管道 | 改了 source/pipeline,验证特定 source 渲染健康 | `probe_orchestrator.py run tests/validate_ui.lua --level L2` | `PROBE: PASS client: verdict=PASS` |
| ② UI 框架 test_suite | 改了 pipeline(schema/layout/render),跑全节点回归 | `probe_orchestrator.py run tests/<ui_framework>_test_suite.lua --level L2` | `30/30 passed` |
| ③ 消费者 probe | 改了消费者 UI,跑该消费者的几何断言 | `probe_orchestrator.py run tests/<plugin>_<ui_framework>_probe.lua --level L2` | `UI_PROBE: PASS` |

**cl_validate 管道(①)详解:**

输入任意声明式 UI 框架(若有)source → 自动跑 5 层验证 → 输出 AI 可消费结构化报告:
- Layer 1 Schema(normalize 不崩)
- Layer 2 Layout(plan 成功 + content-fit)
- Layer 3 Render(render 不崩 + Probe.RunHandle 几何断言)
- Layer 4 不变量(6 类通用检测,不针对具体 bug):
  - ZERO(尺寸等于 0,critical)
  - OVERFLOW(子超出父,warning)
  - DRIFT(actual vs plan 偏差超 10%,info)
  - CUTOFF(子总高超过父高,warning)
  - SCROLL(ScrollPanel VBar.Enabled 是否正确,warning)
  - CLIPPED(子被父裁剪不可见,warning)
- Layer 5 结构化报告(verdict/nodes 每节点 actual vs plan/anomalies 异常列表/summary)

报告 AI 可消费:读 verdict 判 PASS/FAIL,读 anomalies 判断是否需修,读 nodes 定位具体节点 + 尺寸对比。

**门禁**:U轨 FAIL = **硬阻塞**(同 C轨)。有 critical anomaly(ZERO/SCHEMA_FAIL/RENDER_FAIL)→ FAIL,必须修。warning/info 不阻塞(verdict=PASS)。

## 与静态门控(Phase 2.2)的边界

并列,职责不交叠:
- **Phase 2.2 静态**:`lua_contract_lint`(语法/跨文件/hook/timer/net)+ 分级回归检查(Claude Code 已合并进 trellis-check;其他平台(Cursor/OpenCode/Codex)仍派 `regression-runner` sub agent)
- **Phase 2.5 运行时**:形态 A(本地跑断言)+ 形态 C(真机跑断言)

静态查"代码长什么样",运行时查"跑起来什么行为"。互补不替代。

## legacy mock 测试说明

历史 25 个 `tests/test_*.py`(Python+mock)标 legacy:
- `run_tests` 默认**跳过**它们(不纳入新流程)
- `--legacy-mock` 显式跑(仅供历史参考)
- **新代码禁用 mock**——沾 GMod 的一律走形态 C

砍 mock 的理由:mock 假环境测过的逻辑上线照样可能崩(假 Player 对象/hook 调用顺序/timer 计时都与真机不符)。legacy 25 个测试多数已与真机行为脱节(实跑有大量 failure),这正是 B3 决策的依据。

## 官方文档出处

- [ConVars In Garrysmod](https://wiki.facepunch.com/gmod/ConVars_In_Garrysmod) — developer/sv_allowcslua/-condebug
- [GM:OnLuaError](https://wiki.facepunch.com/gmod/GM%3AOnLuaError) — 错误 + stack 参数
- [debugoverlay](https://wiki.facepunch.com/gmod/debugoverlay) — 3D 调试图形
- [Beginner Tutorial](https://wiki.facepunch.com/gmod/Beginner_Tutorial_Intro) — lua_openscript 用法
