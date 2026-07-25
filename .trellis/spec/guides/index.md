# Thinking Guides

> **Purpose**: Expand your thinking to catch things you might not have considered.

---

## Why Thinking Guides?

**Most bugs and tech debt come from "didn't think of that"**, not from lack of skill:

- Didn't think about what happens at layer boundaries → cross-layer bugs
- Didn't think about code patterns repeating → duplicated code everywhere
- Didn't think about edge cases → runtime errors
- Didn't think about future maintainers → unreadable code

These guides help you **ask the right questions before coding**.

---

## Available Guides

| Guide | Purpose | When to Use |
|-------|---------|-------------|
| **项目 guardrails 指南** | 项目开发护栏唯一定义处(核心文件保护、跨文件陷阱、证据制、diff 对账、审阅核查单、删除审计、调试执行流证据、反膨胀元规则) | **每个任务**——种子 jsonl 默认注入;agent/skill/workflow 按节号引用。本骨架为占位,由项目 profile 或本地 guardrails 指南填充 |
| [Weak-Model Dispatch](./weak-model-dispatch.md) | 弱模型派工协议:任务分级、上下文包填表、负面清单、对抗性合议、三层验证 | 执行模型判断力有限时的所有派工 |
| [Code Quality Audit](./code-quality-audit.md) | 代码合理性审计判据唯一定义处:高频路径节流选择表 + 反屎山反模式清单 + 适用边界 | G8 审阅(C3/C7)、trellis-check 代码合理性维度、实施自查 |
| [Code Quality Eval](./code-quality-eval.md) | 语言无关代码质量评判标准(六条:DRY/SRP/Coupling/Cognitive Complexity/KISS/YAGNI),双重验证 | 方案设计/重构决策/trellis-check |
| [Debug Mode Standard](./debug-mode-standard.md) | **强开发规范**:所有新代码须内置 debug 模式,开发时开启,上线关闭不删除 | **每个任务**——实施时加 debug;trellis-check 检查 |
| [Commit Conventions](./commit-conventions.md) | Commit message 格式规范:type/scope/subject 约定、type 清单、正反例 | 写 commit 时对照;workflow Phase 3.4 引用 |
| [Pull Request Conventions](./pull-request-conventions.md) | PR 规范:标题格式、描述结构、squash merge 策略、review 自查、生命周期 | 开 PR / review 时对照 |
| [Branch Naming](./branch-naming.md) | 分支命名(11 前缀)+ 生命周期 + **开分支前置条件** + branch-doctor 工具 + CI | 开分支前读「前置条件」节;命名查「11 前缀清单」 |
| [Harness Governance](./harness-governance.md) | Harness 全栈治理工具链契约:CLI 签名(exit code 0/1/2)、Finding 数据结构(fix_category 四档)、report schema(index+8 域)、base+overlay manifest 规则、safe-fix 白名单(不含 .new/.backup)、7 节可执行规则 | 治理/审阅任务、CI 集成、阶段收尾使用 `harness_health.py` 时参照 |
| [Code Reuse Thinking Guide](./code-reuse-thinking-guide.md) | Identify patterns and reduce duplication | When you notice repeated patterns |
| [Cross-Layer Thinking Guide](./cross-layer-thinking-guide.md) | Think through data flow across layers | Features spanning multiple layers |

---

## Quick Reference: Thinking Triggers

### When to Think About Cross-Layer Issues

- [ ] Feature touches 3+ layers (API, Service, Component, Database)
- [ ] Data format changes between layers
- [ ] Multiple consumers need the same data
- [ ] You're not sure where to put some logic

→ Read [Cross-Layer Thinking Guide](./cross-layer-thinking-guide.md)

### When to Think About Code Reuse

- [ ] You're writing similar code to something that exists
- [ ] You see the same pattern repeated 3+ times
- [ ] You're adding a new field to multiple places
- [ ] **You're modifying any constant or config**
- [ ] **You're creating a new utility/helper function** ← Search first!

→ Read [Code Reuse Thinking Guide](./code-reuse-thinking-guide.md)

---

## Pre-Modification Rule (CRITICAL)

> **Before changing ANY value, ALWAYS search first!**

```bash
# Search for the value you're about to change
grep -r "value_to_change" .
```

This single habit prevents most "forgot to update X" bugs.

---

## How to Use This Directory

1. **Before coding**: Skim the relevant thinking guide
2. **During coding**: If something feels repetitive or complex, check the guides
3. **After bugs**: Add new insights to the relevant guide (learn from mistakes)

---

## Contributing

Found a new "didn't think of that" moment? Add it to the relevant guide.

---

**Core Principle**: 30 minutes of thinking saves 3 hours of debugging.
