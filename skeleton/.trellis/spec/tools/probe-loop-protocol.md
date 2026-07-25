# Probe Loop Protocol

> 闭环自动改码协议（loop 模式）的完整契约定义。D1=manual 信号文件解耦 / D2=慢通道换图 / D3=分层原则 / D4=止损 N=3。

## Scope & Trigger

**适用场景**：probe FAIL 后需要 AI/人改码的迭代场景。适用于所有沾 GMod 的真机 probe（形态 C）。

**触发条件**：
- `probe_orchestrator.py loop <probe> --auto-fix manual`（默认）：FAIL 后写 `.loop_signal.json` → 主会话 AI 读信号改码 → loop 检测 git 变化重跑 → PASS 止环。
- `--auto-fix claude`（opt-in）：FAIL 后自动 spawn `claude -p` 改码，全程无人介入。
- `--auto-fix none`：退化为旧行为（仅 print + sleep）。

**不适用场景**：
- 纯函数测试（形态 A）：本地 LuaJIT 跑，无需 loop。
- 快速验证（run 单次）：不需要迭代改码。

**关键约束**：
- **D1 信号文件解耦**：loop 不调 AI，AI 不调 loop。经 `.loop_signal.json` 协调，平台中立。
- **D3 分层原则**：Python 层（编排/分析/调度/信号）+ Lua 层（CheckInvariants 运行时）。两者经 anomaly 数据解耦，无跨语言调用。
- **单源诊断**：`Validate.CheckInvariants`（cl_validate.lua:31-314）是唯一诊断生产方，diagnose（probe_diagnose.py）和 debug overlay（cl_debug.lua:52）是两个消费方，不重复实现诊断逻辑。

## Signatures

### 1. probe_diagnose.py（纯 Python 诊断层）

```python
# tools/probe_diagnose.py

DIAGNOSIS_TABLE: dict[str, str] = {
    "INVALID": "查 panel 创建/IsValid/registry 注册根因（cl_validate.lua:36-40）",
    "ZERO": "查 panel Dock(FILL/TOP)/parent SetTall/尺寸计算为 0 的根因",
    "OVERFLOW": "查 DockMargin/GetSize/子 pos+size 超父 bounds",
    "DRIFT": "查 title/description/footer 高度估算 vs 实际",
    "CUTOFF": "查 ScrollPanel 容纳/VBar/子总高超父高",
    "SCROLL": "查 VBar.Enabled/SetTall 触发条件",
    "CLIPPED": "查 pos.y+tall 超父/ScrollPanel 边界",
    "SCHEMA_FAIL": "查 schema normalize 失败根因（cl_validate.lua:183）",
    "LAYOUT_FAIL": "查 layout plan 生成失败根因（cl_validate.lua:200）",
    "RENDER_FAIL": "查 render 崩溃根因（cl_validate.lua:229）",
}

def diagnose(markers: list[str]) -> list[dict]:
    """
    从 markers 中解析 `PROBE: FAIL client:` 行尾部的 SerializeReport。
    返回：[{kind, severity, id, msg, direction}]
    """
```

### 2. .loop_signal.json（D1 信号文件）

**位置**：PROJECT_ROOT（`{{repo.path}}/.loop_signal.json`），`.gitignore` 排除。

**Schema（FAIL 状态）**：
```json
{
  "status": "FAIL",
  "round": 1,
  "probe_file": "tests/loop_fail_probe.lua",
  "markers": ["PROBE: FAIL client: verdict=FAIL summary=2 nodes, 1 anomalies layers=[root:ok] anomalies=ZERO/critical/panel_root(0x0)", ...],
  "diagnosis": [
    {"kind": "ZERO", "severity": "critical", "id": "panel_root", "msg": "0x0", "direction": "查 panel Dock(FILL/TOP)/parent SetTall/尺寸计算为 0 的根因"}
  ],
  "verdict": "FAIL",
  "baseline_sha": "abc123...",
  "note": null
}
```

**Schema（PASS 状态）**：
```json
{
  "status": "PASS",
  "round": 3,
  "probe_file": "tests/loop_fail_probe.lua",
  "markers": ["PROBE: PASS client: verdict=PASS summary=3 nodes, 0 anomalies layers=[root:ok,scroll:ok]"],
  "diagnosis": [],
  "verdict": "PASS",
  "baseline_sha": "def456...",
  "note": null
}
```

