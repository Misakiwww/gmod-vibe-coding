# 分支命名规范与生命周期策略

> **Purpose**: 为项目仓库建立分支命名规范 + 生命周期管理策略，让仓库分支列表只反映"当前真正活跃 + 仍有价值"的工作，并通过命名前缀让用户/AI 一眼分辨分支用途。
>
> **任务来源**: [`.trellis/tasks/05-16-branch-governance/prd.md`](../../tasks/05-16-branch-governance/prd.md)
> **工具落地**: [`tools/branch-doctor.py`](../../../tools/branch-doctor.py)
> **自动化**: [`.github/workflows/branch-doctor.yml`](../../../.github/workflows/branch-doctor.yml)

---

## 为什么需要这份规范

观察当前 15 个远程分支后总结的问题：

- **零规范**：同样是"功能"，有的叫 `feat/admin-zone-tool`，有的叫 `addon/new-weapons-0`，有的叫 `jgdaddons`（裸名），有的叫 `5.820-00hebing`（版本号+拼音）。
- **用途无法从名字判断**：`misc/00_00 / 00_01 / 00_02` 完全是数字编号，看不出做什么。
- **Claude Code 自动生成的分支前缀混入 main 工作流**：`claude/check-branch-status-co15N` 这类是 AI 会话开新工作树时自动起的，没有语义。
- **8 个 ahead=0 的"僵尸功能分支"**：创建后从未推进。

---

## 开分支前置条件

命名(见下「11 前缀清单」)管"叫什么名",本节管"什么时候该开、从哪切、开之前做什么"。违反前置条件是产生僵尸分支(实证 8 个 ahead=0)的主因。

### 各前缀触发条件

| 前缀 | 触发条件(满足才开) |
|---|---|
| `feat/<name>` | 已有 Trellis 任务(prd.md 至少进入 planning)或明确的功能需求清单 |
| `addon/<name>` | 独立 addon 包开发(addons/[jgd]*/),已有任务或明确 addon 范围 |
| `fix/<name>` | 有 bug 任务或确定的热修需求(非"顺手修修") |
| `map/<name>` | 地图/Source 资源改动 |
| `chore/<name>` | CI/依赖/文档批量小修(无功能改动) |
| `backup/<name>` | 冻结快照(只读,不开发) |
| `release/<version>` | 版本发布快照 |
| `autopull/<timestamp>` | 服务器 auto-pull 机器人(自动) |

### 基线要求(所有前缀通用)

1. **从最新 main 切**:开分支前 `git checkout main && git pull`,不从其它 feature 分支切(否则继承未合并改动)
2. **确认无同名远程**:开分支前 `git branch -r \| grep <name>`,避免与既有分支撞名
3. **不开无目的分支**:没有对应任务或明确需求时不开(避免僵尸——实证 8 个 ahead=0 分支都是无目的创建后从未推进)
4. **Claude Code 会话分支**:`claude/check-branch-status-*` 这类是 AI 会话自动起的临时分支,**不用于正式开发**,完成后即删(见下方「Claude Code 自动分支」节)

---

## 11 前缀清单

### 核心 8 前缀（团队规范必须使用）

| 前缀 | 语义 | 典型生命周期 |
|---|---|---|
| `feat/<name>` | 新功能开发 | 合入 main 即删 |
| `fix/<name>` | bug 修复 | 合入 main 即删 |
| `addon/<name>` | 单独 addon 包开发 | 合入即删 |
| `map/<name>` | 地图/Source 资源相关 | 合入即删 |
| `backup/<name>` | 冻结备份快照，**长期保留** | 永久（按需归档） |
| `autopull/<timestamp>` | 服务器 auto-pull 机器人推送 | 短期（合入或周期清理） |
| `release/<version>` | 版本发布快照 | 长期保留 |
| `chore/<name>` | 杂务（CI / 依赖 / 文档批量小修） | 合入即删 |

### 半自动 / AI 工具前缀（3）

| 前缀 | 语义 | 处理策略 |
|---|---|---|
| `chore/trellis-update-*` | Trellis CLI / 模板自动更新 | 合并即删，归在 `chore/` 大类下 |
| `claude/<adjective-name-hash>` | Claude Code worktree 自动起名 | **仅本地，不应推远程**（如需推→重命名为业务前缀） |
| `prep/<theme>` | 跨多个功能的集成准备分支 | 项目完成后归档或删除 |

