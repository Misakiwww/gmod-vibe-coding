---
name: changelog-gen
description: 项目每日 changelog 生成器。采集当天跨分支 commit，按 conventional-commit type/scope 自动分类生成开发者版，再由 AI agent（当前对话 AI）编写玩家版摘要。当用户说"生成changelog""更新日志""日志"时触发。
---

# Changelog Gen

本项目 changelog 生成器 `tools/changelog_gen.py` 的 AI 技能封装。

**设计差异**：与原始工具不同，本 skill **不使用 DeepSeek 外部 API**（`--no-ai` 模式）。开发者版由工具机械生成后，由当前 AI agent 基于原始 commit 列表编写玩家版摘要。这样不用配 API key，且 AI 可以结合对项目上下文的深度理解写得更贴切。

## 使用流程

### Step 1：确定日期

| 用户说法 | 实际参数 |
|----------|----------|
| "今天" | `--date $(date +%F)` |
| "昨天" / 默认 | 不传 `--date`（工具默认昨天） |
| "2026-06-20" | `--date 2026-06-20` |
| "这周" / "这几天" | `--range-start 2026-06-20 --range-end 2026-06-22`（范围模式） |

### Step 2：获取开发者版

```bash
# 跳过 DeepSeek，只生成机械版的开发者版
python tools/changelog_gen.py [--date YYYY-MM-DD] --no-ai --stdout
```

`--stdout` 同时打印到终端，方便 AI 捕获输出。

如果需要范围模式：
```bash
python tools/changelog_gen.py --range-start YYYY-MM-DD --range-end YYYY-MM-DD --no-ai --stdout
```

### Step 3：AI 分析 commit 列表 → 写玩家版

工具输出开发者版后，AI agent（当前对话 AI）做以下工作：

1. **提取相关 commit** — 筛选 `feat` / `fix` 类型的 commit（排除纯 chore/docs/refactor）
2. **合并同类项** — 同一功能的多笔 commit 合并为一条玩家体验变化
3. **翻译为玩家视角** — 将技术描述（"重构 skillpack modes 过滤逻辑"）转为玩家可感知的变化（"技能池现在按游戏模式自动切换了"）
4. **写一句概览** — 一句话总结当天主线

约束规则：
- **不出现**：内部库名 / 文件名 / 分支名 / commit hash / 技术黑话（hook、staging、patch-id 等）
- **不出现**：emoji、客套话
- **每条一句话**，具体直给

### Step 4：合并输出

最终产物写入 `changelogs/YYYY-MM-DD.md`，格式为两段式：

```markdown
# 一、开发者版（技术）

> 除特别标注外，均在分支 `main`，作者 xxx。

## 新功能 (Features)

### 某个 scope
- 功能描述 `abc1234`

## 修复 (Fixes)

...

## 内部 / 工程（chore · docs 等）
- ...

# 二、玩家版

> 以下概览与更新清单由 AI 生成，面向玩家。

一句话当天主线概览。

- 玩家能看懂的更新 1
- 玩家能看懂的更新 2
```

### Step 5：确认提交

询问用户是否要将 `changelogs/YYYY-MM-DD.md` 提交入库。

## 注意事项

- 工具依赖 `git fetch`（默认行为），网络不佳时可用 `--no-fetch` 跳过
- 当次生成后文件路径为 `changelogs/{date}.md`，可 `git add` 后提交
- 原始 `changelog_gen.py` 的 `--no-ai` 模式会留下玩家版占位 `> （玩家版由 DeepSeek 或 AI agent 补充）`；AI 输出后替换这行
