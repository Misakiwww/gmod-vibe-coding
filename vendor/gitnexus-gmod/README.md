# gitnexus-gmod (vendored dist)

Vendored copy of the **GitNexus** compiled distribution from the
[`glua-intel-platform`](https://github.com/Misakiwww/glua-intel-platform) fork,
which adds three GMod-specific code-intelligence phases on top of upstream
GitNexus:

- `gmod_scope` — resolve a GMod meta-method to its definition + every call site.
- `gmod_routes` — trace a hook event / net string across files.
- `gmod_metatype` — resolve a receiver metatype from GMod engine signatures.

These tools let an AI agent reason about GMod Lua codebases (gamemodes, addons,
meta-tables, hook/net routing) the way `context`/`impact` do for generic code.

## Layout

```
vendor/gitnexus-gmod/
├── dist/                # compiled ESM JS (from fork gitnexus/dist)
│   └── cli/index.js     # entry point
├── package.json         # runtime deps + bin entry (this dir, not root)
└── README.md
```

The `dist/` tree is the build output of the fork. `src/` and `node_modules/`
are intentionally NOT vendored — runtime deps are fetched by `npm install`
(see below).

## Usage

`add:gmod` wires this vendor dist into the project so the GMod phases are
available. To use it manually:

```bash
cd vendor/gitnexus-gmod
npm install                 # fetch runtime deps (pino, commander, tree-sitter, ...)
cd ../..
node vendor/gitnexus-gmod/dist/cli/index.js --version
node vendor/gitnexus-gmod/dist/cli/index.js analyze .    # build the index
```

Then the MCP tools `gmod_scope` / `gmod_routes` / `gmod_metatype` (plus the
standard `context` / `impact` / `query` / `trace`) are available to your AI.

## Updating the vendor dist

The fork is the source of truth. To pull a newer build:

```bash
# from the fork repo, after `npm run build` (or however dist is produced)
rsync -a --delete --exclude node_modules --exclude src \
  /path/to/glua-intel-platform/gitnexus/dist/  vendor/gitnexus-gmod/dist/
```

A dedicated fork→vendor sync script is available: `npm run sync:vendor`
(`scripts/sync-vendor.mjs`) — wraps the `git pull` + `npm run build` + `rsync`
above. See `docs/sync.md` for fork path configuration.

## License

PolyForm-Noncommercial-1.0.0 (upstream GitNexus). The GMod phases are authored
in the fork under the same license.