**Schema（LINT_FAIL 状态）**：
```json
{
  "status": "FAIL",
  "round": 2,
  "probe_file": "tests/xxx_probe.lua",
  "markers": [],
  "diagnosis": [],
  "verdict": "LINT_FAIL",
  "baseline_sha": "abc123...",
  "lint_output": "E1: symbol missing namespace prefix（src/core.lua:42）\n...",
  "note": "lint E1-E4 违规阻断 redeploy,须先修 lint 再进下一轮"
}
```

### 3. probe_orchestrator.py loop 子命令

```python
# tools/probe_orchestrator.py:1003-1099

def cmd_loop(args):
    """
    loop 模式核心流程：
    1. deploy + execute + collect markers
    2. PASS → 写 .loop_signal.json status:PASS → exit 0
    3. FAIL → diagnose(markers) → 写 .loop_signal.json
       - --auto-fix manual: sleep 等主会话 AI 改码 → 检测 git 变化 → 下一轮
       - --auto-fix claude: subprocess claude -p → lint → 下一轮
    4. lint 门禁：E1-E4 阻断 redeploy；E0（luajit 不在 PATH）降级跳过
    5. D2 慢通道：addon 改动 → deploy_orchestrator.py deploy --target test --apply（换图）
    6. D4 止损：同类 kind 连续 3 轮 → exit 1；max-rounds(5) 兜底
    """
```

### 4. 数据通路（SerializeReport）

**真实 wire 格式**（cl_validate.lua:275-295）：
```
PROBE: FAIL client: verdict=FAIL summary=2 nodes, 1 anomalies layers=[root:ok] anomalies=ZERO/critical/panel_root(0x0)
```

- 顶层字段用空格分隔（`:295 table.concat(parts, " ")`）
- `anomalies=` 块内多条用 `|` 连接（`:293 table.concat(anom, "|")`）
- 单条格式：`kind/severity/id(msg)`（`:289 string.format`，msg 内 `\r\n,` 被 `:291 gsub` 成空格）

**端到端链路**：
1. `validate_ui.lua:59` `report(rep.verdict=="PASS", Validate.SerializeReport(rep))` — msg 上行。
2. `cl_probe_client.lua:54` `net.WriteString(tostring(msg or ""):sub(1, 65533))` — 65533 字节保护（GMod net string 上限），SerializeReport 实际 <1KB，无截断风险。
3. `sv_probe_client.lua:53` `print("PROBE: " .. (ok and "PASS" or "FAIL") .. " client: " .. msg)` — 服务端 console，msg=SerializeReport。
4. `probe_orchestrator.py:582-584` markers.append(stripped) — `_PROBE_MARKERS`（`:108`）+ `_PROBE_FINAL_RE`（`:112`）命中，采集整行。

**修法 a（零 Lua 改动）**：probe_diagnose.py 从 `PROBE: FAIL client:` 行尾部解析 SerializeReport。无需改 validate_ui.lua / cl_probe.lua / 任何 Lua。

## Contracts

### 1. diagnose() 输入输出契约

**输入**：`markers: list[str]`（原始 marker 行，可能包含 `PROBE: FAIL client:` 行）

**输出**：`list[dict]`，每项结构：
```python
{
    "kind": str,      # anomaly kind（INVALID/ZERO/OVERFLOW/DRIFT/CUTOFF/SCROLL/CLIPPED/SCHEMA_FAIL/LAYOUT_FAIL/RENDER_FAIL）
    "severity": str,  # critical/warning/info
    "id": str,        # panel id 或根因标识
    "msg": str,       # 具体细节（如 "size=800x600" / "pos=10 20"），供 AI 改码定位
    "direction": str  # 检查方向建议（DIAGNOSIS_TABLE 映射）
}
```

**容错降级**（A5）：
- 无 `PROBE: FAIL client:` 行 → 返回空 list。
- 有该行但尾部无 `anomalies=` → 返回空 list。
- anomaly kind 不在 DIAGNOSIS_TABLE → 返回空 list（调用方可回传 raw markers）。

### 2. .loop_signal.json 契约

