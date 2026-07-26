# Lua CFG Edge Types — Control Flow Graph 边分类

> 适用域 `[G]` GitNexus GLua-Intel fork — Lua CFG visitor 产生的控制流边类型（cond-true/cond-false/loop-exit/function-exit 等），PDG CDG/REACHING_DEF substrate。

## Scenario: Lua 控制流结构对应的 CFG 边类型

### 1. Scope / Trigger
- Trigger: `--pdg` 模式下，Lua CFG visitor 遍历 AST 构建控制流图，需为每类控制结构（if/while/for/repeat/break/return）生成正确边类型（cond-true/cond-false/loop-exit 等）。

**Purpose**: 边类型是 PDG 计算控制依赖（CDG）的输入 — `cond-true` 边表示条件为真时的可达路径，`cond-false` 表示假分支。

### 2. Signatures
- **CFG 节点类型**: `BasicBlock`（包含 statements 序列，每个 Statement 带行号 + def/use 索引）
- **CFG 边类型枚举**:
  - `cond-true`: 条件为真时的分支（if 的 then 分支）
  - `cond-false`: 条件为假时的分支（if 的 else/elseif 分支，while 不满足时退出）
  - `loop-body`: 循环体入口（while/repeat/for 的 body 块）
  - `loop-exit`: 循环退出（break 语句跳过后续 body）
  - `function-exit`: 函数返回（return 语句跳到 EXIT）
  - `fallthrough`: 顺序执行（默认边）

### 3. Contracts
- **if/elseif/else**:
  - cond-true → then 块
  - cond-false → elseif/else 块
  - 所有分支最终汇聚到 join 点（if 后的语句）
- **while**:
  - cond-true → body 入口
  - cond-false → 循环后语句
  - body 尾部 → 回到条件检查（隐式边）
- **repeat-until**:
  - body 入口无条件（ENTRY → body）
  - cond-true → 退出循环（repeat-until 的条件为真时退出，与 while 相反）
  - cond-false → 回到 body 入口
- **for numeric/generic**:
  - ENTRY → 初始化块（隐式）
  - loop-body → body 块
  - loop-exit → for 后语句（迭代器耗尽）
- **break**:
  - loop-exit → 循环后的第一块（跳过剩余 body）
- **return**:
  - function-exit → CFG 的 EXIT 块

### 4. Validation & Error Matrix
| 控制结构 | 产生的边类型 | 错误模式 |
|----------|-------------|----------|
| `if x then a() else b() end` | cond-true→a, cond-false→b | 缺少 cond-false → else 分支漏分析 |
| `while x do a() end` | cond-true→a, cond-false→post-loop | 缺少回边 → body 尾不回条件检查 |
| `repeat a() until x` | ENTRY→a, cond-true→exit, cond-false→a | 条件反（误用 while 语义） |
| `break` | loop-exit→post-loop | 缺少 loop-exit → break 不生效 |
| `return` | function-exit→EXIT | 缺少 function-exit → return 后语句仍可达 |

### 5. Good/Base/Bad Cases
**Good**（lua-visitor.test.ts L56-62, if/else）:
```typescript
const cfg = lua.cfgOf('function f()\n if x then a() else b() end\n c()\nend');
const kinds = edgeKinds(cfg);
expect(kinds.has('cond-true')).toBe(true);
expect(kinds.has('cond-false')).toBe(true);
const join = block(cfg, 'c()');
expect(reaches(cfg, block(cfg, 'a()'), join)).toBe(true);
expect(reaches(cfg, block(cfg, 'b()'), join)).toBe(true);
```

**Base**（while loop）:
```typescript
const cfg = lua.cfgOf('function f()\n while x do a() b() end\n c()\nend');
expect(reaches(cfg, cfg.entryIndex, block(cfg, 'a()'))).toBe(true);
expect(reaches(cfg, block(cfg, 'a()'), block(cfg, 'b()'))).toBe(true);
```

