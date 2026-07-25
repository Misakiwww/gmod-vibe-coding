# glua-lsp configuration (GMod profile)

LuaLS (lua-language-server) configuration for GMod Lua development. Provides
static analysis (undefined globals, type mismatches, nil-call detection) for
Garry's Mod gamemodes and addons.

## What this provides

- `.luarc.json` — LuaLS workspace config tuned for GMod (LuaJIT runtime, GMod
  engine globals, standard `lua/` + `gamemodes/` search paths).

## Fetching the GMod API definitions

The `.luarc.json` references `./library/glua-api-snippets` — a community-maintained
set of GMod API type annotations for LuaLS. This is **not** vendored here (it is
upstream-maintained and frequently updated). Fetch it into your project:

```bash
# option A: shallow clone of the upstream repo
git clone --depth 1 https://github.com/luttje/glua-api-snippets library/glua-api-snippets
rm -rf library/glua-api-snippets/.git

# option B: if you already have the luttje CLI generator
npx glua-api-snippets --output library/glua-api-snippets
```

The `.luarc.json` already points `workspace.library` at this path.

## Install LuaLS

LuaLS itself is a separate binary (the `lua-language-server` npm package or the
VSCode extension). The wrapper script `tools/luals_check.py` invokes
`lua-language-server --check` in workspace mode.

```bash
npm install -g lua-language-server
# or use the VSCode extension (sumneko.lua)
```

## Customizing globals

If your gamemode defines custom globals (teams, round states, custom NW helpers,
language tokens), add them to `diagnostics.globals` in `.luarc.json`. The
shipped list covers the standard GMod engine globals only — it is intentionally
free of any project-specific names.
