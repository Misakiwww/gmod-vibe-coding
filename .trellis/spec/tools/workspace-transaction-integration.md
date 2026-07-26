# Workspace Transaction Integration Contract

## 1. Scope / Trigger

- Final wiring for the shared-workspace runtime across Codex, Claude Code, and shell.
- Integrates public subsystem APIs; it does not duplicate their state machines or authority.
- Also applies when Claude project hooks/settings or launcher argv handling changes: those live files are local forks and must remain receipt-auditable.

## 2. Signatures

- `RuntimeDaemonAdapter.health(evidence)` / `register(payload_without_token)`
- `IntegrationFacade.open/status/prepare_enter/workspace_report/update_plan/close`
- CLI `status`, `enter`, `report`, `update-plan`
- Internal child-argv adapter: `_normalize_child_args(values, *, dry_run, strip_launcher_dry_run_prefix)`
- Claude audit CLI: `python tools/claude_harness_audit.py [--repo PATH] [--claude-home PATH] --scope project|all [--json]`
- `.trellis/scripts/workspace_bridge.py` thin forwarder
- canonical loaders for workspace, promotion, update, and local-fork policies

## 3. Contracts

- SessionTaskRuntime generates the authoritative token/epoch. Adapter registers once, binds Task with that identity, and returns the persisted bound session. Launcher ticket/env use exactly that token; caller-generated tokens are forbidden.
- Explicit project launchers are the only strong platform entry. Hooks only detect ticket/mode and warn; a hook-less host relies on detection only.
- Claude `2.1.176` sub-agent context uses native `SubagentStart` with matcher `^trellis-(implement|check|research)$`. Input uses top-level `agent_type`; output uses `hookSpecificOutput.hookEventName=SubagentStart` plus `additionalContext`. `PreToolUse(Task/Agent)` remains tested fallback code but is not simultaneously registered in live Claude settings.
- Native `SubagentStart` has no prompt field. `trellis-check` chooses finish context only from canonical `task.json.phase == "finishing"`; prompt markers such as `[finish]` are not a second phase source.
- `TRELLIS_GATES_OFF` is not a Stop-gate bypass. If present, the hook appends a deprecation `systemMessage`, removes it from lint subprocess env, and still evaluates lint/drift/wiki. `stop_hook_active=true` remains the loop-prevention escape.
- Child environment secrets are never rendered by CLI. Real launch activates the one-shot ticket before spawn; dry-run does not. Windows `.cmd/.bat` execute through `cmd.exe /d /s /c` with list2cmdline quoting.
- A Windows launcher that receives leading `--dry-run` forwards original `%*` plus the private `--strip-launcher-dry-run-prefix` bridge flag. The CLI may remove exactly one duplicated leading child token only when both private flag and bridge dry-run are true; direct callers keep child `--dry-run` unchanged.
- Claude settings audit emits key/category findings only. It never prints setting values, Authorization/header content, MCP command/env, raw exceptions, or machine-local absolute paths. Project scope may pass while all scope returns manual machine-local risk findings.
- Missing executable, direct launch, or degraded daemon is observe-only and exit 0 when a safe read/launch projection exists.
- Canonical JSON is exact-key, schema-versioned, source-commit-bound, and SHA-256 verified. Unknown/missing fields fail closed.
- Reports live under `.harness/reports/workspace-transaction/`, separate from `harness_health.py` generated files.
- Local forks align with `LocalForkEntry`; baseline changes only through receipt-gated update convergence. `.new/.backup-*` are preserved.
- A task that changes registered live forks writes a pending handoff with pre/post hashes and sidecar digest. The work Task may complete and commit, but it is not archived and platform cutover does not proceed until a lifecycle/update task verifies commit/new_head, produces the convergence receipt, and updates the registry through a reviewed projection. Pre-existing registry debt must be listed separately from task-introduced mismatch.
- Lifecycle publication is library-injection-only: `consume-handoff --apply` must receive an authorized `CommitCoordinator` publisher and canonical `ReceiptStore`; the CLI never invents a publisher or bypasses observe-only policy. Apply must exactly match the tracked, reviewed plan/inventory and must recompute local-fork inputs immediately before publication. After CAS it requires receipt id/request id, receipt hash, commit/new_head, branch/ref and publication path identity before consuming the handoff.

## 4. Validation & Error Matrix

| Condition | Result |
|---|---|
| Session token/binding missing or mismatched | observe-only; no ticket |
| Forged/old token | write authorization rejected |
| Direct/degraded/missing executable | observe-only warning, exit 0 |
| Invalid policy/hash/schema/runtime corruption | stderr + exit 2 |
| Safety blocker without usable projection | exit 1 |
| Hook without valid launcher evidence | warning only; never register/activate |
| Claude SubagentStart without active implement/check Task | visible `additionalContext` warning; no global-task fallback |
| `TRELLIS_GATES_OFF` present | deprecation message; normal Stop gates still run |
| Audit malformed JSON / invalid UTF-8 / unreadable config | fixed redacted finding, exit 2 |
| Audit finds Git wildcard / permission-prompt skip | project/all finding; HIGH risk makes exit 1, no automatic machine-local edit |
| Private launcher strip flag without bridge dry-run or duplicated sentinel | reject with exit 2; do not guess argv |
| Unknown update/fork convergence | manual action; baseline unchanged |
| Live hash differs from `local-forks.json` with pending handoff | integration gate remains failed until receipt consumption; do not hand-edit the hash |

