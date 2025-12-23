from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional

import structlog

from ..tools.registry import tool_registry

logger = structlog.get_logger()


@dataclass
class MacroRunResult:
    ok: bool
    events: List[dict]


class MacroRunner:
    """Runs a macro step-by-step with a strict allowlist.

    Notes:
    - We deliberately *do not* allow dangerous tools like open_url/show_terminal/etc.
    - Macros are intended to be deterministic and replayable.
    """

    def __init__(self, allowed_tools: Optional[List[str]] = None):
        self.allowed_tools = set(allowed_tools or [])

    async def run(
        self,
        *,
        macro: dict,
        allow_tools: Optional[List[str]] = None,
        stop_on_error: bool = True,
    ) -> MacroRunResult:
        allow = set(allow_tools or [])
        if allow:
            effective_allow = allow
        else:
            effective_allow = set(self.allowed_tools)

        events: List[dict] = []
        steps = list(macro.get("steps") or [])
        events.append({"type": "started", "step_count": len(steps)})

        for idx, step in enumerate(steps):
            tool_name = str(step.get("tool") or "")
            title = step.get("title")
            args = dict(step.get("arguments") or {})

            events.append({"type": "step_started", "step_index": idx, "tool": tool_name, "title": title})

            if tool_name not in effective_allow:
                err = f"Tool not allowed in macro runner: {tool_name}"
                events.append({"type": "step_result", "step_index": idx, "tool": tool_name, "title": title, "success": False, "error": err})
                if stop_on_error:
                    events.append({"type": "completed", "ok": False})
                    return MacroRunResult(ok=False, events=events)
                continue

            tool = tool_registry.get_tool(tool_name)
            if not tool:
                err = f"Unknown tool: {tool_name}"
                events.append({"type": "step_result", "step_index": idx, "tool": tool_name, "title": title, "success": False, "error": err})
                if stop_on_error:
                    events.append({"type": "completed", "ok": False})
                    return MacroRunResult(ok=False, events=events)
                continue

            try:
                res = await tool.execute(**args)
                events.append({"type": "step_result", "step_index": idx, "tool": tool_name, "title": title, "success": True, "result": res})
            except Exception as e:
                logger.warning("macro_step_failed", tool=tool_name, error=str(e))
                events.append({"type": "step_result", "step_index": idx, "tool": tool_name, "title": title, "success": False, "error": str(e)})
                if stop_on_error:
                    events.append({"type": "completed", "ok": False})
                    return MacroRunResult(ok=False, events=events)

        events.append({"type": "completed", "ok": True})
        return MacroRunResult(ok=True, events=events)
