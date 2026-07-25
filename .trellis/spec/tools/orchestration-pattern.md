# Orchestration Pattern

> **Status**: Active (2026-07-05)
> **Scope**: `[G]` 项目通用——本规约是仓库级工具链契约,与任务模块无关。
> **Owner scripts**: `tools/deploy_orchestrator.py` (单消费者骨架包 `tools/orchestration/`)。

## 范围

定义 `tools/orchestration/` 骨架包的 **stage 契约** + **report JSON schema**,作为 `deploy_orchestrator` 自用的 Pipeline/Stage 执行模型规约。reviewer/agent 据此理解编排脚本的失败语义、报告字段、安全边界。

**不是教程**:本文件写「契约是什么」「红线在哪」,不写「怎么用 `deploy_orchestrator.py`」——后者见 [Server Sync](./server-sync.md)「编排入口」节。

## 诚实表述(架构边界)

- `tools/orchestration/` 抽成独立包是 **deploy_orchestrator 单消费者** 的代码清晰(避免单脚本膨胀到 700+ 行)。
- **不预设** probe-orchestrator 复用。`07-04-probe-orchestrator/design.md §2` grep 实证只说「新建编排壳」,未承诺 import `tools/orchestration`。
- report JSON schema(下文)是 deploy 自用契约;若 probe-orchestrator 后续选择同构,**届时**在其 `design.md` 标注「复用 deploy 的 schema」并回头对齐——本规约不替它承诺。
- deploy 先落地为「先」;probe 真复用时回头同步,字段冲突以两任务协商为准,不预设方向。

## Pipeline / Stage 契约

### Stage 执行模型

每个 stage = **执行 (`run`)** + **可选 teardown** + **失败短路**:

| 概念 | 契约 |
|---|---|
| `Stage.run` | 签名 `(pipeline, ctx) -> StageResult`;**必须**返回 `StageResult`,异常被 `Pipeline._run_stage` 捕获并降级为 `ok=False` result(不崩 pipeline) |
| `Stage.teardown` | 签名 `(pipeline, ctx, StageResult) -> None`;异常被吞掉并经 `report.warn` 记录(不阻断后续 teardown) |
| `Stage.always_teardown` | `True` 的 stage **总在** finally 跑 teardown(逆序),无论上游 stage 是否失败/短路 —— 用于幂等清理(删 pending / disconnect session) |
| 失败短路 | `Pipeline.execute()` 任一 stage `ok=False` → 后续非 `always_teardown` stage 跳过 |
| 整体 ok | `len(results) == len(stages) and all(r.ok)` —— 已跑数齐 + 全 ok |

### `always_teardown` 语义细节(红线)

`Pipeline.execute()` 的 finally 跑两阶段 teardown:

1. **已跑 stage 的 teardown**(逆序,stage/result 配对):`always_teardown=True` 或 `not r.ok` 时跑
2. **短路后未跑的 `always_teardown` stage**:其 teardown **仍跑**(用哨兵 FAIL result),保证清理(disconnect / 删 pending)不因短路漏跑

第二条是 `deploy_orchestrator` 的硬需求——`teardown_cleanup` stage 注册为 `always_teardown=True` 必须在 `preflight` 失败后仍 disconnect session。

### StageResult / Ctx 契约

```python
@dataclass
class StageResult:
    ok: bool                       # 单 stage 成败
    name: str                      # 与 Stage.name 对齐
    duration_s: float              # run 实际耗时(_run_stage 填)
    warnings: list[str]            # 非致命告警(进报告 warnings)
    data: dict[str, Any]           # stage 自由载荷(各脚本自定义 key)
```

- `Ctx` 是跨 stage 共享上下文基类;调用方子类化加字段(如 `deploy_orchestrator.DeployCtx`)。
- `StageResult.data` 是 **stage 自由载荷**——各脚本自定义 key(如 `files_written` / `markers_seen`),**顶层 schema 稳定**(见下文 report JSON schema),`data` 内字段不稳。

## Report JSON Schema(deploy 自用契约)

最终 stdout(非 `--json` 模式)或末尾汇总事件(`--json` 模式)遵循此 schema:

```json
{
  "ok": true,
  "op": "deploy",
  "server": "test",
  "mode": "live",
  "ts": "2026-07-05T...",
  "stages": [
    {"name": "preflight", "ok": true, "duration_s": 1.2, "warnings": [], "data": {"session_id": "...", "screen": "gmod", "console_offset": 123456, "changes": [...]}},
    {"name": "classify", "ok": true, "duration_s": 0.1, "warnings": [], "data": {"restart_track": [...], "hotreload_track": [...], "mixed": false}},
    {"name": "server_sync", "ok": true, "duration_s": 8.4, "warnings": [], "data": {"files_written": 0}},
    {"name": "hotreload_stage", "ok": true, "duration_s": 12.1, "warnings": [], "data": {"staged_files": 1, "pack_relevant": false, "pending_set": true}},
    {"name": "trigger_changenow", "ok": true, "duration_s": 0.3, "warnings": [], "data": {"injected": true}},
    {"name": "console_verify", "ok": true, "duration_s": 45.2, "warnings": [], "data": {"markers_seen": ["[jb_hotreload] sync done"], "fail_markers_seen": [], "lua_errors": 0}}
  ],
  "warnings": [],
  "console_excerpt": "[jb_hotreload] pending detected — holding map change, waiting for sync done…\n[jb_hotreload] sync done — resuming map change with new code."
}
```

### 顶层字段契约(稳定)

| 字段 | 类型 | 含义 |
|---|---|---|
| `ok` | bool | 整体成败(所有 stage ok 且数齐) |
| `op` | string | 操作名:`deploy` / `backup` / `restore` / `pull` / `sync` |
| `server` | string | `test` / `prod` |
| `mode` | string | `""` / `"dry-run"` / `"live"` |
| `ts` | string | ISO 时间戳(seconds 精度) |
| `stages[]` | array | 每 stage 的 `name/ok/duration_s/warnings/data`(`data` 是 stage 自由载荷,各脚本自定义) |
| `warnings` | array[string] | 非致命告警(teardown 异常等) |
| `console_excerpt` | string\|null | console 验证段摘录(test deploy 有;prod / 非验证 stage 无) |

### NDJSON 事件流协议

`--json` 模式下 report 走 `tools/cli/_events.emit_event` NDJSON 协议(GUI 已消费,零迁移):

| event | op | 时机 |
|---|---|---|
| `started` | 任意 | `Pipeline.execute()` 入口 |
| `progress` | 任意 | 每 stage 跑完 |
| `ok` / `fail` | 任意 | `Pipeline.execute()` 结束 |

**sys.path 责任**:`Report` 模块的 `from _events import emit_event` 依赖**调用方入口**已 `sys.path.insert(0, <tools/cli 绝对路径>)`(类比 `tools/cli/cli.py:18-21`)。`report.py` 本身**不**自行 insert(保持纯骨架,不感知调用方路径)。

## 落点索引

| 资产 | 路径 | 角色 |
|---|---|---|
| 骨架包 | `tools/orchestration/{__init__,pipeline,report}.py` | `Pipeline` / `Stage` / `StageResult` / `Ctx` / `Report` 定义 |
| 唯一消费者 | `tools/deploy_orchestrator.py` | 5 子命令(deploy/backup/restore/pull/sync)编排脚本 |
| 共享事件通道 | `tools/cli/_events.py` | NDJSON `emit_event`(report.py 复用) |

## 红线(违者即 bug)

1. **`always_teardown=True` 的 stage 不可省略 teardown 注册**——若该 stage 也短路未跑,disconnect/pending 清理漏跑 = session 泄漏 + 半成品 pending 残留。
2. **teardown 异常不阻断后续 teardown**——`Pipeline._run_stage` 吞 teardown 异常并 `report.warn`,不 re-raise。
3. **`Stage.run` 抛异常 = `ok=False`**(不崩 pipeline)——`_run_stage` 捕获并降级。
4. **report 顶层 schema 稳定,`stages[].data` 不稳定**——reviewer 据顶层 `ok` / `stages[].ok` / `warnings` 判定,不要假设 `data` 字段一定存在。
5. **不预设 probe-orchestrator 复用**——若后续选择同构,届时在 probe 的 `design.md` 标注并回头对齐;不替它承诺字段。