**三态**：
- `status: "FAIL"` — FAIL 状态，含 markers/diagnosis，供主会话 AI 改码。
- `status: "PASS"` — PASS 状态，loop 进程 exit 0，闭环完成。
- `verdict: "LINT_FAIL"` — lint E1-E4 违规，阻断 redeploy，计 1 轮失败。

**必填字段**：`status`, `round`, `probe_file`, `markers`, `diagnosis`, `verdict`, `baseline_sha`。

**可选字段**：
- `note`（string）：补充说明（如 LINT_FAIL 的提示）。
- `lint_output`（string）：LINT_FAIL 时 lint 输出摘要（末 2000 字符）。

**主会话消费约定**（testing-guide.md 指定）：
- 每轮开始前读 `.loop_signal.json`（若存在）。
- `status: "FAIL"` → 读 diagnosis+markers → 改码 → 回复"已修复"。
- `status: "PASS"` → 闭环完成，停止改码。

### 3. lint 门禁契约（A7）

**工具**：`tools/lua_contract_lint.py --staged`（仅检查 git staged 的 `.lua` 文件）。

**契约**（lua_contract_lint.py:5-17）：
- **E 级**（E1-E4）：真违规 → exit 1 → 阻断 redeploy。
  - E1: hook.Add 缺少命名空间 prefix。
  - E2: timer.Create/Repeat 缺少唯一 ID 或未清理。
  - E3: net.Start/Receive 未配对。
  - E4: Entity:Remove/IsValid 使用违规。
- **W 级**（W1-W3）：警告 → exit 0 → 不阻断。
- **E0**（luajit 不在 PATH）：环境缺失 → exit 1 → loop 须降级跳过（非真违规）。

**区分 E0 与 E1-E4**：解析 exit code/message。Windows luajit 反复踩坑（MEMORY feedback_windows_luajit_devnull），E0 降级避免无 luajit 机器每轮假阳性 LINT_FAIL 永不 redeploy。

### 4. D2 慢通道换图契约

**触发条件**：AI 改了 addon 代码（非 probe-only）。判断：`_loop_is_slow_path(changed_files, probe_file)`（非 probe 文件在 changed_files 中）。

**调用**：`tools/deploy_orchestrator.py deploy --target test --apply`（probe_orchestrator.py:1116）。

**换图机制**：deploy_orchestrator.py:104 `done.txt 命中 release 换图`，`:1238-1239` `--no-trigger-changenow` 关闭（G8 review 修正 flag 名）。换图是 deploy 子命令的默认行为，无需额外 flag。

**快通道 vs 慢通道**：
- **快通道**：只改 probe 文件 → 不 redeploy（probe 上传在 execute 阶段完成），秒级轮。
- **慢通道**：改了 addon 代码 → redeploy + 换图，分钟级轮。

### 5. D4 止损契约

**同类 FAIL 定义**：按 anomaly kind 集合判断（`frozenset({kind, ...})`）。

**计数规则**：
- `verdict: "FAIL"` + anomaly kinds → 计入同类 FAIL。
- `verdict: "LINT_FAIL"` → kinds=`{"LINT_FAIL"}`，计入同类 FAIL。
- `verdict: "ERROR"`（基础设施故障）→ **不计**同类 FAIL（P3）。
- `git 无变化`（AI 没改成功，A7）→ kinds=`{"__no_change__"}`，计 1 轮失败。

**止损触发**：连续 `--same-fail-limit`（默认 3）轮同类 kind → exit 1，落盘 last diagnosis。

**兜底**：`--max-rounds`（默认 5）轮未 PASS → exit 1（probe_orchestrator.py:1185）。

## Validation & Error Matrix

