# Felix: Big 3 Features (v1)

This doc defines 3 major repo-native features to implement **without external paid APIs/subscriptions**.

## Feature 1 — Memory Timeline (OpenMemory-first, local fallback)

### Goal
Expose “what Felix knows” as a first-class UI: search + timeline + pin/forget + reuse-in-chat.

### Contract
- **Inputs**: user query string, filters, pagination
- **Outputs**: normalized memory items (id, text, time, source) + actions
- **Error modes**:
  - OpenMemory unavailable → automatically fall back to local store
  - auth enabled and user not logged in → 401

### Data model (normalized)
```json
{
  "id": "string",
  "text": "string",
  "created_at": "2025-12-18T18:51:40Z",
  "source": "tool|chat|import|system",
  "tags": ["string"],
  "pinned": false,
  "meta": {"any": "json"}
}
```

### Server endpoints
- `GET /api/memory/items?cursor=&limit=50&filter=`
- `POST /api/memory/search` body: `{ query, limit, cursor, filters }`
- `POST /api/memory/pin` body: `{ id, pinned: true|false }`
- `POST /api/memory/forget` body: `{ id }`

### Tooling
- Tool `memory_find(query, limit=10, filters=...)` → returns `ToolResult.flyout` listing results.
- Tool `memory_forget(id)` / `memory_pin(id, pinned)`.

### UI
- New module: `frontend/modules/memory-timeline/`
  - tab page: search box, timeline list (infinite scroll), filter chips
  - actions per item: Pin, Forget, “Use in chat” (sends a message)

### Storage strategy
- Adapter interface `MemoryStore`:
  - `list_items(user, cursor, limit, filters)`
  - `search(user, query, cursor, limit, filters)`
  - `pin(user, id, pinned)`
  - `forget(user, id)`
- Implementation order:
  1) OpenMemory store via its HTTP API (if reachable)
  2) Local JSON store at `data/users/<username>/memory.json`

---

## Feature 2 — Skill Builder (Tool Macros + Replay)

### Goal
Teach Felix repeatable “skills” from tool usage as **named macros** that can be replayed and iterated.

### Contract
- **Macro** = sequence of tool calls with parameter templates.
- Replay runs steps with timeouts and streams live progress back to UI.

### Data model
```json
{
  "id": "macro_...",
  "name": "string",
  "description": "string",
  "created_at": "...",
  "updated_at": "...",
  "steps": [
    {"tool": "get_weather", "args": {"location": "${location}"}},
    {"tool": "calendar_create", "args": {"title": "..."}}
  ],
  "defaults": {"location": "Seattle"}
}
```

### Server endpoints
- `GET /api/macros`
- `POST /api/macros` create
- `PUT /api/macros/{id}` update
- `DELETE /api/macros/{id}` delete
- `POST /api/macros/{id}/run` body: `{ inputs }` → streams status over WS as `type:"macro_progress"`

### Tooling
- `macro_save(name, steps, defaults, description)`
- `macro_list()`
- `macro_run(name_or_id, inputs)`

### UI
- New module `frontend/modules/macros/`
  - list macros
  - editor (JSON + form)
  - run panel: live step list with ✓/✗ and outputs

---

## Feature 3 — Podcast Mode (Episode planner + TTS queue + chapters)

### Goal
Generate longform, chaptered spoken content with player controls and show notes.

### Contract
- User provides a topic + optional constraints.
- Server produces: outline → chapters → queued TTS segments.
- Client can pause/skip chapters; barge-in interrupts.

### Data model
```json
{
  "episode_id": "ep_...",
  "topic": "string",
  "chapters": [
    {"id": "ch1", "title": "...", "summary": "...", "status": "queued|speaking|done"}
  ],
  "show_notes": {"bullets": ["..."], "sources": ["..."]}
}
```

### Server endpoints
- `POST /api/podcast/start` body: `{ topic, duration_minutes?, style? }`
- `POST /api/podcast/{episode_id}/pause`
- `POST /api/podcast/{episode_id}/resume`
- `POST /api/podcast/{episode_id}/skip` body: `{ chapter_id }`
- `GET /api/podcast/{episode_id}`

### WS events
- `podcast_state` updates (queue, current chapter)
- `podcast_show_notes` flyout

### UI
- New module `frontend/modules/podcast/`
  - episode controls
  - chapter list
  - show notes panel

---

## Implementation notes
- Prefer storing per-user data under `data/users/<username>/...` where auth is enabled.
- Use `ToolResult.flyout` for rich UIs; keep payloads small and paginated.
- All endpoints should be auth-checked (cookie session) where applicable.
