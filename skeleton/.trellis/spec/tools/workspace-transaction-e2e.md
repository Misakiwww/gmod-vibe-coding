# Workspace Transaction E2E Contract

## 1. Scope / Trigger

- Required before promoting shared-workspace transaction modes or changing runtime crash/recovery behavior.
- Tests run only in disposable pytest repositories and never execute destructive Git in the real workspace.

## 2. Signatures

- `RepositoryFactory.create(seed, tracked=500, untracked=300)`
- `RepositoryFixture.validate_disposable/baseline/open_db/spawn_spec`
- `FileBarrier.arrive/wait_for/release/abort`
- subprocess worker CLI: `python -m tools.trellis_workspace.e2e.fixtures.fault_injector --worker-spec <json>`
- `e2e_receipt(kind, fixture, policy_hash, evidence, observed_at)`

## 3. Contracts

- Worker independently validates disposable nonce, fixture base, repo/common-dir/evidence/DB containment, actual Git common-dir, and exclusion of the real repository before any Git/DB action.
- Windows barriers use exclusive arrived files, bounded controller/worker timeouts, release/abort files, and fsynced ordered JSONL evidence; no inherited fork primitives.
- Concurrent commit workers use separate processes/SQLite connections and real SessionTaskRuntime, LeaseRuntime, CheckpointRuntime and coordinator authorization.
- Crash scenarios cover WAL pending/completed/failed replay, checkpoint object/ref/entity/manifest identity, coordinator before/after-CAS and receipt recovery, handoff six-stage reopen/replay, update/rescue reopen, watcher freeze/rescue/audit and break-glass replay.
- Six Harness receipts are generated from the corresponding real pytest scenario subprocess results and unified under one suite project/policy. Evidence binds node ID, exit code, and stdout/stderr digests.

## 4. Validation & Error Matrix

| Condition | Result |
|---|---|
| Worker marker/path/common-dir mismatch | exit before Git/DB |
| Barrier timeout/abort | ordered evidence; fail closed |
| Second writer/old epoch/stale lease | reject; owner unchanged |
| CAS race | winner preserved; loser rebuilds or safely exhausts |
| Missing/tampered checkpoint component | invalid/recovery-required; no unsafe reconcile |
| Crash after ref before receipt/completed state | exact idempotent receipt recovery; no duplicate commit |
| Handoff jump/drift/replay | jump/drift reject; replay idempotent; frozen until unique claim |
| Missing/duplicate E2E kind | Harness multi-writer promotion blocked |

## 5. Good / Base / Bad Cases

- Good: 500+300 corpus, special paths, default index, stash and non-target hashes survive checkpoint/commit/reopen; six real receipts promote.
- Base: injected crash reopens to a persisted recoverable state or explicit recovery-required.
- Bad: testing only exception classes, sharing SQLite connections across threads, synthesizing receipt evidence, or trusting controller-only disposable checks.

## 6. Tests Required

- Real subprocess concurrency/barrier and authorization.
- WAL/checkpoint/coordinator/handoff/update/guard crash matrices.
- Missing executable/degraded daemon/shared-strict launcher contracts.
- Suite-level six-kind receipt aggregation with complete/missing/duplicate evaluator cases.
- Full runtime + E2E regression and fixture `py_compile`.

## 7. Wrong vs Correct

### Wrong

Create six receipt dictionaries with plausible labels after one unrelated green test.

### Correct

Run each named E2E scenario as its own subprocess, require exit 0, hash its node/output evidence, bind all receipts to one suite project/policy, then prove Harness promotion and missing/duplicate rejection.
