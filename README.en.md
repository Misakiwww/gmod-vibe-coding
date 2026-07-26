# gmod-vibe-coding

**[中文](README.md)** | English

Generic AI-coding collaboration harness skeleton — a portable, GMod-agnostic
distillation of a battle-tested Trellis workflow (agents, skills, hooks,
commands, multi-platform overlays, and governance tooling).

`npm install @misakiwww/gmod-vibe-coding` → `npx gmod-vibe-coding-init` → a clean,
generic collaboration harness (new project **or overlay an existing one**,
non-destructive by default), ready to run Trellis tasks on **Claude Code or Codex**.

## Quick start

```bash
# new project
mkdir my-project && cd my-project && npm init -y
npm install @misakiwww/gmod-vibe-coding
npx gmod-vibe-coding-init            # interactive: asks project name + platforms

# or overlay an existing project (non-destructive, skips existing by default):
# cd existing-project
# npm install --save-dev @misakiwww/gmod-vibe-coding
# npx gmod-vibe-coding-init          # --force to overwrite
```

`init` runs `npx @mindfoldhq/trellis init --<platforms>` (standard base) and
overlays this repo's custom layer (custom agents/skills/hooks/specs/tools, GMod
references stripped). It then injects your project identity into the `.harness/`
placeholder contracts.

Non-interactive:

