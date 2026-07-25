# Harness 全栈治理 — 工具链契约与可执行规则

> **本页是以下内容的唯一定义处**:CLI 签名(exit code、--check/--fix/--json/--domain/--read-report/--emit-baseline)、Finding + baseline classification 数据结构、report schema(index + 12 域 .md)、base+overlay manifest 规则、Skill/Context/Assay/Promotion 预算、safe-fix 白名单(不含 .new/.backup)。
>
> 其它文件(design/research/agent prelude)引用节号,不得复制全文。CLI 输出为事实仲裁层。

---

## §1 Scope / Trigger

### 覆盖范围

治理工具链验证 harness 全栈 9 域的"存在性"——已在且被接线且被写入且已同步,不是单纯存在:

| 域 | 验证什么 | scan 函数 | 报告文件 |
|---|---|---|---|
| **Task** | task 状态机健康 | `scan_task_tree` | task.md |
| **文件** | 治理域文件存在性 + 分发通道(C1) | `scan_files` | files.md |
| **Spec+接线** | agent/skill/hook 合规+cross-platform 接线+未跟踪 | `scan_agents_skills`+`scan_hook_wiring`+`scan_zcode_pull_protocol`+`scan_unmanaged` | spec-wiring.md |
| **Reference** | 引用完整性(agent→skill 悬空) | `scan_references` | references.md |
| **Trellis-update(N1)** | `.new` 待合并/.backup/template-hashes | `scan_trellis_update` | trellis-update.md |
| **Knowledge-sync(N2)** | spec/wiki 同步缺口+调用悬空 | `scan_knowledge_sync` | knowledge-sync.md |
| **Tool-unification(N3)** | context7 残留(文案+frontmatter tools) | `scan_tool_unification` | tool-unification.md |
| **Root-hygiene(N5)** | 根目录文件归位违规(zip/scatter) | `scan_root_hygiene` | root-hygiene.md |
| **Skill budget** | canonical owner、overlay adapter、大小预算、语义重复 | `scan_skill_budget` | skill-budget.md |
| **Context budget** | always-loaded 增长与 workflow-state ≤700 chars | `scan_context_budget` | context-budget.md |
| **Assay health** | clone/build/junction/private Git/evidence lifecycle | `scan_assay_health` | assay-health.md |
| **Promotion gate** | PASS/DEFER/REJECT、证据、禁止 live path | `scan_promotion_gate` | promotion-gate.md |

证据:prd.md §目标,design.md §2 九域职责。

### 触发时机

| 场景 | 命令 | 谁跑 |
|---|---|---|
| 阶段收尾(Phase 3.3) | `python tools/harness_health.py --check` | jb-trellis-spec-wiki-writer 或主会话 |
| 治理 on-demand | `python tools/harness_health.py --check` → 读 index → 按需读域 | jb-harness-architect |
| CI/批处理 | `python tools/harness_health.py --check --json` | CI 系统 |
| 安全修复 | `python tools/harness_health.py --fix --safe` | architect 或人 |
| 单域排查 | `python tools/harness_health.py --check --domain <domain>` | 任何人 |
| 读已有报告(不重扫) | `python tools/harness_health.py --read-report <domain>` | 任何人 |

证据:harness_health.py:main() L209-L238,harness_health.py:run_scan() L137-L158。

---

## §2 Signatures

### `harness_health.py` CLI

```
python tools/harness_health.py --check              # 全量扫描+落盘 reports/
python tools/harness_health.py --check --json       # stdout JSON(供 agent/CI)
python tools/harness_health.py --check --domain X   # 单域扫描
python tools/harness_health.py --fix --safe         # 白名单安全修复(幂等)
python tools/harness_health.py --read-report <name> # 读已生成报告(不重扫)
python tools/harness_health.py --emit-baseline      # stdout 输出候选 baseline;不写文件
```

**exit code**:

| code | 含义 | 触发条件 |
|---|---|---|
| `0` | OK | 无新增回归；历史 baseline debt 可存在 |
| `1` | REGRESSION | baseline 后新增 STALE/DRIFT、严重度升级或 always-gate 违规 |
| `2` | ERROR | 扫描异常、domain 不存在、policy/baseline 缺失/无效/hash 不一致 |

证据:harness_health.py:exit_code_for() L161-L166,main() L209-L238。

### Baseline classification

`tools/harness_health_policy.py` 把 raw Finding 展开为 stable instances：

