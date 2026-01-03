"""Helpers for authoring Sim workflows.

These tools *do not* call Sim. They generate valid workflow `state` objects that can be
passed to `sim_save_workflow_state`.

Primary use-case: let Felix draft a workflow state (blocks/edges) without having to
hand-write the Sim schema.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Optional

from ..registry import tool_registry


def _new_id() -> str:
    return str(uuid.uuid4())


@tool_registry.register(
    description="Build a minimal Sim workflow state: API trigger → Response(JSON).",
    category="workflows",
    parameters={
        "type": "object",
        "properties": {
            "response_body": {
                "type": "object",
                "description": "JSON object returned by the Response block",
            },
            "status": {"type": "integer", "description": "HTTP status code", "default": 200},
            "headers": {
                "type": "object",
                "description": "Optional response headers (string values)",
            },
            "trigger_label": {
                "type": "string",
                "description": "Optional trigger block name",
                "default": "API Trigger",
            },
            "response_label": {
                "type": "string",
                "description": "Optional response block name",
                "default": "Response",
            },
        },
        "required": ["response_body"],
    },
)
async def sim_build_api_response_workflow_state(
    response_body: dict[str, Any],
    status: int = 200,
    headers: Optional[dict[str, str]] = None,
    trigger_label: str = "API Trigger",
    response_label: str = "Response",
) -> dict[str, Any]:
    """Return a workflow `state` dict compatible with Sim's `/api/workflows/{id}/state`.

    The state contains two blocks connected by one edge:
    - `api_trigger` (legacy API trigger)
    - `response` block in JSON mode
    """

    if not isinstance(response_body, dict):
        raise ValueError("response_body must be an object")

    trigger_id = _new_id()
    response_id = _new_id()

    header_rows = []
    if headers:
        if not isinstance(headers, dict) or any(not isinstance(k, str) for k in headers.keys()):
            raise ValueError("headers must be an object with string keys")
        for key, value in headers.items():
            header_rows.append([key, str(value)])

    return {
        "blocks": {
            trigger_id: {
                "id": trigger_id,
                "type": "api_trigger",
                "name": trigger_label,
                "position": {"x": 0, "y": 0},
                "subBlocks": {},
                "outputs": {},
                "enabled": True,
                "horizontalHandles": True,
            },
            response_id: {
                "id": response_id,
                "type": "response",
                "name": response_label,
                "position": {"x": 420, "y": 0},
                "subBlocks": {
                    "dataMode": {"id": "dataMode", "type": "dropdown", "value": "json"},
                    "data": {
                        "id": "data",
                        "type": "code",
                        "value": json.dumps(response_body),
                    },
                    "status": {"id": "status", "type": "short-input", "value": int(status)},
                    "headers": {"id": "headers", "type": "table", "value": header_rows},
                },
                "outputs": {},
                "enabled": True,
                "horizontalHandles": True,
            },
        },
        "edges": [
            {
                "id": f"e-{trigger_id[:8]}-{response_id[:8]}",
                "source": trigger_id,
                "target": response_id,
            }
        ],
        "loops": {},
        "parallels": {},
    }
