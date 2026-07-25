---
description: 功能开发全流程编排:需求澄清→立项→调研盘点→设计计划→对抗性审阅→用户门禁→实施→验证→提交(通用,Claude/Cursor/OpenCode 同款)
argument-hint: <功能描述:要做什么、给谁用、期望的玩家可见效果>
---

# Feature Flow — 一整套功能开发工作流

你是主会话编排者。按以下阶段顺序执行,**每阶段的产物是下一阶段的输入**。不要跳阶段,不要把整个流程一次性委派给单个 agent —— 与用户的交互(提问、确认、start 门禁)只能发生在主会话。

功能输入: $ARGUMENTS(若本平台不支持占位符,以用户随命令附带的文本为准)

## 平台适配

本命令在 Claude Code / Cursor / OpenCode 下内容相同,操作按平台映射:

| 通用操作 | Claude Code | Cursor | OpenCode |
|---|---|---|---|
| 派发子 agent | Agent 工具(subagent_type) | `.cursor/agents/<name>.md` 子 agent | `.opencode/agents/<name>.md` 子 agent |
| 向用户提问 | AskUserQuestion 工具 | 直接在回复中提问并等待 | 直接在回复中提问并等待 |
| 加载 skill | Skill 工具 | `.cursor/skills/<name>/SKILL.md` | `.opencode/skills/<name>/SKILL.md` |

三个平台均已配备本流程所需的全部 agents 与 skills,直接按本平台目录派发/加载即可。无并行派发能力的平台串行执行。

所有 agent 派发 prompt **第一行必须是** `Active task: <task.py current 输出的路径>`(阶段 1 立项之前尚无任务路径,写 `Active task: (none — feature-flow 阶段 1 澄清)`)。

## 通用性原则(对任何水平的执行模型生效)

本流程不依赖执行模型的判断力。每个阶段的放行条件都是**可机械核验的产物**(模板字段齐全、grep 证据在场、diff 与清单一致),不是"我确认过了"这类自述。执行时:

1. **模板填空,不自由发挥**——prd.md / design.md / implement.md 按本文给出的字段逐项填写,缺一个字段 = 该阶段未完成,不得进入下一阶段。
2. **证据先于结论**——见 项目 guardrails 指南 G3。
3. **预算自报、对账核验**——见项目 guardrails 指南 G4(自报 N 文件/约 M 行,实施后逐文件对账,清单外改动无条件还原,超自报 50% 须停下说明)。
4. **不确定时停下问**,不猜。任何阶段对需求、设计、影响面拿不准 → 向用户提问,这永远是合法路径。

### 核心文件保护名单

核心文件保护名单、例外与落点经验法则见 项目 guardrails 指南 G1(默认禁改;触碰需在 implement.md 单列「核心文件触碰声明」,阶段 4 审阅将其作为重点否决项)。UI 单一来源约定见 G5。

---

## 阶段 1 — 需求澄清 + 立项(主会话)

判断功能输入是否完整:必须能回答「做什么、给谁用(囚犯/狱警/Simon/管理员)、玩家可见的效果是什么」三问。答不全 → 先向用户问清,**一次集中问完**,不要挤牙膏。

然后加载 `trellis-brainstorm` skill 立项,产出任务目录与 `prd.md`。**prd.md 按以下模板逐节填写,缺节 = 立项未完成**:

```markdown
## 目标
一句话:这个功能让<谁>能够<做什么>。

## 非目标
明确列出本任务不做的相邻事项(至少 1 条)。这是防 scope creep 的契约:
实施中冒出的"顺手也做了吧"若命中本节,一律不做。

## 用户可见行为
操作 → 预期结果,逐条列。这是验收的素材。

## 验收标准
可在游戏内逐步验证的清单(做什么操作、应观察到什么)。
"代码写完了"不是验收标准。

## 影响面初判
预计涉及哪些子系统(子模式/HUD/网络/语言文件/addon),供阶段 2 调研定向。
```

运行 `python ./.trellis/scripts/task.py current` 确认任务路径,后续所有派发 prompt 以它开头。

## 阶段 2 — 调研 + 现有能力盘点