```text
key = domain | check_id | fix_category | path? | d:<normalized-detail-sha256-prefix>
```

- detail normalization 去除 ISO 时间戳与纯整数；字符数/计数变化不改变身份。
- detail 指纹即使有 path 也必须保留，防止同一 `workflow.md + check_id` 下的 planning/planning-inline 相互覆盖。
- `baseline_debt`：baseline 已有且严重度未升级；只报告。
- `new_regression`：新 key、严重度升级或 always-gate；exit 1。
- `resolved`：baseline key 已消失；只报告。
- `current_ok`：当前 OK/INFO；只报告。

`.harness/baselines/health-baseline.json` 记录 source commit、policy hash、Skill/overlay/context inventory 与 stable instances。正常 check 缺 baseline 必须 exit 2；`--emit-baseline` 是唯一 bootstrap 例外，只输出候选 JSON，不接受、不覆盖 baseline。

**Finding 数据结构** (`harness_health.py:Finding` dataclass):

```python
@dataclasses.dataclass
class Finding:
    domain: str      # 所属域(小写,下划线连接,如 "trellis_update")
    check_id: str    # C1-C7 前缀+标识符,如 "C1-gitignore-channel"
    severity: str    # "DRIFT" | "STALE" | "OK" | "INFO"
    detail: str      # 可读描述
    paths: list      # 相关文件路径(相对仓库根)
    fix_category: str # "safe-auto" | "category-gated" | "accept-and-update" | "suppress"
```

证据:harness_health.py:L17-L20。

### `harness_sync.py` CLI

```
python tools/harness_sync.py                   # 扇出 shared→所有平台
python tools/harness_sync.py --check           # dry-run,报告 drift 不复制
python tools/harness_sync.py --platform zcode  # 仅扇出到 ZCode
```

**exit code**:

| code | 含义 |
|---|---|
| `0` | 无变更(全部 up-to-date/skipped-divergent) |
| `1` | dry-run 模式下有 would-copy 项 |
| `2` | 错误(shared root 不存在/manifest JSON 无效) |

证据:harness_sync.py:sync() L137-L249,main() L252-L282。

---

## §3 Contracts

### Finding 四档 fix_category

| 分类 | 含义 | 执行方 | 示例 |
|---|---|---|---|
| **safe-auto** | 白名单内,零判断代价可自动修复 | `--fix --safe` | 删 `Readme.txt`(ROOT_MISC_STALE) |
| **category-gated** | 需人审批,每项逐条过 | architect 审阅→人确认 | C4-registry-9(注册表缺条目)、N1-template-hash-drift |
| **accept-and-update** | 有意 drift,认 canonical 在平台侧 | 人确认→登记 overlay manifest | cross-platform-agent-drift(用户确认 divergence) |
| **suppress** | 不报警、不作为修复项 | 无人 | C5-completed-not-archived(合法中间态) |

证据:harness_health.py:Finding fix_category L19;design.md §5 三路分叉;research/01 §5.1。

### Report schema

**index.md**:

```markdown
# Harness Health Report — <timestamp>
| 域 | Current | Baseline debt | New regressions | Resolved | 详情 |
|---|---:|---:|---:|---:|---|
| task | 16 | 13 | 0 | 0 | [task.md](task.md) |
| skill_budget | 172 | 148 | 0 | 0 | [skill-budget.md](skill-budget.md) |
| context_budget | 12 | 2 | 0 | 0 | [context-budget.md](context-budget.md) |
Generated by: harness_health.py --check
```

证据:harness_health.py:write_reports() L111-L134,index.md 产出格式 L117-L125。

**12 域报告文件**:

`REPORT_FILES` 映射(harness_health.py:L16):

```python
REPORT_FILES = {
    "task": "task.md",
    "files": "files.md",
    "spec_wiring": "spec-wiring.md",
    "references": "references.md",
    "trellis_update": "trellis-update.md",
    "knowledge_sync": "knowledge-sync.md",
    "tool_unification": "tool-unification.md",
    "root_hygiene": "root-hygiene.md",
    "skill_budget": "skill-budget.md",
    "context_budget": "context-budget.md",
    "assay_health": "assay-health.md",
    "promotion_gate": "promotion-gate.md",
}
```

单域报告格式(harness_health.py:L126-L134):

```markdown
# <domain> Report

### [DRIFT] <check_id> — <detail>
- paths: <file1>, <file2>
- fix: <fix_category>

### [STALE] ...
```

