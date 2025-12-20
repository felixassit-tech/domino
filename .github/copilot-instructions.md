# Felix (local realtime voice agent) — Copilot instructions

## Big picture
- FastAPI + WebSocket voice loop: browser streams **16kHz PCM16** → server does **VAD → STT → LLM (+tools) → TTS** with barge‑in. Entry: `server/main.py` (`/ws`, `lifespan()`).
- Audio state machine is session-driven (IDLE/LISTENING/PROCESSING/SPEAKING/INTERRUPTED). Core orchestration is in `server/audio/pipeline.py` (`AudioPipeline._process_speech`, `_handle_barge_in`).
- Frontend is vanilla ES modules (no build): `frontend/index.html` loads `frontend/static/app.module.js` (`VoiceAgentApp`). Legacy nomodule fallback exists in `frontend/static/app.js` + `frontend/static/audio.js`.
- Tools are first-class and stream back to the UI: define in `server/tools/registry.py` (`@tool_registry.register(...)`), execute via `server/tools/executor.py` (`ToolResult`, concurrency+timeouts). If a tool needs UI, return a `ToolResult.flyout` payload.
- Image generation is via embedded ComfyUI in `comfy/`; extend through `server/comfy_service.py` (don’t patch ComfyUI unless unavoidable).
- There’s a separate TypeScript subproject under `mcpart/` with its own lifecycle; don’t mix its deps/build with the Python server.

## Critical workflows (what devs actually run)
- Start/stop (creates venv, installs deps, checks Ollama/OpenMemory/MPD): `./run.sh` (or `./run.sh start|stop|restart|status`). Dev loop: `./run.sh --foreground --reload`.
- Playwright E2E: `package.json` scripts (`test`, `test:phase1`, `test:ui`), config `playwright.config.js`. Tests auto-start Felix via `tests/global-setup.js` (reuses an already-running server) and stop it via `tests/global-teardown.js`. Base URL: `FELIX_BASE_URL`.

## Project conventions (don’t fight these)
- Config is Pydantic `Settings` in `server/config.py` (supports `.env`). Prefer adding settings there over ad-hoc `os.getenv`.
- OpenMemory is part of the core stack (memory features + status light): `./run.sh` expects an OpenMemory backend on `http://localhost:8080` and will attempt to start it. Felix should still boot without it (degraded: memory features/tools unavailable).
- Auth is mixed-mode; don’t re-implement token parsing:
  - User routes: `require_auth_cookie()` / `get_current_user_from_cookie()` in `server/main.py` (cookie: `felix_session`).
  - Admin routes: `require_admin()` accepts `Authorization: Bearer …`, then `X-Admin-Token`, then `felix_session` cookie.
- UI plugin/flyout modules: server discovers `frontend/modules/<name>/module.json` and serves JS via `/modules`; UI hydrates tabs from `GET /api/ui/modules` (`VoiceAgentApp.loadUiModules()`), and per-user enablement persists at `data/users/<username>/ui_modules.json` via `server/storage/ui_modules_persistence.py`.
- Logging is `structlog` in `server/main.py`; log structured fields (`logger.info("event", key=value)`). Enable extra noise with `FELIX_DEBUG=1`.

## WebSocket “gotchas”
- Client sends **binary audio frames** where byte 0 is “TTS playing” flag and the rest is PCM; control messages are JSON with `type` fields (`start_listening`, `interrupt`, etc.). See `frontend/static/app.module.js` (`sendAudio`, `send`) and `server/main.py` (`websocket_endpoint()`).

## Status lights wiring
- The 3 header lights live in `frontend/index.html` (ids: `lightChat`, `lightStt`, `lightTts`) and are driven client-side by `VoiceAgentApp.initSubsystemStatus()` + `updateSubsystemDerivedStatus()` in `frontend/static/app.module.js` (Chat: WS open/close; STT/TTS: `handleStateChange()` + mic/mute events). Server health is exposed at `GET /health` (and `GET /api/admin/health` for the admin UI) in `server/main.py`.

## Concrete example (copy this pattern)
- Canonical flyout tool result: `server/tools/builtin/flyout_demo_tools.py` (`demo_flyout`) returns `{ text, flyout: { moduleId, title, payload, focus, replace } }`, which `server/main.py` forwards to the UI as a `type:"flyout"` WebSocket message.

## Where to change things first
- WebSocket routing, auth, module discovery: `server/main.py`.
- VAD/barge-in + pipeline flow: `server/audio/pipeline.py`.
- Tool wiring: `server/tools/*`.
- Frontend WS handling + flyouts: `frontend/static/app.module.js`.
																																																																																	