# Git Guard and Platform Adapter Contract

## 1. Scope / Trigger

- Applies whenever ZCode, Codex, Claude Code, or a shell runs inside the shared repository workspace.
- Core modules produce policy, launch evidence, hook plans, and recovery state. Platform files and repository hooks are wired only by the integration task.

## 2. Signatures

- `parse_git_argv(argv, repository) -> GuardDecision`
- `EnvelopeStore.issue/consume(...) -> MutationEnvelope`
- `build_hook_plan(repo_root, target_path=".githooks") -> HookPlan`
- `WatcherRuntime.initialize/expect/sample/audit/projection(...)`
- `BreakGlassRuntime.authorize/complete(...)`
- `detect_worktree(repo_root, policy=None) -> WorktreeEvidence`
- `TicketStore.create/activate/delegate(...)`
- `WorkspaceLauncher.prepare(...) -> LaunchContext`

## 3. Contracts

- Git commands are read-only, coordinator-route, hard-deny, or break-glass. Unknown commands, repository escapes, aliases, absolute Git executables, and ambiguous shell commands fail closed.
- Shared worktrees require current session/epoch evidence and a one-shot mutation envelope. Independent worktrees remain compatible but publication stays Task/receipt audited. Direct or degraded launch is observe-only.
- `TRELLIS_WORKSPACE_*` evidence and guarded PATH changes exist only in the child environment; never mutate user or system environment.
- Mutation envelopes and launch tickets are consumed with SQLite compare-and-set in one transaction. Read-then-write is forbidden because two processes can replay the same evidence.
- Child delegation validates the process tree and rotates token/ticket; old evidence becomes invalid.
- Expected watcher mutations are suppressed only when the stored envelope is consumed, repository-matched, unexpired at sample time, and its session/epoch remains current.
- Freeze state and queue/lease freezing share one SQLite transaction through `freeze(reason, evidence, conn)`. Callback failure rolls back the boundary and persists recovery-required.
- Hook plans preserve `core.hooksPath`, bind existing hook content digests, and use backup-before-install instead of self-chaining when current and target hook paths match.

## 4. Validation & Error Matrix

| Condition | Result |
|---|---|
| Unknown/ambiguous Git argv or repository escape | deny, fail closed |
| Missing, expired, replayed, or fenced envelope/ticket | deny |
| Daemon degraded, executable missing, or Task binding mismatch | observe-only |
| Expected mutation expires or is fenced after registration | remove expectation; continue external double-sample detection |
| Freeze adapter fails inside shared transaction | rollback atomic freeze; recovery-required |
| Rescue creation/verification fails | remain frozen/recovery-required |
| Break-glass kind/argv/audit validation fails | remain frozen/recovery-required |

## 5. Good / Base / Bad Cases

- Good: launcher registers the exact Task binding, activates a one-shot ticket, routes mutation through the coordinator, and watcher suppresses only the matching live consumed envelope.
- Base: ZCode has no hooks or a platform executable is unavailable; the projection remains observe-only and relies on detection/recovery rather than claiming prevention.
- Bad: checking `used=False` and later writing `used=True`, trusting an old expectation without revalidation, or committing watcher state before the lease/queue freeze callback.

## 6. Tests Required

- Command matrix including `-C`, `--git-dir`, `--work-tree`, aliases, absolute executables, and shell ambiguity.
- Cross-connection races proving exactly one envelope consume and one ticket activation succeeds.
- Ticket expiry/replay/old epoch, exact Task binding, process-tree delegation, and token rotation.
- Hook content digest drift and current-path self-chain prevention.
- Expected mutation expiry/fencing between `expect()` and `sample()`.
- Atomic freeze rollback, rescue failure, external-write reason, recovery audit, and break-glass kind/replay/crash behavior.
- Focused guard tests plus full daemon/db/session/lease/checkpoint/coordinator/update/guard regression.

## 7. Wrong vs Correct

### Wrong

Read a ticket or envelope, validate it in application code, then save `used=true` in a second transaction.

### Correct

Inside one SQLite write transaction, compare the persisted old JSON/evidence and conditionally replace it with the consumed state; require exactly one updated row. Apply the same rule to freeze boundaries and revalidate time-sensitive evidence at the moment it is used.
