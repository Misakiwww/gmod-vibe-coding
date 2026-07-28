"""
Tests for command_filter.py — whitelist / blacklist command security.
"""

import sys
import unittest

PROJECT_ROOT = __file__[: __file__.rfind("tools")]
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tools.mcp_ssh.command_filter import CommandFilter, _BUILTIN_BLACKLIST


class CommandFilterTest(unittest.TestCase):

    def test_no_rules_allows_everything(self):
        f = CommandFilter()
        allowed, reason = f.check("rm -rf /")
        self.assertTrue(allowed)

    def test_whitelist_allows_matching(self):
        f = CommandFilter(whitelist=[r"^(ls|ps|echo)\b"])
        allowed, _ = f.check("ls -la")
        self.assertTrue(allowed)

    def test_whitelist_blocks_non_matching(self):
        f = CommandFilter(whitelist=[r"^(ls|ps|echo)\b"])
        allowed, reason = f.check("rm -rf /")
        self.assertFalse(allowed)
        self.assertIn("whitelist", reason.lower())

    def test_blacklist_blocks_matching(self):
        f = CommandFilter(blacklist=[r"rm\s+-rf"])
        allowed, reason = f.check("rm -rf /data")
        self.assertFalse(allowed)
        self.assertIn("blacklist", reason.lower())

    def test_blacklist_allows_non_matching(self):
        f = CommandFilter(blacklist=[r"rm\s+-rf"])
        allowed, _ = f.check("ls -la /data")
        self.assertTrue(allowed)

    def test_whitelist_then_blacklist(self):
        f = CommandFilter(
            whitelist=[r"^ls\b"],
            blacklist=[r"secret"],
        )
        # Matches whitelist, doesn't match blacklist
        allowed, _ = f.check("ls /home")
        self.assertTrue(allowed)
        # Matches whitelist but also blacklist
        allowed, reason = f.check("ls /secret")
        self.assertFalse(allowed)
        self.assertIn("blacklist", reason.lower())

    def test_has_rules_true_with_whitelist(self):
        f = CommandFilter(whitelist=[r"^ls"])
        self.assertTrue(f.has_rules)

    def test_has_rules_true_with_blacklist(self):
        f = CommandFilter(blacklist=[r"rm"])
        self.assertTrue(f.has_rules)

    def test_has_rules_false_empty(self):
        f = CommandFilter()
        self.assertFalse(f.has_rules)

    def test_case_insensitive_by_default(self):
        f = CommandFilter(whitelist=[r"^LS\b"])
        allowed, _ = f.check("ls -la")
        self.assertTrue(allowed)

    # --- Built-in blacklist ---

    def test_builtin_blocks_rm_rf_root(self):
        from tools.mcp_ssh.command_filter import default_filter
        f = default_filter()
        for cmd in ("rm -rf /", "rm -rf /var/log"):
            with self.subTest(cmd=cmd):
                allowed, _ = f.check(cmd)
                self.assertFalse(allowed)

    def test_builtin_blocks_fork_bomb(self):
        from tools.mcp_ssh.command_filter import default_filter
        f = default_filter()
        allowed, _ = f.check(":(){ :|:& };:")
        self.assertFalse(allowed)

    def test_builtin_does_not_block_normal_commands(self):
        from tools.mcp_ssh.command_filter import default_filter
        f = default_filter()
        for cmd in ("ls -la", "ps aux", "df -h", "echo hello"):
            with self.subTest(cmd=cmd):
                allowed, _ = f.check(cmd)
                self.assertTrue(allowed)

    def test_builtin_blacklist_has_entries(self):
        self.assertGreater(len(_BUILTIN_BLACKLIST), 5)


if __name__ == "__main__":
    unittest.main()
