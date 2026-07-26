# GMod Taint Model — Lua Security Surface Sources/Sinks

> 适用域 `[G]` GitNexus GLua-Intel fork — GMod 危险调用污点分析模型（source: net.Read* / sink: RunString/sql.Query 等），PDG taint 传播 substrate。

## Scenario: GMod 客户端输入污点源与危险汇

### 1. Scope / Trigger
- Trigger: GMod `net.Receive` 回调通过 `net.Read*` 读取客户端可控数据，需追踪这些值流向服务端危险调用（code/command/sql injection）。

**Threat model**: 客户端可注入任意 `net.WriteString` 数据 → 服务端 `net.ReadString` → 未检查直接传给 `RunConsoleCommand`/`sql.Query` → RCE/数据库劫持。

### 2. Signatures
- **Source 签名**: `kind: 'call-result'`, `receivers: ['net']`, `methods: ['ReadString', 'ReadType', ...]`（16 个方法）
- **Sink 签名**: `kind: 'code-injection'`/`'command-injection'`/`'path-traversal'`/`'sql-injection'`, `args: [0]`（path 槽位 0）
- **Sanitizer 签名**: `name: 'SQLStr'`, `neutralizes: ['sql-injection']`

### 3. Contracts
- **Source model**: CALL-RESULT source → 污点标记在调用返回值赋给的局部变量（如 `local s = net.ReadString()` ⇒ `s` tainted）
- **Sink model**: 危险函数的 arg[0] 位置值若 tainted → 触发 alert
- **Sanitizer model**: `SQLStr(s)` 返回值自动清除 `sql-injection` 污点标记

### 4. Validation & Error Matrix
| 模式 | source → sink | 置信度 | 误报/漏报 |
|------|---------------|--------|----------|
| `local s = net.ReadString(); RunConsoleCommand(s)` | remote-input → command-injection | 1.0 | 无（静态确定） |
| `local cmd = net.ReadString(); RunConsoleCommand("say", cmd)` | remote-input → command-injection | 1.0 | 无（arg[1] 不影响 arg[0] 洁净性） |
| `local s = net.ReadString(); SQLStr(s); sql.Query(s)` | remote-input → sql-injection（未用 sanitizer 结果） | 1.0 | 无（`SQLStr` 返回值未使用） |
| `local s = net.ReadString(); local safe = SQLStr(s); sql.Query(safe)` | remote-input → neutralized → 无 alert | 0.0 | 无（正确识别 sanitizer） |
| `Sink(net.ReadString())` | 直接传透（无中间 local） | 0.0 | 漏报（已知限制，call-result source 设计局限） |

### 5. Good/Base/Bad Cases
**Good**（真实案例模式）:
```lua
-- net.Receive 回调
local s = net.ReadString()
RunConsoleCommand(s) -- 🔴 ALERT: remote-input → command-injection
```

**Base**（无漏洞模式）:
```lua
local cmd = net.ReadString()
if whitelist[cmd] then
  RunConsoleCommand(cmd) -- ✅ sanitizer (whitelist check) 阻断污点
end
```

**Bad**（误报场景，需人工审核）:
```lua
local path = net.ReadString()
if string.match(path, "^data/") then
  file.Write(path, data) -- ⚠️ false positive (string.match 未建模为 sanitizer)
end
```

### 6. Tests Required
- **Unit**: `lua-taint-fixture/` 回归套件覆盖 4 类 sink + 1 个 sanitizer
- **Integration**: 真实 addon（如 `gamemodes/<name>/gamemode/sv_mapvote.lua` / `gmodadminsuite`）索引后 taint 报告验证

### 7. Wrong vs Correct
#### Wrong
遗漏 `net.ReadEntity` / `ReadData` 等 source → 客户端实体引用污点漏追踪：
```typescript
methods: ['ReadString', 'ReadType'] // ❌ 漏 ReadEntity/ReadData
```

#### Correct
完整覆盖 `net.Read*` API（16 个方法）:
```typescript
methods: [
  'ReadString', 'ReadType', 'ReadFloat', 'ReadDouble', 'ReadInt', 'ReadUInt',
  'ReadShort', 'ReadLong', 'ReadChar', 'ReadBool', 'ReadNormal', 'ReadBit',
  'ReadEntity', 'ReadPlayer', 'ReadVector', 'ReadAngle',
  'ReadColor', 'ReadData', 'ReadTable', 'ReadMatrix'
]
```

