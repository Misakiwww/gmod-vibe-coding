# Channel Workflow — Codex/Claude 协作层

> 本页定义本仓库如何使用 `trellis channel`。它只覆盖 Codex 与 Claude provider。其它平台不在本规则范围内。

## 定位

`trellis channel` 是协作事件总线,不是任务状态机。

- 任务生命周期仍由 `python ./.trellis/scripts/task.py` 控制。
- Project guardrails (core-files / cross-file traps / review checklist) live in the project's guardrails guide; this skeleton ships a placeholder, filled per-project.
- Channel 事件日志可以证明流程发生过,不能单独证明实现正确。

## 默认权限

| 用途 | 默认状态 | 说明 |
|---|---:|---|
| research | 允许 | 只读调查,结论必须落盘到 task `research/` 或由主会话转写 |
| review | 允许 | 只读 G8 审阅建议,不得写 `review.md` |
| check | 允许 | 审阅 diff;小的机械修复可由 check agent 处理,判断性问题回主会话 |
| implement | 默认不推荐 | 仅 wrapper 强门禁通过后允许;Codex inline 仍由主会话实施 |

## Provider 范围

本仓库只支持:

- `claude`
- `codex`

通过本地 wrapper 调用时,其它 provider 直接拒绝。

## 阶段接入

### Phase 1.2 Research

可用 channel 做只读 research:

```bash
python ./.trellis/scripts/channel_task.py research <task> --provider claude
python ./.trellis/scripts/channel_task.py research <task> --provider codex
```

Research worker 输出只能作为材料。主会话必须把可复用结论写入 `{TASK_DIR}/research/*.md`。

### Phase 1.4 Review

可用 channel review 辅助 G8:

```bash
python ./.trellis/scripts/channel_task.py review <task> --provider claude
```

Review worker 只给 `APPROVE/REVISE` 建议。`review.md` 必须由主会话根据 G8 规则落盘。

### Phase 2.1 Implement

Channel implement 默认不作为 Codex inline 路径。只有以下条件同时满足,wrapper 才允许:

1. task `status` 为 `in_progress`
2. `implement.md` 存在
3. `review.md` 包含 `VERDICT: APPROVE`
4. 调用者显式运行 `channel_task.py implement`

即使 implement worker 完成,主会话仍必须执行 G4 对账和后续验证。

### Phase 2.2 / 3.1 Check

可用 channel check 作为额外审阅来源:

```bash
python ./.trellis/scripts/channel_task.py check <task> --provider claude
```

Check 输出不能替代:

- `git diff`
- `task.py reconcile`
- Lua lint/loadfile
- `task.py complete`
- 主会话最终裁决

## 事件日志边界

Channel raw messages 是 JSONL 事件流,适合程序调用:

- `seq` 做游标
- `kind` 区分 `message/done/error/killed/thread/context`
- `from/to/thread` 做过滤

但它不是完整审计:

- tool 参数可能被摘要
- stdout/stderr 不保证完整进入事件
- 模型内部推理不可见
- progress 事件可被隐藏或截断
- runtime 位于 `~/.trellis/channels/`,不随仓库同步

## 项目硬边界

Channel worker 必须遵守:

- 核心文件默认禁改（见项目 guardrails 指南的 core-files 列表）
- 跨文件陷阱与并发/计时器约定（见项目 guardrails 指南）
- 证据先于结论
- 改动预算与 diff 对账
- 语言/文件前缀约定（见项目 guardrails 指南）
- 实施硬约束（只改清单内文件，不做占位/简化实现）
- 审阅凭证落盘
- 删除审计
- 调试执行流证据

任何 channel 输出与这些规则冲突时,以项目 guardrails 指南和主会话裁决为准。

## 推荐调用入口

优先使用:

```bash
python ./.trellis/scripts/channel_task.py <command> <task>
```

不要直接手写长 `trellis channel spawn/send` 命令,除非是在调试 wrapper 本身。
