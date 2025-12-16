"""Per-user calendar persistence.

Stores plain JSON under data/users/<username>/calendar.json.
Designed to mirror the lightweight pattern of `server.storage.local_persistence`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Literal
import uuid

from .local_persistence import _user_dir, load_json, atomic_write_json

CalendarItemType = Literal["appointment", "reminder", "note"]


def _now_iso() -> str:
    # Always store timestamps in UTC ISO-8601 with Z
    return datetime.now(timezone.utc).isoformat()


def calendar_path(username: str, base_dir: Optional[Path] = None) -> Path:
    return _user_dir(username, base_dir) / "calendar.json"


def load_calendar(username: str, base_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    data = load_json(calendar_path(username, base_dir))
    return data if isinstance(data, list) else []


def save_calendar(username: str, items: List[Dict[str, Any]], base_dir: Optional[Path] = None) -> None:
    atomic_write_json(calendar_path(username, base_dir), items)


def create_item(
    username: str,
    *,
    item_type: CalendarItemType,
    title: str,
    start_at: Optional[str] = None,
    end_at: Optional[str] = None,
    remind_at: Optional[str] = None,
    description: str = "",
    created_by: str = "assistant",
    tags: Optional[List[str]] = None,
    base_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Create and persist a new calendar item."""
    item = {
        "id": str(uuid.uuid4()),
        "type": item_type,
        "title": title,
        "description": description,
        "start_at": start_at,
        "end_at": end_at,
        "remind_at": remind_at,
        "created_by": created_by,
        "tags": tags or [],
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }

    items = load_calendar(username, base_dir)
    items.append(item)
    save_calendar(username, items, base_dir)
    return item


def update_item(
    username: str,
    item_id: str,
    patch: Dict[str, Any],
    base_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Update a calendar item by id and persist."""
    items = load_calendar(username, base_dir)
    for i, item in enumerate(items):
        if item.get("id") == item_id:
            # Allow updating a controlled set of fields
            allowed = {
                "type",
                "title",
                "description",
                "start_at",
                "end_at",
                "remind_at",
                "tags",
            }
            for k, v in patch.items():
                if k in allowed:
                    item[k] = v
            item["updated_at"] = _now_iso()
            items[i] = item
            save_calendar(username, items, base_dir)
            return item
    raise KeyError(f"calendar item not found: {item_id}")


def delete_item(username: str, item_id: str, base_dir: Optional[Path] = None) -> bool:
    items = load_calendar(username, base_dir)
    new_items = [i for i in items if i.get("id") != item_id]
    if len(new_items) == len(items):
        return False
    save_calendar(username, new_items, base_dir)
    return True


def list_items(
    username: str,
    *,
    start: Optional[str] = None,
    end: Optional[str] = None,
    base_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """List items (optionally filter by start/end ISO timestamps).

    Filtering is best-effort and only considers items with `start_at`.
    """
    items = load_calendar(username, base_dir)
    if not start and not end:
        return items

    def _parse(s: Optional[str]) -> Optional[datetime]:
        if not s:
            return None
        try:
            # datetime.fromisoformat handles offsets; allow 'Z' too
            s2 = s.replace("Z", "+00:00")
            return datetime.fromisoformat(s2)
        except Exception:
            return None

    start_dt = _parse(start)
    end_dt = _parse(end)

    filtered: List[Dict[str, Any]] = []
    for item in items:
        item_start = _parse(item.get("start_at"))
        if item_start is None:
            # Notes/no-date reminders still appear if no filter
            continue
        if start_dt and item_start < start_dt:
            continue
        if end_dt and item_start > end_dt:
            continue
        filtered.append(item)

    return filtered
