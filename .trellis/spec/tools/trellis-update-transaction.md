# Trellis Update Transaction Contract

## 1. Scope / Trigger

- 任何项目内 `trellis update` 必须绑定独立 system Task/update ID，并通过 `tools/trellis_workspace/update_transaction.py` 的事务核心。
- 适用于 managed template、本地 fork、平台镜像和 `.new/.backup-*` sidecar；正式 Harness manifest/report 接线由 Integration Task 完成。

## 2. Signatures

- `LocalForkEntry`、`ForkResolution`、`classify_hashes`、`assess_entry`、`convergence_entries`。
- `UpdateRequest(update_id, task_id, parent_task_id, session_id, fencing_epoch, trellis_version, branch_ref, entries, message)`。
- `UpdateTransaction.discover/run/resolve/projection/rollback`。
- adapters：`Materializer`、`Validator`、`commit_request_factory`、可选 `materialization_reconciler`。

## 3. Contracts

- 三方 hash：`B=last converged upstream baseline`、`L=materialize 前 local`、`U=materialized upstream candidate`；分类仅为 clean/local-changed/upstream-changed/both-changed。
- update claim 在 SQLite `BEGIN IMMEDIATE` 内原子完成；state 带 revision，写入使用 compare-and-swap，禁止跨进程 last-write-wins。
- materialize 前必须 `CheckpointRuntime.create(reason="update", protection=True, manual_only=True)` 并 verify Task/session/epoch/reason/protection/managed path binding。
- materializer 前后必须保持 HEAD/default index/stash/non-target 与 managed local hash；runtime 自己扫描 sidecar path/type/content digest，不信任 adapter 自报。
- existing `.new/.backup-*` 不得删除或修改。upstream-changed 仅在 local 仍等于 baseline、candidate hash 正确时原子应用；sidecar 保留。deletion/both-changed 进入人工 resolution。
- validation 重新检查 result/sidecar evidence。CommitRequest 必须精确绑定 Task/session/epoch/paths/input hashes/checkpoint/ref/validation；canonical receipt、commit==new_head 与 current ref 再验证后才能 converge。
- convergence 只返回 projection/新 manifest entries；不直接写 `.harness/shared/local-forks.json`。
- rollback 必须 preview→confirmed→applying，plan ID 同时作为 rescue journal ID；partial/crash 后发现原 journal 并 resume。`committing/committed/converged` 只能通过新反向事务回滚。

## 4. Validation & Error Matrix

| 条件 | 结果 |
|---|---|
| update ID 同 payload | 幂等返回 persisted state |
| update ID 异 payload / 另一活动 update / stale revision | `UpdateConflict` |
| checkpoint 身份或 verify 失败 | blocked，runner 不执行 |
| materializer 改 Git identity、managed/non-target 或 sidecar | recovery-required |
| both-changed、tombstone、stale resolution/result | resolving/blocked |
| validation digest/result hashes 不一致 | blocked，不提交 |
| CommitRequest/receipt/ref/checkpoint 任一不一致 | recovery-required，不 converge |
| rollback preview stale/未确认 | 零写入 |
| partial rollback | recovery-required，按原 journal resume |

## 5. Good / Base / Bad Cases

- Good：local==baseline，upstream candidate 改变；候选原子应用、`.new` 保留、验证与 receipt 后 converge。
- Base：materializer 后崩溃；根据 persisted pre-inventory、identity 和 reconciler/`.new` 对账，不盲目重跑 updater。
- Bad：信任 adapter 的 sidecar 列表、只用进程内锁、receipt 前更新 baseline、或对 published update 执行 reset/restore。

## 6. Tests Required

- 四类 hash、allowed divergence、manual resolution stale/tombstone。
- 跨连接原子 claim、request conflict、revision CAS。
- checkpoint identity mismatch、materializer identity/managed/non-target/sidecar tamper。
- upstream safe apply 与 replace 后崩溃幂等、materializing recovery。
- validation failure、CommitRequest identity、receipt commit/new_head/ref/tamper。
- projection unresolved evidence、rollback plan confirmation 与 partial journal resume。
- 回归 daemon/db/session/lease/checkpoint/coordinator/update 全套及两实现文件 `py_compile`。

## 7. Wrong vs Correct

### Wrong

直接运行 `trellis update --force`，然后根据文件是否存在判断成功并删除 `.new`。

### Correct

先原子 claim update Task、验证保护性 checkpoint，用 `--create-new` 物化并由 runtime 扫描证据；完成三方分类/人工决议/验证，再经 private-index coordinator 提交，canonical receipt/ref 全部一致后生成 convergence projection。
## Sidecar inventory and lifecycle adapters

### 1. Scope / Trigger

Use when exposing Trellis-update sidecar evidence to Harness or validating a legacy handoff.

### 2. Signatures

- `canonical_digest(value) -> str` reuses the update transaction canonical JSON digest.
- `sidecar_inventory(root) -> {repo_path: {kind, digest}}` records file/directory/symlink content evidence without deleting or merging; lifecycle consumers pair it with an independent mode/permission digest.
- `sidecar_permission_digest(root, inventory=None) -> str` records protected sidecar mode bits without changing the historical D/F content digest.
- `legacy_sidecar_manifest(root) -> (count, digest, rows)` reproduces the historical D/F LF/UTF-8/no-trailing-newline digest.

### 3. Contracts

- `.new` files and `.backup-*` directories are protected inputs; additions, removals, content changes, permission/symlink changes, and unreadable paths fail closed.
- Manifest v1 inventory and the legacy D/F digest are distinct algorithms; a new digest must never substitute for legacy evidence.
- Sidecar inventory documents have exact top-level keys `schema_version/source_handoff_hash/legacy_digest/manifest_v1_digest/permission_digest/count/entries`; each entry has live/candidate hashes, kind, disposition, owner, verify commands, and next task.
- Divergent candidates require a reviewed disposition; unknown paths fail closed instead of being silently labeled `preserve-local`. `.claude/worktrees/**` is historical and excluded from the live candidate inventory.

### 4. Validation & Error Matrix

| Condition | Result |
|---|---|
| Sidecar add/remove/content/symlink/permission drift | UpdateRecoveryRequired/LifecycleError |
| Unknown inventory field or disposition | reject exact schema |
| Identical candidate | record `identical`; retain sidecar |
| Divergent candidate | `preserve-local`, `accept-upstream-pending`, or `defer-to-capability`; no auto-merge |

### 5. Good/Base/Bad Cases

- Good: inventory is recomputed before and after materialization and protected paths are unchanged.
- Base: Windows CRLF worktree evidence is compared to Git LF blobs by normalized content while the recorded live hash remains exact.
- Bad: deleting a `.new` file to make a health check green or using a guessed digest algorithm.

### 6. Tests Required

Cover file/directory/symlink inventory, legacy digest reproduction, unreadable failure, exact schema, and preservation across update recovery.

### 7. Wrong vs Correct

#### Wrong

Replace the legacy handoff digest with the new manifest digest because both enumerate 119 entries.

#### Correct

Verify the historical D/F digest first, then record the independent manifest v1 digest for future transactions.
