# Flyout + Module System Plan (alpha → omega)

This document is written **for an LLM coding agent** (and humans) to implement an end‑to‑end, “plug/unplug” flyout/module system in Felix.

## 0) Current state (what exists today)

**Backend**
- Tools run via `server/tools/registry.py` + `server/tools/executor.py`.
- Tools can return a **structured dict**: `{ "text": "...", "flyout": {"type": "browser|code|terminal", "content": "..." } }`.
- `server/main.py` detects `result.result.get("flyout")` and emits a websocket message:
  - `{ type: "flyout", flyout_type, content }`
- Tools that already use this:
  - `server/tools/builtin/web_tools.py`: `open_url()`, `show_code()`, `show_terminal()`.

**Frontend**
- The UI includes a flyout shell in `frontend/index.html` (tabs include `browser`, `knowledge`, `code`, `terminal`, `preview`, `audio`, `history`, etc.).
- The websocket client (`frontend/static/app.module.js`) handles:
  - `case 'flyout': this.showInFlyout(message.flyout_type, message.content);`

**Gap**
- There is no formal “module” contract, discoverability, versioning, permissions, or consistent payload schema across flyouts.
- Some flyouts are “built-in UI panes” while others are tool-driven one-shot payloads.

The goal is to unify this into a real module system that is:
- **Discoverable** (modules declare themselves)
- **Configurable** (enable/disable per system or per user)
- **Safe** (permissions + sanitization + resource limits)
- **Testable** (unit + Playwright)

---

## 1) Desired outcome (what “alpha → omega” means)

### Alpha
- Tool-driven flyouts are reliable and consistent.
- There is a **single canonical flyout message schema**.
- Frontend can render at least: `browser`, `code`, `terminal` deterministically.

### Beta
- Flyouts become **named modules** with a manifest, and the UI renders by `moduleId`.
- Admin (and optionally per-user settings) can enable/disable modules.
- Modules can declare allowed actions and required permissions.

### Omega
- Modules are “plug/unplug”: drop in a module folder, it self-registers.
- Backend integrates module assets + API routes + tool registrations.
- Frontend loads module UI contributions (tabs/panels) dynamically.
- Versioned contracts, migration story, and compatibility checks.

---

## 2) Canonical contracts (do not improvise)

### 2.1 WebSocket message: `flyout`

**Current:**
```json
{ "type": "flyout", "flyout_type": "browser", "content": "https://…" }
```

**Target (canonical):**
```json
{
  "type": "flyout",
  "moduleId": "core.browser",
  "title": "Browser",
  "payload": { "url": "https://example.com" },
  "focus": true,
  "replace": true,
  "meta": {
    "tool": "open_url",
    "requestId": "...",
    "ts": 1730000000
  }
}
```

Rules:
- `moduleId` is the primary routing key (NOT `flyout_type`).
- `payload` must be JSON-serializable.
- `replace=true` means “replace current content for that module”; `replace=false` means “append/update”.
- `focus=true` means “open flyout panel + switch to that tab/module”.

Compatibility:
- During migration, the client should accept both:
  - legacy `{flyout_type, content}`
  - canonical `{moduleId, payload, ...}`

### 2.2 Tool return shape

**Current tools** return a dict with optional `flyout`.

**Target:** tools return either:
- plain string (legacy ok)
- structured dict:
```json
{
  "text": "short TTS-friendly string",
  "flyout": {
    "moduleId": "core.code",
    "title": "Code",
    "payload": {"language":"python","code":"..."},
    "focus": true,
    "replace": true
  }
}
```

Rules:
- `text` must be safe to speak.
- `flyout.payload` must be renderable without arbitrary HTML.

---

## 3) Module system design (plug/unplug)

### 3.1 What is a “module” in Felix?
A module is a unit that may contribute:
- **Frontend UI**: flyout tab/panel renderer
- **Backend**: optional API routes, websocket handlers
- **Tools**: tool registrations and integration helpers

### 3.2 Module layout (filesystem)
Proposed structure:
```
modules/
  core.browser/
    module.json
    frontend/
      panel.js
      panel.css
  core.code/
    module.json
    frontend/
      panel.js
```

Notes:
- In this phase, **modules are frontend-only**. Avoid backend `server.py` entrypoints.
- Backend remains responsible for emitting flyout messages and for all tool execution.

### 3.3 Module manifest (`module.json`)
```json
{
  "id": "core.browser",
  "name": "Browser",
  "version": "1.0.0",
  "entrypoints": {
    "frontend": "frontend/panel.js"
  },
  "flyout": {
    "tabTitle": "Browser",
    "icon": "browser",
    "defaultEnabled": true
  },
  "permissions": ["network:iframe"],
  "capabilities": ["flyout.render"],
  "schema": {
    "payload": {
      "type": "object",
      "properties": {"url": {"type": "string"}},
      "required": ["url"]
    }
  }
}
```