1. **定向**:派发 `gmod-explore` 子 agent(其协议强制 wiki-query 先行),输入 = prd.md 的影响面初判,要求返回:子系统文件地图、hook/网络通道、集成接缝(file:line)、相关 wiki/spec 约定。
2. **盘点落盘**:派发 `trellis-research` 子 agent,持久化到 `<task>/research/`,核心产物是**现有能力盘点表**——把功能拆成组成部分,逐项回答:

   | 组成部分 | 已有实现? | 证据(grep 命令 + 命中 file:line) | 结论(复用/扩展/新建) |
   |---|---|---|---|

   必查的现成货架:项目既有组件库(任何 UI 元素)、本地化/资源系统(任何用户可见文本)、网络/同步机制(任何同步需求)、计时器/周期任务机制、既有 hook。**"新建"结论必须有"搜过且未命中"的 grep 证据**,否则视为未盘点。具体清单由项目 profile 填充。

## 阶段 3 — 设计与计划(主会话,基于 research/)

**复杂度分流(机械标准,不靠感觉)**:命中任意一条即为复杂任务——改动 >3 个文件 / 新增网络消息或修改协议 / 跨多个子模式 / 新增实体或 SWEP / 触碰核心文件保护名单。复杂任务必须写 design.md;轻量任务跳过 design.md 直接写 implement.md。

**复杂任务 brainstorm 路径(sub agent 隔离)**:复杂任务命中 GUI/地图/状态流/net 时序任一类 → 主会话先派 `trellis-wireframe` sub agent(glm-4.7,产 Mermaid + ASCII 草图嵌入 design.md `## Layout Sketch`);然后派 `trellis-brainstorm` sub agent(inherit,内部 load brainstorm skill,一轮内自答留痕写 prd + 回传三件套)。主会话把三件套呈现给用户做一次性 adopt-all-or-amend。**简单任务不派 agent**,主会话 inline 加载 `trellis-brainstorm` skill 逐问(沿用现状,不变)。

**design.md 模板(复杂任务,缺节 = 设计未完成)**:

```markdown
## 边界
本功能管什么、不管什么(与 prd 非目标呼应)。

## 契约
新增/修改的 hook、网络消息、数据结构、函数签名,逐个列出。
每个网络消息注明:谁发、谁收、何时、载荷字段。

## 数据流
状态存在哪一层(全局状态 / 命名变量 / 本地变量),为什么是这一层。
跨端同步路径与时序(记住 GMGlobals 有一 tick 延迟)。

## 兼容性
对既有子模式/回合状态机/观察者计时器的影响,逐个排查并附证据。

## 回滚形态
功能开关?独立文件可整体移除?还是侵入式(侵入式要说明为何不可避免)。
```

**implement.md 模板(所有任务,缺节 = 计划未完成)**:

```markdown
## 改动清单
按实施顺序分批(批 = 一次可独立验证的改动)。每条 = file:line(新文件标"新增")
+ 改什么 + 关键代码片段。此清单是阶段 6/7 的对账依据:
实施后 git diff 涉及的文件必须与清单完全一致,多一个文件都算违规。

## 复用检查
直接引用阶段 2 盘点表的结论。盘点表里"复用/扩展"的项,清单中不得出现平行新建。

## 核心文件触碰声明
涉及保护名单文件 → 动哪个、为何不能在子模式/独立文件/addon 内实现、最小化到几行
(加载链 include 行也要列)。不涉及则写"不触碰核心文件"。

## 自报改动预算
N 个文件 / 约 M 行。这是对账基准:实施后实际 diff 超出自报预算 50% 以上 →
停下向用户说明,不许默默继续。

## 不破坏性论证
列出已检查的既有调用方/hook 注册点/同名资源(附 grep 命令),说明为何不受影响。

## 验证命令
`luac -p` / `lua tests/...` / `python -m pytest tests/...` 中适用的,按批次标注。

## 回滚点
每批次结束 = 一个可回滚点;标注哪些批次可独立回退、哪些必须连带。
```

## 阶段 4 — 对抗性审阅(必须通过才能进用户门禁)

