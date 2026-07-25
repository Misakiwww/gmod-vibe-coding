# Token 纪律(跨平台行为规约)— 共享 spec guide

> 本节由 `AGENTS.md` 与 `CLAUDE.md` 共同引用。两文件原节已提取至此,消除双文件同步维护。
> 完整成本模型见 `.trellis/tasks/archive/2026-07/07-02-hook-inject-subtraction/prd.md`「四维度成本模型」。

> 实证驱动（`usage-events-2026-07-02.csv`：Cache Read 占 token 量 **94%**）——对话历史雪球、每轮全量缓存重读是第一成本杠杆（非 system prompt、非 sub agent 注入）。以下五块纪律日省 ~85M（50%），强/弱模型统一适用。完整成本模型与决策数学见 `.trellis/tasks/archive/2026-07/07-02-hook-inject-subtraction/prd.md`「四维度成本模型」。

### 1. compact 阈值表（早触发）

| 平台 | context 上限 | 手动 `/compact` 阈值 |
|---|---|---|
| GLM-5.2（ZCode / headroom） | 1M | **300K token**（statusline→UserPromptSubmit 桥接读真实 ctx，task 07-23-deploy-fast-path Step 8b） |
| Cursor composer | 200K | **100K** |

- **Cache Read ∝ 峰值²**：前缀越长，每轮重读成本平方级增长。400K 触发较 1M 满载省 **~42%**（实证）。
- **Claude Code compact 提醒机制**（2026-07-23 Step 8b）：主信号 = statusline.py 渲染时把 `context_window`（token）按 session 哈希缓存到 `~/.claude/cache/ctx/`，inject-workflow-state.py（UserPromptSubmit）读同 session 缓存，按真实 ctx token 触发（env `TRELLIS_COMPACT_TOKENS`，默认 300000）。缓存缺失/陈旧（无 statusline 渲染/非 Claude 平台）回落字节代理（env `TRELLIS_COMPACT_THRESHOLD`，默认 1600000）。**单位**：主信号 token，回落字节——UserPromptSubmit stdin 不含 context_window（StatusLine 专属），故需桥接。
- **compact 无损前提**：压缩前先把关键结论（决策、根因、契约）落盘到 task 工件（prd/design/notes/dispatch_brief），压缩即无损。
- 不可配自动 compact 的平台（Cursor），context 感觉变重即手动 `/compact`。

### 2. sub agent 隔离决策树

```
D = 该工作产生的上下文量    K = 后续还要多少轮    C = sub agent 返回的结论大小    S = sub agent 全价 input 起步价
临界: sub agent 划算  ≈  S ≈ 0.1×K×(D − C)
```

- **D 大 + K 大**（全库检索、多文件审计、长调研）→ 派 sub agent，主会话只收**简短结论**——保护主会话历史不膨胀（这才是省 Cache Read 的真正机制，不是省 sub agent 自己的注入）。
- **小工作 / 一两轮** → 主会话直接做，sub agent 起步价不值。

### 3. 拆会话规则

- 不同任务 / PR 用**独立会话**（`/clear` 或新开）。
- **禁止**把多个任务历史堆进一个会话——前缀雪球不可逆。
- 跨任务依赖写在 task 工件里传递，不靠会话上下文 carry。

### 4. dispatch_brief 提炼纪律

主会话派发 `trellis-implement` / `trellis-check`（ZCode：`jb-trellis-implement` / `jb-trellis-check`）**之前**，先写 `{task_dir}/dispatch_brief.md`（≤2K）：

```
# dispatch_brief: <PR 名 / 主题>
## 目标    （一句话 + 量化靶点）
## 改动项  （编号清单：文件 → 操作）
## 红线    （不碰什么 / 必保留什么）
## 验收    （验证命令 + 阈值）
```

- 提炼在**缓存命中侧**（主会话已有上下文，成本 ×0.1）完成——这是 sub agent 按需 pull 净收益的前提；否则只是把注入换成全价工具输出。
- 详细契约见 design.md；sub agent 优先读 brief + 文件指针，按需 Read 局部片段。

### 5. 工具调用批量并行

- **独立**的读 / 查 / grep 调用，合并到**同一轮并行**发出。
- agent loop 每轮全量重读前缀（Cache Read）——**轮数是乘数**：轮数减半 ≈ 前缀重读成本减半（CSV 实证 22 事件 / 18.2M，均摊 ~827K/事件）。
- 仅当后一调用依赖前一调用结果时才串行。