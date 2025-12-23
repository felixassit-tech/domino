"""Per-user UI module enablement persistence.

Stores plain JSON under data/users/<username>/ui_modules.json.
Designed to mirror the lightweight pattern of `server.storage.local_persistence`.

File shape:
{
  "enabled": {
    "some.module.id": true,
    "other.module.id": false
  }
}

Notes:
- Missing file => defaults (empty overrides).
- Unknown module IDs may be stored (future-proofing); callers can ignore.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

from .local_persistence import _user_dir, load_json, atomic_write_json


def ui_modules_path(username: str, base_dir: Optional[Path] = None) -> Path:
    return _user_dir(username, base_dir) / "ui_modules.json"


def load_ui_modules(username: str, base_dir: Optional[Path] = None) -> Dict[str, Any]:
    data = load_json(ui_modules_path(username, base_dir))
    return data if isinstance(data, dict) else {}


def save_ui_modules(username: str, data: Dict[str, Any], base_dir: Optional[Path] = None) -> None:
    atomic_write_json(ui_modules_path(username, base_dir), data)


def set_module_enabled(
    username: str,
    module_id: str,
    enabled: bool,
    base_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    data = load_ui_modules(username, base_dir)
    enabled_map = data.get("enabled")
    if not isinstance(enabled_map, dict):
        enabled_map = {}
    enabled_map[module_id] = bool(enabled)
    data["enabled"] = enabled_map
    save_ui_modules(username, data, base_dir)
    return data
