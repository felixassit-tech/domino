# VS Code multi-agent quickstart (Felix)

This repo works well with a small multi-agent setup: one agent focuses on frontend flyouts/UI, one on the FastAPI backend, and one on Playwright/QA.

## What you just got (workspace-local agents)
We added workspace-scoped agent profiles under:

- `.github/agents/felix-frontend.agent.md`
- `.github/agents/felix-backend.agent.md`
- `.github/agents/felix-qa.agent.md`

These are *instructions* for VS Code’s custom agents, not runtime code.

## Using built-in delegation (fastest)
1. Open **Chat** in VS Code.
2. Start working with your default agent in this workspace.
3. When you want a different agent to pick up a subtask:
   - Use **Continue in…** in the chat UI (Agent/Session controls), or
   - Type the agent selector supported by your VS Code build (for example `@cloud`) if enabled.

### A good split for Felix
- Frontend UI changes: selectors, flyouts, panels, styling → *Frontend agent*
- API endpoints, auth gating, config → *Backend agent*
- Playwright updates + running tests → *QA agent*

## Using custom agents (recommended workflow)
1. In Chat, open the **New Session** dropdown.
2. Choose **Configure Custom Agents** → **Use workspace agents** (wording varies by version).
3. Pick one of the `felix-*` agents.
4. Give it a tight task, for example:
   - “Update the calendar flyout UI; keep selectors stable for Playwright.”
   - “Add a new admin endpoint and gate it with `require_admin()`.”
   - “Update the Playwright smoke test for the new selector and run it.”

## A simple multi-agent loop (copy/paste prompts)
Use these as a practical recipe.

### 1) Frontend agent
“Remove the radial menu entry points and confirm Calendar is reachable via flyout tabs. Don’t touch server code.”

### 2) Backend agent
“Confirm `/api/ui/modules` returns Calendar as a built-in module and document the expected moduleId for the flyout tab.”

### 3) QA agent
“Update the calendar smoke test to open the flyout via a `.flyout-tab[data-flyout="calendar"]` selector and run that one test.”

## Tips that matter in this repo
- Flyout tabs are rendered dynamically (see `frontend/static/app.module.js`). Prefer stable `data-*` selectors.
- If auth is enabled, keep API/login flows deterministic in tests.
- When adding endpoints, reuse auth helpers from `server/main.py`.

## Troubleshooting
- If you don’t see workspace agents:
  - Ensure VS Code is up to date.
  - Ensure you’re signed into GitHub Copilot.
  - Make sure experimental/preview “agents” features are enabled if your build hides them behind a flag.
