# Checkpoint / Rescue Contract

## 1. Scope / Trigger

- `checkpoint.py` 创建/验证不可变 Git object/ref 快照；`rescue.py` 提供 trigger reason、preview/restore/replay；`gc.py` 提供 retention mark 与保护性 sweep。
- 真实 watcher/platform trigger、commit coordinator、远端备份不在本模块。

## 2. Signatures

- `CheckpointRuntime.create/get/list/verify/manifest/reconcile_refs`
- `RescueRuntime.create/preview/execute/resume/rollback`
- `CheckpointGC.mark/sweep/resume/release_manual`
- refs：`refs/trellis/checkpoints/<checkpoint_id>`、`refs/trellis/rescue/<checkpoint_id>`。

## 3. Contracts

- 内容通过临时 `GIT_INDEX_FILE`、Git objects/tree/commit/ref 保存；默认 index、HEAD、stash 不变。
- manifest 绑定 `checkpoint_id`、canonical `ref`、tree、owner/epoch、HEAD/index tree/dirty hash、reason/kind/time/protection/manual flags；entity/ref/object/manifest 任一不一致即 invalid。
- 工作区文件 blob 使用 `hash-object --path`，与 Git clean filter/Windows 换行语义一致。
- restore plan 必须重新 preview 等值校验；执行前创建 manual rescue。逐文件 temp+atomic replace，多文件不承诺原子；partial apply 进入 recovery-required，并以 persisted applied/pending journal replay/rollback。
- GC mark 后 sweep/resume 必须重查当前 Task 状态；先创建并验证 `gc-protection`，再按 ref-first/entity-second 写 sweep journal。rescue/update/break-glass/manual-only 未释放不 sweep；`gc-protection` 永不可释放。

## 4. Validation & Error Matrix

| 条件 | 结果 |
|---|---|
| alias ref、entity/manifest/hash/tree 不一致 | invalid；reconcile 不恢复第二 entity |
| owner/epoch 无效、daemon degraded | checkpoint 写 fail-closed |
| restore scope/conflict/stale plan/rescue 失败 | 不写工作区 |
| restore 中断或待处理路径被外部修改 | recovery-required，保留 rescue |
| GC 未确认、plan stale、Task 重新 active/unknown | 拒绝 sweep |
| ref 已删、entity 未 swept 的中断 | resume 对账后幂等完成 |
| manual release 未确认或目标为 gc-protection | 拒绝 |

## 5. Good / Base / Bad Cases

- Good：500 tracked + 300 untracked、delete/rename/special path 快照可验证，Git identity 前后不变。
- Base：restore 第二个文件前中断，journal 记录第一项 applied，重启后 resume 或 rollback。
- Bad：仅按 ref 尾段推导 checkpoint ID、信任旧 restore/GC plan、或在无保护 checkpoint 时删除 ref。

## 6. Tests Required

- `test_checkpoint.py` 覆盖大工作区、clean filter rename、alias/entity tamper、refs/manifest 验证和 package/direct import。
- 覆盖 rescue reasons、scope/stale plan、partial restore resume/rollback。
- 覆盖 30 天/最近 20/Task state/manual protection、mandatory protection、partial GC replay。
- 回归：`pytest test_daemon.py test_db.py test_session.py test_lease.py test_checkpoint.py` 与三文件 `py_compile`。

## 7. Wrong vs Correct

### Wrong

把 rescue ref 当成“存在即可信”，或复用旧 plan 直接覆盖/删除。

### Correct

每次操作重新绑定 canonical identity、校验当前 owner/workspace/Task 状态，并在 restore/GC 写入前创建可验证的 rescue/protection checkpoint 与持久 journal。
