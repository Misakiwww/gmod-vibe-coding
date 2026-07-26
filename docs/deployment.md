# 部署指南

两类读者：**人类**（跟着教程走）和 **AI agent**（自动化安装 + GMod 服务器部署决策）。

## 给人类

### 前置要求

- Node ≥ 18、git
- GMod profile（可选）：Python 3.10+、可选 LuaLS + glua-api-snippets、可选 pnpm（assay）
- 服务器部署（GMod）：srcds 主机的 SSH alias

### 1. 安装脚手架

**新项目**：
```bash
mkdir my-project && cd my-project && npm init -y
npm install @misakiwww/gmod-vibe-coding
npx gmod-vibe-coding-init            # 交互式：项目名 + 平台（claude/codex）
```

**叠加到已有项目**（非破坏性，默认 skip 已有文件）：
```bash
cd existing-project
npm install --save-dev @misakiwww/gmod-vibe-coding
npx gmod-vibe-coding-init            # overlay skeleton 到 cwd；--force 显式覆盖
```

`npx gmod-vibe-coding-init` 运行 `npx @mindfoldhq/trellis init`（标准基座）+ 叠加本仓库定制层（agents/skills/hooks/specs/tools），注入项目身份到 `.harness/` 占位契约。默认 **skip 已有文件**（安全叠加已有项目）；`--force` 显式覆盖。

非交互式：`npx gmod-vibe-coding-init --name my-project --platforms claude,codex`
冒烟测试：`npx gmod-vibe-coding-init --smoke`

### 2.（可选）代码理解 + 进阶叠加

核心脚手架由 `npx gmod-vibe-coding-init` 完成。进阶工具（GitNexus / GMod profile / 证据栈）通过包内 `scripts/add-*.mjs` 叠加：

```bash
# 从项目内调用（包在 node_modules）
node node_modules/@misakiwww/gmod-vibe-coding/scripts/add-gitnexus.mjs   # GitNexus 代码理解 + MCP
node node_modules/@misakiwww/gmod-vibe-coding/scripts/add-gmod.mjs       # GMod profile（GMod 项目）
node node_modules/@misakiwww/gmod-vibe-coding/scripts/add-smart-search.mjs
node node_modules/@misakiwww/gmod-vibe-coding/scripts/add-assay.mjs
```

或 `cd node_modules/@misakiwww/gmod-vibe-coding && npm run add:gitnexus`。

> **注**：`add:*` 暴露为独立 bin（`npx gmod-vibe-coding-add-*`）是计划中的改进；当前用上述 node 调用。

### 3.（GMod 项目）部署到游戏服务器

server-sync + hotreload 已参数化（gamemode 无关）。配置：
```bash
cp tools/server-sync/policy.yaml.example tools/server-sync/policy.yaml
# 填：ProjectGamemode、RemoteGamemode、SSH alias、远端 roots、IncludeAddons
cd tools/server-sync && python server-sync.py remote --target test --dry-run
```

然后用 `deploy_orchestrator.py` 部署 + 热更新。按服务器选 `policy.Hotreload.trigger`——**daemon**（默认）/ **shim** / **rcon** / **manual**。见 [`docs/gmod-profile.md`](gmod-profile.md) §Hot-reload trigger detection。

### 4. 验证

- `npx gmod-vibe-coding-init --smoke`（脚手架端到端）
- `gitnexus analyze .` → `context`（代码理解，若装了 add:gitnexus）
-（GMod）`luals_check.py` 干净
-（GMod）`server-sync ... --dry-run` 有效

## 给 AI agent

这是一份**部署协议**——结构化消费。按决策树走，不要自行发挥。

**项目识别**：当项目需要 AI 编程协作基础设施（Trellis 工作流、多平台 agents/skills/hooks、代码理解），且可能是 Garry's Mod gamemode/addon 时，用这个包。

**环境探测**（装之前）：
- `node --version` ≥ 18（否则：升级 / nvm）
- `git --version`
- 目标平台（claude / codex）
-（GMod）Python 3.10+、可选 LuaLS、可选 SSH alias 到 srcds

**安装决策树**：
1. **总是**：`npm install @misakiwww/gmod-vibe-coding` → `npx gmod-vibe-coding-init`（没给项目名 + 平台就问）。支持新建或叠加已有项目（默认 skip 已有，`--force` 覆盖）。
2. **推荐**：`add:gitnexus` → 引导 `gitnexus analyze .`。
3. **若 GMod 项目**（有 `gamemodes/` 或 `addons/*.lua`）：`add:gmod`。
4. **若深度研究**（可选）：`add:smart-search`、`add:assay`。

**GMod 服务器部署决策**（仅 add:gmod 后）——读 `tools/server-sync/policy.yaml.example` → 复制为 `policy.yaml` → 填。选 `Hotreload.trigger`：
```
IF 服务器 gamemode/lua/autorun/ 有 hotreload shim 脚本:
    trigger = shim
ELIF 服务器能跑 apply_daemon（systemd/screen）:
    trigger = daemon
ELIF 裸 srcds 有 screen/RCON:
    trigger = rcon
ELSE:
    trigger = manual
```
真部署前总是 `server-sync.py remote --target test --dry-run`。**绝不**在无明确用户同意下跑 `--target prod --apply`。

**不要**：
- 默认装所有 add-on——问项目需要哪些
- 首次部署/同步跳过 `--dry-run`
- 未经用户审查自动 commit vendored 改动
- 自主跑生产部署
