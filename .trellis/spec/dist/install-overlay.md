# install-overlay.md — add-gmod.mjs 非 fork 扩展范式

> **维护者契约，NOT PUBLISHED**（不在 `package.json` files）。终端用户不需要修改 `add-gmod.mjs`，只 run 它。
> 来源任务：`.trellis/tasks/07-28-arch-flow-blockers`（B-arch1/B-arch2）。代码：`scripts/add-gmod.mjs`。

## 1. Scope / Trigger

dist 把上游 `@mindfoldhq/trellis` 的 base 文件（`trellis-check.md` / `trellis-check.toml` / `workflow.md`）作为通用模板 **overlay 到目标项目**，不 fork。GMod 专属行为（L1a-d 编排、Phase 2.5 测试矩阵）以 **runtime 文本注入**的方式叠加 —— 触发场景：任何"想给上游 base 文件加 GMod 专属段落"的新需求。

**为什么 runtime patch 而非 fork 改源**：base skeleton 从上游模板 ship；fork 会让 dist 背上"每次上游更新手动 rebase"的债，且破坏非 GMod 项目的通用性。runtime patch 让 base 保持 generic，注入块本身是**条件触发**（非 GMod 项目无 `.luarc.json`/`tools/l1_check.py` → AI 自然跳过）。

## 2. Signatures（两个 patch helper）

位于 `scripts/add-gmod.mjs`：

```js
// 通用：往任意文本文件 EOF 追加 marker 包裹的 block（用于 .md）
function patchFile(file, marker, block)  → boolean
//   file 缺 marker → 追加 block（前缀保证 1 个尾换行）；已含 marker → no-op skip
//   返回 true=写入 / false=skip或缺文件；--dry-run 只 log 不写

// TOML 专用：往 developer_instructions = """...""" 三引号串的闭合 """ 前插入 block（用于 .codex/agents/*.toml）
function patchTomlInstructions(file, marker, block)  → boolean
//   同上幂等；但插在三引号串内（EOF 追加 markdown 会破坏 TOML 解析）
//   找不到 developer_instructions / 非三引号 / 未闭合 → skip + log（不抛错）
```

两个 helper 都：**幂等**（`original.includes(marker)` 守卫）、**dry-run 安全**、**缺文件优雅降级**（`existsSync` false → skip）。

## 3. Contracts

**Marker 格式**（HTML 注释，包裹注入块的开头与结尾）：
```
<!-- <scope>:<name> (<source>) -->
... 注入内容（条件触发文本）...
<!-- /<scope>:<name> -->
```
实例（B-arch1 / B-arch2）：
- `<!-- trellis-check:gmod-l1-orchestration (B-arch1) -->` … `<!-- /trellis-check:gmod-l1-orchestration -->`
- `<!-- workflow:gmod-phase-2.5 (B-arch2) -->` … `<!-- /workflow:gmod-phase-2.5 -->`

**注入块内容铁律**：
1. **条件触发文本**：块内必须写明"仅当 `<gmod-signal>` 存在才执行"（如 `.luarc.json` 存在 = GMod profile；`tools/l1_check.py` 存在）。非 GMod 项目读到也自然跳过，不留坏引用。
2. **不改上游结构编号**：workflow.md 注入**绝不改 Phase/step 编号**（保 workflow-state 契约，见 `inject-workflow-state.py` 的 `[workflow-state:...]` 提取）；只追加**独立带标记 subsection**。
3. **指向 profile 内权威文档**：块内引用 `profiles/gmod/spec/guides/gmod-workflow.md` / `testing-layers.md`，不复制全文。

**调用位置**：在 `add-gmod.mjs` overlay（step2）+ gates patch 之后、step "guide" 之前，作为独立 step（当前 step5=trellis-check patch / step6=workflow patch）。patch 的是 **TARGET** 已存在文件（目标跑过 `init` 才有），不是 skeleton 源。

## 4. Validation & Error Matrix

| 条件 | 行为 |
|---|---|
| TARGET 文件不存在（未 init） | `dry("file absent — skip")`，return false，不抛错 |
| marker 已存在（重跑 add:gmod） | `log("already patched — skip")`，return false（**幂等**）|
| `--dry-run` | 只 `dry()` log would-be change，return true，不写 |
| TOML 无 `developer_instructions` 字段 | skip + log（不抛错）|
| TOML 三引号未闭合 | skip + log |
| 注入 .md 在 EOF | 正常（markdown 容忍 EOF 追加）|
| 注入 .toml 在 EOF | **禁止** —— 会破坏 TOML 解析，必须走 `patchTomlInstructions` |

## 5. Good / Base / Bad

- **Good**：B-arch1 —— `.md` 用 `patchFile`（EOF）、`.toml` 用 `patchTomlInstructions`（三引号内），marker 双向包裹，块内写"if tools/l1_check.py exists"条件。非 GMod 项目 base trellis-check 不含 l1_check 引用。
- **Base**：B-arch2 —— workflow.md 的 GMod Phase 2.5 块**追加在 EOF**（Phase 3 之后）而非严格插 Phase 2/3 之间。可接受：块自包含、marker-guarded、条件跳过、不改 step 编号；语义等价且不依赖上游 Phase 边界文本（更抗上游变更）。
- **Bad**：直接编辑 `skeleton/.claude/agents/trellis-check.md` 源文件加 GMod 段落 —— **污染 base**，非 GMod 项目也背上 GMod 文本，且上游更新难合并。**禁止**。

## 6. Tests Required

