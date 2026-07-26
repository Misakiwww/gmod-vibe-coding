# gmod-vibe-coding

**[中文](README.md)** | English

Generic AI-coding collaboration harness — a portable, multi-platform (Claude Code
+ Codex) collaboration skeleton built on the Trellis workflow, layered with code
intelligence (GitNexus), an optional GMod profile, and an evidence research
stack. Battle-tested.

`npm install` → `npx gmod-vibe-coding-init` → a clean collaboration harness
(**new project or overlay an existing one**, non-destructive by default).

## Core features

- **Trellis workflow**: Plan → Execute → Finish, with spec / code / wiki consistency
- **Multi-platform**: Claude Code + Codex (agents / skills / hooks overlay synced)
- **Code intelligence**: GitNexus (`context` / `impact` / `query` / `trace`
  instead of blind grep) + GMod phases (`gmod_scope` / `gmod_routes` / `gmod_metatype`)
- **Sub-agent orchestration**: 9 role-specialized agents, main session as
  orchestrator, context isolation saves tokens
- **GMod profile** (optional): agents / skills / Lua tooling / guardrails G1-G11 /
  server-sync / hotreload
- **Evidence research stack** (optional): smart-search (multi-provider web
  research) + assay (evidence → decision → knowledge workbench)

## Quick start

```bash
# new project
mkdir my-project && cd my-project && npm init -y
npm install @misakiwww/gmod-vibe-coding
npx gmod-vibe-coding-init            # interactive: project name + platform

# or overlay an existing project (non-destructive, skips existing by default):
# cd existing-project
# npm install --save-dev @misakiwww/gmod-vibe-coding
# npx gmod-vibe-coding-init          # --force to overwrite
```

AI agent deployment protocol (structured consumption) in
**[Deployment guide](docs/deployment.md)**; human install/deploy steps above in this README.

## Workflow

A three-phase loop, each with role-specialized sub-agents; the main session is
the orchestrator (decide + dispatch + synthesize). Spec / research / wiki are
persisted throughout, recoverable across sessions.

### Full flow

```mermaid
flowchart TD
    Start([User request]) --> Clarify[Main session<br/>clarify: what / for whom / acceptance]
    Clarify --> Create[task.py create]
    Create --> BS[trellis-brainstorm<br/>relentless interview + open-branch ledger + self-answer trails]
    BS --> Complex{Complex task?}
    Complex -->|yes: new msg / cross-mode / G1| WF[trellis-wireframe<br/>mechanism / UI / state-flow sketches]
    WF --> RS[trellis-research<br/>code / docs findings persisted]
    Complex -->|no: lightweight| RS
    RS --> Artifacts[/"prd.md + design.md + implement.md"/]
    Artifacts --> RV[trellis-review<br/>G8 adversarial review: APPROVE / REVISE]
    RV -->|REVISE| BS
    RV -->|APPROVE| GoLive[task.py start]
    GoLive --> IM[trellis-implement<br/>follow implement.md + grep/verify self-answer + auto-commit]
    IM --> CK[trellis-check<br/>quality review + self-fix]
    CK -->|issues| IM
    CK -->|clean| Verify[Verify: test matrix]
    Verify --> SW[trellis-spec-wiki-writer<br/>persist executable spec + architecture wiki]
    SW --> CD[commit-drafter<br/>draft ordered commit plan by convention]
    CD --> Done[task.py complete / archive]
    Done --> End([Delivered])
```

### Phase 1 — Plan

Turn a fuzzy request into implementable planning artifacts. **Open-branch ledger
drained + five-category coverage matrix + self-answer trails** are hard
preconditions for "ready".

| Node | Role | Input | Output |
|------|------|-------|--------|
| Main session | orchestrator | user request | clarified three-question + `task.py create` |
| `trellis-brainstorm` | interview | prd template | `prd.md` (goal / acceptance / ledger drained / self-answer list) |
| `trellis-wireframe` | sketches (complex) | mechanisms / UI / state flows | Mermaid / ASCII diffable sketches |
| `trellis-research` | research | unresolved code / docs / external | `research/*.md` (one file per question) |
| `trellis-review` | adversarial review | all planning artifacts | `review.md`: APPROVE / REVISE (back to brainstorm) |

Artifacts: `prd.md` (lightweight) / `prd.md` + `design.md` + `implement.md`
(complex). `task.py start` requires passing `trellis-review` (G8 gate).

### Phase 2 — Execute

Implement per `implement.md`, auto-commit with trails, quality-check loop.

| Node | Role | Input | Output |
|------|------|-------|--------|
| `trellis-implement` | implement | `implement.md` checklist + jsonl spec refs | code + grep/verify self-answer trails + auto-commit |
| `trellis-check` | quality check | diff + spec contracts | issue list + **self-fix** (not just report) |

