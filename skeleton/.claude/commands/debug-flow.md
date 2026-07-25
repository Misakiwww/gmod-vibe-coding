---
description: Debug 全流程编排:诊断→疑问确认→立项→方案编写→对抗性审阅→实施→验证→提交(通用,Claude/Cursor/OpenCode 同款)
argument-hint: <bug 描述:症状、复现方式、报错信息,可粘贴控制台输出>
---

# Debug Flow — 一整套 debug 工作流

你是主会话编排者。按以下阶段顺序执行,**每阶段的产物是下一阶段的输入**。不要跳阶段,不要把整个流程一次性委派给单个 agent —— 与用户的交互(提问、确认)只能发生在主会话。

Bug 输入: $ARGUMENTS(若本平台不支持占位符,以用户随命令附带的文本为准)

## 平台适配

本命令在 Claude Code / Cursor / OpenCode 下内容相同,操作按平台映射:

| 通用操作 | Claude Code | Cursor | OpenCode |
|---|---|---|---|
| 派发子 agent | Agent 工具(subagent_type) | `.cursor/agents/<name>.md` 子 agent | `.opencode/agents/<name>.md` 子 agent |
| 向用户提问 | AskUserQuestion 工具 | 直接在回复中提问并等待 | 直接在回复中提问并等待 |
| 加载 skill | Skill 工具 | `.cursor/skills/<name>/SKILL.md` | `.opencode/skills/<name>/SKILL.md` |

三个平台均已配备本流程所需的全部 agents 与 skills,直接按本平台目录派发/加载即可。无并行派发能力的平台串行执行。

所有 agent 派发 prompt **第一行必须是** `Active task: <task.py current 输出的路径>`(阶段 2 立项之前尚无任务路径,写 `Active task: (none — debug-flow 阶段 1 诊断)`)。

## 通用性原则(对任何水平的执行模型生效)

本流程不依赖执行模型的判断力。每个阶段的放行条件都是**可机械核验的产物**(模板字段齐全、grep 证据在场、diff 与清单一致),不是"我确认过了"这类自述。执行时:

1. **模板填空,不自由发挥**——prd.md / implement.md 按本文给出的字段逐项填写,缺一个字段 = 该阶段未完成,不得进入下一阶段。
2. **证据先于结论**——见 项目 guardrails 指南 G3。
3. **最小改动预算**——见项目 guardrails 指南 G4(bug 修复固定预算 ≤3 文件/≤40 行,超出须停下向用户说明)。
4. **不确定时停下问**,不猜。任何阶段对根因、修法、影响面拿不准 → 回到阶段 2 向用户提问,这永远是合法路径。

### 核心文件保护名单

核心文件保护名单、例外与落点经验法则见 项目 guardrails 指南 G1(默认禁改;触碰需在 implement.md 单列「核心文件触碰声明」,阶段 4 审阅将其作为重点否决项)。

---

## 阶段 1 — 诊断(debug-investigator)

判断 bug 输入是否足以开始诊断:至少要有「观察到的症状」。完全为空或只有一个词 → 先向用户问清:症状是什么、何时发生(哪个子模式/回合阶段)、有无控制台报错。

然后派发 `debug-investigator` 子 agent,prompt 包含:
1. 用户的完整 bug 描述(原文,不要转述压缩)
2. 要求按其内置协议执行(wiki-query 先行 → 定位代码路径 → 走查调用链 → 确认根因)
3. 要求按其标准格式返回 Symptom / Root cause / Fix

**收到结果后自检**:根因陈述必须是「X 发生因为 Y,违反了不变量 Z」的形态。如果 agent 只给出了猜测或"未找到",不要继续 —— 把疑点带入阶段 2 向用户求证。

## 阶段 2 — 疑问确认 + 立项(主会话)

这是唯一允许与用户来回交互的阶段,集中处理所有疑问:

1. **疑问确认**:把诊断中的开放问题(复现条件不明、多个可疑根因、多种可行修法)向用户一次性问清。无疑问则跳过提问。
2. **立项**:加载 `trellis-brainstorm` skill,输入 = bug 描述 + 阶段 1 诊断结论 + 用户确认的答案。产出 fix 任务目录与 `prd.md`(种子即五节模板,按 项目 guardrails 指南 **G8 A1-bug 映射**填写):
   - 目标 = 修复什么(根因 file:line + 违反的不变量)
   - 非目标 = 不顺手重构/不扩大修复面
   - 用户可见行为 = 症状(用户原始描述)及修复后消失的可观察表现
   - 验收标准 = **可在游戏内验证的步骤清单**(修复后做什么操作、应观察到什么)
   - 影响面初判 = 根因文件 + 已查调用方

   台账流程照常——N 个 bug 就拆 N 组分支(每 bug 至少:根因假设/影响面/修法选择/回归风险);下方 lightweight 条款仅豁免 design.md,**不豁免台账与覆盖矩阵**。
3. 运行 `python ./.trellis/scripts/task.py current` 确认任务路径,后续所有派发 prompt 以它开头。

> bug 修复任务默认按 lightweight 走(prd.md + implement.md,无需 design.md)。仅当修复涉及跨子系统改动或网络协议变更时才补 design.md。

> **复杂 bug brainstorm 路径(sub agent 隔离)**:仅当 bug 命中 GUI/地图/状态流/net 时序任一类且需 design.md 时 → 主会话先派 `trellis-wireframe` sub agent(glm-4.7,产草图);然后派 `trellis-brainstorm` sub agent(inherit,内部 load skill,一轮内自答留痕写 prd + 回传三件套)。普通 lightweight bug **不派 agent**,主会话 inline 加载 `trellis-brainstorm` skill 逐问(沿用现状)。