### 命名规则补充

- `<name>` 段：小写英文 + 连字符，禁止拼音/中文/版本号混排。例：`feat/admin-zone-tool` ✓ / `5.820-00hebing` ✗
- `<timestamp>` 段（仅 `autopull/`）：`YYYYMMDD-HHMM` 或 `YYYY-MM-DD-HHMM` 任一格式
- `<version>` 段（仅 `release/`）：语义化版本号 `X.Y` 或 `X.Y.Z`
- **裸名分支**（无前缀，如 `jgdaddons` / `server-main`）一律视为违规，建议重命名归入对应前缀大类

---

## 生命周期表（B+D 差异化）

| 前缀 | 寿命 / 触发条件 | 工具产物 |
|---|---|---|
| `autopull/<timestamp>` | 7 天未活动 → 进入"待清理"清单 | 报告 |
| `feat/*` `fix/*` `chore/*` `addon/*` `map/*` | 任一：① 已合并入 main（ahead=0）→ 立即标"可删"；② 30 天未活动 + 未合并 → 标"待确认"；③ 90 天未活动 + 未合并 → 标"过期" | 报告 |
| `prep/*` | 项目完成后由作者显式 archive；超 60 天无活动 → 标"待确认" | 报告 |
| `backup/*` `release/*` | **永久保留**，不进任何待清理清单 | 跳过 |
| `claude/*` | 仅本地，不应推远程；远程出现 → 标"违规"（建议重命名或删除） | 报告 |

---

## 安全规则（硬性约束）

> **工具绝不自动执行 push / delete / rename。**
> 所有清理动作必须由人工复制命令后手动执行。

### 三条铁律

1. **报告即建议，绝不动手**：`branch-doctor` 只读 git 元数据 + `gh pr list`，输出 markdown 报告。任何 `git push --delete` / `git push --force` / `git branch -m` 都由阅读报告的人手工执行。
2. **有 open PR 的分支不进"可删"清单**：通过 `gh pr list --head <branch> --state open --json number` 检测；只要存在 open PR，即使 ahead=0 也不标"可删"。
3. **重命名/删除必须附协作者影响标签**：见下表。

### 协作者影响速查表

| 标签 | 含义 | 出现场景 |
|---|---|---|
| `[安全]` | 无未合并改动 / 无近期活动 | ahead=0 且最近 30+ 天无新提交 |
| `[需通知]` | 有近期活动或单作者持有 | 30 天内有 commit，建议在 Issue/群里 @ 作者后再操作 |
| `[需协调]` | 多人在改 / 多个 worktree 引用 | 出现在多个 worktree HEAD 中，必须先开会协调 |
| `[已合并·零风险]` | 合入 main，删之无害 | ahead=0 且无 open PR |
| `[超期·建议联系作者]` | 90+ 天未推进 | 长期僵尸分支 |
| `[违规·建议立删]` | 远程出现 `claude/*` 等不该上远程的前缀 | 命名违规 |
| `[需人工抉择]` | 与 base 无共同祖先（独立历史线） | `git merge-base` 返空，永不自然合并 |

### 删除/重命名命令格式

可一键复制，每条都附带原因注释：

```bash
# ===== 🟢 可立即删除（已合并入 main） =====
# [已合并·零风险] feat/admin-zone-tool — ahead=0, 无 open PR
git push origin --delete feat/admin-zone-tool

# ===== 🟡 建议重命名（需通知协作者） =====
# [安全] jgdaddons — ahead 3, 3 周无活动；建议归入 release/ 大类
git push origin :jgdaddons && git push origin <commit-sha>:refs/heads/release/jgdaddons
# 协作者操作：git fetch + git branch -m jgdaddons release/jgdaddons + git push -u origin release/jgdaddons
```

---

## 判定逻辑伪代码