`add-gmod.mjs --dry-run` 在 seed target 上：
1. 首跑：step5/step6 log "inject marker block"（写入路径）
2. 重跑（幂等）：log "already patched — skip"（**断言**：marker 守卫生效）
3. patch 后 `tomllib.load(trellis-check.toml)` 不抛（**断言**：TOML 合法）
4. patch 后 `grep marker workflow.md` 命中且 `inject-workflow-state.py` 仍能提取 `[workflow-state:STATUS]`（**断言**：workflow-state 契约不破，I1）
5. 非 GMod target（无 `.luarc.json`）：确认 add:gmod 仍可跑、base 文件不含 GMod marker 引用的工具（**断言**：非破坏 base）

## 7. Wrong vs Correct

### Wrong —— fork 改源
```diff
# skeleton/.claude/agents/trellis-check.md  ← 直接改上游模板源
+ ## GMod L1a-d 编排
+ 跑 python tools/l1_check.py ...
```
**问题**：① 非 GMod 项目也拿到 GMod 段落；② 上游 trellis 更新需手动 rebase；③ base 不再 generic。

### Correct —— runtime marker-guarded 注入
```js
// scripts/add-gmod.mjs —— overlay 后 patch TARGET 文件
const MARKER = "<!-- trellis-check:gmod-l1-orchestration (B-arch1) -->";
const BLOCK = `${MARKER}
## GMod L1a-d 编排（条件）
若 tools/l1_check.py 与 .luarc.json 存在（GMod profile），跑 python tools/l1_check.py。
见 profiles/gmod/spec/guides/testing-layers.md。
<!-- /trellis-check:gmod-l1-orchestration -->`;
patchFile(join(TARGET, ".claude", "agents", "trellis-check.md"), MARKER, BLOCK);
```
**对在哪**：base 源不动（generic）；注入块 marker-guarded 幂等；条件文本让非 GMod 安全跳过；TOML 走 `patchTomlInstructions` 保合法。

---

## 关联
- 用户面（已 publish）：`docs/evidence-stack.md`（skill 多平台镜像）、`profiles/gmod/spec/guides/gmod-workflow.md`（Phase 2.5 / 不 fork 概念）
- 平台目录权威：`.claude/skills/trellis-meta/references/platform-files/platform-map.md`
- workflow-state 契约：`inject-workflow-state.py`（`[workflow-state:...]` 提取，注入不得破）

## 8. 多平台 hook 适配 + gitnexus-guard（0.2.3+）

### 8.1 Hook overlay 对等契约

`init.mjs` overlay（§`overlaySkeleton`）递归拷贝 `skeleton/.claude/` **和** `skeleton/.codex/`，两平台 hooks 对等：

| 事件 | `.claude/settings.json` | `.codex/hooks.json` |
|---|---|---|
| SessionStart | `session-start.py` (matcher `startup\|clear\|compact`) | `session-start.py` (matcher `startup\|resume\|clear\|compact`) |
| UserPromptSubmit | `inject-workflow-state.py` | `inject-workflow-state.py` |
| SubagentStart | `inject-subagent-context.py` (`^trellis-(implement\|check\|research)$`) | 同 |
| Stop | `stop-quality-gate.py` | `stop-quality-gate.py`（**输出 schema 适配**：Codex emit `{continue:false,stopReason}` 替代 `{decision:"block",reason}`）|
| PreToolUse | `gitnexus_guard.py` (matcher `Bash\|Grep`) | `gitnexus_guard.py` (matcher `Bash`) |

**维护者契约**：
- `.codex/hooks/*.py` 前三个（session-start / inject-workflow-state / inject-subagent-context）= `.claude/hooks/` 逐字拷贝（已核实平台无关：无 `.claude/` 硬编码读路径，键名双兼容）。改 Claude 版时**必须同步改 Codex 版**。
- `stop-quality-gate.py` Codex 版唯一差异：`_emit_output` 加 `_is_codex()` 检测（script path 含 `.codex`）+ schema 翻译分支。
- `.codex/hooks.json` 注入类 3 条（SessionStart/UserPromptSubmit/SubagentStart）**必须**带 `additionalContextLimit:8000`；每条带 `command`（python3 正斜杠）+ `commandWindows`（python 反斜杠）。

### 8.2 gitnexus-guard 契约（双平台 PreToolUse）

`skeleton/.claude/hooks/gitnexus_guard.py` 和 `skeleton/.codex/hooks/gitnexus_guard.py` 共享核心逻辑，差异仅在 I/O 外壳（Claude 处理 Bash+Grep 工具；Codex 仅 Bash）：

**硬拦条件（全满足才 deny，否则 exit 0 放行）**：
1. `ALLOW_GREP != "1"`（逃生阀）
2. 在 repo/Trellis 项目（`.git` 或 `.trellis/` 存在）
3. GitNexus 可用：`vendor/gitnexus-gmod/dist/cli/index.js` 存在 **或** `.gitnexus/` 目录存在
4. 命令含 `grep`/`rg`/`find`（token 级判定）
5. 命令文本含**源码后缀**路径

**源码后缀白名单**（纳入拦）：`.lua .py .js .ts .rs .mjs .go .java .c .cpp .cs .rb .php .kt`
**排除**（放行，防自锁）：`.toml .json .yaml .yml .md .txt .log .cfg .ini .xml .csv` 等 config/doc/data

**deny 输出**（双平台同 schema，**嵌套** 在 `hookSpecificOutput` 下，权威见 learn.chatgpt.com/docs/hooks PreToolUse 段）：`{hookSpecificOutput:{hookEventName:"PreToolUse", permissionDecision:"deny", permissionDecisionReason:"<文案>"}}` + stderr 回写文案 + exit 2（exit-2 双保险，两 host 的兜底阻断路径）。

**维护者契约**：改后缀集 / deny 文案 / 可用性判定时，**两份脚本必须同步改**。
