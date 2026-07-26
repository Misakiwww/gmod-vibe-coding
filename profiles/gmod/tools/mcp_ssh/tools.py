"""
Tool registry and handlers for the MCP SSH server.

Defines the schema for each tool and the dispatch function that
routes ``tools/call`` requests to the right handler.
"""

from __future__ import annotations

import logging
from typing import Any

from .session_manager import SessionManager, SessionError
from . import screen_helper, console_reader, file_transfer

logger = logging.getLogger(__name__)

# ------------------------------------------------------------------
# Tool schemas  (JSON Schema for input validation)
# ------------------------------------------------------------------

TOOL_DEFINITIONS: list[dict] = [
    {
        "name": "ssh_connect",
        "description": (
            "Establish a persistent SSH connection to a game server via "
            "OpenSSH ControlMaster.  Subsequent commands reuse the connection "
            "without re-authentication.  Alias must be defined in ~/.ssh/config."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "alias": {
                    "type": "string",
                    "description": "SSH host alias from ~/.ssh/config (e.g. testserver, prodserver)",
                    "enum": ["testserver", "prodserver"],
                },
                "timeout": {
                    "type": "integer",
                    "description": "Connection timeout in seconds",
                    "default": 30,
                },
            },
            "required": ["alias"],
        },
    },
    {
        "name": "ssh_disconnect",
        "description": "Close a persistent SSH session and its control socket.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Session ID returned by ssh_connect",
                },
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "ssh_exec",
        "description": (
            "Execute a shell command on the remote server through an "
            "established persistent SSH session.  The command runs on the "
            "remote shell, not inside srcds — use screen_send to interact "
            "with the game console."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Session ID returned by ssh_connect",
                },
                "command": {
                    "type": "string",
                    "description": "Shell command to execute on the remote server",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Command timeout in seconds (default 60)",
                    "default": 60,
                },
            },
            "required": ["session_id", "command"],
        },
    },
    {
        "name": "screen_send",
        "description": (
            "Inject a command into the srcds console via a GNU Screen session. "
            "Equivalent to typing a line into the game's server console. "
            "The command is followed by a newline (Enter key)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Session ID returned by ssh_connect",
                },
                "command": {
                    "type": "string",
                    "description": "Command to send to srcds (e.g. 'lua_run changeNow(...)', 'status', 'sv_cheats 1')",
                },
                "screen_name": {
                    "type": "string",
                    "description": "Screen session name (default: 'gmod' for test, check dynamically for prod)",
                    "default": "gmod",
                },
            },
            "required": ["session_id", "command"],
        },
    },
    {
        "name": "screen_buffer",
        "description": (
            "Read the visible content of a remote srcds screen session. "
            "Uses screen hardcopy to capture the current terminal buffer. "
            "Useful for reading srcds console output without connecting a "
            "full terminal."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Session ID returned by ssh_connect",
                },
                "screen_name": {
                    "type": "string",
                    "description": "Screen session name to read (default: 'gmod')",
                    "default": "gmod",
                },
                "max_lines": {
                    "type": "integer",
                    "description": "Maximum lines to read from the buffer tail",
                    "default": 200,
                },
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "screen_list",
        "description": (
            "List all active GNU Screen sessions on the remote server. "
            "Useful to discover the correct screen name before calling "
            "screen_send or screen_buffer, especially on the production "
            "server where the screen name is dynamic."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Session ID returned by ssh_connect",
                },
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "console_read",
        "description": (
            "Incrementally read the srcds console.log file from a tracked "
            "byte offset.  Each call returns only new content since the "
            "last read.  Use this to monitor server output, crash logs, "
            "and debug prints without re-reading the whole log file."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Session ID returned by ssh_connect",
                },
                "offset": {
                    "type": "integer",
                    "description": "Start reading from this byte offset. Omit to continue from last read position.",
                },
                "max_bytes": {
                    "type": "integer",
                    "description": "Maximum bytes to read (default 65536, max 262144)",
                    "default": 65536,
                },
                "alias": {
                    "type": "string",
                    "description": "Server alias (testserver/prodserver) to resolve default console.log path",
                    "enum": ["testserver", "prodserver"],
                },
                "console_path": {
                    "type": "string",
                    "description": "Explicit path to console.log (overrides alias-based default)",
                },
            },
            "required": ["session_id"],
        },
    },
    {
        "name": "upload_file",
        "description": (
            "Upload a local file or directory to the remote server using SCP "
            "through the established persistent SSH session.  Requires an "
            "active session (see ssh_connect).  Supports single files and "
            "directories (with recursive=true)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Session ID returned by ssh_connect",
                },
                "local_path": {
                    "type": "string",
                    "description": "Path to the local file or directory to upload",
                },
                "remote_path": {
                    "type": "string",
                    "description": "Destination path on the remote server (absolute POSIX path)",
                },
                "recursive": {
                    "type": "boolean",
                    "description": "If True, upload directories recursively",
                    "default": False,
                },
                "timeout": {
                    "type": "integer",
                    "description": "Operation timeout in seconds (default 120)",
                    "default": 120,
                },
            },
            "required": ["session_id", "local_path", "remote_path"],
        },
    },
    {
        "name": "download_file",
        "description": (
            "Download a remote file or directory to the local machine using "
            "SCP through the established persistent SSH session.  Requires "
            "an active session (see ssh_connect)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {
                    "type": "string",
                    "description": "Session ID returned by ssh_connect",
                },
                "remote_path": {
                    "type": "string",
                    "description": "Path on the remote server to download (absolute POSIX path)",
                },
                "local_path": {
                    "type": "string",
                    "description": "Local destination path",
                },
                "recursive": {
                    "type": "boolean",
                    "description": "If True, download directories recursively",
                    "default": False,
                },
                "timeout": {
                    "type": "integer",
                    "description": "Operation timeout in seconds (default 120)",
                    "default": 120,
                },
            },
            "required": ["session_id", "remote_path", "local_path"],
        },
    },
    {
        "name": "session_list",
        "description": "List all currently active SSH sessions.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
]

