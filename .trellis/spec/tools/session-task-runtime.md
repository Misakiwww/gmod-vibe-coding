# Session / Task Runtime Contract

本规范只覆盖已实现的 session 与 Task binding runtime；路径 lease、平台接线、Git commit、Trellis update 和真实 dirty ownership 不属于本模块。

## 1. Scope / Trigger

- Trigger：`tools/trellis_workspace/session.py` 与 `task_runtime.py` 持久化并驱动跨入口 session 状态。
- 目标：统一 session identity、heartbeat/suspect、fencing epoch、Task binding 与 fail-closed 接管判定。
- 持久化实体：SQLite `runtime_entities` 中 `entity_type='session'`；变更通过既有 request/event 审计链写入。

## 2. Signatures

- `SessionTaskRuntime.dispatch(request: IPCRequest) -> bytes`
- `SessionTaskRuntime.mark_suspects() -> list[SessionRecord]`
- `SessionTaskRuntime.evaluate_suspect(session_id, blocking_flags) -> SessionRecord`
- `SessionTaskRuntime.authorize_write(session_id, *, token, epoch, blocking_flags) -> SessionRecord`
- `BlockingFlags.from_mapping(value) -> BlockingFlags`
- `TaskBinding(task_id, role, parent_task_id=None)`，`role ∈ {parent, leaf, integration}`
- IPC operations：`session.register`、`session.heartbeat`、`session.reconnect`、`session.close`、`session.recover`、`task.bind`

## 3. Contracts

### Session identity and state

`SessionRecord` 必须包含非空 `session_id/platform/process_id/user_id/token`、从 1 开始的 `fencing_epoch`、时间戳和以下状态之一：
`active`、`suspect`、`reclaimed`、`reconnected`、`frozen`、`recovery-required`、`closed`。

- register 只接受 request epoch `0`，创建 epoch `1` 的 `active` session。
- heartbeat 只允许 `active`/`reconnected`，更新 `last_seen` 并回到 `active`。
- heartbeat 超过 30 秒后标记 `suspect`；runtime 启动后的 fresh heartbeat window 防止历史时间立即误判。
- `suspect` 在 2 分钟宽限内不接管；宽限后完整 clear flags 才能 `reclaimed`。
- dirty/pending flag 导致 `frozen`；unknown、缺失、额外字段或类型错误导致 `recovery-required`。
- reconnect 仅允许 `suspect`，并轮换 token 与 epoch；recover 仅允许 frozen/recovery-required，要求明确 action 且 flags 全 clear，回到 `suspect`。
- reclaim/reconnect/close 均轮换 token 与 epoch；旧 token 或 epoch 必须返回 `FENCED`。

### Blocking flags and Task binding

`blocking_flags` 的字段集合必须精确为 `dirty`、`pending_handoff`、`pending_commit`、`unknown`，且全部为布尔值。`clear` 仅在四项均为 false 时成立；任何不确定输入均 fail-closed。

`TaskBinding` 约束：parent 不得有 `parent_task_id`；leaf/integration 必须有非空父 Task ID；Task 不得以自身为父；非法绑定不得写入 runtime entity。

### Persistence and audit

session JSON 保存于 `runtime_entities(entity_type='session')`，包括 binding 与 flags。所有 dispatch 写入使用 request idempotency；状态变更追加对应 event，daemon 重启后可重新读取 binding/state。

## 4. Validation & Error Matrix

| 条件 | 结果 |
|---|---|
| token/epoch 不匹配 | `FENCED`，不执行写入 |
| heartbeat 状态不是 active/reconnected | `InvalidTransitionError` |
| 宽限期未到 | 保持 `suspect` |
| flags 完整 clear | clean reclaim / write allowed |
| dirty/pending flag | `frozen` 或 transactional write blocked |
| 缺失、未知或错误类型 flag | `recovery-required` / write blocked |
| 非法 Task binding | `ValueError`，entity 不改变 |
| recover 无 action 或 flags 未 clear | 拒绝恢复 |
| 重复 request id | 由底层 idempotency 返回原结果，不重复执行 |

## 5. Good / Base / Bad Cases

- Good：session heartbeat 正常，binding 为 leaf+合法 parent，重启后仍能读回。
- Base：heartbeat 超时进入 suspect，2 分钟后 clear flags 才 reclaim 并使旧 epoch 失效。
- Bad：只提供 `{"dirty": false}` 或带未来字段；必须进入 recovery-required，不能自动接管。

## 6. Tests Required

- `tests/test_session.py`：register/bind/heartbeat、restart fresh window、30 秒 suspect、2 分钟 reclaim。
- 断言 reconnect/reclaim/close 轮换 token/epoch，旧身份返回 `FENCED`。
- 参数化 dirty/pending/unknown/缺失/额外字段的 fail-closed 结果。
- 非法 parent/leaf/integration binding 不写入 entity。
- recover action 与 clear flags、SQLite persistence、package/module-directory import。

## 7. Wrong vs Correct

### Wrong

收到缺失或未来的 blocking flag 时，按“当前没有 dirty”自动 reclaim；或只用 PID 判断旧 session 是否仍可写。

### Correct

严格校验四字段；未知输入设 `unknown=true` 并进入 recovery-required。每次写入同时校验 token 与 fencing epoch，旧 session 一律 `FENCED`。
