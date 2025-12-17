# Felix (Voice Agent) – Copilot coding instructions

## Big picture
- This repo is primarily a **local, realtime voice assistant**: browser UI streams 16kHz PCM audio over **WebSocket** to a **FastAPI** server which runs VAD → STT → LLM(+tools) → TTS with barge‑in.
- Main entrypoint: `server/main.py` (FastAPI app + websocket + state machine + admin telemetry buffers).
- Web UI is **vanilla HTML/JS** served by the FastAPI app (see `frontend/` and static assets).
- Image generation is integrated via an **embedded ComfyUI** checkout in `comfy/` and a thin subprocess wrapper in `server/comfy_service.py`.
- There’s also a separate TypeScript MCP server project under `mcpart/` (treat it as a sibling project with its own scripts/deps).

## Developer workflows (what to run)
- Preferred local start (creates venv, installs deps, checks Ollama/OpenMemory/MPD): `./run.sh` (or `./run.sh --foreground --reload`).
- Alternate launcher that opens a Chromium “app window”: `./launch.sh`.
- Python deps are top-level: `requirements.txt` (the ComfyUI subtree has its own deps/config).
- Playwright tests live in `tests/` and run via `package.json` scripts; config is `playwright.config.js` (defaults `FELIX_BASE_URL=http://localhost:8000`).

## Conventions & patterns to follow
- Configuration is via Pydantic settings in `server/config.py` (env-driven; `.env` supported). Prefer adding new settings there rather than ad-hoc `os.getenv` calls.
- Auth/admin is **mixed-mode** and easy to break if you bypass helpers:
	- Gate user pages/APIs with `require_auth_cookie()` / `get_current_user_from_cookie()` (see `server/main.py`). This relies on the auth manager’s cookie session (`felix_session`).
	- Tokens are validated via `get_auth_manager().validate_token(...)` and admin checks via `get_auth_manager().is_admin(...)` (see `server/main.py`).
	- Gate admin endpoints with `require_admin()` (see `server/main.py`). When `settings.enable_auth=True`, it accepts (in order) `Authorization: Bearer <token>`, then `X-Admin-Token`, then the `felix_session` cookie. When auth is off, it falls back to `settings.admin_token`.
	- When adding new endpoints, don’t re-implement token parsing—use `_resolve_auth_token()` / `require_admin()` so the accepted auth modes stay consistent.
- Tools are first-class:
	- Register with `server/tools/registry.py` (`@tool_registry.register(...)`), and execution results flow through `server/tools/executor.py` (`ToolResult`).
	- Tool handler can be sync or async; sync handlers run in a threadpool.
- Structured logging uses `structlog` (see `server/main.py`). Prefer adding fields (e.g. `logger.info("event", key=value)`) over free-form strings.
- ComfyUI integration:
	- Don’t edit ComfyUI core unless required. Felix talks to it through `ComfyUIService` (subprocess + HTTP `/system_stats`, `/queue`, etc.).
	- If adding image-gen features, prefer extending `server/comfy_service.py` + Felix tools rather than patching `comfy/`.

## Where to look first
- Realtime audio/websocket pipeline + lifecycle hooks: `server/main.py` (look at `lifespan()` and websocket handling).
- Defaults & flags (auth, tracing, models): `server/config.py`.
- Tool discovery/execution: `server/tools/registry.py`, `server/tools/executor.py`.
- Frontend UI entry: `frontend/index.html` (no build step).
