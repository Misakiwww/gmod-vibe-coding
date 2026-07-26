"""
Test MCP protocol correctness without actual SSH connections.

Mocks the current paramiko-backed SessionManager so no network
connection is attempted while the real session reuse and tool dispatch
paths still execute.
"""

from __future__ import annotations

import json
import sys
import unittest
from unittest.mock import MagicMock, patch

PROJECT_ROOT = __file__[: __file__.rfind("tools")]
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tools.mcp_ssh.mcpserver import McpServer


class _MockStream:
    """Paramiko-style stream with bytes and an exit-status channel."""

    def __init__(self, content="", exit_code=0):
        self._content = content.encode("utf-8")
        self.channel = MagicMock()
        self.channel.recv_exit_status.return_value = exit_code

    def read(self):
        return self._content


class McpProtocolTest(unittest.TestCase):
    """Verify MCP protocol + tool dispatch with mocked SSH."""

    # Map of command-substring → (stdout, stderr, returncode)
    CMD_RESPONSES: dict[str, tuple[str, str, int]] = {
        "screen -ls": (
            "There is a screen on:\n\t7025.gmod\t(Detached)\n1 Socket in /run/screen/S-testserver.\n",
            "", 0,
        ),
        "screen -S gmod -p 0 -X stuff": ("", "", 0),
        "hardcopy": ("", "", 0),
        "tail -n": (
            "hostname: My GMod Server\nmap: jb_lobby_v3\nplayers: 3 / 32\n",
            "", 0,
        ),
        "dd if=": (
            "Lua output line 1\nLua output line 2\n[MCP-MARKER]\n12345\n",
            "", 0,
        ),
    }

    def setUp(self):
        self.mock_transport = MagicMock()
        self.mock_transport.is_active.return_value = True
        self.mock_client = MagicMock()
        self.mock_client.get_transport.return_value = self.mock_transport
        self.mock_client.exec_command.side_effect = self._fake_exec_command

        self.establish_patcher = patch(
            "tools.mcp_ssh.session_manager.SessionManager._establish_client",
            return_value=self.mock_client,
        )
        self.mock_establish_client = self.establish_patcher.start()
        self.addCleanup(self.establish_patcher.stop)

        self.server = McpServer()

    def _fake_exec_command(self, command, timeout=60):
        """Dispatch mocked paramiko exec_command responses."""
        for pattern, (stdout, stderr, rc) in McpProtocolTest.CMD_RESPONSES.items():
            if pattern in command:
                return MagicMock(), _MockStream(stdout, rc), _MockStream(stderr, rc)

        return MagicMock(), _MockStream(), _MockStream()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _connect(self) -> str:
        """Call ssh_connect and return the session_id."""
        result = self.server._dispatch(
            "tools/call",
            {"name": "ssh_connect", "arguments": {"alias": "testserver"}},
            msg_id=999,
        )
        return json.loads(result["content"][0]["text"])["session_id"]

    # ------------------------------------------------------------------
    # Lifecycle tests
    # ------------------------------------------------------------------

    def test_initialize_returns_capabilities(self):
        """initialize should return protocol version and capabilities."""
        result = self.server._dispatch(
            "initialize",
            {"clientInfo": {"name": "test", "version": "1.0"}},
            msg_id=1,
        )
        self.assertEqual(result["protocolVersion"], "2025-03-26")
        self.assertIn("tools", result["capabilities"])
        self.assertEqual(result["serverInfo"]["name"], "mcp-ssh")

    def test_notification_initialized_returns_none(self):
        """notifications/initialized should return None (no response)."""
        self.server._initialized = True
        self.assertIsNone(
            self.server._dispatch("notifications/initialized", {}, None)
        )

    # ------------------------------------------------------------------
    # tools/list
    # ------------------------------------------------------------------

    def test_tools_list_returns_all_tools(self):
        """tools/list should list every registered tool."""
        self.server._initialized = True
        result = self.server._dispatch("tools/list", {}, msg_id=2)
        tool_names = {t["name"] for t in result["tools"]}
        expected = {
            "ssh_connect", "ssh_disconnect", "ssh_exec",
            "screen_send", "screen_buffer", "screen_list",
            "console_read", "session_list",
            "upload_file", "download_file",
        }
        self.assertEqual(tool_names, expected)

    def test_tools_list_each_has_schema(self):
        """Every tool should have a name, description, and inputSchema."""
        self.server._initialized = True
        result = self.server._dispatch("tools/list", {}, msg_id=2)
        for tool in result["tools"]:
            with self.subTest(tool=tool["name"]):
                self.assertIn("name", tool)
                self.assertIn("description", tool)
                self.assertIn("inputSchema", tool)
                self.assertIn("type", tool["inputSchema"])

    # ------------------------------------------------------------------
    # tools/call — session management
    # ------------------------------------------------------------------

    def test_ssh_connect_returns_session_id(self):
        """ssh_connect should allocate a session_id."""
        self.server._initialized = True
        sid = self._connect()
        self.assertIsNotNone(sid)
        self.assertIsInstance(sid, str)
        self.assertGreater(len(sid), 0)

    def test_ssh_connect_reuses_paramiko_client(self):
        """Connecting to the same alias twice should reuse one SSHClient."""
        self.server._initialized = True
        self._connect()
        self._connect()
        self.mock_establish_client.assert_called_once_with("testserver", 30)
        self.assertEqual(
            self.server.mgr._alias_clients["testserver"]["refcount"], 2
        )

    def test_session_list_returns_connected_sessions(self):
        """session_list should reflect active sessions."""
        self.server._initialized = True
        sid1 = self._connect()

        result = self.server._dispatch(
            "tools/call",
            {"name": "session_list", "arguments": {}},
            msg_id=10,
        )
        sessions = json.loads(result["content"][0]["text"])["sessions"]
        self.assertGreaterEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["alias"], "testserver")
        self.assertEqual(sessions[0]["session_id"], sid1)

    def test_ssh_disconnect_removes_session(self):
        """Disconnecting should remove the session from the listing."""
        self.server._initialized = True
        sid = self._connect()

        self.server._dispatch(
            "tools/call",
            {"name": "ssh_disconnect", "arguments": {"session_id": sid}},
            msg_id=11,
        )

        sessions = self.server.mgr.list_sessions()
        self.assertNotIn(sid, [s["session_id"] for s in sessions])

    # ------------------------------------------------------------------
    # tools/call — remote execution
    # ------------------------------------------------------------------

    def test_ssh_exec_returns_output(self):
        """ssh_exec should return stdout, stderr, exit_code."""
        self.server._initialized = True
        sid = self._connect()

        result = self.server._dispatch(
            "tools/call",
            {
                "name": "ssh_exec",
                "arguments": {"session_id": sid, "command": "echo hello"},
            },
            msg_id=20,
        )
        data = json.loads(result["content"][0]["text"])
        self.assertIn("exit_code", data)
        self.assertIn("stdout", data)
        self.assertIn("stderr", data)

    def test_ssh_exec_unknown_session_errors(self):
        """ssh_exec with a bad session_id should surface as ValueError."""
        self.server._initialized = True
        with self.assertRaises(ValueError) as ctx:
            self.server._dispatch(
                "tools/call",
                {
                    "name": "ssh_exec",
                    "arguments": {"session_id": "no-such-session", "command": "ls"},
                },
                msg_id=21,
            )
        self.assertIn("Session not found", str(ctx.exception))

    # ------------------------------------------------------------------
    # tools/call — screen helpers
    # ------------------------------------------------------------------

    def test_screen_list_parses_output(self):
        """screen_list should parse `screen -ls` into structured data."""
        self.server._initialized = True
        sid = self._connect()

        result = self.server._dispatch(
            "tools/call",
            {"name": "screen_list", "arguments": {"session_id": sid}},
            msg_id=30,
        )
        data = json.loads(result["content"][0]["text"])
        self.assertIn("sessions", data)
        # Our mock returns one screen named "gmod"
        if data["sessions"]:
            self.assertEqual(data["sessions"][0]["name"], "gmod")
            self.assertIn("pid", data["sessions"][0])
            self.assertIn("status", data["sessions"][0])

    def test_screen_send_returns_confirmation(self):
        """screen_send should echo back the command and screen name."""
        self.server._initialized = True
        sid = self._connect()

        result = self.server._dispatch(
            "tools/call",
            {
                "name": "screen_send",
                "arguments": {
                    "session_id": sid,
                    "command": "lua_run print('test')",
                },
            },
            msg_id=31,
        )
        data = json.loads(result["content"][0]["text"])
        self.assertEqual(data["sent"], "lua_run print('test')")
        self.assertEqual(data["screen"], "gmod")

    def test_screen_buffer_returns_content(self):
        """screen_buffer should return text from the hardcopy."""
        self.server._initialized = True
        sid = self._connect()

        result = self.server._dispatch(
            "tools/call",
            {
                "name": "screen_buffer",
                "arguments": {"session_id": sid},
            },
            msg_id=32,
        )
        data = json.loads(result["content"][0]["text"])
        self.assertIn("buffer", data)
        self.assertIn("players", data["buffer"])
        self.assertIn("lines", data)

    # ------------------------------------------------------------------
    # tools/call — console reader
    # ------------------------------------------------------------------

    def test_console_read_returns_content_and_offset(self):
        """console_read should return log content and new offset."""
        self.server._initialized = True
        sid = self._connect()

        result = self.server._dispatch(
            "tools/call",
            {
                "name": "console_read",
                "arguments": {"session_id": sid},
            },
            msg_id=40,
        )
        data = json.loads(result["content"][0]["text"])
        self.assertIn("content", data)
        self.assertIn("new_offset", data)
        self.assertIn("offset", data)
        self.assertIn("truncated", data)
        self.assertGreater(data["new_offset"], data["offset"])

    def test_console_read_with_offset(self):
        """console_read should accept explicit byte offset."""
        self.server._initialized = True
        sid = self._connect()

        result = self.server._dispatch(
            "tools/call",
            {
                "name": "console_read",
                "arguments": {"session_id": sid, "offset": 100},
            },
            msg_id=41,
        )
        data = json.loads(result["content"][0]["text"])
        self.assertEqual(data["offset"], 100)

    # ------------------------------------------------------------------
    # Error handling
    # ------------------------------------------------------------------

    def test_unknown_tool_errors(self):
        """Calling a nonexistent tool should raise ValueError."""
        self.server._initialized = True
        with self.assertRaises(ValueError) as ctx:
            self.server._dispatch(
                "tools/call",
                {"name": "nonexistent", "arguments": {}},
                msg_id=99,
            )
        self.assertIn("Unknown tool", str(ctx.exception))

    def test_not_initialized_blocks_tool_list(self):
        """tools/list before initialize should be blocked."""
        self.server._initialized = False
        with self.assertRaises(RuntimeError):
            self.server._dispatch("tools/list", {}, msg_id=1)

    # ------------------------------------------------------------------
    # Full workflow integration
    # ------------------------------------------------------------------

    def test_full_workflow(self):
        """Simulate a complete debug cycle."""
        self.server._initialized = True

        # 1. Connect
        sid = self._connect()

        # 2. List screens
        result = self.server._dispatch(
            "tools/call",
            {"name": "screen_list", "arguments": {"session_id": sid}},
            msg_id=50,
        )
        screens = json.loads(result["content"][0]["text"])["sessions"]
        screen_name = screens[0]["name"] if screens else "gmod"

        # 3. Send srcds commands
        for cmd in ("status", "lua_run print(1)"):
            self.server._dispatch(
                "tools/call",
                {
                    "name": "screen_send",
                    "arguments": {
                        "session_id": sid,
                        "command": cmd,
                        "screen_name": screen_name,
                    },
                },
                msg_id=51,
            )

        # 4. Read screen buffer
        result = self.server._dispatch(
            "tools/call",
            {
                "name": "screen_buffer",
                "arguments": {"session_id": sid, "screen_name": screen_name},
            },
            msg_id=52,
        )
        buffer_data = json.loads(result["content"][0]["text"])
        self.assertIn("buffer", buffer_data)

        # 5. Read console log
        result = self.server._dispatch(
            "tools/call",
            {
                "name": "console_read",
                "arguments": {"session_id": sid},
            },
            msg_id=53,
        )
        console_data = json.loads(result["content"][0]["text"])
        self.assertIn("content", console_data)
        self.assertIn("new_offset", console_data)

        # 6. Disconnect
        self.server._dispatch(
            "tools/call",
            {"name": "ssh_disconnect", "arguments": {"session_id": sid}},
            msg_id=54,
        )

        # 7. Verify no sessions remain
        sessions_left = self.server.mgr.list_sessions()
        self.assertEqual(len(sessions_left), 0)


if __name__ == "__main__":
    unittest.main()
