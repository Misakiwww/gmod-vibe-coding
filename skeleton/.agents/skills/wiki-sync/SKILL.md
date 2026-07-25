---
name: wiki-sync
description: Diff-driven scheduler for wiki-ingest. Given a git diff (default HEAD vs main), reverse-looks-up which wiki pages reference the changed files, triages each (must re-ingest / minor manual fix / new coverage gap / trivial), and outputs a todo list. Does NOT update wiki pages itself — its output drives wiki-ingest calls. Use AFTER changing code BEFORE committing, when user says "sync wiki" / "wiki 同步" / "/skill wiki-sync". Lightweight diff-scoped — wiki-lint stays the full periodic check.
---

# Wiki Sync — diff-driven ingest 调度器

**重要定位**：Karpathy 的 LLM Wiki 模型只有三个核心操作（**ingest / query / lint**）。`wiki-sync` **不是第 4 个核心操作**，是为"源码持续变动"的工程场景加的**调度器**。它的产出是"该对哪些源跑 wiki-ingest"的清单，不直接改 wiki 页。

**为什么需要**：Karpathy 的 ingest 已经能整合"改过的源"（原文 "updating entity pages, revising topic summaries"），但 gist 的例子（journal、papers、Slack 线程）都假设用户记得"我刚加了什么"。一个活跃项目一周几十次 git diff，没人能记住该重新 ingest 哪些。`wiki-sync` 就是这个记忆替代品。

## 与三个核心操作的关系

```
                  代码改了
                     ↓
              ┌─ /skill wiki-sync ─┐    ← 仅本 skill 是本骨架加的
              ↓                    ↓
        🔴 必须 re-ingest      🟡 仅行号漂移
        【按清单逐个调          【小幅 Edit 修正
        /skill wiki-ingest】     即可，无需 ingest】
              ↓                    ↓
         wiki 页正式更新       wiki 页正式更新

                  周期性 / commit 节奏外
                          ↓
                  /skill wiki-lint
```

`wiki-sync` 永远把"实际修改 wiki"的活推给 `wiki-ingest`（重情况）或人工 Edit（轻情况）。它自己不写 wiki 内容。

## 触发时机

- ✅ 改完代码、准备 commit 之前
- ✅ 用户说 "sync wiki" / "wiki 同步" / "/skill wiki-sync"
- ✅ trellis 工作流 Phase 3.3（spec update）之后、3.4（commit）之前
- ❌ 不在改代码之中调（用 `wiki-query` 先查 contract）
- ❌ 不替代 `wiki-lint` 的周期体检（lint = 全量 health check；sync = diff-scoped 触发器）
- ❌ 不直接代替 `wiki-ingest`（sync 只给清单，ingest 才是真整合）

## 4 步工作流

### Step 1 — 拿 diff

默认 `HEAD` 工作树 vs `main`，用户可指定 base：

```bash
git diff --name-only main...HEAD 2>/dev/null \
  || git diff --name-only HEAD       # 退化路径（如未 fork 自 main）
```

只关注源码改动：

```bash
git diff --name-only main...HEAD | grep -E '\.(lua|py|md)$'
```

边界：

- 工作树干净 → 直接说 "无 diff，无需 sync"
- 全是 wiki 改动 → 建议改跑 `wiki-lint` 看一致性
- 改动 > 50 文件 → 要求用户缩范围（如 `git diff main...HEAD -- 'addons/[jgd]fh*'`）

### Step 2 — 反查受影响 wiki 页

对每个改动文件 `<f>`，三路 grep 找 wiki 引用：

```bash
# A. frontmatter 粗引用（文件级）
grep -l "^\s*-\s*${f}\s*$" .trellis/wiki/**/*.md 2>/dev/null

# B. ## 来源引用 精引用（file:line 形式）
grep -l "\`${f}:[0-9]" .trellis/wiki/**/*.md 2>/dev/null

# C. 正文 basename 提及（包含 fuzzy 命中）
grep -l "$(basename $f)" .trellis/wiki/**/*.md 2>/dev/null
```