### 3.4 Backend “module catalog” + per-user enablement
Backend still scans `modules/**/module.json`, but **only to serve metadata/assets** and enforce enablement rules.

Responsibilities:
- Serve module manifests + static assets (JS/CSS) for the frontend loader.
- Store **per-user** enable/disable state.
- Enforce that a user can only activate modules they have enabled.

Per-user storage (proposed, align with existing `data/` patterns):
- Persist a JSON blob per user under the existing `data/users/` tree (preferred), e.g.:
  - `data/users/<username>/ui_modules.json`
- Shape:
```json
{
  "enabled": ["core.browser", "core.code"],
  "disabled": ["core.terminal"],
  "pinned": ["history", "audio"],
  "updatedAt": 1730000000
}
```

Important: built-in permanent flyouts (`history`, `audio`, `calendar`, `music`) are **always present** regardless of user config.

Constraints:
- Be explicit: **no `pip install` at runtime**, no remote downloads.
- For safety: modules run in-process initially (alpha/beta), but we design contracts so we can sandbox later.

### 3.5 Frontend module loader
- On connect, client fetches a module list from server (or receives it via websocket `hello`).
- Client builds flyout tabs dynamically from **user-enabled modules + permanent built-ins**.
- Each module must export a single factory:
  - `init({ api, dom, state })`
  - `render(payload)`
  - optional `dispose()`

---

## 4) Security + governance (don’t skip)

Non-negotiables:
- **No arbitrary HTML** in flyout payloads by default.
- `core.browser` must validate URLs (http/https only).
- `core.terminal` flyouts must be display-only; if commands are to be executed, they must go through explicit tools with confirmation.
- Max payload sizes (prevent megabyte spam over websocket).

Permissions model (start simple):
- Each module declares `permissions`.
- Server can deny module enablement if permissions are disallowed in settings.

---

## 5) Implementation milestones (punch list)

### A) Alpha: make flyouts reliable end-to-end
1. Define canonical flyout JSON schema (backend + frontend) and keep legacy support.
2. Update backend flyout emitter in `server/main.py`:
   - emit `{moduleId, payload, title, ...}`
   - generate `requestId` and attach tool name
3. Update frontend `showInFlyout()` routing:
   - accept `moduleId` and render via module registry
   - keep legacy `flyout_type` mapping to `core.*` moduleIds
4. Harden payload validation:
   - URL allowlist in browser flyout
   - code payload must include `language`, `code`
   - terminal payload is plain text only
5. Add Playwright tests:
   - trigger `open_url` tool and confirm iframe `src` updated
   - trigger `show_code` tool and confirm code block rendered

### B) Beta: module registry + enable/disable
6. Create “module catalog” service in server (scan filesystem + parse manifest).
  - This is **metadata + static asset serving only** (frontend-only plugins).
7. Add backend APIs (per-user):
  - `GET /api/ui/modules` → list available modules + which ones are enabled for the current user
  - `PUT /api/ui/modules/{id}` body: `{ "enabled": true|false }` → update current user
  - Optional admin API: `GET /api/admin/modules/users` to inspect per-user configs (read-only at first)
8. Persist per-user module enablement under `data/users/<username>/...`.
9. Frontend: build flyout tabs from `GET /api/ui/modules`.
10. Ensure permanent built-in flyouts stay pinned and cannot be removed:
   - `history`, `audio`, `calendar`, `music`

### C) Omega: true plug/unplug & developer ergonomics
11. Module SDK *without* an SDK:
  - document the 2–3 exported functions a module must provide and required manifest fields.
12. Add version negotiation (frontend-focused):
  - module declares `minClientVersion` (optional)
13. Add “module health”:
  - server reports manifest/asset load errors per module
  - UI surfaces failures in admin
14. Add deeper modules (frontend-only):
  - `gallery` (ComfyUI outputs viewer)
  - `preview` improvements (safe URL preview)
  - keep `calendar` built-in for now per decision
15. Full regression suite:
  - Playwright: toggling modules changes tabs and persists per-user
  - server tests: module discovery + per-user config persistence

---

## 6) “If you can code, you can make a module” quick recipe

1. Create `modules/my.feature/module.json`.
2. Add `frontend/panel.js` exporting `init()` and `render(payload)`.
3. Add `server.py` that registers any tools via `tool_registry.register(...)`.
4. Return flyouts from tools using:
```json
{"flyout":{"moduleId":"my.feature","payload":{...}}}
```

---

## 7) Open questions (answer before omega)

### 7.1 Decisions (locked in for this plan)
- **Enable/disable is per-user.** (Not global.)
- **No signing yet.** Assume local/trusted filesystem; we can add signing later.
- **Frontend-only plugins.** Modules are pluggable UI panels (JS/CSS + manifest). Backend integration remains in the main server.
- **Permanent built-ins (not pluggable yet):** `history`, `audio`, `calendar`, `music`.