```text
# merge_kind 五态（git merge-base + git cherry -v <base> <branch> 的 +/- 计数）：
#   strict            : ahead == 0                              （FF / merge-commit）
#   squash_residual   : ahead > 0 且 + == 0 且 - > 0            （全部 commit patch-equiv 进 base：squash/rebase/cherry 残留）
#   partial           : ahead > 0 且 + > 0 且 - > 0             （部分 commit 已合并、部分未合并）
#   unmerged          : ahead > 0 且 - == 0 且 有共同祖先       （真正分叉，等 merge）
#   unrelated_history : 无共同祖先（git merge-base 返空）       （平行历史线，永不自然合并；cherry-pick 后删除）

for branch in remote_branches:
  if prefix in {backup, release}: skip
  if prefix == claude/*: report "violation: claude/* should not be on remote"
  if merge_kind == unrelated_history: report "unrelated: cherry-pick valuable commits then delete"
  if prefix == autopull/* and age > 7d: report "candidate: short-lived bot branch"
  if prefix in {feat, fix, chore, addon, map}:
    if has_open_pr: report "open PR — keep"
    elif merge_kind == squash_residual: report "deletable: patch-equiv residual (squash/rebase/cherry)"
    elif merge_kind == partial: report "stale: partial cherry residual — rebase or replan"
    elif ahead_of_main == 0: report "deletable: merged via FF / merge-commit"
    elif age > 90d: report "expired: long-stale unmerged"
    elif age > 30d: report "stale: waiting author confirm"
  if prefix == prep/*:
    if age > 60d: report "stale: waiting author confirm"
  if no_prefix (bare name):
    report "violation: bare branch name, suggest rename"
```

> **优先级**: `claude/*` 命名违规 > `unrelated_history` 历史断裂 > 其他前缀规则。
> 即使是 `feat/foo` 但与 main 无共同祖先，也会被判为 `unrelated`（不再走 30d/90d 衰老路径）。

---

## 工具产物形态

- 入口：`python tools/branch-doctor.py [--output <file.md>] [--no-render] [--skip-pr]`
- 默认输出：四件套同基名 `tools/reports/branch-doctor-YYYY-MM-DD.{md,mmd,svg,png}`
  - `.md` —— 7 段 markdown 报告（永远生成）
  - `.mmd` —— mermaid flowchart 源码（永远生成，无外部依赖）
  - `.svg` / `.png` —— 经 `npx -y @mermaid-js/mermaid-cli` 渲染（缺 `npx` 自动跳过并 stderr 提示，仍 exit 0）
  - `--no-render` —— 跳过 mmdc，只产 `.md` + `.mmd`（CI 友好）
- 自动化：GitHub Actions cron 每日 00:00 UTC 跑一次，commit 报告到 `chore/branch-doctor-report` 分支并开/更新 issue
- 报告结构（8 段 markdown）：概览段 / 明细表 / 🟢 可立即删除 / 🟡 待人工确认 / 🚧 历史断裂 / 🔴 过期警告 / ❌ 命名违规 / 附录（判定逻辑 + 协作者影响速查表）
- 明细表列：`分支 / 前缀 / age / last commit / ahead / +/- / merged / open PR / 处置 / 原因`。其中：
  - `+/-` 列：`git cherry -v <base> <branch>` 的 `+`（未 patch-equiv 进 base）/ `-`（已 patch-equiv，squash/rebase/cherry 残留）计数；`strict` 状态显示 `—`；`unrelated_history` 时 cherry 不跑，列显示 `+0/-0`
  - `merged` 列升级为五态字形：`✓` strict / `≈` squash_residual / `~` partial / `⚠` unrelated_history / 空 unmerged
  - mermaid 图中 squash 残留节点标 `♻️` 角标；partial 分支并入 🟠「待人工确认」组
- 流程图结构（mermaid，4 大分组 + 条件扩展）：🟢 可删 / ❌ 违规 / 🟡 重命名（按目标前缀二级分组 + 模板节点）/ ✅ 保留；条件渲染 🟠 stale / 🔴 expired / 🚧 unrelated；底部虚线挂安全声明节点

---

## 不在本规范范围内

- 改 `main` 默认分支名 / 启用 git-flow 双主干等结构性变更
- 强制重命名所有历史分支（PR 链接会断）
- GitHub branch protection rules / rulesets（私有仓库无法使用）
- 本地 worktree 治理（不纳入 branch-doctor 报告）
