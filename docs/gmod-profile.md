# GMod Profile (`npm run add:gmod`)

The GMod profile layers Garry's Mod-specific tooling onto the base skeleton:
GMod code-intelligence (GitNexus phases), GMod agents/skills, GMod-aware Lua
tooling, and GMod guardrails. It is **generic** — it works for any GMod
gamemode/addon project, not just jailbreak.

## What it installs

Run `npm run add:gmod` in your project (after `npm run init`). It overlays
`profiles/gmod/` onto your project:

| Layer | Destination | Contents |
|---|---|---|
| **GMod GitNexus** (vendored dist) | `vendor/gitnexus-gmod/` | Compiled GitNexus with `gmod_scope` / `gmod_routes` / `gmod_metatype` phases. Runtime deps fetched via `npm install` in that dir. |
| **Agents** | `.claude/agents/` | `gmod-explore.md` — read-only GMod grounding agent. |
| **Skills** | `.claude/skills/` | `gmod-evidence-research/` — compile validated evidence packs for uncertain GMod questions. |
| **Tools** | `tools/` | `deploy_orchestrator.py`, `luals_check.py`, `lua_contract_lint.py`, `bsp_asset_packer.py`, `bsp_converter.py`, `mapport.py`, `mapport_config.py`, `full_repack.py`, `glua_sim_runner.py` (+ test). |
| **Spec guides** | `.trellis/spec/guides/` | `gmod-guardrails.md` (G1-G9), `testing-layers.md` (L1/L2/L3). |
| **LuaLS config** | `.luarc.json` | LuaJIT runtime, GMod engine globals, `gamemodes/` + `lua/` search paths. |
| **Gates G1** | `.trellis/scripts/common/gates.py` | `G1_CORE_FILES` filled with standard gamemode bootstrap files. |

## What it does NOT install

- **GMod API definitions** (luttje/glua-api-snippets) — fetched separately
  (upstream-maintained, frequently updated). See step 1 below.
- **LuaLS binary** (`lua-language-server`) — install via npm/VSCode separately.
- **server-sync/remote.py and hotreload/** — these are deployment primitives
  that require project-specific config (gamemode paths, addon whitelist). They
  are not vendored; adapt them from the reference if you need remote deploy.

## Post-install steps

```bash
# 1. GMod API definitions for LuaLS (one-time)
git clone --depth 1 https://github.com/luttje/glua-api-snippets library/glua-api-snippets
rm -rf library/glua-api-snippets/.git

# 2. Build the GitNexus code index (GMod phases included)
node vendor/gitnexus-gmod/dist/cli/index.js analyze .

# 3. Wire MCP so your editor sees the GMod tools
node vendor/gitnexus-gmod/dist/cli/index.js setup

# 4. (optional) LuaLS static checks
npm install -g lua-language-server
python tools/luals_check.py
```

## Customizing for your project

- **Core-file list** — edit `profiles/gmod/gates-g1.txt` (or the
  `G1_CORE_FILES` tuple in `.trellis/scripts/common/gates.py`) to match your
  gamemode's bootstrap files.
- **lua_contract_lint paths** — env vars:
  - `GMOD_SCAN_DIRS` — dirs to index (default: `gamemodes,addons`)
  - `GMOD_REPORT_DIRS` — dirs to report issues in (default: `gamemodes,addons`)
  - `GMOD_ADDON_PREFIX` — comma-separated addon-name prefixes you own (default: empty = all)
  - `GMOD_CORE_FILES` — comma-separated core-file globs (default: standard gamemode core)
- **`.luarc.json` globals** — add your gamemode's custom globals (teams, round
  states, NW helpers, language tokens) to `diagnostics.globals`.

## GMod GitNexus phases

The three GMod-specific MCP tools (from the vendored fork dist):

- **`gmod_scope({method})`** — resolve a GMod meta-method (e.g. `SetGM`,
  `GetArmor`) to its definition + every call site, across files. Replaces
  grep-on-name which conflates same-named Panel/SWEP/ENT/meta methods.
- **`gmod_routes({event})`** — trace a hook event or net string across files
  (who registers / listens / starts / receives). Finds orphan nets and
  unregister-only hooks.
- **`gmod_metatype({method})`** — resolve a receiver metatype from GMod engine
  signatures (e.g. `ply` in `GM:PlayerSpawn(ply)` → `Player`), not annotations.

Standard GitNexus tools (`context`, `impact`, `query`, `trace`, `cypher`,
`pdg_query`, `explain`) are also available.

## Updating the vendor dist

The vendored dist is a build snapshot of the
[glua-intel-platform](https://github.com/Misakiwww/glua-intel-platform) fork.
To update:

```bash
# from the fork repo after building dist
rsync -a --delete --exclude node_modules --exclude src \
  /path/to/glua-intel-platform/gitnexus/dist/  vendor/gitnexus-gmod/dist/
cd vendor/gitnexus-gmod && npm install && cd ..
node vendor/gitnexus-gmod/dist/cli/index.js --version
```

A dedicated fork→vendor sync script is tracked as a follow-up.
