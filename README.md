# gmod-vibe-coding

Generic AI-coding collaboration harness skeleton — a portable, GMod-agnostic
distillation of a battle-tested multi-platform Trellis workflow (agents,
skills, hooks, commands, multi-platform overlays, and governance tooling).

Clone → `npm install` → `npm run init` → you get a clean, generic
collaboration harness ready to run Trellis tasks on Claude Code, Cursor,
Codex, ZCode, or `.agents`-compatible runtimes.

## Quick start

```bash
git clone <this-repo> my-project
cd my-project
npm install            # pulls @mindfoldhq/trellis
npm run init           # interactive: asks project name + platforms
```

`init` runs `npx @mindfoldhq/trellis init --<platforms>` (standard base) and
overlays this repo's custom layer (custom agents/skills/hooks/specs/tools,
GMod references stripped). It then injects your project identity into the
`.harness/` placeholder contracts.

Non-interactive:

```bash
node init.mjs --name my-project --platforms claude,cursor
```

Smoke test (runs end-to-end in a temp dir):

```bash
npm run smoke
```

## Code intelligence (optional)

```bash
npm run add:gitnexus
```

Installs [GitNexus](https://github.com/abhigyanpatwari/GitNexus) + configures
MCP for all detected editors, then guides you to `gitnexus analyze .` (build
the code index). Enables the AI to use `context` / `impact` / `query` instead
of blind grep. See [`docs/gitnexus.md`](docs/gitnexus.md).

## GMod profile (optional, for Garry's Mod projects)

```bash
npm run add:gmod
```

Layers GMod-specific tooling onto the base skeleton: GMod GitNexus phases
(`gmod_scope` / `gmod_routes` / `gmod_metatype` — vendored fork dist), GMod
agents (`gmod-explore`), skills (`gmod-evidence-research`), GMod-aware Lua
tooling (`lua_contract_lint`, `luals_check`, `deploy_orchestrator`, map tools),
GMod guardrails (G1-G9), and a LuaLS config tuned for GMod. Generic — works for
any GMod gamemode/addon. See [`docs/gmod-profile.md`](docs/gmod-profile.md).

## Evidence research stack (optional)

```bash
npm run add:smart-search
npm run add:assay
```

Layers two open-source tools that strengthen `gmod-evidence-research`:
[smart-search](https://github.com/konbakuyomu/smartsearch) (multi-provider web
research CLI) + [assay](https://github.com/X-T-E-R/assay) (evidence → decision
→ knowledge workbench). The dist `gmod-evidence-research` SKILL stays generic
and works without them — these are a quality-of-life upgrade for deeper search
and persistent decision/knowledge tracking. See
[`docs/evidence-stack.md`](docs/evidence-stack.md).

## Stepwise install contract

This is **ST1 (base skeleton)**. Optional add-ons are layered on by separate
sub-tasks / add-scripts (not yet implemented in ST1):

| Stage | Add-on | Status |
|-------|--------|--------|
| **ST1** | Base skeleton (Trellis + generic agents/skills/hooks/tools) | **this release** |
| **ST2** | GitNexus — code-intelligence (`npm run add:gitnexus`) | **this release** |
| **ST3** | GMod profile — GMod agents/skills/spec/guardrails/gates + GMod GitNexus phases (`npm run add:gmod`) | **this release** |
| ST4 | Path parameterization (server-sync + hotreload, gamemode-agnostic) | **this release** |
| ST5 | Evidence research stack — smart-search + assay (`npm run add:smart-search` / `add:assay`) | **this release** |
| ST6 | Tests + multi-platform verification + publish | coming in ST6 |

## What's in the skeleton

- `.trellis/` — workflow, specs (generic guides + tools), custom scripts
  (`channel_task.py`, `workspace_bridge.py`, `gates.py` with empty G1 list)
- `.claude/` — 8 custom agents (GMod-stripped), 5 custom skills, 4 hooks,
  commands, `settings.json`
- `.agents/` `.zcode/` `.codex/` — multi-platform overlays (generic subset)
- `.harness/shared/skills/` — canonical source for `harness_sync.py`
- `.harness/shared/*.json` — placeholder contracts (`{{project.name}}` etc.)
- `tools/` — generic governance (branch-doctor, changelog_gen, harness_*,
  trellis_workspace, ...)

## Customization

See `docs/customization.md`. Project-specific guardrails, core-files lists,
and platform conventions live in a project guardrails guide (filled by you
or a future profile add-on).

## Maintenance

See `docs/maintenance.md`. The skeleton tracks `@mindfoldhq/trellis` updates;
`tools/trellis_workspace/` + `.harness/shared/*.json` govern fork divergence.

### Sync vendored / parameterized copies

- `npm run sync:vendor` — update `vendor/gitnexus-gmod/dist/` from the
  `glua-intel-platform` fork (git pull + build + rsync).
- `npm run sync:tools` — update `profiles/gmod/tools/` from a jailbreak source
  repo (sed jailbreak→generic + grep residual verify).

See [`docs/sync.md`](docs/sync.md) for paths, capability boundary, and troubleshooting.

## License

MIT