证据:harness_health.py:L16(L16),write_reports() L126-L134。

### Base + Overlay Manifest 规则

```
.harness/
├── README.md              # 人读索引(分类规则:SHARED/NATIVE/DIVERGENT)
├── shared/
│   ├── agents/            # canonical agents(无 jb- 前缀)
│   └── skills/            # canonical skill 目录树
├── overlays/
│   ├── zcode/manifest.json
│   └── claude/manifest.json
└── reports/               # --check 产出(覆盖更新)
```

**Overlay manifest schema**:

```json
{
  "version": "1",
  "platform": "zcode",
  "overrides": [
    { "path": "agents/some-agent", "reason": "ZCode 特有派发协议" }
  ]
}
```

**规则**:

1. `shared/` 含**字节一致**的跨平台 agent/skill;平台专属或治理专属不进 shared
2. 有意 divergence 须在 overlay manifest 登记;未登记 divergence 视为 drift(fix_category=accept-and-update 待补登)
3. `harness_sync.py` 扇出时跳过 overlay 声明项(输出 SKIPPED-DIVERGENT)
4. full two-platform sync 时 `.agents/skills` 是独立 canonical fan-out；Claude/ZCode overlay 只能跳过各自平台，不能连带跳过 `.agents`

### Scanner ownership and identity extensions

- `scan_agents_skills()` must read `agents/<name>.md` entries from both Claude and ZCode overlay manifests. A byte-different pair declared by **both** manifests is `OK/suppress`; an undeclared pair remains `DRIFT/accept-and-update`.
- `scan_hook_wiring()` must treat `.claude/settings.json.statusLine.command` as a live registry entry in addition to `settings.json.hooks[*].hooks[*].command`.
- Skill frontmatter is a UTF-8 contract: every discovered `SKILL.md` on `.agents`, `.claude`, and `.zcode` must have valid frontmatter, non-empty `name`, `name == directory name`, and non-empty `description`. Invalid UTF-8 is a deterministic `DRIFT`, not a platform-default decode error.
- `scan_tool_unification()` checks live platform roots but skips `.claude/worktrees/**` and `.trellis/tasks/**`; those are historical/task artifacts, not live registration surfaces.
- Stable baseline keys include repository paths. A mechanical Skill directory rename therefore needs an explicit baseline-migration decision; do not hide it with a scanner special case or silently rewrite baseline. In-place frontmatter alignment is the safe repair when the path itself is baseline-owned.

### Skill / Context / Promotion budgets

- canonical Skill 总数上限、router/adapter bytes、required surfaces 与 semantic similarity threshold 位于 `.harness/policy/health-policy.json`。
- 新 logical Skill 无 shared owner 或 PASS promotion record → finding；初始 baseline 前已有项只报告，baseline 后新增项 exit 1。
- G11 workflow-state 每块 ≤700 chars；AGENTS.md、CLAUDE.md、workflow.md 默认不允许相对 policy 的正增长。
- Promotion decision 只允许 `PASS`、`DEFER-TO-SPEC/TOOL`、`REJECT`。DEFER/REJECT 的 forbidden live path 属 always-gate，不可被 baseline 豁免。
- Assay health 只读；不得由 scanner 执行 source sync、analysis/iteration close、knowledge write 或 Git push。

证据:.harness/README.md §分类规则;harness_sync.py:_load_divergent_keys() L50-L66,sync() L137-L249。

---

## §4 Validation & Error Matrix

| 模式 | 条件 | 行为 | exit code |
|---|---|---|---|
| `--check` | 无 domain 指定 | 全域扫描→落盘 reports/→打印摘要 | 0/1/2 |
| `--check --json` | 无 domain 指定 | 同--check,但 stdout 输出 JSON 而非文本摘要 | 0/1/2 |
| `--check --domain X` | X 为合法域 | 仅扫描指定域→落盘该域报告 | 0/1/2 |
| `--check --domain X` | X 非法 | stderr "ERROR: unknown domain" | 2 |
| `--fix --safe` | 无 --safe | stderr "ERROR: --fix requires --safe" | 2 |
| `--fix --safe` | 有 safe-fix 目标 | 执行白名单修复(见 §5 Good/Base/Bad Cases) | 0 |
| `--fix --safe` | 无 safe-fix 目标 | 输出 "nothing to fix" | 0 |
| `--read-report X` | X 存在 | 打印该域报告内容 | 0 |
| `--read-report X` | X 不存在 | stderr "ERROR: report not found" | 2 |
| `--read-report index` | index.md 存在 | 打印 index.md | 0 |
| `--emit-baseline` | policy 有效、scan 无异常 | stdout 候选 JSON；不写 reports/baseline | 0 |
| `--emit-baseline` | 与 --check/--json/--domain/--fix 混用 | 拒绝 | 2 |
| 普通 check | baseline 缺失/无效或 policy hash 不同 | 拒绝，不写报告 | 2 |
| 普通 check | 只有 baseline debt | 报告 debt/current/resolved | 0 |
| 普通 check | 有 new_regression | 报告并硬失败 | 1 |
| scan 抛异常 | 任意 | 扫描层捕获异常→产出 **scan-error** finding(fix=category-gated) | 2 |