## 阶段 3 — 深入调研 + 方案编写

1. **调研落盘**:派发 `trellis-research` 子 agent,要求围绕根因调研并持久化到 `<task>/research/`:
   - 受影响代码的完整调用链(谁调它、它调谁,file:line)
   - wiki / spec 中相关的既有约定(对照项目 guardrails 指南 G2 跨文件陷阱清单)
   - 修复点的所有其它调用方 —— 改动会不会破坏它们
2. **方案编写**(主会话,基于诊断 + research/):写 `<task>/implement.md`,**按以下模板逐节填写,缺节 = 方案未完成**:

   ```markdown
   ## 改动清单
   每条 = file:line + 改什么 + 1-3 行代码片段。此清单是阶段 6/7 的对账依据:
   实施后 git diff 涉及的文件必须与此清单完全一致,多一个文件都算违规。

   ## 复用检查(防止重复造轮子)
   方案若新增任何函数/helper/计时器/网络消息,逐个回答:
   - 搜过什么: <grep 命令原文>
   - 命中了什么: <已有的相似实现 file:line,或"无">
   - 为何不能复用: <理由;能复用就改方案去复用>
   不新增任何东西则写"本方案纯修改,无新增"。

   ## 核心文件触碰声明
   改动清单若涉及保护名单文件:动哪个、为什么不能在子模式/功能文件内修、
   如何最小化(几行)。不涉及则写"不触碰核心文件"。

   ## 自报改动预算
   N 个文件 / 约 M 行。超出 3 文件/40 行 → 标注"超预算,需用户确认"并停下。

   ## 不破坏性论证
   列出已检查的其它调用方/调用点(附 grep 命令),说明为何不受影响。

   ## 验证命令
   `luac -p` / `lua tests/...` / `python -m pytest tests/...` 中适用的。

   ## 回滚点
   单 commit 可 revert,或标注哪条改动可独立回退。
   ```

## 阶段 4 — 对抗性审阅(必须通过才能实施)

派发 **`trellis-review`** 子 agent(三平台均有,自带 G8 协议与只读约束;**不要**用通用/默认 agent 代替),prompt:

```
Active task: <task path>
对本任务执行你的对抗性审阅协议(bug 修复任务,G8 跳过 B2/C6)。
```

- **APPROVE** → 进入阶段 5。
- **REVISE** → 回阶段 3 修订 implement.md(必要时回阶段 1 重新诊断),再次审阅。**最多两轮**;第二轮仍 REVISE → 停下,把双方分歧呈现给用户裁决。

## 阶段 5 — 激活与分支

1. 审阅通过且无残留风险 → 直接 `python ./.trellis/scripts/task.py start`,不再额外询问用户。**例外**:审阅者标注了"接受的风险"或存在多种修法用户未拍板 → 先向用户确认再 start。
2. 分支检查:当前在 `main` → 创建 `fix/<slug>`;在其它功能分支且改动与该分支无关 → 询问用户是新开 `fix/<slug>` 还是就地修。

## 阶段 6 — 实施(trellis-implement)

实施前主会话记基线并落盘到 `<task>/baseline.txt`:`git rev-parse HEAD` + `git status --porcelain`(已有脏文件以该文件为准排除;跨会话续作从该文件取回基线)。

派发 `trellis-implement` 子 agent,prompt = `Active task: <path>` + 复制 项目 guardrails 指南 G7 硬约束原文进 prompt。

**实施后立即对账**(主会话,机械执行):`git diff --name-only <基线>` 的结果必须与改动清单的文件列表**完全一致**。多了文件 → 多出的改动无条件 `git checkout` 还原(无论看起来多有益),并记录在案;少了文件 → 让 implementer 说明哪条没做、为什么。对账不过,不进阶段 7。

## 阶段 7 — 验证

派发只读检查:
- `trellis-check` 子 agent — spec 合规、跨层一致性。**已内嵌 项目契约 lint 门禁 + regression 不变量 15 项 + wiki cross-ref + net 配对**(原独立 regression agent 职责全并入),无需额外派独立 regression agent。

主会话另外运行 implement.md 里列出的验证命令(`luac -p` / `lua tests/...` / `pytest`)。

- 全部通过 → 阶段 8。
- 有 CRITICAL/HIGH 发现 → 回阶段 6 修复,重新验证。**修复-验证最多两轮**;仍失败 → 加载 `trellis-break-loop` skill 做深度分析,并把结论呈给用户。

## 阶段 8 — 收尾

按顺序执行,不得推迟到"下次会话":

1. **wiki 沉淀**:加载 `wiki-ingest` skill 写 debugging 类条目 —— 症状 / 根因 / 修复方案(本次会话内完成,CLAUDE.md 硬性要求)。
2. **spec 更新**:若过程中发现了值得固化的约定(审阅或 break-loop 揭示的模式)→ 加载 `trellis-update-spec` skill;没有就跳过。
3. **提交**:`fix: <一句话描述>`(Conventional Commits),正文含根因摘要 + 验证结果。只 commit 不 push;用户要求才 push。
4. **汇报**:≤10 行 —— 根因、改了哪些文件、验证结果、游戏内待验证步骤(来自 prd 验收标准)、任务路径。

---

## 失败出口

任何阶段卡死(找不到代码、用户无法补充信息、审阅两轮不收敛)→ 不要硬推进。明确报告卡在哪、已排除什么、还需要什么信息,把已有产物(诊断、research/、implement.md 草稿)留在任务目录里,任务保持当前状态等待续作。