# ------------------------------------------------------------------
# Handler dispatch
# ------------------------------------------------------------------


def _call_ssh_connect(args: dict, mgr: SessionManager) -> dict:
    session_id = mgr.connect(args["alias"], timeout=args.get("timeout", 30))
    return {
        "session_id": session_id,
        "alias": args["alias"],
        "status": "connected",
    }


def _call_ssh_disconnect(args: dict, mgr: SessionManager) -> dict:
    return mgr.disconnect(args["session_id"])


def _call_ssh_exec(args: dict, mgr: SessionManager) -> dict:
    return mgr.exec(
        args["session_id"],
        args["command"],
        timeout=args.get("timeout", 60),
    )


def _call_screen_send(args: dict, mgr: SessionManager) -> dict:
    return screen_helper.screen_send(
        mgr,
        args["session_id"],
        args["command"],
        screen_name=args.get("screen_name", "gmod"),
    )


def _call_screen_buffer(args: dict, mgr: SessionManager) -> dict:
    return screen_helper.screen_buffer(
        mgr,
        args["session_id"],
        screen_name=args.get("screen_name", "gmod"),
        max_lines=args.get("max_lines", 200),
    )


def _call_screen_list(args: dict, mgr: SessionManager) -> dict:
    sessions = screen_helper.screen_list(mgr, args["session_id"])
    return {"sessions": sessions}


def _call_console_read(args: dict, mgr: SessionManager) -> dict:
    # Infer alias from session if not provided
    alias = args.get("alias")
    if not alias:
        for s in mgr.list_sessions():
            if s["session_id"] == args["session_id"]:
                alias = s.get("alias")
                break
    return console_reader.console_read(
        mgr,
        args["session_id"],
        offset=args.get("offset"),
        max_bytes=args.get("max_bytes", 65536),
        alias=alias,
        console_path=args.get("console_path"),
    )


def _call_session_list(args: dict, mgr: SessionManager) -> dict:
    return {"sessions": mgr.list_sessions()}


def _call_upload_file(args: dict, mgr: SessionManager) -> dict:
    return file_transfer.upload_file(
        mgr,
        args["session_id"],
        args["local_path"],
        args["remote_path"],
        timeout=args.get("timeout", 120),
        recursive=args.get("recursive", False),
    )


def _call_download_file(args: dict, mgr: SessionManager) -> dict:
    return file_transfer.download_file(
        mgr,
        args["session_id"],
        args["remote_path"],
        args["local_path"],
        timeout=args.get("timeout", 120),
        recursive=args.get("recursive", False),
    )


# Maps tool name -> handler
_HANDLERS: dict[str, callable] = {
    "ssh_connect": _call_ssh_connect,
    "ssh_disconnect": _call_ssh_disconnect,
    "ssh_exec": _call_ssh_exec,
    "screen_send": _call_screen_send,
    "screen_buffer": _call_screen_buffer,
    "screen_list": _call_screen_list,
    "console_read": _call_console_read,
    "session_list": _call_session_list,
    "upload_file": _call_upload_file,
    "download_file": _call_download_file,
}


def get_tool_definitions() -> list[dict]:
    """Return the list of tool definitions for ``tools/list``."""
    return TOOL_DEFINITIONS


def call_tool(name: str, arguments: dict, mgr: SessionManager) -> Any:
    """Dispatch a ``tools/call`` to the correct handler.

    Returns the result dict to be wrapped in a ``ToolResult`` content
    array (the caller handles that).
    """
    if name not in _HANDLERS:
        raise ValueError(f"Unknown tool: {name}")
    try:
        return _HANDLERS[name](arguments, mgr)
    except SessionError as e:
        raise ValueError(str(e))
