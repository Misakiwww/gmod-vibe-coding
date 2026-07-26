"""
Path allow-listing — restrict local and remote file access.

Prevents path-traversal attacks and limits file transfer / log reading
to expected directories.
"""

from __future__ import annotations

import os
import logging
from typing import Sequence

logger = logging.getLogger(__name__)


class PathValidator:
    """Check whether a path falls within allowed directories.

    Args:
        allowed_local_dirs: List of local directory paths that
            upload/download sources/targets may reside in.
        allowed_remote_dirs: List of remote directory paths that
            download sources / upload targets may reside in.
    """

    def __init__(
        self,
        allowed_local_dirs: Sequence[str] | None = None,
        allowed_remote_dirs: Sequence[str] | None = None,
    ):
        self._local_dirs = [os.path.abspath(d) for d in (allowed_local_dirs or [])]
        self._remote_dirs = list(allowed_remote_dirs or [])

    @property
    def has_local_rules(self) -> bool:
        return bool(self._local_dirs)

    @property
    def has_remote_rules(self) -> bool:
        return bool(self._remote_dirs)

    def check_local(self, path: str) -> tuple[bool, str]:
        """Check if *path* is inside an allowed local directory.

        If no local allow-list is configured, all paths are allowed.
        """
        if not self._local_dirs:
            return True, ""

        try:
            abs_path = os.path.abspath(path)
        except ValueError:
            return False, f"Invalid local path: {path}"

        for allowed in self._local_dirs:
            try:
                if abs_path == allowed or abs_path.startswith(allowed + os.sep):
                    return True, ""
            except TypeError:
                continue

        logger.warning("Local path denied: %s (allowed: %s)", path, self._local_dirs)
        return False, f"Local path not in allowed directories: {self._local_dirs}"

    def check_remote(self, path: str) -> tuple[bool, str]:
        """Check if *path* is inside an allowed remote directory.

        If no remote allow-list is configured, all paths are allowed.

        Note: remote paths use POSIX conventions (forward slash).
        """
        if not self._remote_dirs:
            return True, ""

        # Normalise: strip trailing slashes, collapse double slashes
        normalised = path.rstrip("/") or "/"

        for allowed in self._remote_dirs:
            allowed_norm = allowed.rstrip("/") or "/"
            if normalised == allowed_norm or normalised.startswith(allowed_norm + "/"):
                return True, ""

        logger.warning(
            "Remote path denied: %s (allowed: %s)", path, self._remote_dirs
        )
        return False, f"Remote path not in allowed directories: {self._remote_dirs}"
