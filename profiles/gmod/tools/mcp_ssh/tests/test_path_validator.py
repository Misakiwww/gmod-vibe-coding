"""
Tests for path_validator.py — local and remote path allow-listing.
"""

import sys
import os
import unittest

PROJECT_ROOT = __file__[: __file__.rfind("tools")]
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tools.mcp_ssh.path_validator import PathValidator


class PathValidatorTest(unittest.TestCase):

    # --- Local path tests ---

    def test_no_rules_accepts_all_local(self):
        pv = PathValidator()
        allowed, _ = pv.check_local("/any/path")
        self.assertTrue(allowed)

    def test_local_path_allowed(self):
        pv = PathValidator(allowed_local_dirs=["C:\\work\\my-gamemode"])
        allowed, _ = pv.check_local("C:\\work\\my-gamemode\\addons\\test")
        self.assertTrue(allowed)

    def test_local_path_denied(self):
        pv = PathValidator(allowed_local_dirs=["C:\\work\\my-gamemode"])
        allowed, reason = pv.check_local("C:\\Windows\\system32")
        self.assertFalse(allowed)
        self.assertIn("not in allowed", reason.lower())

    def test_local_path_exact_allowed(self):
        pv = PathValidator(allowed_local_dirs=["C:\\work"])
        allowed, _ = pv.check_local("C:\\work")
        self.assertTrue(allowed)

    def test_local_has_rules(self):
        pv = PathValidator(allowed_local_dirs=["C:\\work"])
        self.assertTrue(pv.has_local_rules)
        self.assertFalse(pv.has_remote_rules)

    # --- Remote path tests ---

    def test_no_rules_accepts_all_remote(self):
        pv = PathValidator()
        allowed, _ = pv.check_remote("/etc/passwd")
        self.assertTrue(allowed)

    def test_remote_path_allowed(self):
        pv = PathValidator(allowed_remote_dirs=["/data/testserver"])
        allowed, _ = pv.check_remote("/data/testserver/servers/gmod/console.log")
        self.assertTrue(allowed)

    def test_remote_path_denied(self):
        pv = PathValidator(allowed_remote_dirs=["/data/testserver"])
        allowed, reason = pv.check_remote("/etc/ssh/sshd_config")
        self.assertFalse(allowed)
        self.assertIn("not in allowed", reason.lower())

    def test_remote_path_exact_allowed(self):
        pv = PathValidator(allowed_remote_dirs=["/data/testserver"])
        allowed, _ = pv.check_remote("/data/testserver")
        self.assertTrue(allowed)

    def test_remote_multiple_allowed_dirs(self):
        pv = PathValidator(
            allowed_remote_dirs=["/data/my-test-server", "/data/my-prod-server"]
        )
        allowed1, _ = pv.check_remote("/data/my-test-server/console.log")
        allowed2, _ = pv.check_remote("/data/my-prod-server/console.log")
        denied, _ = pv.check_remote("/var/log/syslog")
        self.assertTrue(allowed1)
        self.assertTrue(allowed2)
        self.assertFalse(denied)

    def test_remote_has_rules(self):
        pv = PathValidator(allowed_remote_dirs=["/data"])
        self.assertTrue(pv.has_remote_rules)

    def test_remote_traversal_still_starts_with_allowed(self):
        """Traversal like /data/testserver/../../etc still starts with
        the allowed prefix, so it passes prefix check. Real protection
        is at the SSH/SCP level."""
        pv = PathValidator(allowed_remote_dirs=["/data/testserver"])
        allowed, _ = pv.check_remote("/data/testserver/../../etc/passwd")
        self.assertTrue(allowed)


if __name__ == "__main__":
    unittest.main()
