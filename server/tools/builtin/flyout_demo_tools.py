"""Flyout demo tool(s).

These tools are deterministic (no network calls) and exist purely to demo the canonical
"flyout" envelope end-to-end.

They intentionally return a structured dict with a `flyout` field so the WebSocket pipeline
can forward it to the client.
"""

from __future__ import annotations

from typing import Any, Literal

from ..registry import tool_registry


@tool_registry.register(
    description="Open the Flyout Demo panel with sample content (no LLM required).",
    category="general",
    parameters={
        "type": "object",
        "properties": {
            "variant": {
                "type": "string",
                "description": "Which demo variant to show: basic | replace | no_focus",
                "enum": ["basic", "replace", "no_focus"],
            }
        },
        "required": [],
    },
)
async def demo_flyout(variant: Literal["basic", "replace", "no_focus"] = "basic") -> dict[str, Any]:
    """Open the Flyout Demo plugin flyout."""

    base_payload: dict[str, Any] = {
        "title": "Flyout Demo",
        "data": {
            "tool": "demo_flyout",
            "variant": variant,
            "message": "Hello from a deterministic built-in tool.",
            "next": [
                "Try variant=replace to see replace behavior.",
                "Try variant=no_focus to open without stealing focus.",
            ],
        },
    }

    focus = variant != "no_focus"
    replace = variant in ("basic", "replace")

    return {
        "text": "Opening Flyout Demo.",
        "flyout": {
            "moduleId": "plugin.flyout_demo",
            "title": "Flyout Demo",
            "payload": base_payload,
            "focus": focus,
            "replace": replace,
        },
    }
