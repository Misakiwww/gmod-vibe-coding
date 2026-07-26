"""
MCP SSH Server — entry point.

Provides an MCP-over-stdio server that manages persistent SSH sessions
to your GMod game servers, with optional command security filtering
and file transfer capabilities.

Usage:

    python -m tools.mcp_ssh.main
    python -m tools.mcp_ssh.main --whitelist "^(ls|ps|status)\b"
    python -m tools.mcp_ssh.main --blacklist "rm\s+-rf"
    python -m tools.mcp_ssh.main --allowed-local-paths "<your-project-root>"

MCP client config:

    {
        "mcpServers": {
            "mcp-ssh": {
                "command": "python",
                "args": ["-m", "tools.mcp_ssh.main"]
            }
        }
    }
"""

from __future__ import annotations

import sys
import os
import argparse
import logging

from .mcpserver import McpServer
from .session_manager import SessionManager
from .command_filter import CommandFilter, _BUILTIN_BLACKLIST
from .path_validator import PathValidator


def _setup_logging(verbose: bool = False):
    """Configure logging to stderr (no interference with stdio MCP)."""
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="[mcp-ssh] %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="MCP SSH Server — persistent SSH session management",
    )

    # Security filtering
    parser.add_argument(
        "--whitelist",
        type=str,
        default="",
        help="Comma-separated regex patterns for command whitelist",
    )
    parser.add_argument(
        "--blacklist",
        type=str,
        default="",
        help="Comma-separated regex patterns for command blacklist (in addition to built-in)",
    )
    parser.add_argument(
        "--no-builtin-blacklist",
        action="store_true",
        default=False,
        help="Disable the built-in safety blacklist (not recommended)",
    )

    # Path restrictions
    parser.add_argument(
        "--allowed-local-paths",
        type=str,
        default="",
        help="Comma-separated list of allowed local directories for file transfers",
    )
    parser.add_argument(
        "--allowed-remote-paths",
        type=str,
        default="",
        help="Comma-separated list of allowed remote directories for file transfers",
    )

    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        default=False,
        help="Enable debug logging",
    )

    return parser.parse_args(argv)


def _split_csv(value: str) -> list[str]:
    """Split a comma-separated string, stripping whitespace."""
    return [s.strip() for s in value.split(",") if s.strip()]


def _resolve_paths(value: str) -> list[str]:
    """Resolve comma-separated paths, expanding env vars and user home."""
    result: list[str] = []
    for raw in _split_csv(value):
        expanded = os.path.expandvars(os.path.expanduser(raw))
        result.append(os.path.abspath(expanded))
    return result


def _build_filter(args: argparse.Namespace) -> CommandFilter:
    """Construct a CommandFilter from parsed args."""
    user_whitelist = _split_csv(args.whitelist) if args.whitelist else None
    user_blacklist = _split_csv(args.blacklist) if args.blacklist else None

    if args.no_builtin_blacklist:
        # User explicitly disabled built-in safety
        return CommandFilter(
            whitelist=user_whitelist,
            blacklist=user_blacklist,
        )

    if user_whitelist:
        # Whitelist mode: built-in blacklist is irrelevant (whitelist is restrictive)
        return CommandFilter(whitelist=user_whitelist, blacklist=user_blacklist)

    # Default: built-in blacklist + user additions
    merged_blacklist = list(_BUILTIN_BLACKLIST)
    if user_blacklist:
        merged_blacklist.extend(user_blacklist)
    return CommandFilter(whitelist=None, blacklist=merged_blacklist)


def main():
    args = _parse_args()
    _setup_logging(verbose=args.verbose)
    logger = logging.getLogger(__name__)

    # --- Build command filter ---
    cmd_filter = _build_filter(args)

    if cmd_filter.has_rules:
        wl = _split_csv(args.whitelist)
        bl = _split_csv(args.blacklist)
        if wl:
            logger.info("Command whitelist: %s", wl)
        # Report effective blacklist (including built-in)
        effective_bl = [p.pattern for p in cmd_filter._blacklist]
        if effective_bl:
            logger.info("Command blacklist: %d pattern(s) active", len(effective_bl))
            for p in effective_bl:
                logger.debug("  blacklist pattern: %s", p)

    # --- Path validator ---
    local_paths = _resolve_paths(args.allowed_local_paths) if args.allowed_local_paths else None
    remote_paths = _split_csv(args.allowed_remote_paths) if args.allowed_remote_paths else None

    path_validator = PathValidator(
        allowed_local_dirs=local_paths,
        allowed_remote_dirs=remote_paths,
    )

    if local_paths:
        logger.info("Local path restriction: %s", local_paths)
    if remote_paths:
        logger.info("Remote path restriction: %s", remote_paths)

    # --- Build session manager ---
    session_mgr = SessionManager(
        command_filter=cmd_filter,
        path_validator=path_validator,
    )

    # --- Start MCP server ---
    server = McpServer(session_manager=session_mgr)
    logger.info("MCP SSH Server starting ...")
    try:
        server.run()
    except KeyboardInterrupt:
        logger.info("Shutting down (SIGINT)")
    except BrokenPipeError:
        logger.info("stdin closed, shutting down")
    finally:
        server.shutdown()
        logger.info("Goodbye.")


if __name__ == "__main__":
    main()
