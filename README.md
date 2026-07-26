# gmod-vibe-coding

**[English](README.en.md)** | 中文

通用 AI 编程协作脚手架——一个可移植、GMod 无关的 Trellis 工作流精简版（agents、skills、hooks、commands、多平台 overlay、治理工具），经过实战检验。

`npm install @misakiwww/gmod-vibe-coding` → `npx gmod-vibe-coding-init` → 干净的通用协作脚手架（**新建项目或叠加已有项目**，默认非破坏性），可在 **Claude Code 或 Codex** 上跑 Trellis 任务。

## 快速开始

```bash
# 新项目
mkdir my-project && cd my-project && npm init -y
npm install @misakiwww/gmod-vibe-coding
npx gmod-vibe-coding-init            # 交互式：问项目名 + 平台

# 或叠加到已有项目（非破坏性，默认 skip 已有文件）：
# cd existing-project
# npm install --save-dev @misakiwww/gmod-vibe-coding
# npx gmod-vibe-coding-init          # --force 显式覆盖
```

`init` 运行 `npx @mindfoldhq/trellis init --<platforms>`（标准基座），并叠加本仓库的定制层（定制 agents/skills/hooks/specs/tools，已剥离 GMod 引用），再把你的项目身份注入 `.harness/` 占位契约。

非交互式：

```bash
node init.mjs --name my-project --platforms claude,codex
```

冒烟测试（在临时目录端到端跑一遍）：

```bash
npm run smoke
```

## 代码理解（可选）

```bash
npm run add:gitnexus
```

