# gmod-vibe-coding

**[English](README.en.md)** | 中文

通用 AI 编程协作脚手架——基于 Trellis 工作流的可移植、多平台（Claude Code + Codex）协作骨架，叠加代码理解（GitNexus）、可选 GMod profile、证据研究栈。经过实战检验。

`npm install` → `npx gmod-vibe-coding-init` → 干净的协作脚手架（**新建项目或叠加已有项目**，默认非破坏性）。

## 核心特性

- **Trellis 工作流**：Plan → Execute → Finish 三阶段，spec / code / wiki 一致性治理
- **多平台**：Claude Code + Codex（agents / skills / hooks overlay 同步）
- **代码理解**：GitNexus（`context` / `impact` / `query` 代替盲目 grep）+ GMod 相位（`gmod_scope` / `gmod_routes` / `gmod_metatype`）
- **sub-agent 编排**：brainstorm / wireframe / research / implement / check / review / spec-wiki-writer 分工，主会话 orchestrator
- **GMod profile**（可选）：agents / skills / Lua 工具 / 护栏 / server-sync / hotreload
- **证据研究栈**（可选）：smart-search（多 provider web 研究）+ assay（证据→决策→知识工作台）

## 快速开始

```bash
# 新项目
mkdir my-project && cd my-project && npm init -y
npm install @misakiwww/gmod-vibe-coding
npx gmod-vibe-coding-init            # 交互式：项目名 + 平台

# 或叠加到已有项目（非破坏性，默认 skip 已有）：
# cd existing-project
# npm install --save-dev @misakiwww/gmod-vibe-coding
# npx gmod-vibe-coding-init          # --force 显式覆盖
```

完整部署流程（前置 / 验证 / GMod 服务器 / AI 协议）见 **[部署指南](docs/deployment.md)**。

## 工作流

Trellis 三阶段，每阶段有 sub-agent 分工，主会话作 orchestrator（决策 + 派发 + 汇总）。

### Phase 1 — Plan（规划）

主会话澄清需求（做什么 / 给谁用 / 验收）→ `trellis-brainstorm`（盘问需求 + 未决分支台账 + 自答留痕）→ `trellis-wireframe`（复杂机制 / UI / 状态流草图）→ `trellis-research`（调研落盘 research/）→ 产出 `prd.md` / `design.md` / `implement.md` → `trellis-review` 对抗审阅 → `task.py start` 进实施。

### Phase 2 — Execute（实施）

`trellis-implement` 按 `implement.md` 清单实现（grep / verify 自答留痕 + 自动 commit）→ `trellis-check` 代码质量检查 + 自修。

### Phase 3 — Finish（收尾）

验证（测试矩阵）→ `trellis-spec-wiki-writer` 沉淀可执行契约（spec）+ 架构长文（wiki）→ `commit-drafter` 起草有序 commit → `task.py complete` / `archive`。

### 流程编排

- **主会话**：决策、派发 sub-agent、汇总、与用户交互——单一 orchestrator
- **sub-agent**：隔离 context（省 token + 专注），按角色分工（brainstorm / implement / check / ...）
- **`trellis-channel`**：多 sub-agent 并发通信
- **`trellis-meta`**：跨阶段状态协调 + 平台文件同步
- **`trellis-session-insight`**：会话健康度 + token 预算追踪

## 工具箱

### 包内脚本

| 命令 | 作用 |
|------|------|
| `npx gmod-vibe-coding-init` | 叠加协作骨架（新建 / 已有项目，非破坏性）|
| `add:gitnexus` | 装 GitNexus 代码理解 + MCP（context / impact / query）|
| `add:gmod` | 叠加 GMod profile（agents / skills / Lua 工具 / 护栏 G1-G9）|
| `add:smart-search` | 叠加 smart-search（多 provider web 研究 CLI）|
| `add:assay` | 叠加 assay（证据→决策→知识工作台）|
| `sync:vendor` | 从 fork 更新 vendored GitNexus dist（维护）|
| `sync:tools` | 从源仓库更新 profiles/gmod/tools（维护）|

> `add:*` / `sync:*` 在包内 `scripts/`，叠加项目从 `node_modules/@misakiwww/gmod-vibe-coding/scripts/` 调用（见 [部署指南](docs/deployment.md)）。

### agents（`.claude/agents/` + `.codex/agents/`）

`trellis-brainstorm` · `trellis-wireframe` · `trellis-research` · `trellis-implement` · `trellis-check` · `trellis-review` · `trellis-spec-wiki-writer` · `commit-drafter` · `gmod-explore`（GMod）

### skills（`.claude/skills/`）

`trellis-before-dev` · `trellis-brainstorm` · `trellis-break-loop` · `trellis-channel` · `trellis-check` · `trellis-meta` · `trellis-session-insight` · `trellis-spec-bootstrap` · `trellis-update-spec` · `wiki-ingest` · `wiki-lint` · `wiki-query` · `wiki-sync` · `gmod-evidence-research`（GMod）· `grill-me`

### 治理工具（`tools/`）

- `branch-doctor.py` — 分支体检（只读）
- `changelog_gen.py` — AI changelog 生成
- `harness_health*.py` / `harness_sync.py` / `harness_lifecycle.py` — harness 健康度 + 同步
- `trellis_workspace/` — workspace 交易（commit / archive 安全闸）
- `headroom_dashboard_zh.py` — token 仪表盘
- GMod：`deploy_orchestrator.py` · `luals_check.py` · `lua_contract_lint.py` · `bsp_asset_packer.py` · `bsp_converter.py` · `mapport.py` · `glua_sim_runner.py`

## 定制与维护

- **定制**：[`docs/customization.md`](docs/customization.md)（护栏、core-files、平台约定）
- **维护**：[`docs/maintenance.md`](docs/maintenance.md)（跟踪 `@mindfoldhq/trellis` 更新、fork 治理）
- **同步 vendored 副本**：[`docs/sync.md`](docs/sync.md)

## License

MIT
