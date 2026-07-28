"""
Command security filter — whitelist / blacklist.

Inspired by classfang/ssh-mcp-server.  All remote commands issued via
``ssh_exec`` / ``screen_send`` pass through this filter before reaching
the server shell.
"""

from __future__ import annotations

import re
import logging
from typing import Sequence

logger = logging.getLogger(__name__)


class CommandFilter:
    """Regex-based allow/deny filter for SSH commands.

    Args:
        whitelist: List of regex patterns.  If non-empty, *every*
            command must match at least one pattern to be allowed.
        blacklist: List of regex patterns.  Commands matching any
            pattern are rejected.

    If both are supplied, whitelist is checked first, then blacklist.
    """

    def __init__(
        self,
        whitelist: Sequence[str] | None = None,
        blacklist: Sequence[str] | None = None,
    ):
        self._whitelist = [re.compile(p, re.IGNORECASE) for p in (whitelist or [])]
        self._blacklist = [re.compile(p, re.IGNORECASE) for p in (blacklist or [])]

    @property
    def has_rules(self) -> bool:
        return bool(self._whitelist) or bool(self._blacklist)

    def check(self, command: str, context_hint: str = "") -> tuple[bool, str]:
        """Check whether *command* is allowed.

        Returns ``(allowed, reason)``.
        """
        # 1. Whitelist — if set, command must match at least one pattern
        if self._whitelist:
            if not any(p.search(command) for p in self._whitelist):
                logger.warning(
                    "Command blocked by whitelist%s: %.120r",
                    f" ({context_hint})" if context_hint else "",
                    command,
                )
                return False, _DENIED_WHITELIST

        # 2. Blacklist — if set, command must NOT match any pattern
        for p in self._blacklist:
            if p.search(command):
                logger.warning(
                    "Command blocked by blacklist%s: %.120r  (pattern: %s)",
                    f" ({context_hint})" if context_hint else "",
                    command,
                    p.pattern,
                )
                return False, f"Command matches blacklist pattern: {p.pattern}"

        return True, ""


# Built-in safe defaults (always-on, even without explicit config)
_BUILTIN_BLACKLIST = [
    # Destructive operations
    r"\brm\s+-rf\s+/",           # rm -rf /
    r"\brm\s+-rf\s+.*\s+/\b",   # rm -rf ... /
    r"\bdd\s+if=/dev/zero",       # dd if=/dev/zero of=...
    r"\bdd\s+if=/dev/urandom\s+of=",
    r":\(\)\s*\{",                # Fork bomb
    r"\bmkfs\.",                  # Formatting
    r"\bmkswap\b",
    # Shutdown / reboot
    r"\bshutdown\b",
    r"\breboot\b",
    r"\bpoweroff\b",
    r"\binit\s+0\b",
    r"\binit\s+6\b",
    # Modify SSH config (could lock us out)
    r"~/.ssh/",
    r"/etc/ssh/",
]

# Built-in safe whitelist (off by default; enabled with --whitelist)
_BUILTIN_WHITELIST: list[str] = []


def default_filter() -> CommandFilter:
    """Return a filter with the built-in blacklist only."""
    return CommandFilter(blacklist=_BUILTIN_BLACKLIST)


_DENIED_WHITELIST = "Command does not match any whitelist pattern"
