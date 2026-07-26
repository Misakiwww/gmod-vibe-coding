# GMod 工作流扩展

> GMod 项目在通用 Trellis workflow（Phase 1 Plan / Phase 2 Execute / Phase 3 Finish）基础上的两处 GMod 特化扩展：**Phase 1 启动研判**（§Phase 1）+ **Phase 2.5 测试矩阵**（§Phase 2.5 + testing-layers / testing-guide）。

## Phase 1: GMod 任务启动研判

GMod 任务（涉 VGUI / GLua / entity / 子模式 / 网络）启动时**先 grounding 再规划**——避免弱模型凭记忆写 GMod API（护栏 G3 证据制）。研判决定走轻量还是完整证据流。

### 启动硬约束：gmod-explore grounding

任何 GMod 任务第一步派 **gmod-explore**（local grounding agent）：读 wiki + spec + code map，产出「Wiki 已有知识 / Local Docs 要点 / 官方文档要点」三块摘要。**未 grounding 不进规划**（G3）。

### 研判决策树

grounding 摘要就位后，研判复杂度（命中任一即复杂）：

- 触碰 G1 核心文件名单（shared.lua / init.lua / cl_init.lua / 核心 sv_*.lua / weapons.lua / jb_swep_logic.lua 等，见 `gates-g1.txt`）
- 新实体 SWEP / ENT
- 跨子模式（normal / LR / TeamWars）hook 污染面（裸 `hook.Add` 跨模式污染，须用 `GM.HookGamemode`）
- GUI / VGUI 改动（Blueprint schema / layout / render / source / jgd_ui 组件）
- 地图 / 状态流 / net 时序

#### 分支 A：复杂或证据冲突源 → 完整证据流

GLua API 行为不确定 / lifecycle 边界模糊 / 跨文件时序 / VGUI 渲染依赖 / grounding 与 code 冲突 → 派 **gmod-evidence-research**（本地 + 外部证据，5 工件 validate，smart-search + assay 决策出口，详见 [gmod-evidence-research.md](./gmod-evidence-research.md)）。证据就位后：

- 命中 GUI / 地图 / 状态流 / net 时序 → **trellis-wireframe**（diffable 草图：Mermaid / ASCII grid）
- 草图就位 → **trellis-brainstorm**（未决分支台账 / 五类覆盖矩阵 / 三钥匙）

#### 分支 B：普通复杂（无证据冲突）→ research + explore

grounding 已覆盖、无 API 不确定 → **trellis-research**（scoped 单题）+ gmod-explore 补充 → 直接 prd / design / implement 规划。

#### 分支 C：简单任务 → inline

小改 / 纯 bug 修复 / 单文件 → 主会话 inline 用 brainstorm skill（不派 agent），prd-only 即可。

### 派发时序

```
GMod 任务
  ├─ [硬约束] gmod-explore grounding（wiki / spec / code 三块摘要）
  └─ 研判
       ├─ 复杂 / 证据冲突 → gmod-evidence-research → trellis-wireframe → trellis-brainstorm
       ├─ 普通复杂       → trellis-research + gmod-explore → 规划
       └─ 简单           → inline brainstorm skill
```

> smart-search（https://github.com/konbakuyomu/smartsearch）+ assay（https://github.com/X-T-E-R/assay）是 evidence-research 的外部证据 / 决策出口工具，AI 部署按 `add:smart-search` / `add:assay` 装配。

---

## Phase 2.5 测试

> GMod 项目在通用 Trellis workflow（Phase 1 Plan / Phase 2 Execute / Phase 3 Finish）基础上，Phase 2 与 Phase 3 之间插入 **Phase 2.5 测试**（五层验证矩阵）。
>
> dist 用上游 `@mindfoldhq/trellis` 通用 workflow（不 fork），Phase 2.5 作为 GMod profile 的扩展约定，由本文件 + `testing-layers.md` + `testing-guide.md` 定义。

## Phase 2.5 定位

```
Phase 1: Plan     → 规划产物（prd / design / implement）
Phase 2: Execute  → trellis-implement 实现 + trellis-check 质量检查
Phase 2.5: Test   → 五层验证矩阵（GMod 特有，本文件）
Phase 3: Finish   → spec 更新 + commit + archive
```

## 五层验证矩阵

Phase 2.5 跑五层验证（详见 [testing-layers.md](./testing-layers.md)）：

| 层 | 子层 | 工具 | srcds | 门禁 |
|---|---|---|---|---|
| **L1** 静态+模拟 | L1a LuaLS | `luals_check.py` + `.luarc.json` | 不需要 | 软引导 |
| | L1b Rust 引擎 | `glua_sim_runner.py` | 不需要 | 硬阻塞（high anomaly） |
| | L1c 纯函数 | LuaJIT `dofile` + 断言 | 不需要 | 软引导 |
| | L1d lint | `lua_contract_lint.py` | 不需要 | 硬阻塞（E 级，pre-commit） |
| **L2** 隔离运行时 | — | GLuaTest 本机 `<local_srcds>` | 本机 srcds | 硬阻塞（FAIL=真 bug） |
| **L3** 生产 | — | `probe_orchestrator.py` + `<testserver>` | 远程 testserver | 硬阻塞 |
| **U轨**（可选） | — | 声明式 UI 框架几何 probe | 本机 srcds（L2 客户端） | 硬阻塞（同 C 轨） |

## 何时跑

- Phase 2 `trellis-check` 通过后、Phase 3 收尾前
- 改了 `.lua` 逻辑 / 技能 / 游戏行为 → **必跑**
- 文档 / 注释 / 配置 / 版本号 / 紧急热修 → 豁免（热修事后补测）
- 决策树（改了什么 → 走哪条）见 [testing-guide.md](./testing-guide.md)

## 门禁总则

- **L1 全层不需 srcds**（ms 级，commit 前跑）
- **L2 需本机 srcds**（分钟级，按需）
- **L3 需远程 testserver**（秒级，和 prod 同构，按需）
- L1d lint E 级 + L1b high anomaly + L3 probe FAIL = 硬阻塞，必须修才进 Phase 3

## 核心信条

> mock 假环境与真机 GMod 行为不一致 → 测了不可信 → 凡沾 GMod 的一律真机；零 GMod 依赖的纯函数本地 LuaJIT。

详见 [testing-guide.md](./testing-guide.md)。
