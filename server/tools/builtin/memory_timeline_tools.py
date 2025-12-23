# server/tools/builtin/memory_timeline_tools.py
"""Memory Timeline tools.

These are UI-first tools that return a flyout payload for the Memory Timeline plugin.
They work even in degraded mode (local JSON fallback).
"""

from __future__ import annotations

from typing import Optional

from ..registry import tool_registry
from ...memory.service import get_memory_store_resilient


@tool_registry.register(description="Search long-term memory and show results in the Memory Timeline flyout.")
async def memory_find(query: str, limit: Optional[int] = 10) -> dict:
    store = get_memory_store_resilient()
    # Tool invocation doesn't have a user token context today; use shared bucket.
    result = await store.search(username="default", query=query, limit=max(1, min(int(limit or 10), 25)))
    return {
        "text": f"Found {len(result.items)} memories for: {query!r}",
        "flyout": {
            "moduleId": "plugin.memory_timeline",
            "title": "Memory",
            "payload": {
                "prefill": query,
                "items": [i.to_dict() for i in result.items],
            },
            "focus": True,
            "replace": True,
        },
    }