安装 [GitNexus](https://github.com/abhigyanpatwari/GitNexus) + 为所有检测到的编辑器配置 MCP，然后引导你 `gitnexus analyze .`（构建代码索引）。让 AI 用 `context` / `impact` / `query` 代替盲目 grep。见 [`docs/gitnexus.md`](docs/gitnexus.md)。

## GMod profile（可选，Garry's Mod 项目用）

```bash
npm run add:gmod
```

在基座脚手架上叠加 GMod 专用工具：GMod GitNexus 相位（`gmod_scope` / `gmod_routes` / `gmod_metatype`——vendored fork dist）、GMod agents（`gmod-explore`）、skills（`gmod-evidence-research`）、GMod 感知的 Lua 工具（`lua_contract_lint`、`luals_check`、`deploy_orchestrator`、地图工具）、GMod 护栏（G1-G9）、以及为 GMod 调校的 LuaLS 配置。通用——适用于任何 GMod gamemode/addon。见 [`docs/gmod-profile.md`](docs/gmod-profile.md)。

## 证据研究栈（可选）

```bash
npm run add:smart-search
npm run add:assay
```

叠加两个开源工具增强 `gmod-evidence-research`：[smart-search](https://github.com/konbakuyomu/smartsearch)（多 provider web 研究 CLI）+ [assay](https://github.com/X-T-E-R/assay)（证据→决策→知识工作台）。dist 版 `gmod-evidence-research` SKILL 保持通用，不装也能用——这俩是深度搜索 + 持久决策/知识追踪的体验升级。见 [`docs/evidence-stack.md`](docs/evidence-stack.md)。

## 部署指南

两类读者：**人类**（跟着教程走的开发者）和 **AI agent**（自动化安装 + GMod 服务器部署决策）。选你的段落。

### 给人类

**前置要求**：Node ≥ 18、git。GMod profile 需 Python 3.10+、可选 LuaLS + glua-api-snippets、可选 pnpm（assay）。服务器部署需 srcds 主机的 SSH alias。

**1. 安装脚手架**

```bash
mkdir my-project && cd my-project && npm init -y
npm install @misakiwww/gmod-vibe-coding
npx gmod-vibe-coding-init   # 交互式：项目名 + 平台（claude/codex）
```

`init` 运行 `npx @mindfoldhq/trellis init --<platforms>` + 叠加本仓库定制层（agents/skills/hooks/specs/tools，剥离 GMod）。非交互式：`node init.mjs --name my-project --platforms claude,codex`。冒烟：`npm run smoke`。

**2. 加代码理解（推荐）**

```bash
npm run add:gitnexus   # GitNexus MCP → context/impact/query 代替 grep
```

见 [`docs/gitnexus.md`](docs/gitnexus.md)。

**3.（仅 GMod 项目）加 GMod profile**

```bash
npm run add:gmod       # GMod GitNexus 相位 + agents + Lua 工具 + server-sync/hotreload
```

叠加 `gmod_scope`/`gmod_routes`/`gmod_metatype`、`gmod-explore` agent、`gmod-evidence-research` skill、`deploy_orchestrator`/`luals_check`/`lua_contract_lint`、参数化的 server-sync + hotreload、GMod 护栏 G1-G9。见 [`docs/gmod-profile.md`](docs/gmod-profile.md)。

可选证据栈：`npm run add:smart-search` / `npm run add:assay`（[`docs/evidence-stack.md`](docs/evidence-stack.md)）。

**4.（GMod 项目）部署到游戏服务器**

server-sync + hotreload 已参数化（gamemode 无关）。配置一次：

```bash
cp tools/server-sync/policy.yaml.example tools/server-sync/policy.yaml
# 填：ProjectGamemode、RemoteGamemode、SSH alias、远端 roots、IncludeAddons
cd tools/server-sync && python server-sync.py remote --target test --dry-run
```

然后用 `deploy_orchestrator.py` 部署 + 热更新。按服务器情况选 `policy.Hotreload.trigger`——**daemon**（默认，你在服务器跑 apply_daemon）/ **shim**（gamemode 在 `lua/autorun/` 有 hotreload shim）/ **rcon**（裸 srcds）/ **manual**。见 [`docs/gmod-profile.md`](docs/gmod-profile.md) §Hot-reload trigger detection。

**5. 验证**：`npm run smoke` · `gitnexus analyze .` → `context` ·（GMod）`luals_check.py` 干净 ·（GMod）`server-sync ... --dry-run` 有效。

### 给 AI agent

这是一份**部署协议**——结构化以便你直接消费。按决策树走，不要自行发挥。

**项目识别**——当项目需要 AI 编程协作基础设施（Trellis 工作流、多平台 agents/skills/hooks、代码理解），且可能是个 Garry's Mod gamemode/addon 项目时，用这个 dist。

**环境探测**（装之前）：

- `node --version` ≥ 18（否则：让用户升级 / 用 nvm）
- `git --version` 在
- 目标编辑平台（claude / codex）
- （GMod）Python 3.10+、可选 LuaLS、可选到 srcds 主机的 SSH alias

**安装决策树**：

1. **总是**：`npm install @misakiwww/gmod-vibe-coding` → `npx gmod-vibe-coding-init`（没给项目名 + 平台就问）。**支持新建项目或叠加已有项目**（默认 skip 已有文件，`--force` 显式覆盖）。
2. **推荐**：`npm run add:gitnexus`，再引导 `gitnexus analyze .`。
3. **若是 GMod 项目**（仓库有 `gamemodes/` 或 `addons/*.lua`）：`npm run add:gmod`。
4. **若要深度研究**（可选）：`add:smart-search`、`add:assay`。

**GMod 服务器部署决策**（仅当 add:gmod）——读 `tools/server-sync/policy.yaml.example` → 复制为 `policy.yaml` → 按探测结果填。选 `Hotreload.trigger`：

```
IF 服务器 gamemode/lua/autorun/ 有 hotreload shim 脚本:
    trigger = shim   （从 shim 实际控制台输出设 Hotreload.shim.{prefix,ok_marker,fail_marker,changenow_cmd}）
ELIF 服务器上能跑 apply_daemon（有 systemd/screen）:
    trigger = daemon
ELIF 裸 srcds 有 screen/RCON 访问:
    trigger = rcon
ELSE:
    trigger = manual   （打印提示；操作员手动换图）
```

真部署前总是先 `server-sync.py remote --target test --dry-run`。**绝不**在无明确用户同意下跑 `--target prod --apply`（orchestrator 硬挡）。

**同步（维护）**——上游变化时刷新 vendored/参数化副本：`npm run sync:vendor`（fork → vendor dist；私有，需访问权）、`npm run sync:tools`（source repo tools → profiles/gmod/tools；sed + grep 验证）。见 [`docs/sync.md`](docs/sync.md)。

**不要**：

- 默认装所有 add-on——问项目需要哪些
- 首次部署/同步跳过 `--dry-run`
- 未经用户审查自动 commit vendored dist 改动
- 自主跑生产部署

## 分阶段安装契约

| 阶段 | add-on | 状态 |
|-------|--------|--------|
| **ST1** | 基座脚手架（Trellis + 通用 agents/skills/hooks/tools） | **本 release** |
| **ST2** | GitNexus——代码理解（`npm run add:gitnexus`） | **本 release** |
| **ST3** | GMod profile——GMod agents/skills/spec/guardrails/gates + GMod GitNexus 相位（`npm run add:gmod`） | **本 release** |
| ST4 | 路径参数化（server-sync + hotreload，gamemode 无关） | **本 release** |
| ST5 | 证据研究栈——smart-search + assay（`npm run add:smart-search` / `add:assay`） | **本 release** |
| ST6 | 测试 + 多平台验证 + 发布 | **本 release** |

## 脚手架里有什么

- `.trellis/`——工作流、specs（通用指南 + 工具）、定制脚本（`channel_task.py`、`workspace_bridge.py`、空 G1 名单的 `gates.py`）
- `.claude/`——定制 agents（剥离 GMod）、skills、hooks、commands、`settings.json`
- `.agents/` `.codex/`——多平台 overlay（通用子集）
- `.harness/shared/skills/`——`harness_sync.py` 的 canonical 源
- `.harness/shared/*.json`——占位契约（`{{project.name}}` 等）
- `tools/`——通用治理（branch-doctor、changelog_gen、harness_*、trellis_workspace、...）

## 定制

见 `docs/customization.md`。项目专属护栏、core-files 名单、平台约定放在项目 guardrails 指南里（你填，或未来的 profile add-on 填）。

## 维护

见 `docs/maintenance.md`。脚手架跟踪 `@mindfoldhq/trellis` 更新；`tools/trellis_workspace/` + `.harness/shared/*.json` 治理 fork 分歧。

### 同步 vendored / 参数化副本

- `npm run sync:vendor`——从 `glua-intel-platform` fork 更新 `vendor/gitnexus-gmod/dist/`（git pull + build + rsync）。
- `npm run sync:tools`——从 source 仓库更新 `profiles/gmod/tools/`（sed source→generic + grep 残留验证）。

见 [`docs/sync.md`](docs/sync.md)（路径、能力边界、排障）。

## License

**MIT**（见 [LICENSE](LICENSE)）——覆盖 dist 本体代码（agents / skills / scripts / tools / skeleton / profiles）。

**例外**：

- `vendor/gitnexus-gmod/`（GitNexus + GMod 代码理解相位）是 **PolyForm-Noncommercial-1.0.0**（见 [`vendor/gitnexus-gmod/README.md`](vendor/gitnexus-gmod/README.md) §License）——该子目录**不可商业使用**。
- `.agents/skills/prompt-master/` 为 MIT（第三方，Copyright Nidhin Joseph Nelson）。

npm package 以**双 license** 分发：dist 本体 MIT，`vendor/gitnexus-gmod/` 子目录 PolyForm-Noncommercial。详见 [NOTICE](NOTICE)。