证据:harness_health.py:main() L209-L238,run_scan() L137-L158,exit_code_for() L161-L166,read_report() L200-L206。

---

## §5 Good/Base/Bad Cases

### Good(白名单安全修复)

**读根目录杂物**:
- 删除 `Readme.txt`(ROOT_MISC_STALE)
- 删除 `nul`(ROOT_MISC_STALE)

查:harness_health.py:L14 `ROOT_MISC_STALE = (REPO_ROOT / "Readme.txt", REPO_ROOT / "nul")`

**修 typo 目录**(内容一致才删):
- `trellis-spec-bootstarp`(typo,`bootstarp`→`bootstrap`)已存在正确目录(`CORRECT_BOOTSTRAP`) → 删除 typo 目录

查:harness_health.py:L12-L13 `TYPO_BOOTSTRAP`/`CORRECT_BOOTSTRAP`,apply_safe_fixes() L182-L197。

### Base(overlay 豁免,不报错)

- 跨平台 agent 文件内容有意不同且已登记 overlay manifest → harness_sync 输出 SKIPPED-DIVERGENT,不覆盖
- baseline 已登记的历史 DRIFT/STALE → `baseline_debt`，仍显示但 exit 0

查:harness_sync.py:_load_divergent_keys() L50-L66,sync() L153-L167。

### Bad(白名单外,决不自动删)

**不准 safe-fix 触碰以下类型**:

| 文件类型 | 理由 | 来源 |
|---|---|---|
| `.new` 文件 | Trellis update 一等产物;删了 `trellis update` 会反复重生 | design.md §5 safe-fix 白名单(v4 纠偏) |
| `.backup-*` 目录 | Trellis update 安全网,应等人确认可删 | design.md §5 |
| `.new` 不在 safe-fix 白名单 | N1 红线 | harness_health_scans.py:scan_trellis_update() L193-L231;prd 验收标准 |

证据:harness_health_scans.py:L69 `if ".backup" in path.name or path.name.endswith(".pyc") or path.name.endswith(".new"): continue`(skip walk 跳过 .new/.backup,但不是 safe-fix 主动保护);design.md §5 safe-fix 白名单 v4 纠偏:「❌ 移除:删 `.new`」「❌ 移除:删 `.backup-*`」。

### Correct(正确清理)

**typo 目录有正确目录才删** - apply_safe_fixes() 逻辑:

```python
if TYPO_BOOTSTRAP.is_dir():
    if CORRECT_BOOTSTRAP.is_dir():
        shutil.rmtree(TYPO_BOOTSTRAP)   # 安全:正确目录已存在
    else:
        # 不删:正确目录缺失 → 需人审查
        actions.append("skip typo dir — correct dir missing, needs review")
```

证据:harness_health.py:apply_safe_fixes() L182-L197。

---

## §6 Tests Required

