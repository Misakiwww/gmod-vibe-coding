#!/usr/bin/env python3
"""Config loader for the mapport CLI.

Stores CS:GO / CS:S VPK paths and an optional GMod maps directory in
a JSON config file.  The CLI looks up config in this order (first match
wins, later entries override earlier ones for individual keys):

1. ``./mapport.json`` in the current working directory or any parent
   directory (project-local override; commit-friendly).
2. User-global config:
     * Windows: ``%APPDATA%/mapport/config.json``
     * macOS:   ``~/Library/Application Support/mapport/config.json``
     * Linux:   ``~/.config/mapport/config.json``
3. Environment variables (``MAPPORT_CSGO_VPK``, ``MAPPORT_CSS_VPK``,
   ``MAPPORT_GMOD_MAPS_DIR``) — highest precedence.

Saving always writes to the user-global config unless an explicit path
is given.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any


CONFIG_KEYS = (
    "csgo_vpk",         # path to CS:GO pak01_dir.vpk
    "css_vpk",          # path to CS:S cstrike_pak_dir.vpk
    "gmod_maps_dir",    # optional GMod maps install dir for direct deploy
)

ENV_PREFIX = "MAPPORT_"

PROJECT_CONFIG_NAME = "mapport.json"


def _user_config_dir() -> Path:
    """Return the user-global config directory for mapport."""
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA")
        if base:
            return Path(base) / "mapport"
        return Path.home() / "AppData" / "Roaming" / "mapport"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "mapport"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "mapport"
    return Path.home() / ".config" / "mapport"


def user_config_path() -> Path:
    return _user_config_dir() / "config.json"


def find_project_config(start: Path | None = None) -> Path | None:
    """Walk up from *start* (default: cwd) looking for ``mapport.json``."""
    cur = (start or Path.cwd()).resolve()
    for d in (cur, *cur.parents):
        candidate = d / PROJECT_CONFIG_NAME
        if candidate.is_file():
            return candidate
    return None


def _load_json(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError) as exc:
        print(f"  WARNING: failed to read {path}: {exc}", file=sys.stderr)
    return {}


def load_config() -> dict[str, Any]:
    """Load and merge config from user, project, and env sources."""
    cfg: dict[str, Any] = {}

    # 1. user-global
    up = user_config_path()
    if up.is_file():
        cfg.update(_load_json(up))

    # 2. project-local (overrides user)
    pp = find_project_config()
    if pp is not None:
        cfg.update(_load_json(pp))

    # 3. env vars (override file)
    for key in CONFIG_KEYS:
        env_name = f"{ENV_PREFIX}{key.upper()}"
        if env_name in os.environ and os.environ[env_name]:
            cfg[key] = os.environ[env_name]

    return cfg


def save_user_config(cfg: dict[str, Any]) -> Path:
    """Write *cfg* to the user-global config file. Returns the path."""
    path = user_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    cleaned = {k: v for k, v in cfg.items() if k in CONFIG_KEYS and v}
    with path.open("w", encoding="utf-8") as f:
        json.dump(cleaned, f, indent=2, ensure_ascii=False, sort_keys=True)
        f.write("\n")
    return path


def require(cfg: dict[str, Any], key: str) -> str:
    """Return cfg[key] or raise SystemExit with a friendly message."""
    val = cfg.get(key)
    if not val:
        env_name = f"{ENV_PREFIX}{key.upper()}"
        print(
            f"Error: '{key}' is not set.  Configure it with one of:\n"
            f"  mapport config set {key} <path>\n"
            f"  export {env_name}=<path>\n"
            f"  add \"{key}\": \"<path>\" to {user_config_path()}",
            file=sys.stderr,
        )
        sys.exit(2)
    if not Path(val).exists():
        print(
            f"Error: '{key}' = {val!r} does not exist.",
            file=sys.stderr,
        )
        sys.exit(2)
    return val
