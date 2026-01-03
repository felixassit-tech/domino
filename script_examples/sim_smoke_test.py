"""Smoke test: Felix ↔ Sim workflow API integration.

Requires:
- Sim running (default: http://localhost:3000)
- `SIM_API_KEY` set in environment

Usage:
  SIM_API_KEY=... SIM_BASE_URL=http://localhost:3000 \
    /home/stacy/ass/felix/venv/bin/python script_examples/sim_smoke_test.py
"""

from __future__ import annotations

import os
import sys
import uuid
import sys
from pathlib import Path
def main() -> int:
    # Allow running this file directly without installing Felix as a package.
    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    os.environ.setdefault("SIM_BASE_URL", "http://localhost:3000")

    if not os.getenv("SIM_API_KEY"):
        print("ERROR: SIM_API_KEY is not set", file=sys.stderr)
        return 2

    # Import registers built-in tools.
    from server.tools.registry import tool_registry
    from server.tools.builtin import sim_workflow_tools  # noqa: F401
    from server.tools.builtin import sim_workflow_author_tools  # noqa: F401

    workflow_name = f"felix-smoke-{uuid.uuid4().hex[:8]}"

    print(f"Creating workflow: {workflow_name}")
    created = tool_registry.execute

    async def run():
        wf = await tool_registry.execute(
            "sim_create_workflow",
            name=workflow_name,
            description="Felix↔Sim smoke test",
        )
        workflow_id = wf.get("id") or wf.get("workflowId")
        if not workflow_id:
            raise RuntimeError(f"Unexpected create response: {wf}")

        print(f"Created workflow id: {workflow_id}")

        state = await tool_registry.execute(
            "sim_build_api_response_workflow_state",
            response_body={"ok": True, "source": "felix-smoke"},
            status=200,
        )

        print("Saving workflow state")
        await tool_registry.execute("sim_save_workflow_state", workflow_id=workflow_id, state=state)

        print("Deploying workflow")
        await tool_registry.execute("sim_deploy_workflow", workflow_id=workflow_id)

        print("Executing workflow")
        result = await tool_registry.execute(
            "sim_execute_workflow",
            workflow_id=workflow_id,
            input={"message": "hello"},
        )

        print("Execution result:")
        print(result)

        print("Listing workflows (sanity)")
        workflows = await tool_registry.execute("sim_list_workflows")
        print(f"Workflows visible: {len(workflows)}")

    import asyncio

    asyncio.run(run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