| 场景 | 预期行为 | 验证点 | 错误处理 |
|---|---|---|---|
| diagnose 解析 `PROBE: FAIL client:` | 提取 kind → DIAGNOSIS_TABLE | Python 单测 mock markers 断言 | 无该行/无 anomaly → 返回空 list（A5 容错） |
| anomaly kind 不在 DIAGNOSIS_TABLE | 返回空 list | Python 单测 mock 未知 kind | 调用方可回传 raw markers |
| 信号文件写入失败 | 打印错误 + exit 1 | L3 实测 round1 FAIL → 信号存在 | 文件权限问题：提示用户检查 |
| 主会话不读信号（manual 模式） | loop sleep 等待，不阻塞 | L3 实测 round2 no-change | 超时（默认 300s）→ 计 1 轮失败 |
| lint E1-E4 违规 | 写 LINT_FAIL 信号，阻断 redeploy | 注入 E 级错误 → 信号 verdict=LINT_FAIL | E0（luajit 不在 PATH）→ 降级跳过，不阻断 |
| lint E0（环境缺失） | 降级跳过，继续 redeploy | Windows 无 luajit 机器 → 顺利 redeploy | 解析 exit code/message 区分 E0 与 E1-E4 |
| git 无变化（AI 没改成功） | kinds=`{"__no_change__"}`，计 1 轮失败 | L3 实测 round2 no-change | 不直接停环，达 N 再停（A7） |
| 连续 3 轮同类 kind | exit 1，落盘 last diagnosis | 注入不可修 FAIL → 3 轮后停 | 检查点信号含 last_fail_kinds/round |
| max-rounds(5) 未 PASS | exit 1，报告失败摘要 | 注入 FAIL → 6 轮后停 | 避免无限循环 |
| verdict=ERROR（部署失败） | 不计同类 FAIL，写信号供人介入 | SSH 失败 → 信号 verdict=ERROR | 主会话读信号后人工介入 |
| D2 慢通道 redeploy 失败 | verdict=ERROR，不计同类 FAIL | 测试服 offline → 信号 verdict=ERROR | 主会话修复部署后手动重跑 loop |

## Good / Base / Bad Cases

### Good Case（典型闭环）

**场景**：Blueprint UI panel 尺寸为 0（ZERO anomaly），AI 修复后 PASS。

**流程**：
1. **Round 1**：
   - loop 跑 `tests/loop_fail_probe.lua` → FAIL。
   - 采集 markers：`PROBE: FAIL client: verdict=FAIL summary=2 nodes, 1 anomalies layers=[root:ok] anomalies=ZERO/critical/panel_root(0x0)`。
   - diagnose 提取 kind=ZERO → direction="查 panel Dock(FILL/TOP)/parent SetTall/尺寸计算为 0 的根因"。
   - 写 `.loop_signal.json`（status:FAIL, round:1, diagnosis 包含 ZERO）。
   - sleep 等待主会话 AI 改码。

2. **主会话 AI**：
   - 读 `.loop_signal.json` → 看到 diagnosis[ZERO] + markers[ZERO/critical/panel_root(0x0)]。
   - 改 `addons/.../wbal_admin_panel.lua`（加 Dock(FILL)）。
   - 回复"已修复"。

3. **Round 2**：
   - loop 检测 git 变化 → 重跑 probe → PASS。
   - 写 `.loop_signal.json`（status:PASS, round:2）。
   - exit 0，闭环完成。

**验证点**：L3 实证（review.md L3 节 round1-3，真实 wire 行）。

### Base Case（容错降级）

**场景**：旧 probe 无 `PROBE: FAIL client:` 行（只有纯几何 FAIL）。

**流程**：
1. loop 跑 probe → FAIL，markers 无 `PROBE: FAIL client:`。
2. diagnose 返回空 list（A5 容错）。
3. 写 `.loop_signal.json`（diagnosis=[], markers 回传原始）。
4. 主会话 AI 读 markers → 凭经验改码（无结构化 diagnosis）。
5. 下一轮检测 git 变化 → 重跑。

**验证点**：Python 单测 mock markers（无 client 行）→ 返回空 list。

### Bad Case（lint 阻断）

**场景**：AI 改码引入 E1 违规（hook.Add 缺少 prefix）。

**流程**：
1. **Round 1**：
   - loop 跑 probe → FAIL，diagnosis 正常。
   - AI 改码（加 hook.Add 但无 prefix）。
   - loop 检测 git 变化 → lint 门禁 → `lua_contract_lint.py --staged` → E1 违规。
   - 写 `.loop_signal.json`（verdict:LINT_FAIL, lint_output="E1: symbol missing namespace prefix（src/core.lua:42）"）。
   - **不 redeploy**，直接 sleep 等待下一轮。

