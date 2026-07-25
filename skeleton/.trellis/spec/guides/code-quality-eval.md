# Code Quality Evaluation — 代码质量评判标准机制

> 读者:实施方自查、trellis-check agent、G8 审阅者、方案设计阶段。
> 本页是语言无关的代码质量**基础判据**;项目专用护栏见项目 guardrails 指南,性能审计见 [code-quality-audit](./code-quality-audit.md)。
>
> **用途**:当一个机制/方案/重构需要从"代码规范性"根本层面做判断时,用本页六条标准逐条审视。不是可选 checklist,是必须逐条通过的基准。
>
> **标准版本**:2026-07-16 更新。标准四从 Cyclomatic Complexity(1976)升级为 Cognitive Complexity(2018,SonarQube 当前默认)。新增经验证据段(Google 2022 因果研究)和未采纳标准说明。

## 使用方式

对任何方案/代码改动,逐条评判下方六条标准。每条给出判定:

- **通过** — 方案满足该标准
- **不通过** — 方案违反该标准,需要修正或放弃
- **不适用** — 该标准对此方案无意义(必须写明为什么)

**结论规则**:六条中任何一条"不通过" = 方案需要修正。多条"不通过" = 方案方向性错误,应考虑放弃或转向。

---

## 标准一:DRY(Don't Repeat Yourself)

**定义**:每一个知识点在系统中有且仅有一个唯一表示。重复代码、重复逻辑、重复配置都是违反。

