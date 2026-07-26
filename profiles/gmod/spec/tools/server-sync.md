# Server Sync

> **2026-06-10**: Rewritten from PowerShell to cross-platform Python.  
>  Original `.ps1` scripts remain for reference; source of truth is now `tools/server-sync/*.py` + `policy.yaml`.

## Scenario: Deploy Repository Changes To Test Server

### 1. Scope / Trigger

- Trigger: deploy local repository code to the remote GMod test server.
- Tool source of truth: `tools/server-sync/policy.yaml` and `tools/server-sync/*.py`.
- Target: test server only unless the user explicitly says production/formal server.
- Cross-platform: Windows, macOS, Linux. Uses Python 3 + PyYAML.

### 2. Signatures

```bash
# AI/script entry point (recommended)
python tools/server-sync/server-sync.py remote --target test              # dry-run
python tools/server-sync/server-sync.py remote --target test --apply      # deploy live
python tools/server-sync/server-sync.py remote --target test --pull       # hotfix check
python tools/server-sync/server-sync.py remote --target test --backup     # backup only
python tools/server-sync/server-sync.py remote --target test --stage-only # offline audit

# New unified CLI (手动操作 / TUI 交互, 整合 server-sync + hotreload, 2026-06-20)
python tools/cli/cli.py remote --server test                # dry-run
python tools/cli/cli.py remote --server test --apply        # deploy live
python tools/cli/cli.py hotreload stage --server test       # hotreload stage
python tools/cli/cli.py config add                          # 添加服务器
python tools/cli/cli.py ssh-key                             # SSH 密钥引导
python tools/cli/cli.py interactive                         # TUI 菜单

# Legacy interactive menu (旧, 无 hotreload)
python tools/server-sync/cli.py

# Individual scripts (also importable as Python modules)
python tools/server-sync/sync.py --apply     # server → project
python tools/server-sync/deploy.py --apply   # project → server (local)
python tools/server-sync/remote.py --target test --apply  # SSH remote
```

Remote target mapping comes from `policy.yaml`:

- `test` -> SSH alias `testserver`
- live root -> `/data/testserver/servers/gmod/garrysmod`
- staging root -> `/data/testserver/<project>_deploy_staging`

### 3. Contracts

- `remote.py` defaults to dry-run unless `--apply` is present.
- `--target test --pull` is a hotfix check. It may rebuild remote staging, but does not write live.
- `--target test` uploads a local LF staging mirror and runs remote rsync dry-run.
- `--target test --apply` writes live only after automatic backup succeeds.
- The script never uses `--delete`; remote-only directories, runtime data, and configs are preserved.
- `RemoteExcludeFileNames` protects exact file names such as `config.lua` during deployment staging.
- Text files are converted to LF for remote deployment.
- **BOM stripping**: `copy_with_lf` uses `utf-8-sig` encoding to strip UTF-8 BOM on deploy (GMod Lua on Linux does not handle BOM).
- **Line ending diff filter**: before rsync, staging files whose content differs from live only in CRLF vs LF are removed from staging (reported as no-op). This prevents noise from old CRLF deployments.
- **Prod confirmation**: `--target prod --apply` requires typed `prod` confirmation before writing live.

### 4. Module Architecture

```
policy.py   ← policy.yaml   Shared config loading + filter functions + I/O helpers
sync.py     ← policy.py     Server → project sync (CRLF direction)
deploy.py   ← policy.py     Project → local server (LF direction)
remote.py   ← policy.py     SSH remote sync (tar+rsync, backup/restore)
cli.py      ← all above     Interactive menu
server-sync.py ← all above  AI-friendly argparse CLI (non-interactive)
```

### 4.1 Markdown run reports (2026-07-02)

Narrow terminals no longer carry full deploy evidence. Each `remote` / `hotreload stage` run writes a per-execution report directory:

- **Path:** `tools/logs/reports/<tool>/<timestamp>_<mode>_<target>/` (gitignored)
- **Sections:** `summary.md`, `whitelist.md`, `staging.md`, `staging-integrity.md`, `rsync.md`, `gluapack.md`, `error.md`, `manifest.md` (hotreload only) — omitted when empty
- **Terminal:** counts + report path only; full lists live in Markdown
- **Retention:** newest 10 runs per tool (`server-sync` / `hotreload` buckets)
- **Failure policy:** report init failure aborts `--apply` only; mid-run write failures warn and continue
- **JSON:** `report_path` on terminal `ok` / `fail` events only (`hotreload/stage.py --json`)
- **Helper:** `policy.MarkdownRunReport`, `try_init_markdown_report`, `report_write_safe`

