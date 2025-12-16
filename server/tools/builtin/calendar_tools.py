from __future__ import annotations

from typing import Any, Dict, Optional

from ..registry import tool_registry
from server.storage.calendar_persistence import (
    create_item,
    delete_item,
    list_items,
    update_item,
)


def _get_username(tool_context: Optional[dict]) -> str:
    # Tool execution context varies by backend; we support both.
    if not tool_context:
        return "default"
    return (
        tool_context.get("username")
        or tool_context.get("user")
        or tool_context.get("user_id")
        or "default"
    )


@tool_registry.register(
    name="calendar_list",
    description="List calendar items for the current user (optionally within a time window).",
)
def tool_calendar_list(
    *,
    tool_context: Optional[dict] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
) -> Dict[str, Any]:
    """List calendar items for the current user.

    Args:
        start: Optional ISO timestamp; return items that overlap [start, end].
        end: Optional ISO timestamp.
    """
    username = _get_username(tool_context)
    return {"items": list_items(username, start=start, end=end), "username": username}


@tool_registry.register(
    name="calendar_create",
    description="Create a calendar item for the current user (note/appointment/reminder).",
)
def tool_calendar_create(
    *,
    tool_context: Optional[dict] = None,
    type: str = "appointment",
    title: str,
    description: str = "",
    start_at: Optional[str] = None,
    end_at: Optional[str] = None,
    remind_at: Optional[str] = None,
    tags: Optional[list[str]] = None,
) -> Dict[str, Any]:
    """Create a calendar item for the current user."""
    username = _get_username(tool_context)
    item = create_item(
        username,
        item_type=type,
        title=title,
        description=description,
        start_at=start_at,
        end_at=end_at,
        remind_at=remind_at,
        created_by="llm",
        tags=tags or [],
    )
    return {"item": item}


@tool_registry.register(
    name="calendar_update",
    description="Update fields on an existing calendar item by id.",
)
def tool_calendar_update(
    *,
    tool_context: Optional[dict] = None,
    item_id: str,
    patch: Dict[str, Any],
) -> Dict[str, Any]:
    """Patch a calendar item (by id) for the current user."""
    username = _get_username(tool_context)
    item = update_item(username, item_id, patch)
    return {"item": item}


@tool_registry.register(
    name="calendar_delete",
    description="Delete a calendar item by id.",
)
def tool_calendar_delete(
    *,
    tool_context: Optional[dict] = None,
    item_id: str,
) -> Dict[str, Any]:
    """Delete a calendar item (by id) for the current user."""
    username = _get_username(tool_context)
    ok = delete_item(username, item_id)
    return {"success": ok}