### 7.2 Still-open follow-ups
- Should flyouts support streaming updates (progress/log tail) via `replace=false`?
- Do we need a second tier of “built-in but disable-able” vs “permanent”?

---

## 8) Single source of truth: lifecycle + message flow (end-to-end)

This section is the **stem-to-stern** sequence for how modules and flyouts work.

### 8.1 Boot + connect + module hydration sequence

Actors:
- Client: `frontend/static/app.module.js`
- Server: `server/main.py`
- Auth: `server/auth.py` (via helpers in `server/main.py`)
- Module catalog + per-user state: (to be implemented per this plan)

Sequence (Mermaid):
```mermaid
sequenceDiagram
  autonumber
  participant U as User
  participant C as Browser UI
  participant S as FastAPI (server/main.py)
  participant A as Auth Manager
  participant M as Module Catalog

  U->>C: Open /
  C->>S: GET / (serves frontend/index.html)
  C->>S: WebSocket connect (/ws)
  S->>A: resolve session from cookie (felix_session)
  A-->>S: user identity (or 401 if enable_auth)
  S-->>C: WS "hello" (server version, user info, permanent flyouts list)
  C->>S: GET /api/ui/modules
  S->>M: load manifests from modules/**/module.json
  S->>M: load per-user ui_modules.json
  M-->>S: {availableModules, enabledForUser, permanentBuiltins}
  S-->>C: JSON module list
  C->>C: Build flyout tabs (permanent + enabled modules)
  C->>S: (optional) PUT /api/ui/modules/{id} enabled=true/false
  S-->>C: 204 + updated module list
```

Required invariants:
- Permanent built-ins (`history`, `audio`, `calendar`, `music`) are always present.
- Enabled modules are **per-user**.
- Module assets are served locally by Felix; no remote fetching.

### 8.2 Flyout emission + rendering sequence (tool → flyout)

Actors:
- Tool code: e.g. `server/tools/builtin/web_tools.py`
- Tool runner: `server/tools/executor.py`
- WS router: `server/main.py`
- Client renderer: module registry (to be implemented) + `showInFlyout()`

Sequence (Mermaid):
```mermaid
sequenceDiagram
  autonumber
  participant C as Browser UI
  participant S as FastAPI (server/main.py)
  participant T as Tool Executor
  participant K as Tool Handler
  participant UI as Flyout Module Registry

  C->>S: WS {type:"text", text:"open example.com"}
  S->>T: execute(toolName,args)
  T->>K: call tool handler
  K-->>T: {text:"Opening...", flyout:{moduleId:"core.browser", payload:{url:"https://example.com"}}}
  T-->>S: ToolResult(success=true,result=dict)
  S-->>C: WS {type:"tool_result", tool:"open_url", result:"Opening..."}
  S-->>C: WS {type:"flyout", moduleId:"core.browser", title:"Browser", payload:{url:"https://example.com"}, focus:true, replace:true, meta:{tool:"open_url"}}
  C->>UI: route(moduleId)
  UI->>C: render payload in the browser flyout panel
```

Ordering rule:
- It’s okay to emit `tool_result` and `flyout` in either order, but the UI must be resilient.
- Preferred: emit `flyout` immediately when available so the user sees the “show me” response without waiting.

### 8.3 Canonical message contracts (copy/paste)

#### 8.3.1 `GET /api/ui/modules` (per-user)
Response shape:
```json
{
  "permanentBuiltins": ["history", "audio", "calendar", "music"],
  "modules": [
    {
      "id": "core.browser",
      "name": "Browser",
      "version": "1.0.0",
      "enabled": true,
      "defaultEnabled": true,
      "flyout": {"tabTitle": "Browser", "icon": "browser"},
      "assets": {"js": "/modules/core.browser/frontend/panel.js", "css": "/modules/core.browser/frontend/panel.css"}
    }
  ]
}
```

#### 8.3.2 WebSocket `flyout` (canonical)
```json
{
  "type": "flyout",
  "moduleId": "core.browser",
  "title": "Browser",
  "payload": {"url": "https://example.com"},
  "focus": true,
  "replace": true,
  "meta": {"tool": "open_url", "ts": 1730000000}
}
```

#### 8.3.3 Legacy compatibility shim
If the server emits the old shape:
```json
{"type":"flyout","flyout_type":"browser","content":"https://example.com"}
```
The client maps it as:
- `flyout_type:"browser"` → `moduleId:"core.browser"`, payload `{url: content}`
- `flyout_type:"code"` → `moduleId:"core.code"`, payload `{code: content}`
- `flyout_type:"terminal"` → `moduleId:"core.terminal"`, payload `{text: content}`