### 4.2 Python API Signatures (2026-07-04)

Internal Python helpers in `tools/server-sync/policy.py` exposed for cross-tool reuse (server-sync + hotreload). Stable contracts:

- **`add_gluapack_plugin_files(policy, local_stage, *, alias=None, live_root=None, ssh_config=None) -> list[str]`** — Copy external gluapack Linux plugin files (`.vdf` / `.so` / `.mdmp`) from `policy["Gluapack"]["Source"]` into a staging tree. Returns repo-relative staged paths.
  - The three keyword-only params (`alias` / `live_root` / `ssh_config`) are accepted for **caller-signature compatibility** with `tools/hotreload/stage.py` (which threads remote context through all its staging calls); the copy itself is purely local, so they are intentionally unused inside this function (`_ = (alias, live_root, ssh_config)` silences linters).
  - **Backward compatible**: pre-2026-07-04 callers passing only `(policy, local_stage)` still work. New hotreload callers can pass the remote context tuple without conditionals.
  - Added in commit `317587c7` (task `07-04-perm-group-panel`「部署工具修复」).

- **`collect_pack_relevant(paths: list[str]) -> list[str]`** — Filter a path list down to gluapack-pack-relevant Lua (client/shared autorun, `cl_*`/`sh_*`, gamemode gui/languages). Server-only `sv_*` and `autorun/server/*` are excluded. Pure function, no I/O.

- **`is_pack_relevant_lua(repo_rel: str) -> bool`** — Per-path predicate used by `collect_pack_relevant`. Heuristic by filename prefix + path pattern (see source for the full rule table).

### 5. Validation & Error Matrix

| Condition | Expected behavior |
|-----------|-------------------|
| SSH target cannot list remote addons | Stop before staging/deploy; fix SSH or policy target |
| Local tar command fails | Stop before deployment; fix local tar compatibility |
| `--pull` reports managed-file differences | Treat as possible remote hotfix; review before `--apply` |
| Dry-run reports unexpected broad changes | Stop; inspect policy whitelist/exclusions before `--apply` |
| Automatic backup fails during `--apply` | Stop; do not write live without rollback point |
| `--apply` succeeds | Restart GMod server so changed Lua loads |
| White-listed new addon not on remote | Abort; create remote directory or use `--force` |
| `--stage-only` reports png/zip/ani > 0 | Leak in exclusion logic; fix before deploy |
| `--stage-only` reports config.lua > 0 | Leak in filename exclusion; fix before deploy |

### 6. Good/Base/Bad Cases

- Good: `--pull` completes, dry-run reports only the intended file, then `--apply` backs up and writes that file.
- Base: dry-run reports zero changes; skip `--apply`.
- Bad: dry-run reports many unrelated addons or `<gamemode-root>` changes for a one-file fix; do not deploy until explained.

### 7. Tests Required

- Before deploying a Lua fix, run available syntax checks for the changed Lua file.
- Always run `--pull` before test deployment and inspect managed-file differences.
- Always run dry-run before `--apply`; record expected `addons` and `<gamemode-root>` change counts.
- After `--apply`, record the backup directory and changed counts reported by rsync.

### 8. Wrong vs Correct

#### Wrong

```bash
# Skips hotfix detection and dry-run.
python tools/server-sync/server-sync.py remote --target test --apply
```

#### Correct

```bash
python tools/server-sync/server-sync.py remote --target test --pull
python tools/server-sync/server-sync.py remote --target test
python tools/server-sync/server-sync.py remote --target test --apply
```

### 9. 编排入口(2026-07-05)

> 现有 `server-sync.py` / `cli.py` 入口的 **模块架构 / 报告 / API 签名仍准**(上文 §2-§4)。本节只追加 agent 推荐的编排 entry,不重写既有内容。

