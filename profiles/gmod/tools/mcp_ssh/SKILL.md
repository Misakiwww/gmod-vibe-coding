---
name: mcp-ssh
description: 通过 MCP 协议提供持久 SSH 会话管理，用于 GMod 服务器后台实时交互。涵盖建立 SSH 连接、远程执行命令、srcds 控制台指令注入、screen 缓冲区读取、console.log 增量跟踪。
---

# MCP SSH Server — SSH 持久会话管理

通过 **paramiko** 建立到 test/prod 服务器的持久 SSH 连接（`SSHClient`+`Transport` 进程内长连接,引用计数复用），避免每次操作重复认证。提供实时后台指令输入能力。

> **后端**：paramiko（2026-07-05 从 OpenSSH ControlMaster 迁移;Windows OpenSSH 架构性不支持 ControlMaster）。依赖 `pip install paramiko`,无需系统 ssh.exe。

## 启动方式

MCP 客户端配置（Claude Code / MCP Inspector）：

```json
{
  "mcpServers": {
    "mcp-ssh": {
      "command": "python",
      "args": ["-m", "tools.mcp_ssh.main"]
    }
  }
}
```

## 可用工具

### 会话管理

| 工具 | 描述 |
|------|------|
| `ssh_connect` | 建立持久 SSH 连接到服务器。alias: testserver / prodserver |
| `ssh_disconnect` | 关闭持久连接 |
| `session_list` | 查看所有活跃会话 |

### 远程执行

| 工具 | 描述 |
|------|------|
| `ssh_exec` | 在远程服务器执行 shell 命令（通过持久会话） |
| `screen_send` | 向 srcds 屏幕会话发送控制台指令（如 `lua_run ...`、`status`） |
| `screen_buffer` | 读取 screen 会话的可见缓冲区内容 |
| `screen_list` | 列出远程服务器上所有活跃 screen 会话 |

### 日志监控

| 工具 | 描述 |
|------|------|
| `console_read` | 增量读取 srcds console.log，支持 byte offset 跟踪 |

## 典型工作流

```
# 1. 连接
ssh_connect(alias="testserver")
→ session_id: "abc-123"

# 2. 查看 screen
screen_list(session_id="abc-123")
→ [{"name": "gmod", "status": "detached"}]

# 3. 发送 srcds 指令
screen_send(session_id="abc-123", command="status")
screen_send(session_id="abc-123", command="lua_run PrintTable(player.GetAll())")

# 4. 读取响应
screen_buffer(session_id="abc-123")
→ {"buffer": " ... srcds console output ... "}

# 5. 关闭
ssh_disconnect(session_id="abc-123")
```

## 触发条件

当用户需要：查看服务器状态、在 srcds 控制台输入指令、调试运行时问题、阅读日志、执行多步 SSH 操作时，自动加载本技能。
