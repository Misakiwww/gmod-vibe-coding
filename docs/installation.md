# Installation

## Prerequisites

- Node.js >= 18 (for `init.mjs` and pulling `@mindfoldhq/trellis`)
- Python 3.9+ (for `.trellis/scripts/`, `tools/`, and hooks)
- Git

## Steps

1. **Clone**

   ```bash
   git clone <this-repo> my-project
   cd my-project
   ```

2. **Install dependencies**

   ```bash
   npm install
   ```

   This installs `@mindfoldhq/trellis` (the template engine that generates
   the standard `.trellis/` + `.claude/` base).

3. **Run init**

   ```bash
   npm run init
   ```

   You will be prompted for:
   - **Project name** — used for identity injection (default: `my-project`)
   - **Platforms** — comma list of `claude,cursor,agents,zcode,codex`
     (default: `claude`)

   `init` then:
   - runs `npx @mindfoldhq/trellis init --<platforms> -u <name>` (standard base)
   - overlays `skeleton/` custom layer (this repo's customizations)
   - injects `{{project.name}}` / `{{repo.path}}` / `{{git.remote}}` into
     `.harness/shared/*.json`

4. **Initialize developer identity**

   ```bash
   python ./.trellis/scripts/init_developer.py <your-name>
   ```

5. **Start a task**

   ```bash
   python ./.trellis/scripts/task.py create "my first task"
   ```

## Non-interactive init (CI / scripting)

```bash
node init.mjs --name my-project --platforms claude,cursor
```

Flags:

- `--name <n>` — project name (skips prompt)
- `--platforms <a,b>` — comma list (default: `claude`)
- `--no-overlay` — skip copying `skeleton/` custom layer
- `--smoke` — run end-to-end in a temp dir and exit
- `-h, --help`

## Smoke test

```bash
npm run smoke
```

Runs `init` end-to-end in a fresh temp directory, performs structural
spot-checks, and prints PASS/FAIL. Useful for verifying the skeleton before
committing customizations.

## Troubleshooting

- **`npx trellis init` fails**: ensure Node >= 18 and network access to npm.
  The pinned version is `^0.6.9`.
- **Python hooks not firing**: hooks are registered in `.claude/settings.json`
  and invoke `python .claude/hooks/*.py`. Verify `python` is on PATH.
- **Placeholder tokens remain**: re-run `node init.mjs` to re-inject, or
  manually replace `{{project.name}}` / `{{repo.path}}` / `{{git.remote}}`.