**来源与双重验证**:
1. **原始来源**:Hunt & Thomas, *The Pragmatic Programmer* (Addison-Wesley, 2000/2019), Chapter 2。原话:"Every piece of knowledge must have a single, unambiguous, authoritative representation within a system."
2. **第二来源(交叉验证)**:Robert C. Martin, *Clean Code* (Prentice Hall, 2008), 引用 DRY 为基础原则。ISBN 978-0-13-235088-4。
3. **行业采用验证**:SonarSource/SonarQube 将 duplication 列为核心质量门禁指标(https://www.sonarsource.com/resources/library/cyclomatic-complexity/);Codacy、CodeClimate 等主流静态分析工具默认检测重复。

**度量**:
- 重复块计数:复制粘贴的代码块(>5 行相似度>80%)数量。
- 阈值参考:行业非正式共识 < 3-5% 可接受,> 10% 需处理(无 ISO 正式阈值;SonarQube 默认在新代码上为 3%)。

**判定问题**:
- 这个改动是否消灭了既有的重复,还是制造了新的重复?
- 同一个知识点(一个规则、一个公式、一个配置)是否只存在于一处?

---

## 标准二:SRP(Single Responsibility Principle)

**定义**:一个模块/函数/文件只有一个变更原因。如果一个模块因为多个不相关的理由需要修改,它就违反了 SRP。

**来源与双重验证**:
1. **原始来源**:Robert C. Martin, *Clean Code* (2008), Chapter 3 "Functions" + Chapter 10 "Classes"。SRP 是 SOLID 中的 S。
2. **第二来源(交叉验证)**:Martin, *Agile Software Development, Principles, Patterns, and Practices* (Pearson, 2002)。ISBN 978-0-13-597444-5。SOLID 原则首次系统化发表。
3. **行业采用验证**:ISO/IEC 5055:2021 将 "Maintainability" 列为四个可自动度量的质量因子之一,其度量基础包括模块职责单一性(https://www.iso.org/standard/80623.html)。

**度量**:
- 职责计数:列出这个模块/文件"因为什么原因会被修改"。>1 个不相关原因 = 违反。
- 判据:"这个函数做什么?"如果回答里有"和",可能违反 SRP。

**判定问题**:
- 这个文件的职责是否单一到可以用一句话描述?
- 如果需求 A 变了,是否需要修改这个文件?需求 B 呢?如果 A 和 B 都要改它,它有多个变更原因。

---

## 标准三:Coupling & Cohesion(耦合与内聚)

**定义**:
- **耦合**(Coupling):模块之间的依赖程度。低耦合 = 改一个模块不需要改另一个。
- **内聚**(Cohesion):模块内部元素的关联程度。高内聚 = 模块内所有东西都服务于同一个目标。

**来源与双重验证**:
1. **原始来源**:Yourdon & Constantine, *Structured Design* (Prentice Hall, 1979)。耦合与内聚概念的原始定义。ISBN 978-0-13-854471-3。
2. **第二来源(交叉验证)**:ISO/IEC 25010:2023 SQuaRE 质量模型将 "Maintainability" 定义为包含 "Modularity"(模块化程度)和 "Reusability"(可复用性)子特征,其核心度量就是耦合/内聚(https://www.iso.org/standard/35733.html)。
3. **行业采用验证**:Microsoft Visual Studio 内置 "Class Coupling" 指标度量(https://learn.microsoft.com/en-us/visualstudio/code-quality/code-metrics-class-coupling);CodeMR、SonarQube 均提供耦合度量。

**度量**:
- Efferent 耦合数:一个模块依赖(引用/import/include)了多少其他模块。数字越大耦合越高。
- 内聚判断:模块内的函数/变量是否都服务于同一职责。如果有些函数与其他函数无关联,内聚低。

**判定问题**:
- 这个改动是增加了模块间的依赖,还是减少了?
- 依赖方向是否指向稳定性?(不稳定模块不应被很多模块依赖)

---

## 标准四:Cognitive Complexity(认知复杂度)— 当前主指标

**定义**:一个函数对人类理解造成的负担。不同于圈复杂度测"有多少执行路径"(可测性),认知复杂度测"有多难读懂"(可理解性)。核心创新是**惩罚嵌套**——一个 `if` 在顶层 +1,但同样的 `if` 嵌套在第 3 层 +4,因为嵌套越深人脑越难追踪。

**为什么从 Cyclomatic Complexity 升级**:CC(1976)对平铺的 if 链和深度嵌套的 if 给同样的分,但后者对人远更难理解。Cognitive Complexity(2016/2018)修正了这个缺陷。SonarQube 已从 CC 切换到 Cognitive Complexity 作为默认复杂度指标。

**来源与双重验证**:
1. **原始来源**:Campbell, G. A. "Cognitive Complexity: An Overview and Evaluation." *Proceedings of the 2018 International Conference on Technical Debt (TechDebt)*, ACM, 2018。引用 209+ 次。(https://dl.acm.org/doi/abs/10.1145/3194164.3194186)
2. **第二来源(交叉验证)**:SonarSource 白皮书 "Cognitive Complexity: a new way of measuring understandability" (2016, https://www.sonarsource.com/docs/CognitiveComplexity.pdf)。SonarSource 产品(SonarQube/SonarCloud/SonarLint)内置此指标。
3. **行业采用验证**:SonarQube 默认复杂度指标(2024+);JetBrains、CodeClimate 等主流工具跟进支持。

**度量规则(简化)**:
- 基础结构(if/for/while/switch/catch)在顶层 +1
- 嵌套层每多一层额外 +1(嵌套惩罚)
- 布尔运算符序列(&& / ||)第一个 +1,后续连续的 +1
- 递归调用 +1(额外认知负担)

**阈值(SonarQube 默认,与 NIST CC 上限一致)**:

| Cognitive Complexity | 风险等级 | 处置 |
|---|---|---|
| 0-10 | 低风险 | 可接受 |
| 11-15 | 中风险 | SonarQube 默认告警阈值,应考虑简化 |
| 16-20 | 高风险 | 应重构 |
| >20 | 极高风险 | 必须拆分 |

**判定问题**:
- 改动后的函数 Cognitive Complexity 是否 ≤15?(嵌套 if/for 是主要加分项)
- 是否有可以用 early return / guard clause 扁平化的深度嵌套?
- 注意:Cognitive Complexity 是参考指标不是否决指标(见下方优先级)。一个 DRY 且低耦合的函数即使 Cognitive Complexity 略高也比为了降分而拆出的单调用点函数好。

**参考:Cyclomatic Complexity(旧指标,McCabe 1976)**

仍被 Microsoft Visual Studio 和 JetBrains ReSharper 内置使用,适合度量"需要多少测试用例覆盖所有路径"(可测性)。公式 `CC = E - N + 2P`。阈值:10(低)/15(中,NIST 确认)/20(高)。当需要评估**测试覆盖难度**而非**可读性**时使用 CC;其他场景优先用 Cognitive Complexity。

---

## 标准五:KISS(Keep It Simple, Stupid)

**定义**:用最简单可行的方案解决问题。引入的每一个间接层(抽象、接口、转换层、配置系统)都必须证明它带来的杠杆大于它引入的复杂度。

**来源与双重验证**:
1. **原始来源**:美国海军 1960 年代工程原则(Johnson, Kelly)。在软件领域由 Hunt & Thomas 在 *The Pragmatic Programmer* 中引用强化。
2. **第二来源(交叉验证)**:Martin, *Clean Code* (2008) Chapter 2 全篇强调函数应短小、单一意图、最小化嵌套。
3. **行业采用验证**:Linux 内核编码规范(Torvalds)、Google C++ Style Guide 均以简单性为核心原则。

**度量(定性为主)**:
- 间接层数:从输入到输出经过了多少层抽象/转换/映射?
- 杠杆比:间接层带来的收益(消灭重复/提升可测性/提升复用)是否明显大于它的成本(理解成本/维护成本/调试成本)?

**判定问题**:
- 有没有更简单的方式达到同样效果?
- 引入的这个抽象/框架/层,它的杠杆比 > 1 吗?如果不确定,默认不引入(YAGNI)。

---

## 标准六:YAGNI(You Aren't Gonna Need It)

**定义**:不为推测的未来需求构建。只实现当前确定需要的功能。

**来源与双重验证**:
1. **原始来源**:Beck, K. *Extreme Programming Explained* (Addison-Wesley, 1999/2004)。YAGNI 是 XP 的核心实践之一。ISBN 978-0-321-27865-4。
2. **第二来源(交叉验证)**:Hunt & Thomas, *The Pragmatic Programmer* (2000/2019), Tip 11 "Don't Build Frameworks Ahead of Need"。
3. **行业采用验证**:Agile/Scrum 社区广泛采用;作为反过度设计的核心原则出现在几乎所有主流工程实践指南中。

**度量(定性)**:
- 推测需求比例:这个改动中有多少代码是为了"将来可能需要"而非"现在确定需要"?
- 使用率:引入的抽象/接口/框架,是否在引入时就有 >=2 个调用方?如果只有 1 个,违反 YAGNI(单调用点抽象)。

**判定问题**:
- 这部分代码是现在需要的,还是"为了未来"?
- 如果现在删掉这部分,当前功能会坏吗?如果不会坏,它在服务一个还不存在的需求。

---

## 标准来源汇总(双重验证矩阵)

| 标准 | 原始来源(第一来源) | 第二来源(交叉验证) | 行业工具采用 | 验证状态 |
|---|---|---|---|---|
| DRY | Hunt & Thomas, *Pragmatic Programmer* (2000) | Martin, *Clean Code* (2008) | SonarQube, Codacy, CodeClimate | 双重验证通过 |
| SRP | Martin, *Clean Code* (2008) | Martin, *Agile SW Development* (2002) | ISO/IEC 5055:2021 Maintainability | 双重验证通过 |
| Coupling/Cohesion | Yourdon & Constantine, *Structured Design* (1979) | ISO/IEC 25010:2023 Modularity | MS Visual Studio, CodeMR, SonarQube | 双重验证通过 |
| Cognitive Complexity | Campbell, *TechDebt 2018* ACM (引用 209+) | SonarSource 白皮书 (2016) | SonarQube 默认指标, JetBrains | 双重验证通过 |
| Cyclomatic Complexity(参考) | McCabe, *IEEE TSE* (1976) | Watson & McCabe, *NIST SP 500-235* (1996) | MS VS, JetBrains ReSharper | 双重验证通过 |
| KISS | US Navy (1960s) → Hunt & Thomas (2000) | Martin, *Clean Code* (2008) | Linux kernel, Google style guide | 双重验证通过 |
| YAGNI | Beck, *Extreme Programming* (1999) | Hunt & Thomas, *Pragmatic Programmer* (2000) | Agile/Scrum 社区共识 | 双重验证通过 |

## 标准之间的优先级

当标准冲突时(例如 KISS 要求简单但 SRP 要求拆分),优先级从高到低:

1. **DRY** — 最高优先级。重复是大多数代码质量问题的根源。如果一个方案消灭了重复但增加了间接层(KISS 轻微违反),DRY 胜出。
2. **Coupling/Cohesion** — 第二优先级。依赖方向正确比简单更重要。
3. **YAGNI** — 第三优先级。宁可现在简单,将来重构。
4. **KISS** — 第四优先级。简单是目标但不是唯一目标。
5. **SRP** — 第五优先级。职责拆分有价值但过度拆分是反模式(单调用点抽象)。
6. **Cognitive Complexity** — 最低优先级(最可度量但也最机械)。参考指标,不是否决指标。

> **注意**:这个优先级意味着——如果一个方案同时满足 DRY(消灭重复)和 Coupling(依赖方向正确),即使它引入了一层间接(KISS 轻微违反)和增加了文件数(SRP 表面违反),它仍然是好方案。因为 DRY 和 Coupling 是根本性的,KISS/SRP 是衍生性的。

## 经验证据:代码质量 → 生产力(为什么这些标准值得遵守)

以上六条标准不是纯教条——有实证研究支撑其商业价值:

**Google 2022 研究**:"What Improves Developer Productivity at Google? Code Quality" (Cheng et al., *ESEC/FSE 2022*, ACM)

核心发现:**代码质量提升 → 随后生产力提升**(而非反过来)。这是目前最强的因果方向证据,说明投资代码质量不是"洁癖",是生产力的前置驱动因素。

**双重验证**:
1. **原始论文**:Cheng et al., *Proceedings of the 30th ACM Joint European Software Engineering Conference and Symposium on the Foundations of Software Engineering (ESEC/FSE 2022)*。(https://dl.acm.org/doi/10.1145/3540250.3558940)
2. **跟进发表**:IEEE Software 2024, "Developer Productivity for Humans, Part 7: Software Quality", Vol. 41 Issue 1。(https://www.computer.org/csdl/magazine/so/2024/01/10372494/1T8Pnf7q0oM)

> 这意味着:当不确定"要不要花时间提升代码质量"时,默认答案是"要"——实证表明它会在后续带来生产力回报。

## 未采纳的标准(及原因)

以下标准在调研中被评估但不纳入本评判机制:

| 标准 | 来源 | 不采纳原因 |
|---|---|---|
| DORA 四指标 | Forsgren, Humble & Kim, *Accelerate* (2018); dora.dev | 度量**团队交付性能**(部署频率/变更前置时间/变更失败率/恢复时间),不是代码质量本身。对单人 GMod 项目不适用——没有"部署频率"可度量。 |
| SPACE 框架 | Forsgren et al., *ACM Queue* (2021) | 度量**开发者体验/生产力**(满意度/活动/沟通/效率),是组织级框架,不是代码评判标准。 |
| ISO/IEC 5055:2021 | ISO/CISQ (2021) | 仍是当前有效标准,但**SonarQube 未原生支持**(SonarSource 明确表示短期无计划),实际工具仅 CAST/Perforce 等商业工具。对 Lua/GMod 开源生态无工具支撑,过于企业化。保留为理论参考。 |

> **补充说明**:DORA 和 SPACE 是优秀的框架,但它们解决的是"团队交付得多快多稳"(交付性能)和"开发者体验好不好"(生产力),而非"代码本身写得好不好"(代码质量)。代码质量是这些框架的**输入**之一,不是它们度量的对象。

## 引用索引

- 项目 guardrails 指南 — G8 审阅条目(C3 复用/C6 过度设计/C7 高频路径)的项目定义处
- [code-quality-audit.md](./code-quality-audit.md) — GMod 专用性能审计(节流/反模式)
- [code-reuse-thinking-guide.md](./code-reuse-thinking-guide.md) — 复用思考引导
- [cross-layer-thinking-guide.md](./cross-layer-thinking-guide.md) — 跨层数据流思考