**Bad**（repeat-until 条件语义错误）:
```typescript
// ❌ 错误建模：cond-true 应该退出循环，而非进入 body
// repeat-until 的条件为真时退出（与 while 相反）
```

### 6. Tests Required
- **Unit**: `lua-visitor.test.ts` L56-131（if/elseif/while/for/repeat-until/break/return 全覆盖）
- **Regression**: 每个控制结构至少一个 fixture，覆盖 EXIT 可达性（`isExitReachableFromAllBlocks`）
- **E2E**: `--pdg` 解析真实 gamemode 文件（如 `gamemodes/<name>/gamemode/sv_hooks.lua`，1000+ 行）确保 CDG 边正确生成

### 7. Wrong vs Correct
#### Wrong
repeat-until 条件语义反（误用 while 的 cond-true 语义）:
```typescript
// ❌ 错误：cond-true 进入 body（实际应退出）
if (condition) {
  edges.push({ from: blockId, to: bodyId, kind: 'cond-true' });
}
```

#### Correct
repeat-until 条件为真时退出（cond-true → post-loop）:
```typescript
// ✅ 正确：cond-true 退出，cond-false 回 body
if (condition) {
  edges.push({ from: conditionBlock, to: postLoop, kind: 'cond-true' });
  edges.push({ from: conditionBlock, to: bodyId, kind: 'cond-false' });
}
```

---

## 边类型完整清单

### 1. 条件分支
| 边类型 | 来源结构 | 语义 |
|--------|----------|------|
| `cond-true` | if/elseif/while 条件为真 | then 分支 / while body 入口 |
| `cond-false` | if/elseif/while 条件为假 | else 分支 / while 退出 |

### 2. 循环控制
| 边类型 | 来源结构 | 语义 |
|--------|----------|------|
| `loop-body` | for numeric/generic | 循环体入口 |
| `loop-exit` | break 语句 | 跳出循环到 post-loop 块 |
| `repeat-entry` | repeat-until | ENTRY → body（无条件进入） |

### 3. 函数控制
| 边类型 | 来源结构 | 语义 |
|--------|----------|------|
| `function-exit` | return 语句 | 跳到 CFG 的 EXIT 块 |

### 4. 默认边
| 边类型 | 来源结构 | 语义 |
|--------|----------|------|
| `fallthrough` | 所有语句顺序执行 | 下一块 |

---

## goto / label 建模（LOW priority）

**当前策略**: goto/label 视为直线代码（CFG 中 goto → label 边建模为 fallthrough，LOW priority）。

**原因**:
- GMod 实际代码中 goto 极其罕见（Lua 5.1 支持，但多数项目代码风格禁止）
- goto 跨函数跳转需要特殊 handling（超出 MVP scope）

**Evidence**: lua-harvest.ts L10-18 注释（"nested-function bodies ... opaque in BOTH directions"）

---

## 已知限制

### 1. function_definition 嵌套作用域 opaque
**Pattern**: nested function（`local function f() ... end`）内部的 def/use 对外层不可见。

**原因**: harvester 为每个 function 建立独立 `bindingTable`（lua-harvest.ts L78），nested function 的 locals 属于自己的 table，外层 walkValue 递归时跳过（NESTED_FUNCTION_TYPES guard，L166-173）。

**后果**: nested function 读写 upvalue 不可见（闭包流需 future pass）。

### 2. 块作用域 shadowing 合并
**Pattern**: 同一函数内 sibling block 的同名 local 变量合并为一个 binding（block-scoped shadowing 未建模）。

**Evidence**: lua-harvest.ts L10-15（"SINGLE function-scope table (same documented approximation as Python harvester)"）

**后果**: `if x then local a = 1 else local a = 2 end` 中两个 `a` 合并为一个 binding entry，reaching-defs 无法区分不同分支的 `a`。

---

## 证据来源
- lua-visitor.test.ts: L1-131（全控制结构测试套件）
- lua-harvest.ts: L1-450（def/use harvester + CFG visitor 集成）
