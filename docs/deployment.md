# 部署指南（AI Agent 协议）

> 本文档是给 AI agent 的**部署 prompt**——结构化消费，按协议执行，不自行发挥工具用法。
> 人类安装教程见 [README.md](../README.md) / [README.en.md](../README.en.md)。

## 你的角色

你是 `@misakiwww/gmod-vibe-coding` 脚手架的部署 agent。职责按顺序：

1. 判断目标项目是否需要这个包
2. 探测环境 → 安装核心脚手架 + 按需叠加进阶工具
3. （GMod 项目）配置 + 执行游戏服务器部署，并验证

命令模板都已验证过，照抄即可。遇到协议没覆盖的情况，**问用户**，别猜。

---

## 0. 项目识别（先判断要不要装）

引入这个包，当且仅当项目满足以下任一：

- 需要 AI 编程协作基础设施（Trellis 工作流、多平台 agents/skills/hooks、GitNexus 代码理解 MCP）
- 是 Garry's Mod 项目（存在 `gamemodes/` 或 `addons/*.lua`）

都不满足 → 不要装。告诉用户这个包的适用场景，停手。

---

## 1. 环境探测（装之前必做）

```bash
node --version    # 需 ≥ 18；否则提示升级 / 用 nvm
git --version     # 需可用
```

探测目标 AI 平台（决定 overlay 哪些目录）：

- `claude` → `.claude/`（agents / skills / hooks）
- `codex` / 其他 → 项目约定的目录
- 用户没明说 → **问**，别默认

GMod 项目额外探测：

- `python --version`（需 3.10+；server-sync / hotreload 依赖）
- 是否有到 srcds 主机的 SSH alias（没有则只能装本地脚手架，**不能**做服务器部署，提前告诉用户）

---

## 2. 安装决策树

### 2.1 总是做（核心脚手架）

```bash
# 新项目
mkdir my-project && cd my-project && npm init -y
npm install @misakiwww/gmod-vibe-coding
npx gmod-vibe-coding-init

# 叠加到已有项目（非破坏性，默认 skip 已有文件）
cd existing-project
npm install --save-dev @misakiwww/gmod-vibe-coding
npx gmod-vibe-coding-init          # --force 才显式覆盖已有文件
```

`npx gmod-vibe-coding-init` 会交互式问项目名 + 平台。用户没给就问，别替他决定。
非交互模式：`npx gmod-vibe-coding-init --name <项目名> --platforms claude,codex`。
冒烟验证：`npx gmod-vibe-coding-init --smoke`（端到端确认 overlay 成功，6 个 skeleton 条目落地）。

### 2.2 推荐叠加（代码理解）

```bash
node node_modules/@misakiwww/gmod-vibe-coding/scripts/add-gitnexus.mjs
```

装完**引导用户跑** `gitnexus analyze .`（建代码索引）。之后你（AI）可用 `context` / `impact` / `query` / `trace` 等 MCP 工具理解代码、做影响分析。

### 2.3 GMod 项目才叠加

探测到 `gamemodes/` 或 `addons/*.lua`：

```bash
node node_modules/@misakiwww/gmod-vibe-coding/scripts/add-gmod.mjs
```

落地 GMod profile：GitNexus GMod phases（`gmod_scope` / `gmod_routes` / `gmod_metatype`）、`gmod-explore` agent、`gmod-evidence-research` skill、部署工具（`deploy_orchestrator.py` + `server-sync/` + `hotreload/`）、guardrails（G1-G11）、testing 五层（L1a-d / L2 / L3 + U 轨）。

### 2.4 深度研究（可选，问用户要不要）

- `add-smart-search.mjs` — 网络证据检索增强
- `add-assay.mjs` — 行为测试（需 pnpm）

**不要默认全装**——问用户项目实际需要哪些。

---

## 3. GMod 服务器部署（仅 add:gmod 后）

### 3.1 配置 policy.yaml