`trellis-implement` auto-commits each meaningful step; `trellis-check` **fixes
issues itself** (not just lists them) — loops until clean before Phase 3.

### Phase 2.5 — Test (GMod profile extension)

The GMod profile inserts **Phase 2.5 Test** (five-layer verification matrix) between Phase 2 (Execute) and Phase 3 (Finish) of the generic Trellis workflow. Defined in `profiles/gmod/spec/guides/gmod-workflow.md`; layers and tools in [`testing-layers.md`](profiles/gmod/spec/guides/testing-layers.md); probe orchestration and decision tree in [`testing-guide.md`](profiles/gmod/spec/guides/testing-guide.md).

| Layer | Sub-layer / tool | Blocking level |
|-------|------------------|----------------|
| L1 static + simulation | L1a LuaLS / L1b Rust engine / L1c pure-fn / L1d lint | L1b high + L1d E-level hard-block; others soft |
| L2 isolated runtime | GLuaTest (local `<local_srcds>`) | hard-block (FAIL = real bug) |
| L3 production | `probe_orchestrator.py` + `<testserver>` | hard-block |
| U-track (optional) | declarative UI framework geometry probe | hard-block (same as C-track) |

### Phase 3 — Finish

Verify + knowledge persistence + ordered delivery.

| Node | Role | Input | Output |
|------|------|-------|--------|
| Verify | test matrix | changes | test results (L1a LuaLS / L1b Rust engine / L1c pure-fn / L1d lint / L2 GLuaTest / L3 probe) |
| `trellis-spec-wiki-writer` | archive | code changes + decisions | executable spec (`.trellis/spec/`) + architecture wiki (`.trellis/wiki/`) |
| `commit-drafter` | commit drafting | git status + log | ordered commit plan (msg + files, separating this-session vs unidentified dirty files) |
| `task.py complete/archive` | wrap up | done | task archived |

### Orchestration

- **Main session = single orchestrator**: decides, dispatches sub-agents,
  synthesizes, interacts with user — doesn't write large code blocks itself
  (saves context)
- **Sub-agents = context-isolated**: each has its own context window (saves
  tokens + focus), results flow back to the main session
- **`trellis-channel`** skill: concurrent multi-agent communication (progress /
  handoff / blocking)
- **`trellis-meta`** skill: cross-phase state coordination + multi-platform file
  sync (`.claude/` ↔ `.codex/` ↔ `.agents/`)
- **`trellis-session-insight`** skill: session health + token budget + compact timing
- **`trellis-break-loop`** skill: infinite-loop detection + escape
- **`trellis-before-dev`** / **`trellis-spec-bootstrap`** / **`trellis-update-spec`**:
  pre-dev + spec bootstrap + incremental update
- **wiki-***: `wiki-ingest` (persist) / `wiki-query` (retrieve) / `wiki-lint`
  (validate) / `wiki-sync` (sync)

## Toolbox

### Package scripts (`scripts/`)

| Command | Purpose | When |
|---------|---------|------|
| `npx gmod-vibe-coding-init` | Overlay the collaboration harness (agents/skills/hooks/specs/tools) | Install / overlay existing project (non-destructive) |
| `add:gitnexus` | Install GitNexus + configure MCP (all detected editors) | Want code intelligence (context/impact/query) |
| `add:gmod` | Overlay GMod profile (agents/skills/Lua tools/guardrails/server-sync/hotreload) | Garry's Mod project |
| `add:smart-search` | Overlay smart-search (multi-provider web research CLI) | Want deep external research |
| `add:assay` | Overlay assay (evidence → decision → knowledge workbench) | Want persistent decision/knowledge tracking |
| `sync:vendor` | Update vendored GitNexus dist from fork (git pull + build + rsync) | Maintenance: fork updated |
| `sync:tools` | Update profiles/gmod/tools from source repo (sed + grep verify) | Maintenance: source tools updated |

> `add:*` / `sync:*` live in `scripts/`; overlay projects invoke them from
> `node_modules/@misakiwww/gmod-vibe-coding/scripts/` (AI agent call decisions see [Deployment guide](docs/deployment.md)).

### Agents (`.claude/agents/` + `.codex/agents/`, 9)