```bash
npx gmod-vibe-coding-init --name my-project --platforms claude,codex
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
MCP for all detected editors, then guides you to `gitnexus analyze .` (build the
code index). Enables the AI to use `context` / `impact` / `query` instead of
blind grep. See [`docs/gitnexus.md`](docs/gitnexus.md).

## GMod profile (optional, for Garry's Mod projects)

```bash
npm run add:gmod
```

Layers GMod-specific tooling onto the base skeleton: GMod GitNexus phases
(`gmod_scope` / `gmod_routes` / `gmod_metatype` — vendored fork dist), GMod agents
(`gmod-explore`), skills (`gmod-evidence-research`), GMod-aware Lua tooling
(`lua_contract_lint`, `luals_check`, `deploy_orchestrator`, map tools), GMod
guardrails (G1-G9), and a LuaLS config tuned for GMod. Generic — works for any
GMod gamemode/addon. See [`docs/gmod-profile.md`](docs/gmod-profile.md).

## Evidence research stack (optional)

```bash
npm run add:smart-search
npm run add:assay
```

Layers two open-source tools that strengthen `gmod-evidence-research`:
[smart-search](https://github.com/konbakuyomu/smartsearch) (multi-provider web
research CLI) + [assay](https://github.com/X-T-E-R/assay) (evidence → decision →
knowledge workbench). The dist `gmod-evidence-research` SKILL stays generic and
works without them — these are a quality-of-life upgrade for deeper search and
persistent decision/knowledge tracking. See [`docs/evidence-stack.md`](docs/evidence-stack.md).

## Deployment guide

Two audiences: **humans** (developers following a tutorial) and **AI agents**
(automated install + GMod server-deploy decisions). Pick your section.

### For humans

**Prerequisites**: Node ≥ 18, git. For GMod profile: Python 3.10+, optional
LuaLS + glua-api-snippets, optional pnpm (assay). For server deploy: SSH alias
to the srcds host.

**1. Install the harness**

```bash
mkdir my-project && cd my-project && npm init -y
npm install @misakiwww/gmod-vibe-coding
npx gmod-vibe-coding-init   # interactive: project name + platforms (claude/codex)
```

`init` runs `npx @mindfoldhq/trellis init --<platforms>` + overlays this repo's
custom layer (agents/skills/hooks/specs/tools, GMod-stripped). Non-interactive:
`npx gmod-vibe-coding-init --name my-project --platforms claude,codex`. Smoke: `npm run smoke`.

**2. Add code intelligence (recommended)**

```bash
npm run add:gitnexus   # GitNexus MCP → context/impact/query instead of grep
```

See [`docs/gitnexus.md`](docs/gitnexus.md).

**3. (GMod projects only) Add the GMod profile**

```bash
npm run add:gmod       # GMod GitNexus phases + agents + Lua tooling + server-sync/hotreload
```

Layers `gmod_scope`/`gmod_routes`/`gmod_metatype`, `gmod-explore` agent,
`gmod-evidence-research` skill, `deploy_orchestrator`/`luals_check`/
`lua_contract_lint`, parameterized server-sync + hotreload, GMod guardrails G1-G9.
See [`docs/gmod-profile.md`](docs/gmod-profile.md).

Optional evidence stack: `npm run add:smart-search` / `npm run add:assay`
([`docs/evidence-stack.md`](docs/evidence-stack.md)).

**4. (GMod projects) Deploy to a game server**

server-sync + hotreload are parameterized (gamemode-agnostic). Configure once:

```bash
cp tools/server-sync/policy.yaml.example tools/server-sync/policy.yaml
# fill: ProjectGamemode, RemoteGamemode, SSH alias, remote roots, IncludeAddons
cd tools/server-sync && python server-sync.py remote --target test --dry-run
```

Then deploy + hot-reload via `deploy_orchestrator.py`. Pick `policy.Hotreload.trigger`
based on your server — **daemon** (default, you run apply_daemon) / **shim**
(gamemode ships a hotreload shim in `lua/autorun/`) / **rcon** (bare srcds) /
**manual**. See [`docs/gmod-profile.md`](docs/gmod-profile.md) §Hot-reload trigger detection.

**5. Verify**: `npm run smoke` · `gitnexus analyze .` → `context` · (GMod)
`luals_check.py` clean · (GMod) `server-sync ... --dry-run` valid.

### For AI agents

This is a **deployment protocol** — structured to consume directly. Follow the
decision tree; do not improvise.

**Project identification** — use this dist when the project needs AI-coding
collaboration infrastructure (Trellis workflow, multi-platform agents/skills/hooks,
code intelligence), optionally a Garry's Mod gamemode/addon project.

**Environment probe** (before install):

- `node --version` ≥ 18 (else: instruct upgrade / nvm)
- `git --version` present
- target edit platforms (claude / codex)
- (GMod) Python 3.10+, optional LuaLS, optional SSH alias to srcds host

**Install decision tree**:

1. **Always**: `npm install @misakiwww/gmod-vibe-coding` → `npx gmod-vibe-coding-init` (ask project name +
   platforms if not given).
2. **Recommended**: `npm run add:gitnexus`, then guide `gitnexus analyze .`.
3. **If GMod project** (repo has `gamemodes/` or `addons/*.lua`): `npm run add:gmod`.
4. **If deep research wanted** (optional): `add:smart-search`, `add:assay`.

**GMod server-deploy decision** (only if add:gmod) — read
`tools/server-sync/policy.yaml.example` → copy to `policy.yaml` → fill from probe.
Pick `Hotreload.trigger`:

```
IF server gamemode/lua/autorun/ has a hotreload shim script:
    trigger = shim   (set Hotreload.shim.{prefix,ok_marker,fail_marker,changenow_cmd}
                      from the shim's actual console output)
ELIF apply_daemon runnable on server (systemd/screen available):
    trigger = daemon
ELIF bare srcds with screen/RCON access:
    trigger = rcon
ELSE:
    trigger = manual   (print hint; operator changes map by hand)
```

Always `server-sync.py remote --target test --dry-run` before a real deploy.
**Never** run `--target prod --apply` without explicit user consent (orchestrator
hard-blocks it).

**Sync (maintenance)** — refresh vendored/parameterized copies when upstream
changes: `npm run sync:vendor` (fork → vendor dist; private, needs access),
`npm run sync:tools` (source repo tools → profiles/gmod/tools; sed + grep verify).
See [`docs/sync.md`](docs/sync.md).

**Do NOT**:

- install all add-ons by default — ask which the project needs
- skip `--dry-run` on first deploy / sync
- auto-commit vendored dist changes without user review
- run prod deploys autonomously

## Stepwise install contract

| Stage | Add-on | Status |
|-------|--------|--------|
| **ST1** | Base skeleton (Trellis + generic agents/skills/hooks/tools) | **this release** |
| **ST2** | GitNexus — code-intelligence (`npm run add:gitnexus`) | **this release** |
| **ST3** | GMod profile — GMod agents/skills/spec/guardrails/gates + GMod GitNexus phases (`npm run add:gmod`) | **this release** |
| ST4 | Path parameterization (server-sync + hotreload, gamemode-agnostic) | **this release** |
| ST5 | Evidence research stack — smart-search + assay (`npm run add:smart-search` / `add:assay`) | **this release** |
| ST6 | Tests + multi-platform verification + publish | **this release** |

## What's in the skeleton

- `.trellis/` — workflow, specs (generic guides + tools), custom scripts
  (`channel_task.py`, `workspace_bridge.py`, `gates.py` with empty G1 list)
- `.claude/` — custom agents (GMod-stripped), skills, hooks, commands, `settings.json`
- `.agents/` `.codex/` — multi-platform overlays (generic subset)
- `.harness/shared/skills/` — canonical source for `harness_sync.py`
- `.harness/shared/*.json` — placeholder contracts (`{{project.name}}` etc.)
- `tools/` — generic governance (branch-doctor, changelog_gen, harness_*, trellis_workspace, ...)

## Customization

See `docs/customization.md`. Project-specific guardrails, core-files lists, and
platform conventions live in a project guardrails guide (filled by you or a
future profile add-on).

## Maintenance

See `docs/maintenance.md`. The skeleton tracks `@mindfoldhq/trellis` updates;
`tools/trellis_workspace/` + `.harness/shared/*.json` govern fork divergence.

### Sync vendored / parameterized copies

- `npm run sync:vendor` — update `vendor/gitnexus-gmod/dist/` from the
  `glua-intel-platform` fork (git pull + build + rsync).
- `npm run sync:tools` — update `profiles/gmod/tools/` from a source repo
  (sed source→generic + grep residual verify).

See [`docs/sync.md`](docs/sync.md) for paths, capability boundary, and troubleshooting.

## License

**MIT** (see [LICENSE](LICENSE)) — covers the dist body (agents / skills / scripts
/ tools / skeleton / profiles).

**Exceptions**:

- `vendor/gitnexus-gmod/` (GitNexus + GMod code-intelligence phases) is
  **PolyForm-Noncommercial-1.0.0** (see
  [`vendor/gitnexus-gmod/README.md`](vendor/gitnexus-gmod/README.md) §License) —
  this subdirectory is NOT for commercial use.
- `.agents/skills/prompt-master/` is MIT (third-party, Copyright Nidhin Joseph
  Nelson).

The npm package ships under a **split license**: dist body MIT, `vendor/gitnexus-gmod/`
subdirectory PolyForm-Noncommercial. See [NOTICE](NOTICE).
