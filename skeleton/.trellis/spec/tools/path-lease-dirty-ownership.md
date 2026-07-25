# Path Lease / Dirty Ownership Contract

## 1. Scope / Trigger

- Trigger：共享 worktree 中需要为叶子 Task 或 Integration Task 判定逐文件事务写/提交资格。
- 模块：`tools/trellis_workspace/lease.py`、`dirty.py`、`handoff.py`。
- 本模块只授予事务资格并分类/freeze 外部改动；物理写入拦截、checkpoint ref 创建、private index 与 commit coordinator 由后续模块接线。

## 2. Signatures

- `PathNormalizer(repo_root).normalize(path) -> NormalizedPath`
- `parse_implement_declarations(markdown, normalizer) -> DeclarationSet`
- `LeaseRuntime.dispatch(request: IPCRequest) -> bytes`
- `LeaseRuntime.get(path) -> LeaseRecord | None`
- `reconcile_dirty(changes, *, normalizer, declarations, leases, session_id, task_id, fencing_epoch, task_role, ...) -> ReconcileResult`
- `scan_dirty(adapter: GitStatusAdapter, **kwargs) -> ReconcileResult`
- `HandoffRuntime.request/checkpoint/reconcile/release/accept/claim(...) -> HandoffRecord`

## 3. Contracts

- 路径必须规范化为仓库相对 POSIX path；拒绝绝对路径、`..`、仓库外解析结果、symlink 逃逸和 casefold 碰撞。
- Task 改动清单只解析 `## 改动清单` 的首个声明块；目录声明只产候选，最终 lease 必须逐文件 claim；file/dir 嵌套重叠拒绝。
- private lease 只允许绑定到同一 parent 的 leaf Task；shared lease 只允许 Integration Task。claim/renew/release 同时校验 session token、fencing epoch、当前 Task binding 与 lease epoch。
- 过期 active lease 可被合法接管；frozen 或 handoff-released lease 即使过期也不可抢占。
- dirty 分类为 `owned/shared/generated/orphan/conflict`；新增、删除和 rename 的 old/new path 都参与校验。ignored/submodule/generated 必须由显式 marker 分类，未知输入 fail-closed。
- `ReconcileResult.can_commit` 只在所有 entry 可归属、session epoch/Task role 当前有效且无 pending handoff/commit 时为 true。
- handoff 顺序固定为 frozen → checkpointed → reconciled → released → accepted → claimed。同一步同参数 replay 返回持久记录；参数不一致、跳步、乱序、超时或重启中断均拒绝并保持 frozen。

## 4. Validation & Error Matrix

| 条件 | 结果 |
|---|---|
| 第二 writer / 非法 Task role | `LeaseConflictError`，不改 owner |
| token、session epoch 或 lease epoch 过期 | `FENCED`/lease error，写入拒绝 |
| 路径逃逸、大小写碰撞、file/dir 重叠 | `PathValidationError` |
| 声明缺失、未知 Git status、lease 与 dirty 不一致 | orphan/conflict，`can_commit=false` |
| expired active lease | 合法新 owner 可 claim |
| expired frozen/handoff-released lease | 仍不可抢占 |
| handoff 同步骤同参数 replay | 返回当前持久记录，不重复副作用 |
| handoff replay 参数变化或跳步 | `HandoffError`，保持 frozen/current stage |
| daemon degraded | 所有 lease/handoff 事务写 fail-closed |

## 5. Good / Base / Bad Cases

- Good：leaf Task 声明并 claim 私有文件，dirty epoch/binding 一致，reconcile 后可提交。
- Base：source 经六阶段把 shared path 交给 Integration Task；daemon 重启后从持久记录继续或安全 replay 当前步骤。
- Bad：直接把目录声明当 lease、把 unknown status 当 owned、让过期 frozen lease 被抢占，或只按 session ID 不按 epoch 判归属。

## 6. Tests Required

- `tests/test_lease.py` 必须覆盖路径逃逸/casefold/symlink、file-directory overlap、第二 writer、旧 epoch/错误 role、expired active/frozen lease。
- 覆盖 added/deleted/renamed、ignored/submodule/generated、orphan/conflict 与 blocking flags。
- 覆盖 handoff 六阶段、每阶段中断/重启、同步骤 replay、参数不一致 replay、跳步和 timeout frozen。
- 回归命令：

```powershell
python -m pytest tools/trellis_workspace/tests/test_daemon.py tools/trellis_workspace/tests/test_db.py tools/trellis_workspace/tests/test_session.py tools/trellis_workspace/tests/test_lease.py
python -m py_compile tools/trellis_workspace/lease.py tools/trellis_workspace/dirty.py tools/trellis_workspace/handoff.py
```

## 7. Wrong vs Correct

### Wrong

只看到 Git diff 属于某 session，就允许提交；或者 handoff step 重放时再次执行 release/claim 副作用。

### Correct

以 Task 声明、有效 lease、dirty 事实三者交集判定，并重新校验当前 fencing epoch/Task role；handoff 每一步持久化且同参数 replay 幂等，任何未知或不一致都 fail-closed。