---

## Source 精确清单（net.Read* × 20）

**API**: `net.ReadString` / `net.ReadType` / `net.ReadFloat` / `net.ReadInt` / `net.ReadEntity` / `net.ReadData` / `net.ReadAngle` / `net.ReadVector` 等（共 20 个方法）

**Taint kind**: `remote-input`（网络数据，客户端可控）

**Receiver**: `net`（`net.ReadString` = `net:ReadString` 的 OOP 语法糖，Lua provider flatten 为 `kind: 'call', receiver: 'net'`）

**Evidence**: lua-model.ts L44-69

---

## Sink 四类分类

### 1. Code-injection（任意代码执行）
| 函数 | args 槽位 | receivers | 危险原因 |
|------|----------|----------|----------|
| `RunString` | [0] | global | 编译字符串为 Lua 代码并执行 |
| `RunStringEx` | [0] | global | 同 RunString，带 realm 参数 |
| `CompileString` | [0] | global | 编译字符串为 Lua 函数（延迟执行） |
| `loadstring` | [0] | global | Lua 标准库，同 CompileString |
| `JavaScript` | [0] | `util` | JS 引擎桥接，可执行任意 JS |

**Evidence**: lua-model.ts L73-77

### 2. Command-injection（引擎命令注入）
| 函数 | args 槽位 | receivers | 危险原因 |
|------|----------|----------|----------|
| `RunConsoleCommand` | [0] | global | 执行引擎控制台命令（say/kick/rcon） |
| `os.execute` | [0] | `os` | 执行 OS shell 命令 |
| `ConCommand` | [0] | anyReceiver | per-player 控制台命令（ply:ConCommand） |

**Evidence**: lua-model.ts L79-81

### 3. Path-traversal（文件系统路径穿越）
| 函数 | args 槽位 | receivers | 危险原因 |
|------|----------|----------|----------|
| `file.Write` | [0] | `file` | 写入任意路径文件 |
| `file.Append` | [0] | `file` | 追加到任意路径文件 |
| `file.Open` | [0] | `file` | 打开任意路径文件 |
| `file.Delete` | [0] | `file` | 删除任意路径文件 |
| `file.CreateDir` | [0] | `file` | 创建任意目录 |

**Evidence**: lua-model.ts L83-87

### 4. SQL-injection（SQL 注入）
| 函数 | args 槽位 | receivers | 危险原因 |
|------|----------|----------|----------|
| `sql.Query` | [0] | `sql` | 执行原始 SQL 查询 |
| `sql.QueryRow` | [0] | `sql` | 执行原始 SQL 查询（返回首行） |

**Evidence**: lua-model.ts L89-90

---

## Sanitizer 清单

### 1. SQLStr
- **Signature**: `SQLStr(query: string) -> string`（GMod 内置，转义 SQL 单引号）
- **Neutralizes**: `sql-injection`（仅 sql-injection，不 neutralize command/code injection）
- **Usage**: `sql.Query("SELECT * FROM players WHERE name = " .. SQLStr(name))`

**Evidence**: lua-model.ts L93-94

---

## 已知限制

### 1. 直接传透漏报
**Pattern**: `Sink(net.ReadString())`（无中间 local 变量）

**原因**: CALL-RESULT source 设计依赖 harvester 捕获赋值目标（`local s = net.ReadString()` ⇒ `s` def 标记 tainted），直接传透时无 def 点可标记。

**Workaround**: 人工 code review 覆盖这类模式（GMod 实际代码中罕见，绝大多数为 `local s = ...` 后使用）。

### 2. Sanitizer 覆盖不全
**已建模**: `SQLStr`（sql-injection）

**未建模**: `string.match` whitelist check, `util.QuickScope` 等（需 future 扩展 `lua-model.ts`）

---

## 证据来源
- lua-model.ts: L1-95（完整 source/sink/sanitizer 定义）
- lua-harvest.ts: L1-450（def/use harvester，支持 call-result source 标记）
