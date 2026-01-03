
# Domino (local realtime voice agent) — Copilot instructions

## Big picture (follow the data flow)
- Real-time voice loop: browser streams **16kHz PCM16** over WebSocket → server runs **VAD → STT → LLM (+tools) → TTS** with barge-in.
  - WebSocket endpoint + session manager: `server/main.py` (`@app.websocket("/ws")`, `websocket_endpoint`).
  - Pipeline/state machine implementation: `server/audio/pipeline.py` (`AudioPipeline._process_speech`, `_handle_barge_in`).
- Frontend is **vanilla ES modules, no build step**: `frontend/index.html` → `frontend/static/app.module.js` (`VoiceAgentApp`).

## Critical workflows (the ones devs actually use)
- Start/stop Domino (creates venv, installs deps, checks Ollama/OpenMemory/MPD): `./run.sh` (`start|stop|restart|status`).
  - Dev loop: `./run.sh --foreground --reload`.
- Playwright E2E (Node): root `package.json` scripts + `playwright.config.js`.
  - Harness: `tests/global-setup.js` chooses a free port, sets `DOMINO_PORT` + `DOMINO_BASE_URL` (and legacy aliases), and **reuses** an already-running server if reachable; `tests/global-teardown.js` only stops servers it spawned.

## Conventions that matter in this repo
- Settings live in Pydantic `Settings` (`server/config.py`, loads `.env`). Prefer adding settings there vs ad-hoc `os.getenv`.
- WebSocket protocol gotcha: client binary audio frames are `[1 byte ttsPlaying flag][PCM16 bytes...]`; control messages are JSON with `type` (e.g. `start_listening`, `interrupt`, `text_message`). See `frontend/static/app.module.js` and `server/main.py`.
- Do not create UI mockups, design comps, or UI redesign mockups unless the user explicitly asks/consents.
- Auth: session-cookie based.
  - User flows use cookie `domino_session` (server still accepts legacy `felix_session` for back-compat; see helpers + WS auth checks in `server/main.py`).
  - When `settings.enable_auth` is false, server behavior falls back to a shared "default" user bucket (see WS handlers in `server/main.py`).
- Tools:
  - Register via `server/tools/registry.py` (`tool_registry.register(...)` / `register_tool(...)`).
  - Execute w/ timeouts + limited concurrency via `server/tools/executor.py` (`ToolExecutor`, returns `ToolResult`).
  - UI integration: tools can emit flyouts; copy the pattern in `server/tools/builtin/flyout_demo_tools.py` and the WS forwarding in `server/main.py`.
- UI modules (flyout tabs): definitions under `frontend/modules/<name>/module.json`; UI hydrates from `GET /api/ui/modules` (`VoiceAgentApp.loadUiModules()`), and per-user enablement persists under `data/users/<username>/ui_modules.json`.
- Observability: `structlog` is the logging style in `server/main.py` (use structured fields like `logger.info("event", key=value)`). Toggle extra WS noise with `DOMINO_DEBUG=1` (legacy `FELIX_DEBUG=1` still works).

## VibeVoice integration (current direction)
- If/when `tts_engine=vibevoice` is used, treat VibeVoice as a **sidecar service** (separate process) and keep Domino free of heavy torch/transformers dependencies.

## “Change it here first” map
- WebSocket routing/state transitions, auth, module discovery: `server/main.py`.
- VAD + barge-in behavior: `server/audio/pipeline.py`.
- Frontend WS handling, flyouts, status lights: `frontend/static/app.module.js` + `frontend/index.html` (lights: `lightChat`, `lightStt`, `lightTts`).
- Embedded ComfyUI lives in `comfy/` (prefer extending via `server/comfy_service.py` rather than patching ComfyUI internals).
- `mcpart/` is a separate TypeScript subproject; don’t mix its deps with the Python server.
																																																																																	