2. **主会话 AI**：
   - 读 `.loop_signal.json` → 看到 verdict=LINT_FAIL + lint_output。
   - 修复 lint（加 prefix）。

3. **Round 2**：
   - loop 检测 git 变化 → lint 门禁 → 通过 → redeploy → 重跑 → PASS。

**验证点**：注入 E 级错误 → 信号 verdict=LINT_FAIL → 阻断 redeploy。

### Bad Case（同类 kind 止损）

**场景**：ZERO anomaly 不可修（panel 布局根本问题）。

**流程**：
1. **Round 1**：FAIL，kinds={ZERO}，same_fail_count=1。
2. **Round 2**：AI 改码但未根除 ZERO，FAIL，kinds={ZERO}，same_fail_count=2。
3. **Round 3**：AI 再次改码但 ZERO 仍存在，FAIL，kinds={ZERO}，same_fail_count=3 → **触发止损**。
4. loop 写 `.loop_signal.json`（含 last_fail_kinds={ZERO}，round=3）。
5. exit 1，打印"STOP: same-fail limit 3 (ZERO)"。

**验证点**：注入不可修 FAIL → 3 轮后停，信号含 last_fail_kinds。

### Bad Case（verdict=ERROR）

**场景**：测试服 SSH 连接失败。

**流程**：
1. loop 尝试 deploy → SSH 失败 → verdict=ERROR。
2. 写 `.loop_signal.json`（verdict:ERROR, round:1, note="SSH connection failed: ...", diagnosis=[]）。
3. **不计**同类 FAIL（same_fail_count 不变）。
4. exit 1，打印"ERROR: SSH connection failed"。

**验证点**：SSH 失败 → 信号 verdict=ERROR → 不计同类计数。

## Tests Required

### L1（静态+模拟，ms 级）

1. **probe_diagnose.py 单测**（tools/probe_diagnose.py:119-149）：
   - Mock markers 含 `PROBE: FAIL client: ... anomalies=ZERO/critical/a(0x0)` → 断言 diagnosis[0].kind=="ZERO"。
   - Mock markers 含多 anomaly（`anomalies=ZERO/critical/a(0x0)|CLIPPED/warning/b(...)`）→ 断言 diagnosis 长度=2，kind 分别是 ZERO/CLIPPED。
   - Mock markers 无 `PROBE: FAIL client:` → 断言 diagnosis==[]（容错）。
   - Mock markers 含未知 kind（如 "UNKNOWN/critical/x"）→ 断言 diagnosis==[]（容错）。

2. **py_compile**：`python -m py_compile tools/probe_diagnose.py` + `tools/probe_orchestrator.py`（硬门禁）。

3. **L1d lint**：若本任务碰 cl_validate.lua，跑 `tools/lua_contract_lint.py addons/.../cl_validate.lua`（本任务零 Lua 改动，无需）。

### L2（本机 srcds，分钟级）

**N/A** —— loop 是编排层，依赖远程 testserver 的 probe 执行，非本机隔离模块逻辑。L2 适合单体插件逻辑，loop 不适用。

### L3（测试服，真闭环）

1. **真闭环（manual 模式）**：
   - 注入已知 FAIL probe（如 `tests/loop_fail_probe.lua`）。
   - 跑 `python tools/probe_orchestrator.py loop tests/loop_fail_probe.lua --max-rounds 5`。
   - Round 1 FAIL → 主会话读 `.loop_signal.json` → 改码 → 下一轮检测 git 变化 → Round 2 PASS → exit 0。
   - 验证：`.loop_signal.json` 存在，round=2, status=PASS。

2. **D2 慢通道换图**：
   - 注入 FAIL probe（addon 根因，非 probe-only）。
   - 跑 loop → FAIL → AI 改 addon 代码（非 probe）。
   - loop 检测 code_changed → 调 `deploy_orchestrator.py deploy --target test --apply` → 换图 → 重跑。
   - 验证：测试服换图（console.log 有 "Changing map to ..."）。

3. **D4 止损**：
   - 注入不可修 FAIL（ZERO anomaly）。
   - 跑 loop → 连续 3 轮 FAIL（同类 kind=ZERO）。
   - 验证：第 3 轮后 exit 1，打印"STOP: same-fail limit 3 (ZERO)"。

