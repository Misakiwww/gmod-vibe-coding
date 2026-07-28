# MCP SSH Server

通过 MCP (Model Context Protocol) 提供持久 SSH 会话管理，用于 GMod 服务器的**实时后台交互**。

## 动机

现有工具（hotreload、server-sync）都是一次性 SSH 调用：

```bash
ssh testserver 'screen -S gmod -p 0 -X stuff "lua_run changeNow(...)\n"'
ssh prodserver tail -20 /data/my-prod-server/hotreload/daemon.log
```

每次操作都要重新 TCP 握手 + 密钥认证。且只能**单向注入**指令到 srcds，无法读取控制台输出。

本工具通过 **paramiko** 维护持久连接（2026-07-05 从 OpenSSH ControlMaster 迁移），支持：

- ✅ 持久连接：一次认证，多次复用，零延迟
- ✅ 双向交互：既能发指令到 srcds，也能读 screen buffer / console.log
- ✅ 增量日志：byte offset 跟踪，每次只读新内容
- ✅ 多会话：同时维护 test + prod 的连接

> **为何不用 OpenSSH ControlMaster**:Windows OpenSSH 8.6p1 架构性不支持 ControlMaster(unix domain socket 未实现,报 `getsockname failed: Not a socket`;实证 [PowerShell/Win32-OpenSSH#405](https://github.com/PowerShell/Win32-OpenSSH/issues/405))。Git SSH 9.7p1 的 ControlMaster 也不稳(复用挂死)。paramiko(纯 Python `SSHClient`+`Transport`)绕开系统 ssh.exe,跨平台一致。依赖:`pip install paramiko`。

## 架构

```
┌──────────────────────┐     JSON-RPC 2.0      ┌─────────────────────┐
│  MCP Client          │  ──────────────────→   │  mcp-ssh (Python)   │
│  (Claude Code, etc)  │  ←──────────────────   │  tools/mcp_ssh/     │
└──────────────────────┘     over stdio         └─────────────────────┘
                                                       │
                                          paramiko SSHClient + Transport
                                          (引用计数复用 ~/.ssh/config)
                                                       │
                                          ┌────────────┴────────────┐
                                          │  testserver:2244        │
                                          │  prodserver:2233        │
                                          │  202.189.4.129          │
                                          └─────────────────────────┘
```

## 工具列表

| 工具名 | 功能 | 输入参数 |
|--------|------|----------|
| `ssh_connect` | 建立持久 SSH 连接 | alias: testserver/prodserver |
| `ssh_disconnect` | 关闭持久连接 | session_id |
| `ssh_exec` | 远程执行 shell 命令 | session_id, command |
| `screen_send` | 向 srcds 控制台发指令 | session_id, command, screen_name |
| `screen_buffer` | 读 screen 可见缓冲区 | session_id, screen_name |
| `screen_list` | 列出远程 screen 会话 | session_id |
| `console_read` | 增量读 console.log | session_id, offset |
| `session_list` | 列出所有活跃会话 | — |

## 配置

### MCP 客户端配置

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

### 依赖

- Python 3.10+
- **paramiko**（`pip install paramiko`;纯 Python SSH 实现,跨平台）
- 已配置的 `~/.ssh/config`（含 `testserver` / `prodserver` 别名;paramiko 用 `SSHConfig` 解析）
- 远程服务器运行 GNU Screen 管理 srcds
- (无需系统 ssh.exe;paramiko 自带 SSH 协议实现)

## 使用示例

```python
# --- 用 MCP Inspector 测试 ---
# npx @modelcontextprotocol/inspector python -m tools.mcp_ssh.main

# --- 典型工作流 ---
# 1. 连接 test 服务器
# → ssh_connect(alias="testserver")
#   ← {"session_id": "a1b2c3", "alias": "testserver", "status": "connected"}

# 2. 查看 screen 会话
# → screen_list(session_id="a1b2c3")
#   ← {"sessions": [{"name": "gmod", "status": "detached"}]}

# 3. 发指令到 srcds
# → screen_send(session_id="a1b2c3", command="status")
#   ← {"sent": "status", "screen": "gmod"}

# 4. 读 srcds 输出
# → screen_buffer(session_id="a1b2c3")
#   ← {"buffer": "hostname: ... players: ...", "lines": 42}

# 5. 读日志
# → console_read(session_id="a1b2c3")
#   ← {"content": "Lua Error: ...", "new_offset": 12345}

# 6. 关闭
# → ssh_disconnect(session_id="a1b2c3")
```

## 相关文件

| 文件 | 说明 |
|------|------|
| `main.py` | 入口点，stdio 事件循环 |
| `mcpserver.py` | MCP JSON-RPC 协议实现 |
| `session_manager.py` | SSH 持久会话管理（paramiko `SSHClient` + 引用计数复用） |
| `tools.py` | 工具定义和 handler 分发 |
| `screen_helper.py` | GNU Screen 交互 |
| `console_reader.py` | console.log 增量读取 |
| `SKILL.md` | Agent skill 定义 |
