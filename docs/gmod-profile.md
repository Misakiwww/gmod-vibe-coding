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
| **Tools** | `tools/` | GMod tooling layered on by `add:gmod` (base `tools/` ships only harness/governance scripts): `glua_test/` (L1b Rust engine + prebuilt `bin/glua_test.exe`), `probe_orchestrator.py` + `console_probe_summary.py` + `mcp_ssh/` (parameterized headless-server probing), plus `server-sync/` (parameterized remote deploy/pull/backup/stage) and `hotreload/` (mapchange hot-reload, gluapack feature-flagged) with a `policy.yaml.example` template. |
| **Spec guides** | `.trellis/spec/guides/` | `gmod-guardrails.md` (G1-G11), `testing-layers.md` (L1a-d/L2/L3/U轨). |
| **LuaLS config** | `.luarc.json` | LuaJIT runtime, GMod engine globals, `gamemodes/` + `lua/` search paths. |
| **Gates G1** | `.trellis/scripts/common/gates.py` | `G1_CORE_FILES` filled with standard gamemode bootstrap files. |

## What it does NOT install

- **GMod API definitions** (luttje/glua-api-snippets) — fetched separately
  (upstream-maintained, frequently updated). See step 1 below.
- **LuaLS binary** (`lua-language-server`) — install via npm/VSCode separately.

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

## Remote deploy & hot-reload (optional)

`tools/server-sync/` and `tools/hotreload/` ship parameterized (gamemode-agnostic).
Both are driven by `tools/server-sync/policy.yaml`.

1. Create your policy from the template:
   ```bash
   cp tools/server-sync/policy.yaml.example tools/server-sync/policy.yaml
   ```
2. Fill in your gamemode name (`ProjectGamemode` / `RemoteGamemode`), SSH alias,
   remote roots, and your addon whitelist (`IncludeAddons`).
3. Smoke test (dry-run, no writes):
   ```bash
   cd tools/server-sync && python server-sync.py remote --target test --dry-run
   ```
4. (optional) Hot-reload via mapchange — see `tools/hotreload/README.md`.
   The `Gluapack.enabled` flag defaults to `false`; enable it only if your
   gamemode ships the gluapack FastDL CDN pipeline.

### Hot-reload trigger detection

`deploy_orchestrator.py` triggers + waits for a map change via a generic
`MapChangeTrigger` (`tools/hotreload/trigger.py`), selected by
`policy.Hotreload.trigger`. Pick based on your server:

- **`daemon`** (default) — this profile ships `stage.py` + `apply_daemon.py`
  (push shadow, local rsync shadow→live, wait `done.txt`). Use when you can run
  the apply daemon on the server (systemd / screen).
- **`shim`** — the server gamemode ships its own hotreload shim addon
  (check `gamemode/lua/autorun/` for a shim script). Configure
  `Hotreload.shim.{prefix, ok_marker, fail_marker, changenow_cmd}` to match the
  shim's console output. All names are generic (not tied to any project's shim).
- **`rcon`** — bare srcds, no shim, no daemon. Orchestrator sends
  `changelevel <map>` over the screen/RCON channel + waits for the map name to
  reload.
- **`manual`** — operator changes the map by hand; orchestrator just prints a hint.

Default `daemon` covers the common case (the profile installs stage+daemon).
Override in `policy.yaml`:

```yaml
Hotreload:
  trigger: shim            # or daemon | rcon | manual
  shim:
    prefix: "[hotreload]"
    ok_marker: "sync done"
    fail_marker: "HOLD_TIMEOUT"
    flag_subdir: "data/hotreload"
    changenow_cmd: "lua_run changeNow(engine.ActiveGamemode(), game.GetMap())"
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

A dedicated fork→vendor sync script is available: `npm run sync:vendor`
(`scripts/sync-vendor.mjs`) — wraps `git pull` + `npm run build` + the rsync above.
See `docs/sync.md` for fork-path configuration and the parallel `sync:tools`.