| Agent | Phase | Responsibility |
|-------|-------|----------------|
| `trellis-brainstorm` | Plan | Interview to shared understanding, drain open-branch ledger, self-answer trails |
| `trellis-wireframe` | Plan | Diffable sketches for mechanisms / UI / maps / state flows / net timing (Mermaid + ASCII) |
| `trellis-research` | Plan | Single-topic deep research, findings persisted to `research/*.md` |
| `trellis-review` | Plan | Adversarial review of planning artifacts, G8 checklist APPROVE/REVISE (read-only) |
| `trellis-implement` | Execute | Implement per `implement.md`, grep/verify self-answer + auto-commit |
| `trellis-check` | Execute | Quality review against spec, **self-fixes** issues (not just reports) |
| `trellis-spec-wiki-writer` | Finish | Persist executable spec + architecture wiki (docs only, no source/git) |
| `commit-drafter` | Finish | Read git status + log, draft ordered commit plan by convention (draft only, no execution) |
| `gmod-explore` | (GMod) | Build GMod execution / data / lifecycle / integration maps from wiki/spec/code/history |

### Skills (`.claude/skills/`, 15 base; plus 6 `gitnexus-*` via `add:gitnexus` overlay — see "Code understanding" below)

**Flow coordination**: `trellis-before-dev` (pre-dev) · `trellis-break-loop`
(loop escape) · `trellis-channel` (multi-agent comms) · `trellis-meta`
(cross-phase + platform sync) · `trellis-session-insight` (session health)

**spec/wiki**: `trellis-spec-bootstrap` (spec bootstrap) · `trellis-update-spec`
(incremental update) · `wiki-ingest` (persist) · `wiki-query` (retrieve) ·
`wiki-lint` (validate) · `wiki-sync` (sync)

**Quality**: `trellis-check` (review + self-fix)

**GMod**: `gmod-evidence-research` (compile validated evidence packs)

**General**: `grill-me` (self-interrogation)

### Governance tools (`tools/`)

**Branch / changelog**: `branch-doctor.py` (branch health, read-only) ·
`changelog_gen.py` (AI changelog, dev + player editions)

**Harness governance**: `harness_health.py` / `harness_health_policy.py` /
`harness_health_scans.py` (health scan + policy) · `harness_sync.py`
(multi-platform skill sync) · `harness_lifecycle.py` (lifecycle) ·
`claude_harness_audit.py` (audit)

**Workspace transactions**: `trellis_workspace/` (commit / archive / branch
safety gates — atomic multi-step operations)

**GMod** (overlaid by `add:gmod` into `tools/`; base ships only harness/governance
scripts): `glua_test/` (L1b Rust engine; prebuilt `bin/glua_test.exe` for Windows,
Linux/mac need `cargo build --release`) · `probe_orchestrator.py` +
`console_probe_summary.py` + `mcp_ssh/` (headless-server probing, parameterized —
no hardcoded paths) · `server-sync/` · `hotreload/` · `lua_contract_lint.py` ·
`luals_check.py` · `bsp_*` · `mapport*` · `full_repack.py`

> **Dedicated Server notice**: `server-sync` / `hotreload` / the probe trio touch
> GMod dedicated servers (srcds) via remote SSH/RCON/hot-reload and require explicit
> user approval before running (dist enables them only after `add:gmod` + an explicit
> policy config).

> **hooks wiring**: Claude-platform hooks are written automatically by `init.mjs`
> into `.claude/settings.json`; Codex-platform hooks must be wired manually into
> `.codex/config.toml` (dist does not modify global Codex config — by design).

## Code intelligence (GitNexus)

After `add:gitnexus`, the AI uses graph queries instead of blind grep:

- **`context({name})`** — 360° symbol view (all callers / callees / refs)
- **`impact({target, direction})`** — change blast radius (upstream who-depends /
  downstream depends-on), HIGH/CRITICAL risk warnings
- **`query({search})`** — natural-language execution-flow search (process)
- **`trace({from, to})`** — shortest call path A → B
- **`rename({symbol, new_name})`** — graph-aware safe rename (not find-replace)
- **`detect_changes()`** — git diff → affected execution flows (pre-commit)

GMod projects (`add:gmod`) add: `gmod_scope` / `gmod_routes` / `gmod_metatype`
(solves grep-on-name blind spots — disambiguates same-named Panel/SWEP/ENT/meta
methods).

After install, `.claude/skills/gitnexus-*/` provides MCP usage guides (exploring
/ impact-analysis / debugging / refactoring / guide / cli) so the AI picks the
right tool and workflow for each task.

See [`docs/gitnexus.md`](docs/gitnexus.md).

## Customization & maintenance

- **Customization**: [`docs/customization.md`](docs/customization.md) (guardrails,
  core-files, platform conventions)
- **Maintenance**: [`docs/maintenance.md`](docs/maintenance.md) (tracking
  `@mindfoldhq/trellis` updates, fork governance)
- **Sync vendored copies**: [`docs/sync.md`](docs/sync.md)
- **GMod profile details**: [`docs/gmod-profile.md`](docs/gmod-profile.md)
- **Evidence research stack**: [`docs/evidence-stack.md`](docs/evidence-stack.md)

## License

MIT
