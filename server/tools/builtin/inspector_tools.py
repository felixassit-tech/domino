"""Inspector tool(s).

These are meant to be deterministic, offline-friendly tools that emit a rich flyout payload.
"""

from __future__ import annotations

from typing import Any

from ..registry import tool_registry


@tool_registry.register(
    description="Show a structured snapshot of Felix runtime state (useful for debugging).",
    category="general",
)
async def inspect_runtime() -> dict[str, Any]:
    """Return a small structured snapshot and open the Inspector flyout."""

    # Keep this intentionally lightweight and deterministic (no network calls).
    # Anything heavier should be a separate tool.
    data = {
        "tool": "inspect_runtime",
        "notes": "This is a lightweight runtime snapshot. Add fields as needed.",
    }

    return {
        "text": "Opening the Inspector panel.",
        "flyout": {
            "moduleId": "plugin.inspector",
            "title": "Inspector",
            "payload": {
                "title": "Runtime snapshot",
                "data": data,
            },
            "focus": True,
            "replace": True,
        },
    }