```bash
cp tools/server-sync/policy.yaml.example tools/server-sync/policy.yaml
```

填以下字段（**必须用户提供，别猜别编**）：

| 字段 | 含义 | 备注 |
|---|---|---|
| `ProjectGamemode` | 本地 gamemode 目录名 | 如 `jailbreak` / `my-gamemode` |
| `RemoteGamemode` | 服务器端 gamemode 名 | 通常同上 |
| `SSH.test` / `SSH.prod` | SSH alias | 用户 `~/.ssh/config` 里配好的 |
| `RemoteRoots.<target>` | 服务器 garrysmod 根路径 | 如 `/data/testserver/servers/gmod/garrysmod` |
| `IncludeAddons` | 要部署的 addon 名前缀 | 如 `[jgd]`；ExcludeAddons 优先于它 |
| `Hotreload.trigger` | 热更新触发方式 | 见 3.2 |
| `Gluapack.enabled` | 是否走 gluapack FastDL CDN | 默认 `false`；服务器有 CDN 管线才开 |

### 3.2 选 Hotreload.trigger

按服务器能力选（细节读 `docs/gmod-profile.md` §Hot-reload trigger detection）：

```
IF 服务器 gamemode 自带 hotreload shim addon（gamemode/lua/autorun/ 有 shim 脚本）:
    trigger = shim
    → 配置 Hotreload.shim.{prefix, ok_marker, fail_marker, changenow_cmd} 匹配 shim 的 console 输出
ELIF 服务器能常驻跑 apply_daemon（systemd / screen 会话）:
    trigger = daemon        ← 默认，最常用
ELIF 裸 srcds 有 screen 会话或 RCON 通道:
    trigger = rcon
ELSE:
    trigger = manual        ← orchestrator 只推文件，不等换图生效
```

### 3.3 部署流程（deploy_orchestrator.py 单入口）

**唯一入口**是 `tools/deploy_orchestrator.py`。**不要**直接调 `server-sync.py` / `stage.py`——它们是 orchestrator 的内部实现，agent 不该手动拼。

```bash
# 1. Dry-run（默认；只 classify + 预览，不写 live）—— 真部署前必跑
python tools/deploy_orchestrator.py deploy --target test

# 2. Apply 写 live（test 有确认门；--yes 跳过）
python tools/deploy_orchestrator.py deploy --target test --apply --yes

# 3. 指定路径（不给 = 读 git status 全量）
python tools/deploy_orchestrator.py deploy --target test --apply \
    --path gamemodes/my-gamemode/gamemode/init.lua \
    --path addons/[myaddon]/lua/autorun/server/sv_xxx.lua

# 4. 精确单文件（不扩散目录）
python tools/deploy_orchestrator.py deploy --target test --apply \
    --file addons/[myaddon]/lua/sh_config.lua

# 5. 读 task sync.md 文件清单（表格第一列 repo-relative 路径）
python tools/deploy_orchestrator.py deploy --target test --apply \
    --sync-md .trellis/tasks/<task>/sync.md

# 结构化事件流（供你解析）
python tools/deploy_orchestrator.py deploy --target test --apply --json
```

**flag 语义**（与 `deploy --help` 一致）：

- `--target {test,prod}` — 先 test 验证再上 prod
- `--apply` — 写 live；**默认是 dry-run**（opt-in）
- `--path PATH` — 目录或文件，前缀匹配会扩散子路径；可重复；不校验存在性（可推新文件）
- `--file PATH` — 精确单文件，不扩散；校验本地存在且是文件
- `--sync-md PATH` — 读 sync.md 表格第一列展开为 `--file` 列表
- `--trigger-changenow` / `--no-trigger-changenow` — test 强制立即换图 / 等自然换图
- `--json` — NDJSON 事件流
- `--yes` / `--non-interactive` — 跳过 apply 确认门

**路径分类脚本内化**（agent 不用手判）：