合并去重得 `<f>` → `[page1, page2, ...]` 映射。

如果 `<f>` 在所有 wiki 里 0 命中 → 标记 🆕 NEW-COVERAGE 候选。

### Step 3 — 逐页严重度三档分类

对每个 (`<f>`, `<page>`) 对，对照具体内容判断：

**🔴 必须 re-ingest**

满足任一：

- 改动落在 wiki 页精引用的 file:line 范围**内**，且改的不只是空白 / 注释
- 改的是 wiki 明确提到的函数签名 / 常量值 / 状态名
- 文件被删 / 重命名（wiki 引用 dead source）
- 改动新增 wiki 完全未提的概念（hook / 命令 / 实体）

**🟡 仅行号漂移 + 局部措辞**

满足全部：

- 函数 / 常量 / 行为本身未变
- 仅是 wiki 精引用的行号需要偏移更新
- 偏移量 < 100 行

——这种**不需要走 ingest**，直接对那几个 file:line 段做 Edit 就行。

**🟢 无影响**

- 改的是 wiki 没引用的代码段
- 仅是注释 / 空白 / 局部重构不改语义

不展开列，只算总数即可。

**🆕 NEW-COVERAGE**

- 文件 wiki 0 命中
- 但行数 > 200 或包含新增 hook / 命令 / 实体声明

——建议走 `wiki-ingest` 创建新页或扩展现有相关页。

### Step 4 — 报告 + 操作建议

输出格式：

```markdown
# Wiki Sync — YYYY-MM-DD

## Diff scope
- Base: <base-ref>
- N 源码文件改动（L lua / P py / M md）
- 影响 wiki 页：K 个

## 🔴 必须 re-ingest (W 项)
- (`addons/[jgd]fh_system/...lua`, [[fh-system]])
  - 改动：行 195-242 完全重写（RegisterDeath 参数表变了）
  - 行动：`/skill wiki-ingest addons/[jgd]fh_system/lua/autorun/server/sv_jgd_fh_system.lua`
- ...

## 🟡 仅需 Edit (X 项)
- [[hook-flow]] `## 来源引用` 引 src/hooks/core.py:1336
  - 实际位置：偏移到 1340（diff 增了 4 行 hook）
  - 行动：直接 Edit 把 :1336 改成 :1340

## 🆕 NEW-COVERAGE (Y 项)
- `addons/[jgd]discipline_system/...lua`（879 行，0 wiki 命中）
  - 建议：调 `wiki-ingest` 创建 `subsystems/discipline.md`

## 🟢 无影响 (Z 项 / 不展开)

## ⚠️ 一致性警告（仅当 W > 0）
本次有 W 个 🔴 项。**这些必须在同一批 commit 内全部处理**，否则破坏 schema
"一致性不变量 #5：同一术语在多页里定义必须一致"，下次 wiki-lint 会报 CRITICAL。

如本次不能全部处理：
- 选项 a：缩小本次 commit 范围（不 commit 触发 🔴 的代码改动）
- 选项 b：明确接受 wiki 暂时不一致 → commit message 加 `wiki-stale: <page1, page2>` 标记，让未来 reader / lint 看到"已知偏差"

