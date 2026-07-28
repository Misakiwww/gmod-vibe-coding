"""
MCP (Model Context Protocol) server implementation.

Implements the JSON-RPC 2.0 based protocol that MCP clients (e.g. Claude
Code, MCP Inspector) use to discover and call tools.

Protocol reference: https://modelcontextprotocol.io
"""

from __future__ import annotations

import json
import sys
import logging
import traceback
from typing import Any

from .session_manager import SessionManager
from . import tools as tools_module

logger = logging.getLogger(__name__)

# Capabilities we advertise
_SERVER_INFO = {
    "name": "mcp-ssh",
    "version": "1.0.0",
}

_PROTOCOL_VERSION = "2025-03-26"


class McpServer:
    """MCP-over-stdio server that wraps an SSH session manager.

    Usage::

        server = McpServer()
        server.run()
    """

    def __init__(self, session_manager: SessionManager | None = None):
        self.mgr = session_manager or SessionManager()
        self._initialized = False

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def run(self):
        """Read JSON-RPC messages from stdin and write responses to stdout.

        Lines are newline-delimited JSON.  This is the standard MCP
        transport for subprocess-based servers.
        """
        logger.info("MCP SSH server starting (protocol: %s)", _PROTOCOL_VERSION)
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError as exc:
                self._send_error(None, -32700, f"Parse error: {exc}")
                continue

            # Notification (no id) — no response
            msg_id = message.get("id")
            method = message.get("method", "")
            params = message.get("params", {})

            try:
                response = self._dispatch(method, params, msg_id)
            except Exception as exc:
                logger.exception("Unhandled error dispatching %s", method)
                self._send_error(
                    msg_id, -32603,
                    f"Internal error: {exc}",
                    traceback.format_exc() if logger.isEnabledFor(logging.DEBUG) else None,
                )
                continue

            # Notifications have no id → no response
            if msg_id is not None and response is not None:
                self._send(msg_id, response)

    def shutdown(self):
        """Clean up all SSH sessions."""
        self.mgr.disconnect_all()

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------

    def _dispatch(self, method: str, params: dict, msg_id: Any):
        """Route a received method to its handler."""

        # --- Lifecycle ---
        if method == "initialize":
            client_info = params.get("clientInfo", {})
            logger.info(
                "Client connected: %s v%s",
                client_info.get("name", "?"),
                client_info.get("version", "?"),
            )
            self._initialized = True
            return {
                "protocolVersion": _PROTOCOL_VERSION,
                "capabilities": {
                    "tools": {},
                },
                "serverInfo": dict(_SERVER_INFO),
            }

        if method == "notifications/initialized":
            return None

        # Require initialized
        if not self._initialized and method not in ("initialize",):
            raise RuntimeError("Server not initialized")

        # --- Tools ---
        if method == "tools/list":
            return {
                "tools": tools_module.get_tool_definitions(),
            }

        if method == "tools/call":
            name = params.get("name", "")
            arguments = params.get("arguments", {})
            logger.info("Tool call: %s %s", name, arguments)
            result = tools_module.call_tool(name, arguments, self.mgr)
            return {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(result, ensure_ascii=False, indent=2),
                    }
                ],
            }

        # --- Shutdown / exit ---
        if method == "exit":
            self.shutdown()
            return None

        raise ValueError(f"Unknown method: {method}")

    # ------------------------------------------------------------------
    # Wire helpers
    # ------------------------------------------------------------------

    def _send(self, msg_id: Any, result: dict):
        """Write a success response."""
        payload = {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": result,
        }
        self._write_line(payload)

    def _send_error(self, msg_id: Any, code: int, message: str, data: str | None = None):
        """Write an error response."""
        err: dict = {"code": code, "message": message}
        if data is not None:
            err["data"] = data
        payload = {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": err,
        }
        self._write_line(payload)

    def _write_line(self, payload: dict):
        """JSON-encode and write a single line to stdout."""
        line = json.dumps(payload, ensure_ascii=False)
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
