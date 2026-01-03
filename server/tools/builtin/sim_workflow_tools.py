"""Sim workflow tools.

These tools let Felix create/update/deploy/execute Sim workflows via Sim's local HTTP API.

Config:
- SIM_BASE_URL (default: http://localhost:3000)
- SIM_API_KEY (required)

Note: These tools assume you are running Sim locally.
"""

from __future__ import annotations

import os
from typing import Any, Optional

import httpx

from ..registry import tool_registry


def _sim_base_url() -> str:
    return os.getenv("SIM_BASE_URL", "http://localhost:3000").rstrip("/")


def _sim_api_key() -> str:
    api_key = os.getenv("SIM_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("SIM_API_KEY is not set")
    return api_key


def _headers() -> dict[str, str]:
    return {"X-API-Key": _sim_api_key(), "Content-Type": "application/json"}


async def _request(method: str, path: str, *, params: dict[str, Any] | None = None, json: Any = None):
    url = f"{_sim_base_url()}{path}"
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.request(method, url, headers=_headers(), params=params, json=json)

    # Sim usually returns JSON; fall back to text.
    if resp.status_code >= 400:
        try:
            payload = resp.json()
            message = payload.get("error") or payload.get("message") or str(payload)
        except Exception:
            message = resp.text
        raise RuntimeError(f"Sim API error {resp.status_code}: {message}")

    if resp.status_code == 204:
        return None

    try:
        return resp.json()
    except Exception:
        return resp.text


@tool_registry.register(
    description="Create an empty workflow in Sim (returns workflow id).",
    category="workflows",
    parameters={
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "Workflow name"},
            "description": {"type": "string", "description": "Workflow description"},
            "workspace_id": {"type": "string", "description": "Optional workspace ID"},
            "folder_id": {"type": "string", "description": "Optional folder ID (nullable in Sim)"},
            "color": {"type": "string", "description": "Optional color hex (Sim default #3972F6)"},
        },
        "required": ["name"],
    },
)
async def sim_create_workflow(
    name: str,
    description: str = "",
    workspace_id: Optional[str] = None,
    folder_id: Optional[str] = None,
    color: str = "#3972F6",
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": name,
        "description": description,
        "color": color,
    }
    if workspace_id:
        body["workspaceId"] = workspace_id
    # Sim accepts null; if omitted, it will default.
    if folder_id is not None:
        body["folderId"] = folder_id

    return await _request("POST", "/api/workflows", json=body)


@tool_registry.register(
    description="List workflows visible to the Sim API key (optionally by workspace).",
    category="workflows",
    parameters={
        "type": "object",
        "properties": {
            "workspace_id": {"type": "string", "description": "Optional workspace ID"},
        },
        "required": [],
    },
)
async def sim_list_workflows(workspace_id: Optional[str] = None) -> list[dict[str, Any]]:
    params = {"workspaceId": workspace_id} if workspace_id else None
    payload = await _request("GET", "/api/workflows", params=params)
    data = payload.get("data") if isinstance(payload, dict) else None
    return data if isinstance(data, list) else []


@tool_registry.register(
    description="Save full workflow state (blocks/edges/loops/parallels) to Sim.",
    category="workflows",
    parameters={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "string", "description": "Workflow id"},
            "state": {
                "type": "object",
                "description": "Workflow state: {blocks, edges, loops?, parallels?, variables?}",
            },
        },
        "required": ["workflow_id", "state"],
    },
)
async def sim_save_workflow_state(workflow_id: str, state: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(state, dict):
        raise ValueError("state must be an object")
    if "blocks" not in state or "edges" not in state:
        raise ValueError("state must include at least 'blocks' and 'edges'")

    return await _request("PUT", f"/api/workflows/{workflow_id}/state", json=state)


@tool_registry.register(
    description="Deploy a Sim workflow so it can be executed via API key.",
    category="workflows",
    parameters={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "string", "description": "Workflow id"},
        },
        "required": ["workflow_id"],
    },
)
async def sim_deploy_workflow(workflow_id: str) -> dict[str, Any]:
    return await _request("POST", f"/api/workflows/{workflow_id}/deploy")


@tool_registry.register(
    description="Execute a deployed Sim workflow (non-streaming) and return the JSON result.",
    category="workflows",
    parameters={
        "type": "object",
        "properties": {
            "workflow_id": {"type": "string", "description": "Workflow id"},
            "input": {
                "type": "object",
                "description": "Input object passed to the workflow (top-level fields)",
            },
            "selected_outputs": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Optional list like ['agent1.content']",
            },
        },
        "required": ["workflow_id", "input"],
    },
)
async def sim_execute_workflow(
    workflow_id: str,
    input: dict[str, Any],
    selected_outputs: Optional[list[str]] = None,
) -> dict[str, Any]:
    if not isinstance(input, dict):
        raise ValueError("input must be an object")

    body: dict[str, Any] = {**input, "stream": False}
    if selected_outputs:
        body["selectedOutputs"] = selected_outputs

    return await _request("POST", f"/api/workflows/{workflow_id}/execute", json=body)