| 测试 | 验证内容 | 验证命令 | 预期 |
|---|---|---|---|
| 幂等性 | `--fix --safe` 跑两次结果不变 | `python tools/harness_health.py --fix --safe && python tools/harness_health.py --fix --safe` | 第二次输出 "nothing to fix" |
| 单域扫描 | `--domain` 仅扫指定域 | `python tools/harness_health.py --check --domain files --json` | JSON.domain 全部为 "files" |
| .new 保护 | safe-fix 不删 .new | `find . -name "*.new" \| wc -l` 在 `--fix --safe` 前后不变 | 计数不变 |
| exit code 0 | 干净状态 | `python tools/harness_health.py --check; echo $?` | 0 |
| exit code 1 | 有 DRIFT | 故意制造 drift→`python tools/harness_health.py --check; echo $?` | 1 |
| exit code 2 | 非法 domain | `python tools/harness_health.py --check --domain nonexistent; echo $?` | 2 |
| report 写入 | 报告目录存在且有内容 | `test -f .harness/reports/index.md` | 存在 |
| harness_sync check | dry-run 模式不写任何文件 | `python tools/harness_sync.py --check 2>&1` | 无 "copied" 行 |
| baseline bootstrap | 缺 baseline 时只允许 emit | `--emit-baseline` / `--check` | 0 / 2 |
| stable identity | 同 path/check 不同语义实例 | planning + planning-inline fixture | 2 个不同 key |
| history vs regression | baseline debt + 新 path | fixture 分类 | debt exit 0；新 path exit 1 |
| policy integrity | baseline policy hash 不同 | fixture | exit 2 |
| UI DEFER | 创建任一 gmod-ui-design forbidden path | fixture | always-gate exit 1 |
| Assay lifecycle | latest observation/closed analysis/iteration 指针断裂 | fixture | exit 1 |
| dual overlay fan-out | Claude/ZCode 都 divergent | harness_sync fixture | 两平台跳过；`.agents` 仍复制 |
| Agent ownership | declared vs undeclared two-platform files | `test_agent_scanner_*` | declared → OK/suppress; undeclared → DRIFT |
| statusLine registry | `.claude/settings.json.statusLine.command` | `test_hook_scanner_reads_claude_status_line_registration` | no false `C4-registry-9` |
| Skill identity | valid/missing/mismatch/invalid UTF-8 | `test_skill_scanner_validates_utf8_frontmatter_name_and_description` | four deterministic contract findings |

证据:prd.md 验收标准;design.md §5。

---

## §7 Wrong vs Correct

### Wrong: 乱删 .new 文件

**行为**:safe-fix 白名单包含 `.new` 删除,或 agent 在 category-gated 修复中擅自删除 `.new`。

**后果**:`.new` 是 `trellis update` 的产物(一等公民)。删了后下次 `trellis update` 将**再次生成相同的 `.new`**,形成"生成→误删→再生成"反复循环。

**证据**:design.md §5 safe-fix 白名单 v4 纠偏:「❌ 移除:删 `.new`(trellis update 一等产物,删了会反复重生)」。

### Correct: 展示 diff + 建议,不自动合并

**行为**:`scan_trellis_update()` 报告 `.new` 清单 + 与原始文件的 diff 摘要,由人读 diff 决定 merge 方向。agent 只展示不合并,语义判断归用户。

**证据**:harness_health_scans.py:_n1_dotnew_diff_summary() L174-L190;agent jb-harness-architect.md 红线「绝不自动合并 `.new`(只展示 diff + 建议,语义判断归用户)」。

### Wrong: 擅自覆盖 overlay 声明 divergence

**行为**:`harness_sync` 覆盖 overlay manifest 声明的 divergence,或 agent 在治理中静默同步 divergent 文件。

**后果**:平台有意 divergence 丢失(如 ZCode jb- 前缀 vs Claude 无前缀),导致一方平台 agent 不可用。