## Next actions
1. 必须 re-ingest 的 W 项 → 用户逐项确认后调 wiki-ingest（**所有 🔴 必须本批 commit 内全部走完**）
2. 仅 Edit 的 X 项 → 你可以直接修，或我来
3. NEW-COVERAGE → 用户决定是否新页（不是所有 addon 都值得 wiki）
4. commit 时把 wiki 改动与代码改动一起进同一 commit
5. 进度查 / 接力：见 `.trellis/wiki/.sync-todo.md`
```

### Step 4.5 — 写 staging todo 文件（持久化）

把 Step 4 的完整报告也写到磁盘，跨 session 接力用：

```bash
# 写入（覆盖上次 todo）
cat > .trellis/wiki/.sync-todo.md <<'EOF'
<完整 Step 4 报告>
EOF
```

约定：

- `.trellis/wiki/.sync-todo.md` 已在 `.gitignore`，纯本地状态，不进 git
- 每次 sync 跑都**覆盖**上次 todo（不 append —— 旧 diff 已失效）
- 跑 sync 前若该文件已存在，sync 报告头加一行 "**上次 todo 未清空，已覆盖**"
- 处理完一项，**用户手动从 todo 文件划掉**（在行首加 `~~`）；wiki-sync 不自动维护勾选状态
- 全部清空后用户手动删该文件，或下次 sync 覆盖

### Step 5 — Append log.md

```markdown
## [YYYY-MM-DD] sync | N 文件 diff → K 影响页（W critical / X likely-stale / Y new-coverage）
```

仅 sync **检查**写一行 log。**实际 ingest / Edit 是后续动作**，由对应 skill / 工具自己 append 自己的 log 条目。**待办清单**走 `.sync-todo.md`（持久化），log.md 只记 sync 跑了这件事。

## 与其它 skill 的边界

| 工具 | 何时用 | 输出 | 与 sync 关系 |
|---|---|---|---|
| `wiki-sync`（本 skill）| commit 前 | 待办清单 | 调度器 |
| `wiki-ingest` | sync 列了 🔴；或新功能要建页 | wiki 页更新 | sync 的下游 |
| `wiki-query` | 改代码前查 contract | 答案 + 引用 | 跟 sync 互补：query 是事前、sync 是事中 |
| `wiki-lint` | 周期 / 大重构后 | 全量 finding | 跟 sync 互补：lint 是周期性 full scan、sync 是 commit-scoped diff scan |
| `docs-keeper` agent | 大重构后整套 wiki + spec 重整 | agent 主导工作 | sync 输出可喂给 docs-keeper 当 backlog |

## 反模式

- ❌ 自称"第 4 个核心操作"（Karpathy 只有 3 个，sync 是工程扩展）
- ❌ 自己改 wiki 页（输出清单就停，让 ingest 或 Edit 做实际修改）
- ❌ 把 🟡 当 🔴 处理（噪音洪水会让用户不再相信报告）
- ❌ 不区分 🔴 / 🟡 / 🆕 / 🟢 四档（用户没法 triage）
- ❌ 在 sync 报告里只列 page 名不列具体改动段（用户还得再读一遍）
- ❌ 替代 wiki-lint 跑全量（sync 必须 diff-scoped）
- ❌ 看到 diff 任何提及就报警（要看具体声明是否被 diff 影响）
- ❌ 把 🔴 报告只留在 chat 里不落盘 → session 关了 todo 就丢，必须写 `.sync-todo.md`
- ❌ 部分处理 🔴 后照样 commit 不留警告 → 破坏 schema 一致性不变量 #5，必须在 commit message 加 `wiki-stale: <pages>` 标记

## 已知限制

`wiki-sync` 是简化的工程扩展，下列场景需配合其它工具：

1. **不追 cross-ref 链路（一级反查）**
   sync 只 grep 直接引用了改动文件的 wiki 页（frontmatter sources / 来源引用 / 正文 basename）。
   不会跟 `[[page]]` 链接 BFS。若改 `src/logic/core.py` 行为影响 `[[core-system]]`，而 `[[module-registry]]` 又通过 cross-ref 间接依赖 core-system 的语义，sync 只报第一层。
   **绕开方法**：跑完 sync 后用 `wiki-lint` 的 D2/D4 检查抓跨页矛盾。

2. **与 wiki-lint 检查 A2 重叠**
   sync 的 🟡 行号漂移分类 = lint A2 检查的子集（单纯精引用行号有效性）。
   功能重叠不致命，只是 sync 是 diff-scoped、lint 是 full-scan。两者实现独立避免互相依赖。

3. **sync 不强制 atomic**
   sync 输出是建议，不阻塞 commit。用户可选择"部分处理 + 标 wiki-stale"接受暂时不一致。
   如要硬阻塞，需要在 trellis 工作流 Phase 3.4 commit 阶段加 `.trellis/wiki/.sync-todo.md` 非空检查 —— 当前不做。
