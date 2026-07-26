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
- **Code intelligence**: GitNexus (`context` / `impact` / `query` instead of blind
  grep) + GMod phases (`gmod_scope` / `gmod_routes` / `gmod_metatype`)
- **Sub-agent orchestration**: brainstorm / wireframe / research / implement /
  check / review / spec-wiki-writer roles, main session as orchestrator
- **GMod profile** (optional): agents / skills / Lua tooling / guardrails /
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

Full deployment (prerequisites / verification / GMod server / AI protocol) in
**[Deployment guide](docs/deployment.md)**.

## Workflow

Trellis has three phases, each with sub-agent roles; the main session is the
orchestrator (decide + dispatch + synthesize).

### Phase 1 — Plan

Main session clarifies requirements (what / for whom / acceptance) →
`trellis-brainstorm` (relentless interview + open-branch ledger + self-answer
trails) → `trellis-wireframe` (sketches for complex mechanisms / UI / state
flows) → `trellis-research` (findings persisted to research/) → produces
`prd.md` / `design.md` / `implement.md` → `trellis-review` adversarial review →
`task.py start`.

### Phase 2 — Execute

`trellis-implement` follows the `implement.md` checklist (grep / verify
self-answer trails + auto-commit) → `trellis-check` quality review + self-fix.

### Phase 3 — Finish

Verify (test matrix) → `trellis-spec-wiki-writer` persists executable contracts
(spec) + architecture long-form (wiki) → `commit-drafter` drafts ordered
commits → `task.py complete` / `archive`.

### Orchestration

- **Main session**: the single orchestrator — decides, dispatches sub-agents,
  synthesizes, interacts with the user
- **Sub-agents**: context-isolated (saves tokens + focus), role-specialized
- **`trellis-channel`**: concurrent multi-agent communication
- **`trellis-meta`**: cross-phase state coordination + platform file sync
- **`trellis-session-insight`**: session health + token budget tracking

## Toolbox

### Package scripts

| Command | Purpose |
|---------|---------|
| `npx gmod-vibe-coding-init` | Overlay the collaboration harness (new / existing project, non-destructive) |
| `add:gitnexus` | Install GitNexus code intelligence + MCP (context / impact / query) |
| `add:gmod` | Overlay the GMod profile (agents / skills / Lua tooling / guardrails G1-G9) |
| `add:smart-search` | Overlay smart-search (multi-provider web research CLI) |
| `add:assay` | Overlay assay (evidence → decision → knowledge workbench) |
| `sync:vendor` | Update vendored GitNexus dist from the fork (maintenance) |
| `sync:tools` | Update profiles/gmod/tools from the source repo (maintenance) |

> `add:*` / `sync:*` live in `scripts/`; overlay projects invoke them from
> `node_modules/@misakiwww/gmod-vibe-coding/scripts/` (see [Deployment guide](docs/deployment.md)).

### Agents (`.claude/agents/` + `.codex/agents/`)

`trellis-brainstorm` · `trellis-wireframe` · `trellis-research` ·
`trellis-implement` · `trellis-check` · `trellis-review` ·
`trellis-spec-wiki-writer` · `commit-drafter` · `gmod-explore` (GMod)

### Skills (`.claude/skills/`)

`trellis-before-dev` · `trellis-brainstorm` · `trellis-break-loop` ·
`trellis-channel` · `trellis-check` · `trellis-meta` · `trellis-session-insight` ·
`trellis-spec-bootstrap` · `trellis-update-spec` · `wiki-ingest` · `wiki-lint` ·
`wiki-query` · `wiki-sync` · `gmod-evidence-research` (GMod) · `grill-me`

### Governance tools (`tools/`)

- `branch-doctor.py` — branch health check (read-only)
- `changelog_gen.py` — AI changelog generation
- `harness_health*.py` / `harness_sync.py` / `harness_lifecycle.py` — harness
  health + sync
- `trellis_workspace/` — workspace transactions (commit / archive safety gates)
- `headroom_dashboard_zh.py` — token dashboard
- GMod: `deploy_orchestrator.py` · `luals_check.py` · `lua_contract_lint.py` ·
  `bsp_asset_packer.py` · `bsp_converter.py` · `mapport.py` · `glua_sim_runner.py`

## Customization & maintenance

- **Customization**: [`docs/customization.md`](docs/customization.md) (guardrails,
  core-files, platform conventions)
- **Maintenance**: [`docs/maintenance.md`](docs/maintenance.md) (tracking
  `@mindfoldhq/trellis` updates, fork governance)
- **Sync vendored copies**: [`docs/sync.md`](docs/sync.md)

## License

MIT
