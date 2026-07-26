# gmod-evidence-research（spec guide）

> Spec 层方法说明：**何时触发** `gmod-evidence-research` agent + 证据流契约。agent 行为（prompt / 工具 / 输出格式）定义见 skill [`skills/gmod-evidence-research/SKILL.md`](../../../skills/gmod-evidence-research/SKILL.md)——互补，不重复。

## 何时触发

GMod 任务启动研判（[gmod-workflow.md §Phase 1](./gmod-workflow.md) 分支 A）命中以下任一时触发：

- GLua API 行为不确定（hook 时序 / GM 方法生命周期 / meta table 接收者解析）
- lifecycle 边界模糊（PlayerSpawn 清空跨重生数据 / PlayerDeath 后 3-5s 计时器覆盖 / SetGM 跨重生 / OBS_MODE 切换）
- 跨文件时序 / 状态流依赖（net 六频道 / GMGlobals 每 tick 广播 / ClearGlobals 回合清键）
- VGUI 渲染依赖（Blueprint schema 消费链 / jgd_ui 组件树 / ScaleFactor）
- grounding（gmod-explore）摘要与 code / spec 实测冲突

**不触发**：grounding 已覆盖且无 API 不确定 → 走分支 B（trellis-research + gmod-explore）；简单任务 → 分支 C（inline brainstorm skill）。

## 证据流契约（5 工件 validate）

`gmod-evidence-research` 产出须经 5 工件交叉 validate（护栏 G3 证据制，**缺任一 = 证据不足，研判不下结论**）：

| 工件 | 来源 | 用途 |
|---|---|---|
| Wiki 已有知识 | `.trellis/wiki/`（architecture / debugging / 子模式） | 项目内既成结论 |
| Local Docs 要点 | `docs/`（本地深度文档，不入版本控制） | 补充实现细节 |
| 官方文档要点 | Context7 / GMod wiki / Lua 5.1 手册（**GMod 禁 5.2+**） | API 权威行为 |
| 代码实证 | Grep / Read 实测（不信记忆 / 摘要，亲手验） | ground truth |
| 外部证据 | smart-search（https://github.com/konbakuyomu/smartsearch）聚合 + assay（https://github.com/X-T-E-R/assay）决策出口 | 跨源校验 + 决策 |

## 与 brainstorm / wireframe 的衔接

evidence 产出**未决分支台账**（代码可答分支自答留痕，用户决策分支回传三件套：问题 / 推荐 / 争议）→ 命中 GUI / 状态流 / net 时序时进 **trellis-wireframe**（diffable 草图）→ **trellis-brainstorm**（五类覆盖矩阵 + 三钥匙）。

evidence **不替代** brainstorm / wireframe，只提供证据底座——避免规划建于未验证的 API 假设上（弱模型最易在此翻车）。

## 落盘

证据结论写入 task 的 `research/` 目录（`.trellis/tasks/<task>/research/*.md`），供 prd `## 影响面初判` / `## 架构决策` 引用。复杂任务的 design.md 须引用 evidence 结论作为设计依据。