**证据**:harness_sync.py:sync() L164-L166 「`if skip_plats: skipped.append(...declared divergence)」」。

### Correct: 跳过 divergent,输出 SKIPPED-DIVERGENT

**行为**:对 overlay manifest 登记项,`harness_sync` 跳过不覆盖,输出 `skipped-divergent` 清单。治理中 `scan_agents_skills()` 报 **accept-and-update** 性质 drift(不是 safe-auto 也不是 category-gated 修复)。

**证据**:harness_sync.py:sync() L164-L166「skipped: ...declared divergence」;harness_health_scans.py:scan_agents_skills() L88-L102。

### Wrong: 在 spec-wiring 报告的 "cross-platform-agent-drift" 擅自修复

**行为**:`scan_agents_skills()` 发现 `.zcode/cli/agents/jb-x.md` 与 `.claude/agents/x.md` 内容不同 → 报 DRIFT。agent 不应当直接复制覆盖。

**后果**:误覆盖削掉 jb- 前缀或其他有意 divergence。

**证据**:harness_health_scans.py:scan_agents_skills() L100-L101「fix: accept-and-update」。

### Correct: 标记为 accept-and-update,提示用户登记 overlay

**行为**:发现跨平台 drift 但无法确定是否有意 → fix_category=accept-and-update。agent 展示 diff,由人判定:有意→登记 overlay manifest;无意→按 canonical 修复。

**证据**:harness_health_scans.py:scan_agents_skills() L101;harness_health_scans.py:scan_zcode_pull_protocol() L146。

### Wrong: 无读者清单就删文件

**行为**:E1 违反——在治理中删除注册表缺条目的 hook 文件前,未 grep 读者清单。

**后果**:`stop-quality-gate.py` 虽未在注册表登记,但被 Trellis 其他机制调用;删除后 gate 失效。

**证据**:项目 guardrails 指南 §G9 删除审计;design.md §8 红线「绝不白名单外修复未经审批」。

### Correct: 列出读者,只删零引用文件

**行为**:对 `C4-registry-9` 类 finding,先 grep `<filename>` 确认无其他引用方,再在 category-gated 审批中提交删除方案。

**证据**:design.md §8 红线;jb-harness-architect.md §红线。

### Wrong: --fix 缺 --safe 直接跑

**行为**:`python tools/harness_health.py --fix`(无 `--safe`)。

**后果**:CLI 应当拒绝执行并报错。

**证据**:harness_health.py:main() L220-L222「if args.fix and not args.safe: print("ERROR: --fix requires --safe"); return 2」。

### Wrong: 用当前状态自动刷新 baseline

**行为**:发现 new_regression 后自动 `accept current`、覆盖 baseline 或提供 `--force` 让 exit 变 0。

**后果**:真实新增回归被重命名成历史债务，门禁失去意义。

### Correct: emit candidate + review + Git

**行为**:`--emit-baseline` 只输出候选；只有明确治理任务审阅 policy、inventory 与 findings 后，才把 baseline 文件作为普通受审变更写入 Git。运行时没有 accept/overwrite 参数。

### Wrong: stable key 只用 check_id + path

**行为**:多个 workflow-state finding 共用 `context-breadcrumb-budget + .trellis/workflow.md`，字典化时互相覆盖。

**Correct**:path 后追加去掉时间/数字的 detail 指纹；planning 与 planning-inline 身份不同，字符数变化身份不变。
## Platform lifecycle registry and handoff consumer

### 1. Scope / Trigger

This contract governs lifecycle-driven Harness sync, health, and receipt-gated handoff consumption.

### 2. Signatures

- `load_platform_lifecycle(path) -> PlatformLifecycle`
- `python tools/harness_sync.py --check --platform zcode --include-legacy`
- `python tools/harness_health.py --check --domain platform_lifecycle --json`
- `python tools/harness_lifecycle.py check|consume-handoff --preview|--apply --json`

### 3. Contracts

- The registry has exact `claude/codex/zcode` entries and states `primary|fallback|compatibility|retired`; one primary, matching fallback list, and primary sync/health/launch are mandatory.
- Default sync selects `sync=true`; `.agents/skills` remains an independent shared canonical surface.
- Compatibility/retired ZCode is read-only and requires the explicit legacy check; writes exit 2 before copying.
- Handoff validation binds commit ancestry, protected live hashes, legacy D/F sidecar digest, and reviewed local-fork projection. `.new/.backup-*` are never merged or deleted.
- Publication uses existing Checkpoint/CommitCoordinator/ReceiptStore authority; preview or unauthorized apply performs zero writes.

### 4. Validation & Error Matrix

| Condition | Result |
|---|---|
| Unknown schema/hash/state | exit 2 |
| Compatibility/retired write | exit 2, zero copies |
| Sidecar/live hash drift | handoff remains pending, fail closed |
| Baseline-only fork drift | report baseline debt separately |
| CAS/receipt/ref mismatch | recovery-required, no reset |

### 5. Good/Base/Bad Cases

- Good: Claude is the default sync target, Codex is fallback health, and ZCode is preserved by explicit legacy check.
- Base: pending handoff emits deterministic 41-entry inventory and exact plan without registry mutation.
- Bad: manually changing `local_hash` or treating work commit as publication `new_head`.

### 6. Tests Required

Cover exact loaders, sync fixtures, hook/phase wiring, handoff ancestry/path/sidecar checks, mixed upstream versions, preview zero-write, and coordinator rejection.

### 7. Wrong vs Correct

#### Wrong

Copy ZCode because its files still exist.

#### Correct

Read lifecycle state first; compatibility ZCode is checked only through the explicit read-only legacy route.
