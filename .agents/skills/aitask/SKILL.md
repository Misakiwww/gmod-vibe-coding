---
name: aitask
description: "本地定时任务管理工具。当用户提到定时任务、cron、定时执行、每天/每小时跑、计划任务、自动化调度、周期性运行脚本、定期备份/同步/检查/清理、'让某个脚本定时跑'、'电脑关机后能不能补跑'、安排未来的任务，或需要让 AI 自己注册/查询/触发本地定时任务时使用。这是 AI 的定时能力层——通过 aitask CLI 注册任务到 Windows 任务计划程序，任务结果以 JSON 落本地供查询。即使没明说'aitask'，只要涉及本机周期性自动化就应触发。"
---

# aitask — AI 的本地定时任务层

通过 `aitask` CLI 注册和管理本机定时任务。底层是 Windows 任务计划程序（关机后自动补跑），所有命令输出 **JSON**，便于 AI 消费。

## 调用前：先确认工具可用

aitask 装在 `D:\tools\aitask\aitask.cmd`（固定路径）。**直接用完整路径调用最可靠**，不依赖 PATH 是否配置：

```bash
"D:/tools/aitask/aitask.cmd" list
```

先跑一次 `list` 确认工具正常（返回 JSON 即可）。若报"系统找不到路径"，说明工具未安装——告诉用户查阅 `D:\tools\aitask\README.md`。

> 注：本 skill 的命令示例统一简写为 `aitask`，实际调用时用完整路径 `D:\tools\aitask\aitask.cmd`。如果用户已把 `D:\tools\aitask` 加入 PATH，直接 `aitask` 也行。

## 权限模型（重要，影响你能做什么）

| 命令 | 需要管理员？ |
|------|-------------|
| `add` / `enable` / `disable` / `remove` | **是**（改任务计划程序） |
| `list` / `status` / `logs` / `next` / `run` | 否 |

如果当前终端不是管理员而用户要 `add/remove`，**先检测权限**再行动，不要盲目调用后才发现失败：

```bash
# PowerShell 检测（无输出=非管理员，True=管理员）
powershell -NoProfile -Command "(New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)"
```

非管理员时，明确告诉用户："注册/删除定时任务需要管理员权限，请在管理员终端重试，或我用查询类命令（list/status/logs）帮你确认现状。"

## 命令参考（全部 JSON 输出）

### `add` — 注册任务（需管理员）
```bash
aitask add --name <taskname> --cron "<expr>" --command "<cmd>" [--workdir <dir>]
```
- `--name`：仅 `[A-Za-z0-9._-]`，重名会报 `dup`
- `--cron`：标准 5 字段（分 时 日 月 周）或 `@daily`/`@hourly`/`@weekly`/`@monthly`/`@yearly`
- `--command`：要执行的命令（在 workdir 下用 `cmd /c` 调用）
- **复杂命令（含引号/特殊字符）用 `--from <spec.json>`**，避开 shell 引号陷阱：
  ```bash
  aitask add --from D:/tmp/spec.json
  ```
  spec.json：`{"name":"...","cron":"...","command":"...","workdir":"..."}`

成功输出：`{"ok":true,"action":"add","name":...,"cron":...,"kind":...,"next_run":...}`

### `list` — 所有任务概览（无需管理员）
```bash
aitask list
```
输出：`{"ok":true,"count":N,"tasks":[{name,cron,kind,enabled,last_status,last_run,next_run}]}`

`last_status` 取值：`success`/`failed`/`skipped`/`never`。这是快速了解全局健康度的入口。

### `status <name>` — 最近一次执行详情（无需管理员）
```bash
aitask status <taskname>
```
返回完整记录：`exit_code`、`duration_ms`、`status`、`stdout_tail`（末 30 行）、`stderr_tail`、`stdout_log`/`stderr_log`（完整日志路径）。
从未运行时 `last:null`。**判断任务是否正常，主要看这个。**

### `logs <name> --count <N>` — 历史执行（无需管理员）
```bash
aitask logs <taskname> --count 5
```
返回最近 N 次的精简记录（started_at/status/exit_code/duration/trigger/gate_reason/stderr_tail）。用于看趋势、找失败模式。

### `run <name>` — 立即手动执行并返回结果（无需管理员）
```bash
aitask run <taskname>
```
同步执行，返回当次的完整记录。**测试新任务时优先用它**，不用等到 cron 触发。

### `enable` / `disable <name>` — 启停（需管理员）
临时暂停任务用 `disable`，恢复用 `enable`。

### `remove <name>` — 删除（需管理员）
删除调度和任务定义，但**保留 runs/ 历史记录**供审计。

### `next` — 所有任务下次触发时间（无需管理员）
```bash
aitask next
```
按时间排序，告诉用户接下来哪个任务会跑。

## 输出使用规则

1. **所有命令都是 JSON**，解析 `ok` 字段判断成败。`ok:false` 时看 `error`（code）和 `message`。
2. **判断任务成败看 `status`**：`success`（exit 0）/`failed`（exit≠0）/`skipped`（被 gate 过滤，如月末任务在非月末触发）。
3. **`skipped` 不是错误**——它表示任务被正确评估但因条件不符跳过（如 `0 0 L * *` 月末任务在非月末跑）。向用户解释时别当成故障。
4. 报告任务状态时，引用 `started_at`、`exit_code`、`duration_ms`、`stderr_tail` 等具体字段，而不是泛泛说"跑过了"。
5. 失败排查：先 `status` 看 `stderr_tail` 和 `exit_code`；要看更久历史用 `logs`；要看完整输出读 `stdout_log`/`stderr_log` 路径的文件。

## 典型工作流

**用户："帮我每天凌晨2点备份 E:\proj 到 D:\backup"**
1. 确认管理员权限
2. 写备份脚本（或直接内联命令）
3. `aitask add --name daily-backup --cron "0 2 * * *" --command "<备份命令>" --workdir E:\proj`
4. `aitask run daily-backup` 立即验证一次
5. `aitask status daily-backup` 确认 success

**用户："我之前设的那个任务跑成功了吗？"**
1. `aitask list`（找到任务名和 last_status）
2. 对关心的任务 `aitask status <name>` 看详情
3. 失败的话用 `aitask logs <name> --count 5` 看是不是连续失败

**用户："把 X 脚本改成每小时跑"**
1. 如果任务已存在，先 `aitask remove <oldname>`（需管理员）再 `add`，或换新名
2. 注意 cron：每小时整点是 `0 * * * *`，每小时第 30 分钟是 `30 * * * *`

## cron 语法

详细语法表见 `references/cron-reference.md`。常用：
- `0 2 * * *` 每天 02:00
- `0 * * * *` 每小时整点
- `*/15 * * * *` 每 15 分钟
- `0 2 * * 1-5` 工作日 02:00
- `0 0 1 * *` 每月 1 号
- `@daily` / `@hourly` / `@weekly` / `@monthly`

**注意**：不支持同时限定 日 和 周（如 `0 0 1 * 1`），会报错——这是 Windows 触发器的限制，要求拆成两个任务。

## 边界

- 只用 `aitask` CLI，不直接调用 `schtasks` 或改任务计划程序
- aitask 工具本身**无后台进程**，调度全靠系统级任务计划程序，关机不漏（补跑靠 `StartWhenAvailable`）
- 注册的任务以 SYSTEM + 最高权限运行，无需用户登录
- 不要把 aitask 用于跨机器调度或需要常驻服务编排的复杂 DAG 场景——那是 Dagu/Cronicle 的领域
