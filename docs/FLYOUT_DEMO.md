# Flyout demo (no LLM required)

This repo supports **canonical flyouts**: tools can return a structured `flyout` envelope and the server will forward it to the browser as a `type: "flyout"` WebSocket message.

This guide shows how to demo that flow **without** depending on an external LLM backend (e.g. Ollama).

## What got added

- Plugin UI module: `frontend/modules/flyout-demo/`
  - Module id: `plugin.flyout_demo`
  - Renders the flyout payload + meta as formatted JSON.

- Built-in tool: `server/tools/builtin/flyout_demo_tools.py`
  - Tool name: `demo_flyout`
  - Returns `{ text, flyout: { moduleId, payload, title, focus, replace } }`

- Admin-only endpoint: `POST /api/admin/tools/execute`
  - Executes any registered tool deterministically (no LLM).

- Admin UI: `frontend/admin.html` now has a **Tools** tab to call the endpoint.

## Demo steps

1. Start Felix as usual (and open the main UI once so you’re logged in):
   - The normal launch scripts `run.sh` / `launch.sh` work.

2. Open the Admin dashboard:
   - `http://localhost:8000/admin.html`

3. Go to the **Tools** tab.

4. Run the tool:
   - Tool name: `demo_flyout`
   - Args:
     - `{"variant":"basic"}`
     - `{"variant":"replace"}`
     - `{"variant":"no_focus"}`

5. In the main UI (same browser session), you should see the **Flyout Demo** panel render via the plugin module.

## Notes

- The admin endpoint is protected by `require_admin()`.
- The plugin module is discovered automatically from `frontend/modules/<name>/module.json` and served via `/modules/...`.