**Agent 推荐入口**:`python tools/deploy_orchestrator.py <subcommand>` —— 把「preflight(SSH 会话+screen 在场)→ 路径分类(restart-track / hot-reload-track)→ server-sync deploy → hot-reload stage → (可选)test changeNow 注入 → console 验证 → 幂等 teardown」收敛为单脚本,agent 派一次读一份报告即可(prd 目标:派发次数从 ~5 降至 1)。

**5 子命令**:

```bash
# dry-run 默认(无 --apply = 只预览,等价 server-sync.py remote dry-run)
python tools/deploy_orchestrator.py deploy  --target test
# 写 live(opt-in,触发强制 input() 确认门)
python tools/deploy_orchestrator.py deploy  --target test --apply
# 备份 / 恢复 / hotfix 检测(read-only)/ server→repo 反向同步
python tools/deploy_orchestrator.py backup  --target test
python tools/deploy_orchestrator.py restore --target test --from <dir> [--apply]
python tools/deploy_orchestrator.py pull    --target test            # read-only
python tools/deploy_orchestrator.py sync    --target test [--apply]
```

**安全门**(与 `server-sync.py` 安全门实现一致,不降水位):

- `deploy` / `restore` / `sync` 默认 **dry-run**;`--apply` 是 **opt-in** 显式 flag。
- `--apply` 触发时,脚本强制 `input("将向 test 写 live + 触发换图,确认? [y/N] ")`;`--non-interactive` / `--yes` 跳过(供 GUI / CI / 明确授权)。
- `--trigger-changenow` 仅 test 注册;**prod 硬编码拒绝**(首版只支持 test;即使误传 flag 也不注入 changeNow)。

**与 server-sync `remote.py` 的关系**:`deploy_orchestrator.py` **编排** `RemoteEngine`(import `RemoteEngine` + 构造器传 `include_paths`(`remote.py:258`)+ 调 `deploy(apply=...)`(`remote.py:781`,签名 `(apply=False, force=False, on_progress=None)`,**无** `include_paths` 参数))。`RemoteEngine` 的行为不变,只被调用。

**骨架契约**(Pipeline/Stage + report schema)见 [Orchestration Pattern](./orchestration-pattern.md)。stage 契约要点:每 stage = 执行 + 判定 + 失败短路到幂等 teardown;`always_teardown=True` 的 stage(如 `teardown_cleanup`)总跑(删 pending.txt + disconnect session)。

## Scenario: Cross-Platform Tar Compatibility

### 1. Scope / Trigger

- Trigger: running `remote.py` on any platform that has `tar`.
- Python uses `subprocess.run(['tar', ...])` which works with both GNU tar and bsdtar.
- No GNU-specific flags (`--force-local`, etc.) are used.

### 2. Signatures

```bash
tar -czf <archive> -C <source-dir> .
tar -xzf <archive> -C <dest-dir>
```

### 3. Contracts

- Do not assume GNU tar is installed.
- Use only POSIX-compatible tar flags (`-czf`, `-xzf`, `-C`).
- Python subprocess pipes tar stdout → ssh stdin, no intermediate file on local disk (except NamedTemporaryFile fallback).

### 4. Validation & Error Matrix

| Condition | Expected behavior |
|-----------|-------------------|
| `tar` not found in PATH | `subprocess.run` raises `FileNotFoundError`; script stops |
| Tar archive creation fails | Stop before uploading to remote staging |
| Tar extraction of backup fails | Treat backup as failed and do not deploy |

### 5. Good/Base/Bad Cases

- Good: local tar creates the staging archive and deployment continues to remote rsync.
- Base: dry-run succeeds and reports expected changes.
- Bad: agent retries deployment without fixing tar availability.

## Scenario: SSH Configuration

### 1. Scope / Trigger

- Trigger: first-time setup on a new machine.
- SSH key must be added to remote server's `authorized_keys`.
- SSH config aliases (`testserver`, `prodserver`) map to policy targets.

### 2. Required Setup

```bash
# Generate key (if not exists)
ssh-keygen -t ed25519

# Copy to server
ssh-copy-id -i ~/.ssh/id_ed25519.pub user@<ip>

# ~/.ssh/config
Host testserver
    HostName <test-server-ip>
    User <user>
    IdentityFile ~/.ssh/id_ed25519

Host prodserver
    HostName <prod-server-ip>
    Port 2233
    User <user>
    IdentityFile ~/.ssh/id_ed25519
```