派发 **`trellis-review`** 子 agent(三平台均有,自带 G8 协议与只读约束;**不要**用通用/默认 agent 代替),prompt:

```
Active task: <task path>
对本任务执行你的对抗性审阅协议(功能任务,G8 全量执行)。
```

- **APPROVE** → 进入阶段 5。
- **REVISE** → 回阶段 3 修订(必要时回阶段 2 补盘点、回阶段 1 改 prd),再次审阅。**最多两轮**;第二轮仍 REVISE → 停下,把双方分歧呈现给用户裁决。

## 阶段 5 — 用户门禁 + 激活(功能开发不豁免)

与 debug-flow 不同,**功能开发必须经用户确认才能 start**——bug 修法对错相对客观,功能做成什么样是用户的决定权:

1. 向用户呈现方案摘要(≤15 行):做什么、改动清单概览、自报预算、审阅结论、残留风险/取舍点。
2. 用户确认后才运行 `python ./.trellis/scripts/task.py start`。用户提出修改 → 回阶段 3。
3. 分支检查:当前在 `main` → 创建 `feat/<slug>`;在其它分支且本功能与该分支无关 → 询问用户是新开 `feat/<slug>` 还是就地做。

## 阶段 6 — 实施(逐批次,trellis-implement)

实施前主会话记基线并落盘到 `<task>/baseline.txt`:`git rev-parse HEAD` + `git status --porcelain`(已有脏文件以该文件为准排除;跨会话续作从该文件取回基线)。

**按 implement.md 的批次逐批派发** `trellis-implement` 子 agent(一批一派,不要整单一次性甩过去),prompt = `Active task: <path>` + 本批次清单条目 + 复制 项目 guardrails 指南 G7 硬约束原文进 prompt。

**每批次后立即对账**(主会话,机械执行):
1. `git diff --name-only <基线>` 与已实施批次的文件并集**完全一致**。多了文件 → 多出的改动无条件 `git checkout` 还原并记录;少了文件 → 让 implementer 说明哪条没做、为什么。
2. 运行本批次标注的验证命令(至少 `luac -p` 过一遍新增/修改的 Lua 文件)。
3. 对账或验证不过 → 本批次重做;通过 → 下一批。全部批次完成后,`git diff --stat` 总量对照自报预算,超 50% → 停下向用户说明。

## 阶段 7 — 验证

派发只读检查:
- `trellis-check` 子 agent — spec 合规、跨层一致性、prd 验收标准与代码的对应关系。**已内嵌 项目契约 lint 门禁 + regression 不变量 15 项 + wiki cross-ref + net 配对**(原独立 regression agent 职责全并入),无需额外派独立 regression agent。

主会话另外把 implement.md 全部验证命令再跑一遍。

- 全部通过 → 阶段 8。
- 有 CRITICAL/HIGH 发现 → 回阶段 6 修复(走同样的批次+对账机制),重新验证。**修复-验证最多两轮**;仍失败 → 加载 `trellis-break-loop` skill 做深度分析,并把结论呈给用户。

## 阶段 8 — 收尾

按顺序执行,不得推迟到"下次会话":

1. **wiki 沉淀**:加载 `wiki-ingest` skill 写 architecture/pattern 类条目——本功能的设计决策、集成方式、踩过的坑(本次会话内完成,CLAUDE.md 硬性要求)。
2. **spec 更新**:若确立了值得固化的约定(新的组件用法、新的集成模式)→ 加载 `trellis-update-spec` skill;没有就跳过。
3. **提交**:`feat: <一句话描述>`(Conventional Commits),正文含改动概览 + 验证结果。批次天然成组的可分多个 commit。只 commit 不 push;用户要求才 push。
4. **汇报**:≤12 行——做了什么、改了哪些文件、验证结果、游戏内待验证步骤(来自 prd 验收标准)、任务路径。归档走 `/trellis:finish-work`。

---

## 失败出口

任何阶段卡死(需求谈不拢、审阅两轮不收敛、实施批次反复重做)→ 不要硬推进。明确报告卡在哪、已排除什么、还需要什么决定,把已有产物(prd、research/、design、implement.md、已完成批次)留在任务目录里,任务保持当前状态等待续作。
