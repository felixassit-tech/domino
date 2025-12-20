# Felix Safety & Release Journal

This document is a **living safety journal** for Felix releases.
It answers: *what could go wrong, what we did about it, and what to double-check before shipping.*

## Scope

Felix is a local-first realtime voice agent:
- Browser streams audio to a FastAPI WebSocket (`/ws`) for **VAD → STT → LLM (+tools) → TTS**.
- Felix can run with optional/degraded subsystems (notably OpenMemory) but should keep the core loop stable.

## Safety principles

1) **Local-first by default**: store user data under `data/` on the machine running Felix.
2) **Fail closed on risky automation**: “macros” replay only a safe allowlist of tools.
3) **Degrade gracefully**: if a dependency partially fails (e.g., OpenMemory embeddings mismatch), the server should return non-500 responses and keep the UI responsive.
4) **Explainability**: automation features produce step-by-step logs so users can understand outcomes.

## Threat model (practical)

### External side-effects
**Risk:** Tools that hit the network, run shell commands, open arbitrary URLs, or change system state.

**Mitigation (today):**
- Skill Builder macros reject non-allowed tools at save-time and block them at run-time.
- Allowlist is conservative and can only be expanded intentionally via `.env` (`macro_allowed_tools`).

**Residual risk:**
- Individual tools (e.g., music/calendar) can have side effects even if “local”. Keep them off the macro allowlist unless explicitly reviewed.

### Prompt injection / tool abuse
**Risk:** Model output attempts to trigger unsafe tools or smuggle arguments.

**Mitigation (today):**
- Macro runner only executes tools present in its allowlist; all steps are validated.
- Admin routes are protected via `require_admin()` (mixed-mode auth).

### Privacy & data handling
**Risk:** Sensitive content written to disk, leaked via logs, or sent to remote LLM backends.

**Mitigation (today):**
- Data persistence is under `data/users/<username>/...`.
- Auth mode influences user bucket selection; anonymous requests isolate to `anonymous`.
- This repo supports multiple LLM backends; safe deployment depends on choosing a backend aligned with privacy expectations.

**Operator checklist:**
- Treat `data/` and `/tmp/felix-uvicorn.log` as sensitive.
- Decide whether Ollama/LM Studio/OpenAI-compatible endpoints are local vs remote.

## Feature safety notes (release journal)

### Memory Timeline (OpenMemory-first, resilient fallback)
- Server APIs: `POST /api/memory/search`, `/api/memory/pin`, `/api/memory/forget`
- Backend selector: `server/memory/service.py` uses OpenMemory when available, but wraps it in a resilient fallback.

**Known failure mode addressed:**
- OpenMemory attempting embeddings via `http://localhost:11434/api/embeddings` returning 404.
- Mitigation: log a warning (`memory_store_primary_failed`) and fall back to `LocalJsonMemoryStore` instead of returning 500.

**Local seed behavior:**
- First-time fallback store shows a seed item so the UI isn’t empty.
- If a user deletes everything, we do **not** re-seed automatically.

### Skill Builder (Macros)
- Storage: `data/users/<username>/macros.json`
- APIs: `GET /api/macros`, `POST /api/macros`, `DELETE /api/macros/{id}`, `POST /api/macros/{id}/run`
- UI module: `frontend/modules/skill-macros/` (`plugin.skill_macros`)

**Safety contract:**
- Macros are deterministic, replayable tool sequences.
- Only allowlisted tools can be stored and executed.

**Config:**
- `.env`: `MACRO_ALLOWED_TOOLS="tool_a,tool_b"` (maps to `Settings.macro_allowed_tools`)

## Release checklist 📋

Before announcing a release/demo:
- [ ] Run unit tests (`pytest`) and E2E (`npm test`).
- [ ] Confirm Felix boots when OpenMemory is down or misconfigured (Memory Timeline should still return 200).
- [ ] Confirm macros reject disallowed tools (try saving `open_url`/`show_terminal`).
- [ ] Review logs for accidental sensitive dumps.
- [ ] Confirm auth mode alignment for the demo environment (`enable_auth`).

## Change log

### 2025-12-18
- Added Memory Timeline resilient fallback behavior and tests.
- Added Skill Builder macros (safe allowlist, storage, UI) and tests.
- Added this `SAFETY.md` as a release safety journal.

## Dev journal (working notes)

This section is intentionally lightweight: short bullets that capture “great ideas” and non-obvious decisions while building.

### 2025-12-18 — Podcast Mode (Feature 3) kickoff
- Identified the stable integration contract for queued TTS playback:
	- Server stays in `SessionState.SPEAKING` after sending audio.
	- Client sends `{"type":"playback_done"}` when finished; server returns to LISTENING.
	- Client marks microphone frames with a 1-byte `tts_playing` flag; server uses VAD during playback for barge-in.
