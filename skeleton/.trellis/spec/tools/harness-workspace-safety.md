# Harness Workspace Safety Contract

## 1. Scope / Trigger

- Use when Harness evaluates shared-workspace safety, update convergence, transaction convergence, or promotion between observe/single-writer/multi-writer modes.
- The core is read-only and adapter-neutral. Actual Harness reports, policy files, platform wiring, freeze, degrade, and promotion writes belong to integration code.

## 2. Signatures

- `WorkspaceSafetyPolicy.from_mapping(mapping)` and computed `policy_hash`
- `EvidenceAdapter.read(snapshot_at) -> EvidenceSnapshot`
- `EvidenceAdapters.collect(snapshot_at)`
- `build_report(policy, adapters, mode, source_commit, snapshot_at, ...) -> SafetyReport`
- `evaluate_promotion(policy, samples, current_mode, now) -> PromotionDecision`

## 3. Contracts

- Existing Harness enums remain unchanged: severity=`OK/INFO/STALE/DRIFT`; fix category=`safe-auto/category-gated/accept-and-update/suppress`. Manual-only is an action guard, not another category.
- Policy hash is recomputed from canonical policy content; caller-supplied hashes are verified, never trusted.
- All seven adapters receive the same aware UTC snapshot time and return versioned `ok/unavailable/corrupt` evidence with project, commit, payload digest, and error semantics. Missing/corrupt evidence is blocking, not an empty healthy state.
- Reports scan workspace safety, update convergence, and transaction convergence. Finding IDs and report digests are deterministic and order-independent.
- Display-only `detail` and `generated_at` do not affect report identity. Historical samples carry detail-free finding evidence, provenance, and enough stable fields to recompute both findings and report digests.
- Promotion uses only the continuous valid suffix with matching project/schema/policy/mode, monotonic time, cadence, zero DRIFT/manual-only, and self-verifying sample evidence.
- Single-writer requires >=7 days and >=100 samples. Multi-writer requires >=14 days and >=500 samples, all six exact E2E kinds, unique window-bound receipts, and an independent APPROVE review bound to the sample report digest.
- Redline degradation is exact: multi→single, single→observe, observe stays observe with freeze recommendation. The core never executes mutation.

## 4. Validation & Error Matrix

| Condition | Result |
|---|---|
| Unknown schema/enum/field or forged policy hash | reject/fail closed |
| Adapter unavailable, corrupt, or provenance mismatch | error report; block promotion |
| Manual-only STALE or any DRIFT | invalid sample |
| Forged findings/report digest | invalid sample; freeze-and-degrade |
| Duplicate/out-of-order/future sample or wrong mode | truncate/block; freeze-and-degrade |
| Receipt duplicate, wrong kind/project/policy/result/time | multi promotion blocked |
| Review wrong digest/project/policy/result/identity/time | multi promotion blocked |

## 5. Good / Base / Bad Cases

- Good: seven aligned snapshots build a self-verifying report; a continuous clean history recommends the next mode without writing it.
- Base: thresholds are incomplete; recommendation is `hold` with explicit missing evidence.
- Bad: trusting `sample.valid`, arbitrary receipt/review strings, treating unavailable adapters as empty, or hashing generated time/display prose.

## 6. Tests Required

- Three-domain redlines and unavailable/corrupt evidence.
- Policy/report/finding deterministic hashes and forged hash rejection.
- Exact time/sample boundaries, gaps, invalid middle samples, mode mismatch, future/duplicate IDs.
- Six E2E kinds, unique receipts, window/project/policy/PASS binding.
- Independent review binding to self-verifying report digest.
- Exact degradation targets and proof the core never invokes mutation.
- Full workspace runtime regression and `py_compile`.

## 7. Wrong vs Correct

### Wrong

Accept a history row because it says `valid=true`, then accept an independent review because it contains any non-empty report string.

### Correct

Recompute detail-free findings and report digests from the sample's stable evidence and provenance; only then accept a review that binds the exact digest, project, policy, result, reviewer identity, independence flag, and sample time.