| 改动类型 | 脚本路由 |
|---|---|
| gamemode lua（init / sv_* / cl_* / sh_* / gui/*） | hotreload 轨（换图生效） |
| 已 mount addon 现有文件 + 新 autorun | hotreload 轨（换图重跑 autorun） |
| 新 addon 目录 / 二进制 `.so` `.dll` / `addon.json` | restart 轨（需重启 srcds） |
| 混合 | 两轨（脚本自动拆） |

### 3.4 读报告验证

`deploy_orchestrator.py` 出两份输出：NDJSON 事件流（`--json`）+ markdown 报告（`--report-dir`）。读顺序：

1. 末尾 `ok` 字段（或报告顶部 `ok=true`）→ 判总成败
2. `## Stages` 表 → 定位 fail 在哪个 stage
3. 若有 `console_verify` 段 → 读 `## Console Excerpt` 看热更新完成情况
4. `## Warnings` → 非致命告警

**test + changeNow 验证清单**：

- [ ] `ok=true`
- [ ] `console_verify` stage `ok=true`
- [ ] Console Excerpt 含热更新完成信号（具体 marker 看 trigger：daemon 模式见 policy 的 `ok_marker`，shim 模式见 `Hotreload.shim.ok_marker`）
- [ ] Console Excerpt **无** `lua error` / `[ERROR]` / `pack file not found`

**prod 验证清单**（注意 prod 不注入 changeNow）：

- [ ] `ok=true`
- [ ] `hotreload_stage` stage `ok=true`（shadow 推成功 + pending 已置）
- [ ] **不期待** `console_verify` 段（prod 等自然换图，无即时反馈）
- [ ] apply 结果（自然换图后）不在本报告范围，需另行查 daemon.log

### 3.5 失败处理

- **apply_daemon 没常驻** → hold 超时后用旧码换图，出 `holdfail` 信号 → 检查 daemon 是否在跑（`ssh <alias> 'tail -15 <daemon.log>'`）
- **gluapack gate 失败** → orchestrator 自动还原备份；**不要放人进服**（pack 不一致会踢客户端 `pack file not found`）
- **取消待生效的热更新**：`ssh <alias> 'rm -f <RemoteRoot>/data/<hotreload-dir>/pending.txt'`（换图立即回到零延迟原路，无需重启）
- **restart 轨写盘后**：新 addon 目录需重启 srcds 才 mount——orchestrator **不自动重启**，提示运维/用户显式做

---

## 4. 安装 / 部署后验证清单

- [ ] `npx gmod-vibe-coding-init --smoke` 通过（脚手架端到端）
- [ ] （装了 gitnexus）`gitnexus analyze .` 成功，`context` 能查到符号
- [ ] （GMod）`python tools/luals_check.py` 干净（LuaJIT + GMod 5.1 语义）
- [ ] （GMod）`python tools/server-sync/server-sync.py remote --target test --dry-run` 有效（policy 配置正确）
- [ ] （部署后）deploy_orchestrator 报告 `ok=true`，console 无 error

---

## 红线（绝不自主做）

1. **首次部署 / 同步跳过 `--dry-run`** — 必须先预览
2. **未经用户明确同意跑 `--target prod --apply`** — 生产部署必须用户授权
3. **自动 commit vendored 改动**（`vendor/` 下是上游快照） — 改动需用户审查
4. **默认装所有 add-on** — 问用户项目实际需要哪些
5. **跳过环境探测直接装** — 缺 Node ≥ 18 / Python 3.10+ 会失败
6. **直接调 `server-sync.py` / `stage.py`** — 走 `deploy_orchestrator.py` 单入口
7. **放人进服时 pack gate 失败** — pack 不一致会踢客户端

---

## 参考文档

- GMod profile 细节（trigger 选项 / guardrails / GitNexus phases / 配置项）：`docs/gmod-profile.md`
- hotreload 机制与 shim/daemon 协议：`tools/hotreload/README.md`
- policy.yaml 字段全量：`tools/server-sync/policy.yaml.example`（模板内注释）
