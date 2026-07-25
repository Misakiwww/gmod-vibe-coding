# Commit 规范

> 适用域 `[G]` 项目通用——仓库级提交格式约定,所有任务均适用。
> 与 `branch-naming.md`(分支命名)、`pull-request-conventions.md`(PR 规范)同属开发治理规范层。

---

## 为什么需要

近 100 条 commit 已形成稳定格式,但散落在 `workflow.md` Phase 3.4 流程描述里,无独立规范文档。实证:`称号系统更新`、`Merge branch` 等非规范标题零星混入——没有文档就无法机械判定违规。本页把既有隐性约定显式化(同 `branch-naming.md` 已做过的范式)。

---

## 格式

```
<type>(<scope>): <subject>
```

- **type**(必填,从清单选):提交类型
- **scope**(选填,软约定):子系统名,如 `skill`/`wiki`/`task`/`addon`/`mapvote`
- **subject**(必填,中文):一句话描述,可用 `——`/`—` 做主副标题分隔

### type 清单

| type | 语义 | 示例 |
|---|---|---|
| `feat` | 新功能 | `feat(skill): 接入 architecture-copilot——架构级 task 的重型决策工具` |
| `fix` | bug 修复 | `fix(revive): 修复复活别名写 self 致 PlayerTick 读另一表` |
| `chore` | 构建/工具/杂务/任务流转 | `chore(task): archive 06-22-workflow-architecture-decision-step` |
| `docs` | 文档(spec/wiki/README) | `docs(wiki): 补充 gang model 架构说明` |
| `misc` | 其它(优先用上面四类,misc 是兜底) | `misc: ...` |

### scope 软约定

scope **不强制**——实证近 100 条 commit 的 scope 分布极度分散(`task` 出现 19 次是 Trellis 自动归档产物,其余从 1 次到数次不等)。有明确子系统归属时填 scope(如 `feat(skill):`),无明确归属或改动跨多个子系统时省略 scope(如 `chore: 更新依赖`)。

---

## 正例(取自最近 commit)

```
feat(skill): 接入 architecture-copilot——架构级 task 的重型决策工具
chore(task): archive 06-22-workflow-architecture-decision-step
feat(mcp-ssh): MCP SSH Server — 持久 SSH 会话管理 + 安全过滤 + 文件传输
```

## 反例(实证违规)

| 违规 commit | 问题 |
|---|---|
| `称号系统更新` | 无 type 前缀 |
| `Merge branch 'xxx'` | 合并提交应避免(用 squash merge,见 pull-request-conventions.md) |
| `更新了一些东西` | subject 模糊,无法判断改动内容 |

---

## Trellis 自动产物

`chore(task): archive <task-slug>` 由 `task.py` 归档时**自动产生**,不需手写。`chore(task)` 在 commit 历史里高频(实证 19 条/100)是 Trellis 工作流的正常产物,不是人工提交。

---

## 与 workflow.md Phase 3.4 的关系

`workflow.md` Phase 3.4 定义提交流程(批量提交、两轮确认、不 amend、不 push),本页只定义**格式**。提交时:
1. 按 Phase 3.4 流程批量 stage
2. 对照本页格式写 commit message
3. Phase 3.4 两轮确认兜底格式违规(本页不配 git hook 机械拦截,符合 G11 反膨胀)