- Design intent: implement Podcast Mode as a queue-based TTS “player” that reuses the existing TTS streaming + interrupt semantics.
- Constraint to preserve: barge-in must keep working exactly as today (no new cancellation mechanism).

### 2025-12-18 — Podcast Mode backend scaffold
- Added `server/podcast/` with:
	- `models.py`: `PodcastEpisode` + `PodcastSegment` + `PodcastPlaybackState`
	- `store.py`: local-first persistence to `data/users/<username>/podcast_mode.json`
	- `service.py`: convenience methods (queue episode, play/pause, skip)
- Intentional choice: keep “resume inside a segment” as a future feature (`segment_offset_chars` reserved but not used yet).

### 2025-12-18 — Podcast Mode API endpoints (initial)
- Added REST endpoints in `server/main.py` (local-first, no external APIs):
	- `GET /api/podcast/episodes` (episodes + playback snapshot)
	- `POST /api/podcast/episodes` (upsert episode)
	- `DELETE /api/podcast/episodes/{episode_id}`
	- `GET /api/podcast/playback`
	- `POST /api/podcast/queue` (choose episode + start_index)
	- `POST /api/podcast/play` / `POST /api/podcast/pause`
	- `POST /api/podcast/skip` (delta)
- Chosen auth bucket behavior: reuse `_memory_username_for_request(...)` so Podcast Mode follows Memory/Macros conventions.

### 2025-12-18 — Podcast Mode playback loop (first cut)
- Added a per-connection async playback loop (`_podcast_playback_loop` in `server/main.py`):
	- Streams one segment at a time using the existing `type:"audio"` base64 messages.
	- Waits for the browser’s `playback_done` signal between segments (uses an `asyncio.Event` per client).
	- If the user barges in (`Session.interrupt()`), Podcast Mode auto-pauses.
- Added WS control messages (meant for the new UI module):
	- `podcast_play`, `podcast_pause`, `podcast_skip`, `podcast_status_request`
- Extra fun: seeded a starter episode “Felix FM: Welcome to Podcast Mode” the first time a user opens Podcast Mode.

### 2025-12-18 — Podcast Mode flyout UI + API tests (ship-ready usability)
- Finished the new UI module:
	- `frontend/modules/podcast-mode/module.json` + `frontend/modules/podcast-mode/index.js`
	- Module id: `plugin.podcast_mode` (flyout)
	- UI features:
		- Episode list + quick actions: **Edit**, **Queue**
		- Episode editor: title/description + segments edited as JSON array
		- Playback controls: **Play / Pause / Skip** (WebSocket control messages)
		- Queue action uses REST (`POST /api/podcast/queue`) so users can stage playback before playing
- “Perks” / why this matters:
	- Makes Feature #3 actually demoable from the browser (no curl/python needed).
	- Keeps things local-first: episodes live in `data/users/<username>/podcast_mode.json`.
	- Preserves the existing TTS/barge-in contract (no risky new cancellation pathways).
- Added a focused pytest suite so this doesn’t get lost/regress:
	- `tests/test_podcast_mode_api.py`
	- Coverage:
		- Seeded demo episode appears on a fresh data dir
		- CRUD episode lifecycle (create/list/delete)
		- Playback state transitions through REST endpoints (queue/play/pause/skip)
		- Validation behavior (400/404 cases)
	- Test isolation: monkeypatches `settings.data_dir` to a `tmp_path` so real user data isn’t touched.

### Finish checklist (tomorrow)
Small polish items that will make Podcast Mode feel “first-class”:

1) Wire Podcast status updates into modules
	- Problem: module can send WS messages, but isn’t guaranteed to receive `podcast_status` unless the core app forwards it.
	- Fix (preferred): in `frontend/static/app.module.js`, when receiving `{type:"podcast_status"}`, dispatch:
		- `window.dispatchEvent(new CustomEvent('felix:podcast_status', { detail: msg }))`
	- Then the flyout can update progress lines live (it already listens for this event).

2) Standardize the module → WebSocket send hook
	- Problem: flyout currently uses `window.felixApp.send(...)` best-effort; the real global may differ.
	- Finish: expose a stable `window.felixApp` (or a small `ctx.sendWs(...)` helper) so modules don’t guess.

3) Nice-to-have demo sugar
	- Add a one-click “Generate demo episode” button (pure local data) to make first-time UX delightful.
	- Optional: show “Now playing: <segment title>” + simple progress (segment index / total).