## 5. Good / Base / Bad Cases

- Good: under the initial canonical `observe` policy, wrapper reports observe-only and issues no ticket. After a separately approved enforcement policy is installed, it may register/bind authority and report a strong mode only when a verified guarded Git entrypoint exists.
- Good: Claude SubagentStart receives the active Task through `additionalContext`; project audit exits 0 while all-scope audit reports redacted local permission debt.
- Base: platform executable missing; wrapper returns observe-only successfully with no secret leakage.
- Base: hardening work is committed while its local-fork handoff is pending; the Task stays unarchived and the integration hash assertion remains intentionally red until lifecycle receipt convergence.
- Bad: generating token in launcher, printing child env, adding fake Bash hooks, writing existing harness-health report paths, or updating template hashes manually.
- Bad: registering both native SubagentStart and Task/Agent PreToolUse, using an env variable to disable Stop gates, or changing `local_hash` solely to make a test green.

## 6. Tests Required

- Authority token equals persisted session and authorizes write; forged token fails.
- CLI envelope/exit codes/redaction/ticket activation and Windows cmd quoting.
- Child argv tests cover private sentinel validation, direct child `--dry-run`, spaces/quotes, and dry-run projection without ticket/secret.
- Wrapper discovery/dry-run/missing executable; hook detection-only behavior; skill/command mirror.
- Claude hook tests cover native/fallback schemas, phase-selected finish context, missing Task warning, retired bypass behavior, message merge, and `stop_hook_active`.
- Claude audit tests cover project/all scope, JSON/text output, secret/absolute-path redaction, malformed JSON, invalid UTF-8, and IO errors.
- Four canonical loaders, local-fork coverage and sidecar preservation.
- Full integration must fail on stale local-fork hashes and pass only after the reviewed receipt projection is consumed.
- Independent report namespace/determinism/degraded safety and update-plan projection-only behavior.
- Full runtime + E2E + harness health checks.

## 7. Wrong vs Correct

### Wrong

Launcher invents a token and expects a separately registered session to accept it.

### Correct

Session authority registers and returns the only token/epoch, Task binding is applied with that identity, and ticket/env consume the persisted result. Any mismatch degrades to observe-only.

### Wrong

Use `shift` in a Windows batch launcher and assume `%*` lost the consumed `--dry-run`; or manually replace a registry hash after editing the launcher.

### Correct

Forward original argv with an explicit private strip flag, validate and remove exactly one duplicated sentinel in the CLI, then record the live-file delta in a pending handoff. Update `local-forks.json` only after commit-bound receipt convergence.
## Platform lifecycle integration

### 1. Scope / Trigger

Applies when shared-workspace integration consumes platform lifecycle state or a reviewed Trellis-update handoff.

### 2. Signatures

- `PlatformLifecycle.sync_platforms()` and `health_platforms()` expose deterministic target sets.
- `build_consumption_plan(root, handoff_path, task_id, work_commit, request_id)` returns an exact 14-field public plan plus private coordinator evidence.
- `apply_projection(root, plan, publisher=...) -> receipt projection` requires an authorized publisher.

### 3. Contracts

- The lifecycle adapter never duplicates session, lease, checkpoint, CAS, receipt, or rollback state machines.
- Public plan fields include `registry_before_hash/registry_after_hash/current_head_before_apply/request_id/plan_hash`; registry, inventory, and consumed handoff bytes are supplied only to the existing coordinator publisher.
- A pre-CAS failure leaves registry and handoff pending. A post-CAS receipt failure preserves the published commit and reports recovery-required.

### 4. Validation & Error Matrix

| Condition | Result |
|---|---|
| Plan field set/hash is wrong | reject before publisher |
| Publisher absent or returns unknown status | LifecycleError, zero writes |
| Publisher absent or receipt lacks stable id/hash/new_head/current-ref/path identity | recovery-required/error; no handoff rewrite |

### 5. Good/Base/Bad Cases

- Good: private-index publication stages only lifecycle-owned paths and leaves unrelated dirty files untouched.
- Base: observe-only workspace policy prevents apply until a real checkpoint/lease/session authority is available.
- Bad: direct registry writes from a CLI branch that bypasses CommitCoordinator.

### 6. Tests Required

Assert exact plan schema/hash, publisher requirement, request identity, CAS/recovery behavior, and unchanged default-index/non-target identity.

### 7. Wrong vs Correct

#### Wrong

Treat a successful preview as a receipt and mark the handoff consumed.

#### Correct

Preview only emits deterministic evidence; consumption is written only through a verified canonical receipt.