4. **lint E 级阻断**：
   - 注入 FAIL probe → AI 改码引入 E1 违规（hook.Add 无 prefix）。
   - loop 检测 git 变化 → lint 门禁 → E1 违规 → 阻断 redeploy → 写 LINT_FAIL 信号。
   - 验证：`.loop_signal.json` verdict=LINT_FAIL，lint_output 含 E1。

5. **E0 降级**：
   - Windows 无 luajit 机器跑 loop → lint 门禁 → E0（luajit 不在 PATH）→ 降级跳过 → 继续 redeploy。
   - 验证：console 输出"lint E0(luajit 不在 PATH)→ 降级跳过"，不阻断。

**L3 实证**（review.md L3 节）：
- Round 1：FAIL SCHEMA_FAIL critical → diagnose 解析成功 → 信号写入。
- Round 2：no-change → kinds=`{"__no_change__"}` → 计失败 2/3。
- Round 3：PASS → status=PASS → exit 0。

## Wrong vs Correct

### 错误示例

1. **客户端 print 桥接**（第一轮采纳、第二轮推翻）：
   - 错误：在 `validate_ui.lua` 客户端区 `print("BLUEPRINT_PROBE: Validate.SerializeReport(rep))"`，试图让 anomaly 进 markers。
   - 纠正：客户端 print 永不进 markers（probe_orchestrator:565 只读服务端 console）。改用已存在的 ReportResult net 通路（sv_probe_client.lua:53 `PROBE: FAIL <SerializeReport>`）。

2. **E0 与 E1-E4 不区分**：
   - 错误：所有 lint exit 1 都阻断 redeploy。
   - 纠正：E0（luajit 不在 PATH）是环境缺失，非真违规，需降级跳过（probe_orchestrator.py:1105-1107）。

3. **git 无变化直接停环**：
   - 错误：AI 没改成功 → 立即 exit 1。
   - 纠正：计 1 轮失败，达 N 再停（A7），给 AI 重试机会。

4. **verdict=ERROR 计入同类 FAIL**：
   - 错误：SSH 失败 → kinds={ERROR} → 计入 same_fail_count。
   - 纠正：verdict=ERROR 是基础设施故障，非代码故障，不计同类 FAIL（P3）。

5. **慢通道只 print 不执行**：
   - 错误：`probe_orchestrator.py:1049` "will redeploy+换图" 是空头 print。
   - 纠正：真实调用 `deploy_orchestrator.py deploy --target test --apply`（probe_orchestrator.py:1116）。

### 正确示例

1. **修法 a（零 Lua 改动）**：
   - 正确：probe_diagnose.py 从 `PROBE: FAIL client:` 行尾部解析 SerializeReport（cl_validate.lua:275-295）。
   - 证据：`validate_ui.lua:59` → `cl_probe_client.lua:54` → `sv_probe_client.lua:53` → `probe_orchestrator.py:582-584`。

2. **DIAGNOSIS_TABLE 10 kind 覆盖**：
   - 正确：7 几何不变量（INVALID/ZERO/OVERFLOW/DRIFT/CUTOFF/SCROLL/CLIPPED）+ 3 层级 fail（SCHEMA_FAIL/LAYOUT_FAIL/RENDER_FAIL）。
   - 证据：`probe_diagnose.py:24-35` 对齐 `cl_validate.lua:36-116`（7 几何）+ `:183/200/229`（3 层级）。

3. **主会话消费 `.loop_signal.json`**：
   - 正确：每轮开始前读信号，status=FAIL → 改码，status=PASS → 停止。
   - 证据：testing-guide.md（本文件第 176-189 行）指定流程。

4. **D2 慢通道真实换图**：
   - 正确：`deploy_orchestrator.py deploy --target test --apply`（probe_orchestrator.py:1116）。
   - 证据：deploy_orchestrator.py:104 `done.txt 命中 release 换图`，`:1238-1239` `--no-trigger-changenow`。

5. **D4 止损 N=3**：
   - 正确：同类 kind 连续 3 轮 → exit 1。
   - 证据：probe_orchestrator.py:1095-1101 `_track_same_fail` + `--same-fail-limit`（默认 3）。
