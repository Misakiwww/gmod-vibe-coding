# Sync Scripts (vendor + tools)

Two scripts keep the dist repo's vendored / parameterized copies in sync with
their upstream sources. Both are **manual** (npm script) and support `--dry-run`.

> **Maintainer-only.** These sync the dist from its original source repos. End
> users of the dist don't run them — they consume the already-synced
> `profiles/gmod/` and `vendor/` shipped in the dist.

| Script | Source | Target | Transform |
|--------|--------|--------|-----------|
| `sync:vendor` | `glua-intel-platform` fork `gitnexus/dist/` (build output) | `vendor/gitnexus-gmod/dist/` | rsync (no rewrite) |
| `sync:tools` | source repo `tools/{server-sync,hotreload}/*.py` | `profiles/gmod/tools/` | sed source→generic + grep verify |

## sync:vendor

```bash
npm run sync:vendor                                # fork pull + build + rsync dist
npm run sync:vendor -- --dry-run                   # preview
npm run sync:vendor -- --fork-path /path/to/fork   # override fork location
```

Wraps `vendor/gitnexus-gmod/README.md` §Updating: `git pull` the fork → `npm run build` → `rsync dist/` → `npm install` (runtime deps). The fork is the source of truth.

**Fork path resolution** (first match wins):

1. `--fork-path <path>` CLI flag
2. `FORK_PATH` env
3. default `../glua-intel-platform` (sibling of this repo)

**Requirements**: fork = github.com/Misakiwww/glua-intel-platform (private; needs
SSH key / token). Windows needs `rsync` (bundled with Git for Windows / git bash).

## sync:tools

```bash
npm run sync:tools                                # copy + transform + grep verify
npm run sync:tools -- --dry-run                   # preview (no write)
npm run sync:tools -- --source-path /path/to/src  # override source
```

Copies `tools/{server-sync,hotreload}/*.py` from the source repo, applies
the ST4 §2 parameterization rules (sed string replacement), writes to
`profiles/gmod/tools/`, then greps for source-specific residuals.

**Source path resolution**:

1. `--source-path <path>` CLI flag
2. `SYNC_TOOLS_SOURCE` env
3. default `../<source-repo>` (sibling — set to your gamemode source repo)

### Capability boundary (important)

`sync:tools` does **only mechanical string replacement**. ST4's structural
changes are NOT re-applied by this script:

- ❌ gluapack feature-flag wrapping (`if policy.gluapack.enabled:` blocks)
- ❌ `MapChangeTrigger` factory + `trigger.py` (4 implementations)
- ❌ `apply_daemon.py` CDN/FastDL branch logic

These were one-off ST4 changes, already on disk in the target. `sync:tools` syncs
**incremental** source changes (bug fixes, small features) — mostly string-level.
If a source change adds new project-specific structure (e.g. a new feature-flag), the
grep residual report will flag it for manual design.

### Transform rules (ST4 §2, hard-coded in sync-tools.mjs)

> These rules are **literal** — they match actual identifier strings in the
> source repo. `sync-tools.mjs` hard-codes them; they reflect how the dist was
> extracted from its source. Edit the script (not this doc) to change them.

```
JGD_SSH_CONFIG      → SERVERSYNC_SSH_CONFIG
jgd_remote_stage    → serversync_stage
JGD_OPERATOR        → HOTRELOAD_OPERATOR
jb_hotreload        → hotreload
JailbreakSubpath    → GamemodeSubpath      (policy.yaml.example keys)
ProjectJailbreak    → ProjectGamemode
RemoteJailbreak     → RemoteGamemode
"jailbreak-main"    → policy['ProjectGamemode']   (best-effort; context-sensitive)
```

Context-sensitive residuals (e.g. `_DEFAULT_GAMEMODE_SUBPATH = "gamemodes/jailbreak-main"`
default in `apply_daemon.py`, `jailbreak-main` inside f-strings) are caught by the post-sync
grep and need manual fix. `apply_daemon.py` already parameterizes the gamemode subpath via
`--gamemode-subpath` CLI arg (default kept for backward compat); the `_DEFAULT_GAMEMODE_SUBPATH`
default is the only remaining literal and is intentional.

### Excludes

Not synced (source-specific): `logs/`, `policy/targets/`, `restart_test_server.py`,
`deploy_restart_test.py`, `policy.yaml` (actual config — only `.example` template
is synced, with whitelists cleared).

## Troubleshooting

- **fork not a git repo / access denied**: fork is private; ensure SSH key / token
  can reach github.com/Misakiwww/glua-intel-platform.
- **rsync not found (Windows)**: use git bash (Git for Windows bundles rsync), or WSL.
- **build fails (fork)**: check fork Node/TS versions; see fork README.
- **source residual after sync:tools**: expected for context-sensitive refs;
  read the grep report, manually transform (see transform rules above).
