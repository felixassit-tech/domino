"""
Main FastAPI server for Voice Agent.
Production-ready with GPU acceleration.

⚠️ NOTE: If executing MERGE_INSTRUCTIONS_FOR_LLM.md, follow only that file.
Hardware-specific references in this file are for documentation only.
"""
import asyncio
import json
import os
import base64
from pathlib import Path
from typing import Optional
from contextlib import asynccontextmanager
import threading
import uuid
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
import time
from collections import deque
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.responses import RedirectResponse
from fastapi.responses import StreamingResponse
import httpx
import structlog

from .config import Settings, get_settings, settings
from .session import Session, SessionState
from .audio.vad import create_vad, SileroVAD
from .stt.whisper import get_stt  # faster-whisper with CUDA
from .llm.ollama import get_llm_client, list_models_for_backend
from .tts.piper_tts import get_tts, list_voices  # Piper local TTS
from .tools import tool_registry, tool_executor
from .tools.tutor.tutor import create_tool_tutor
from .tracing import init_tracing, get_tracer, start_stt_span, start_llm_span, start_tool_span, start_tts_span
from .auth import get_auth_manager
from .storage.local_persistence import (
    load_user_settings as load_local_settings,
    save_user_settings as save_local_settings,
    load_history as load_local_history,
    save_history as save_local_history,
)
from .storage.calendar_persistence import (
    create_item as calendar_create_item,
    update_item as calendar_update_item,
    delete_item as calendar_delete_item,
    list_items as calendar_list_items,
    load_calendar as calendar_load,
    save_calendar as calendar_save,
)
from .storage.ui_modules_persistence import load_ui_modules, set_module_enabled
from .comfy_service import initialize_comfy_service, shutdown_comfy_service, get_comfy_service

# Memory Timeline (OpenMemory-first, local fallback)
from .memory.service import get_memory_store_resilient, ensure_user_seed

# Skill Builder macros
from .macros.store import MacroStore
from .macros.runner import MacroRunner
from .macros.service import default_allowed_macro_tools

# Podcast Mode
from .podcast.service import PodcastService


def _atomic_write_json(path: Path, data: object) -> None:
    """Write JSON atomically (best effort)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + f".tmp.{uuid.uuid4().hex}")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)


# Configure structured logging
structlog.configure(
    processors=[
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.dev.ConsoleRenderer()
    ],
    wrapper_class=structlog.stdlib.BoundLogger,
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger()

# Optional debug logging (kept off by default to avoid noisy CLI/test output).
# Enable with FELIX_DEBUG=1
FELIX_DEBUG = os.getenv("FELIX_DEBUG", "0") not in ("", "0", "false", "False")


class AdminExecuteToolRequest(BaseModel):
    name: str
    arguments: dict = {}

# Admin telemetry buffers
ADMIN_EVENT_LIMIT = 200
ADMIN_LOG_LIMIT = 200
admin_events: deque[dict] = deque(maxlen=ADMIN_EVENT_LIMIT)
admin_logs: deque[dict] = deque(maxlen=ADMIN_LOG_LIMIT)

# Tool Tutor (optional)
tool_tutor = None


def record_event(event_type: str, **payload) -> None:
    admin_events.append({
        "type": event_type,
        "timestamp": time.time(),
        **payload,
    })


def record_log(level: str, message: str, **payload) -> None:
    admin_logs.append({
        "level": level,
        "message": message,
        "timestamp": time.time(),
        **payload,
    })


def require_admin(
    request: Request,
    token: str = Header(default=None, alias="X-Admin-Token"),
    authorization: Optional[str] = Header(default=None, alias="Authorization")
) -> None:
    # Mixed-mode admin protection. If multi-user auth is enabled, accept Bearer tokens
    if settings.enable_auth:
        # Accept, in order:
        #  1) Authorization: Bearer <token>
        #  2) X-Admin-Token: <token>
        #  3) Cookie felix_session (normal UI login)
        auth_token = _resolve_auth_token(request, authorization, token)
        if not auth_token:
            raise HTTPException(status_code=401, detail="Authentication required")

        username = get_auth_manager().validate_token(auth_token)
        if not username:
            raise HTTPException(status_code=401, detail="Invalid auth token")
        if not get_auth_manager().is_admin(username):
            raise HTTPException(status_code=403, detail="Admin privileges required")
        return
    else:
        if not settings.admin_token:
            raise HTTPException(status_code=401, detail="Admin access disabled")
        if token != settings.admin_token:
            raise HTTPException(status_code=401, detail="Invalid admin token")


def _extract_token_from_header(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    if authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1]
    return authorization


def _resolve_auth_token(
    request: Request,
    authorization: Optional[str],
    token: Optional[str]
) -> Optional[str]:
    token_value = _extract_token_from_header(authorization)
    if not token_value and token:
        token_value = token
    if not token_value:
        token_value = request.cookies.get("felix_session")
    return token_value


def get_current_user_from_cookie(
    request: Request,
    settings: Settings = Depends(get_settings)
) -> Optional[str]:
    if not settings.enable_auth:
        return None
    session = get_auth_manager().get_session_from_cookie(request)
    return session.username if session else None


def require_auth_cookie(
    request: Request,
    settings: Settings = Depends(get_settings)
) -> str:
    username = get_current_user_from_cookie(request, settings)
    if username is None and settings.enable_auth:
        raise HTTPException(status_code=401, detail="Authentication required")
    return username


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifecycle management."""
    logger.info("Starting Voice Agent server...")
    record_event("startup")
    
    # Initialize STT (faster-whisper with CUDA)
    logger.info("Loading Whisper model on CUDA GPU...")
    await get_stt()
    logger.info("Whisper ready", model=settings.whisper_model)
    
    # Initialize TTS (Piper)
    logger.info("Initializing Piper TTS...")
    get_tts()
    voices = list_voices()
    logger.info("Piper ready", voices=[v["id"] for v in voices])
    
    # Log registered tools
    tools = tool_registry.list_tools()
    logger.info("Registered tools", count=len(tools), tools=[t.name for t in tools])
    
    # Initialize OpenTelemetry tracing
    logger.info("Initializing tracing...")
    init_tracing(service_name="voice-agent")
    
    # Initialize ComfyUI service
    logger.info("Initializing ComfyUI service...")
    comfy_service = await initialize_comfy_service(auto_start=False)  # Don't auto-start, start on-demand
    if comfy_service:
        logger.info("ComfyUI service initialized", url=comfy_service.base_url)
    else:
        logger.warning("ComfyUI service not available (image generation tools will be disabled)")

    # Initialize Tool Tutor if enabled
    global tool_tutor
    try:
        if settings.enable_tool_tutor:
            tool_tutor = create_tool_tutor(
                settings=None,
                enabled=settings.enable_tool_tutor,
                data_dir=settings.data_dir,
                confidence_threshold=settings.tool_confidence_threshold,
                example_count=3,
                learning_enabled=True,
            )
        else:
            tool_tutor = None
    except Exception as e:
        logger.error("Failed to initialize tool_tutor", error=str(e))
        tool_tutor = None
    # Restore persisted sessions from disk (best effort)
    try:
        load_sessions_from_disk()
        logger.info("Loaded persisted sessions from disk", path=str(_sessions_file_path()))
    except Exception:
        logger.exception("Failed to load persisted sessions from disk")
    
    # Start background session persistence worker if configured
    session_persistence_task = None
    try:
        interval = getattr(settings, 'session_save_interval', 0)
        if isinstance(interval, int) and interval > 0:
            async def _session_persistence_worker():
                while True:
                    await asyncio.sleep(interval)
                    try:
                        await save_sessions_to_disk()
                    except Exception:
                        logger.exception("Background session saver failed")
            session_persistence_task = asyncio.create_task(_session_persistence_worker())
            logger.info("Started background session persistence", interval=interval)
    except Exception:
        logger.exception("Failed to start background session persistence")
    
    yield
    
    logger.info("Shutting down Voice Agent server...")
    record_event("shutdown")
    
    # Shutdown ComfyUI service
    if comfy_service:
        logger.info("Shutting down ComfyUI service...")
        await shutdown_comfy_service()
    # Cancel background session persistence task
    if session_persistence_task:
        try:
            session_persistence_task.cancel()
            await asyncio.wait([session_persistence_task], timeout=1.0)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            pass

    # Persist sessions before exit
    try:
        await save_sessions_to_disk()
    except Exception:
        logger.exception("Failed to save sessions on shutdown")


# Create FastAPI app
app = FastAPI(
    title="Voice Agent",
    description="Real-time voice assistant with barge-in support",
    lifespan=lifespan,
)

# Mount static files
frontend_path = Path(__file__).parent.parent / "frontend"
app.mount("/static", StaticFiles(directory=frontend_path / "static"), name="static")

# Frontend-only plugin modules (served as static files so the browser can import())
app.mount("/modules", StaticFiles(directory=frontend_path / "modules"), name="modules")

# Repo docs (markdown + reference docs). Useful for in-app help links.
docs_path = Path(__file__).parent.parent / "docs"
if docs_path.exists():
    app.mount("/docs", StaticFiles(directory=docs_path), name="docs")


@app.get("/")
async def index():
    """Serve the main page."""
    return FileResponse(frontend_path / "index.html")


@app.get("/admin.html")
async def admin() -> FileResponse:
    """Serve the admin dashboard."""
    return FileResponse(frontend_path / "admin.html")


@app.get("/manifest.json")
async def manifest():
    """Serve the PWA manifest."""
    return FileResponse(
        frontend_path / "manifest.json",
        media_type="application/manifest+json"
    )


@app.get("/sw.js")
async def service_worker():
    """Serve the service worker."""
    return FileResponse(
        frontend_path / "sw.js",
        media_type="application/javascript"
    )


@app.get("/api/history")
async def api_history(request: Request):
    """Return persisted chat history for the current browser session.

    The frontend History flyout shows this alongside its in-memory (browser) history.
    This is intentionally best-effort: if no history exists, return an empty list.
    """
    # Local history is keyed by the same browser/session id used by the websocket.
    # For the UI, we accept either the normal auth cookie or a raw client_id cookie.
    client_id = request.cookies.get("felix_session") or request.cookies.get("client_id")

    if not client_id:
        return {"messages": []}

    try:
        messages = load_local_history(client_id) or []
    except Exception:
        logger.exception("Failed to load local chat history", client_id=client_id)
        messages = []

    # Keep shape stable for the UI.
    if not isinstance(messages, list):
        messages = []
    return {"messages": messages}


@app.post("/api/session")
async def api_session_bootstrap(response: Response, request: Request):
    """Ensure the browser has a stable session id cookie.

    When auth is disabled, the frontend still needs a stable identifier so
    `/api/history` can load/save the correct `data/users/<id>/history.json`.

    Returns: {"client_id": "..."}
    """

    client_id = request.cookies.get("felix_session") or request.cookies.get("client_id")
    if not client_id:
        client_id = str(uuid.uuid4())[:8]

    # We set `client_id` as the lightweight session key used by history/settings.
    # (felix_session is reserved for the auth flow when enabled.)
    response.set_cookie(
        key="client_id",
        value=client_id,
        httponly=False,
        samesite="lax",
        secure=False,
        path="/",
        max_age=60 * 60 * 24 * 30,
    )
    return {"client_id": client_id}


@app.post("/api/history/new")
async def api_history_new(request: Request):
    """Archive the current chat session and start a fresh one.

    This is keyed off the same cookie as /api/history (felix_session or client_id).
    We archive both:
      1) the on-disk persisted history (data/users/<id>/history.json), and
      2) the active in-memory conversation history if a websocket session exists.

    Then we clear both histories.

    Returns: {"archived": bool, "archive_path": str | None}
    """

    client_id = request.cookies.get("felix_session") or request.cookies.get("client_id")
    if not client_id:
        raise HTTPException(status_code=401, detail="Missing session")

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe_id = "".join(ch for ch in client_id if ch.isalnum() or ch in ("-", "_")) or "session"

    archives_dir = Path(settings.data_dir).resolve() / "users" / safe_id / "archives"
    archive_file = archives_dir / f"history-{ts}.json"

    payload = {
        "archived_at": ts,
        "client_id": client_id,
        "persisted": [],
        "active_session": [],
    }

    archived = False
    archive_path: Optional[str] = None

    try:
        payload["persisted"] = load_local_history(client_id) or []
    except Exception:
        logger.exception("Failed to load local history for archive", client_id=client_id)

    try:
        sess = manager.sessions.get(client_id)
        if sess:
            payload["active_session"] = sess.conversation_history.get_messages(include_system=False)
    except Exception:
        logger.exception("Failed to snapshot active session history for archive", client_id=client_id)

    try:
        has_any = bool(payload.get("persisted")) or bool(payload.get("active_session"))
        if has_any:
            await asyncio.to_thread(_atomic_write_json, archive_file, payload)
            archived = True
            archive_path = str(archive_file)
    except Exception:
        logger.exception("Failed to write history archive", client_id=client_id, path=str(archive_file))

    # Clear local + in-memory histories (best-effort).
    try:
        save_local_history(client_id, [])
    except Exception:
        logger.exception("Failed to clear local history", client_id=client_id)

    try:
        sess = manager.sessions.get(client_id)
        if sess:
            sess.conversation_history.clear()
    except Exception:
        logger.exception("Failed to clear in-memory conversation history", client_id=client_id)

    return {"archived": archived, "archive_path": archive_path}


@app.api_route("/comfyui", methods=["GET"], include_in_schema=False)
@app.api_route("/comfyui/{path:path}", methods=["GET"], include_in_schema=False)
async def comfyui_proxy(request: Request, path: str = ""):
    """Proxy the embedded ComfyUI web UI into Felix.

    This keeps the launch UX simple: the frontend can iframe `/comfyui` and the server
    will start/relay to the local ComfyUI instance.
    """
    svc = get_comfy_service()
    if not svc:
        raise HTTPException(status_code=503, detail="ComfyUI service is not available")

    if not svc.is_running:
        started = await svc.start()
        if not started:
            raise HTTPException(status_code=503, detail="Failed to start ComfyUI service")

    upstream_base = svc.base_url.rstrip("/")

    # Normalize and preserve query string.
    upstream_path = f"/{path}" if path else "/"
    url = f"{upstream_base}{upstream_path}"
    if request.url.query:
        url = f"{url}?{request.url.query}"

    # Make relative asset links work better by ensuring /comfyui gets a trailing slash.
    if request.url.path == "/comfyui" and not request.url.query:
        return RedirectResponse(url="/comfyui/", status_code=307)

    async with httpx.AsyncClient(follow_redirects=True, timeout=30.0) as client:
        r = await client.get(url)

    headers = dict(r.headers)
    # Remove headers that can cause issues when proxying.
    headers.pop("content-encoding", None)
    headers.pop("content-length", None)
    headers.pop("transfer-encoding", None)
    headers.pop("connection", None)

    # Allow the Felix UI to iframe this path.
    headers["x-frame-options"] = "SAMEORIGIN"

    return Response(content=r.content, status_code=r.status_code, media_type=headers.get("content-type"), headers=headers)


@app.get("/health")
async def health():
    """Health check endpoint."""
    stt_backend = "faster-whisper"
    if settings.whisper_device:
        device_label = settings.whisper_device.upper()
        if settings.whisper_device == "cuda":
            device_label = f"CUDA (GPU {settings.whisper_gpu_device})"
        stt_backend = f"{stt_backend} ({device_label})"


    llm_backend = settings.llm_backend
    try:
        if llm_backend == "ollama" and settings.ollama_model:
            llm_backend = f"ollama ({settings.ollama_model})"
            # Only check Ollama if selected, and only log errors if selected
        elif llm_backend == "lmstudio":
            llm_backend = "lmstudio"
        elif llm_backend == "openai":
            llm_backend = "openai-compatible"
    except Exception as e:
        # Only log a warning if the selected backend is the one that failed
        if settings.llm_backend == "ollama":
            logger.warning("LLM backend unavailable or error during backend check", backend=llm_backend, error=str(e))
        # Otherwise, suppress the error entirely

    tts_backend = settings.tts_engine
    if tts_backend == "piper" and settings.tts_voice:
        tts_backend = f"piper ({settings.tts_voice})"
    elif tts_backend == "clone":
        tts_backend = "voice-clone"

    # Check ComfyUI status
    comfy_service = get_comfy_service()
    comfy_status = "not_available"
    if comfy_service:
        if comfy_service.is_running:
            comfy_status = "running"
        else:
            comfy_status = "stopped"

    return {
        "status": "ok",
        "stt": stt_backend,
        "tts": tts_backend,
        "llm": llm_backend,
        "tools_registered": len(tool_registry.list_tools()),
        "comfyui": comfy_status,
    }


def _session_snapshot(client_id: str, session: Session) -> dict:
    history = session.conversation_history
    messages = list(history._messages)
    return {
        "client_id": client_id,
        "state": session.state.name,
        "last_activity": session.last_activity,
        "speaking_timeout": session.check_speaking_timeout(),
        "history_counts": {
            "total": len(messages),
            "user": len([m for m in messages if m.role == "user"]),
            "assistant": len([m for m in messages if m.role == "assistant"]),
            "tool": len([m for m in messages if m.role == "tool"]),
        },
    }


@app.get("/api/admin/health")
async def admin_health(_: None = Depends(require_admin)):
    base_health = await health()
    return {
        **base_health,
        "active_connections": len(manager.active_connections),
        "active_sessions": len(manager.sessions),
        "events": len(admin_events),
        "logs": len(admin_logs),
    }


@app.get("/api/admin/sessions")
async def admin_sessions(_: None = Depends(require_admin)):
    return {
        "sessions": [_session_snapshot(cid, sess) for cid, sess in manager.sessions.items()]
    }


@app.get("/api/admin/events")
async def admin_events_feed(_: None = Depends(require_admin)):
    return {"events": list(admin_events)}


@app.get("/api/admin/logs")
async def admin_logs_feed(_: None = Depends(require_admin)):
    return {"logs": list(admin_logs)}


@app.post("/api/admin/tools/execute")
async def admin_execute_tool(payload: AdminExecuteToolRequest, _: None = Depends(require_admin)):
    """Execute a tool by name (admin only).

    This is intended for deterministic demos and debugging without requiring an LLM backend.

    Request body:
      {"name": "demo_flyout", "arguments": {"variant": "basic"}}
    """

    name = (payload.name or "").strip()
    arguments = payload.arguments or {}
    if not name:
        raise HTTPException(status_code=400, detail="Tool name required")

    try:
        result = await tool_executor.execute(name, arguments)
    except ValueError:
        # ToolExecutor uses ValueError for tool-not-found.
        raise HTTPException(status_code=404, detail="Tool not found")
    except Exception:
        # Avoid leaking internal exception strings.
        raise HTTPException(status_code=500, detail="Tool execution failed")

    # ToolExecutor returns ToolResult; expose it in a stable JSON shape.
    return {"success": result.success, "result": result.result, "error": result.error}


@app.post("/api/auth/login")
async def api_login(payload: dict, response: Response, request: Request):
    """Simple login endpoint that returns a session token.

    Request body: {"username": "user", "password": "pass"}
    """
    if not settings.enable_auth:
        raise HTTPException(status_code=400, detail="Multi-user auth disabled")
    username = payload.get("username")
    password = payload.get("password")
    if not username or not password:
        raise HTTPException(status_code=400, detail="username and password required")
    client_ip = request.client.host if request.client else ""
    token, msg = get_auth_manager().login(username, password, ip_address=client_ip)
    if token is None:
        raise HTTPException(status_code=401, detail=msg)
    get_auth_manager().create_session_cookie(username, response, token=token)
    return {"token": token, "message": msg}


@app.post("/api/auth/logout")
async def api_logout(
    response: Response,
    request: Request,
    payload: Optional[dict] = None
):
    """Invalidate a token by clearing the cookie."""
    if not settings.enable_auth:
        raise HTTPException(status_code=400, detail="Multi-user auth disabled")
    token = (payload or {}).get("token")
    if not token:
        token = request.cookies.get("felix_session")
    if token:
        get_auth_manager().logout(token)
    response.delete_cookie(key="felix_session", path="/")
    return {"success": True}


@app.post("/api/auth/register")
async def api_register(payload: dict, _: None = Depends(require_admin)):
    """Create a new user (admin only).
    
    Request body: {"username": "user", "password": "pass", "is_admin": false}
    """
    if not settings.enable_auth:
        raise HTTPException(status_code=400, detail="Multi-user auth disabled")
    username = payload.get("username")
    password = payload.get("password")
    is_admin = payload.get("is_admin", False)
    if not username or not password:
        raise HTTPException(status_code=400, detail="username and password required")
    success, msg = get_auth_manager().create_user(username, password, is_admin)
    if not success:
        raise HTTPException(status_code=400, detail=msg)
    return {"success": True, "message": msg}


@app.get("/api/auth/users")
async def api_list_users(_: None = Depends(require_admin)):
    """List all users (admin only)."""
    if not settings.enable_auth:
        raise HTTPException(status_code=400, detail="Multi-user auth disabled")
    users = get_auth_manager().list_users()
    return {"users": users}


@app.delete("/api/auth/users/{username}")
async def api_delete_user(
    username: str,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: str = Header(default=None, alias="X-Admin-Token"),
    _: None = Depends(require_admin)
):
    """Delete a user (admin only)."""
    if not settings.enable_auth:
        raise HTTPException(status_code=400, detail="Multi-user auth disabled")
    
    # Get the requesting user from token
    auth_token = None
    if authorization:
        if authorization.lower().startswith("bearer "):
            auth_token = authorization.split(" ", 1)[1]
        else:
            auth_token = authorization
    if not auth_token:
        auth_token = token
    
    requester = get_auth_manager().validate_token(auth_token) or "admin"
    success, msg = get_auth_manager().delete_user(username, requester)
    if not success:
        raise HTTPException(status_code=400, detail=msg)
    return {"success": True, "message": msg}


@app.get("/api/auth/user")
async def api_get_current_user(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token")
):
    """Get current authenticated user's info."""
    if not settings.enable_auth:
        return {"user": None, "auth_enabled": False}
    
    # Frontend uses this endpoint to decide whether to show the login modal.
    # Prefer the normal cookie-based auth flow; fall back to bearer/admin tokens.
    username = get_current_user_from_cookie(request, settings)
    if not username:
        auth_token = _extract_token_from_header(authorization)
        if not auth_token and token:
            auth_token = token
        if auth_token:
            username = get_auth_manager().validate_token(auth_token)

    if not username:
        return {"user": None, "auth_enabled": True}
    
    user = get_auth_manager().get_user(username)
    if not user:
        return {"user": None, "auth_enabled": True}
    
    return {
        "user": {
            "username": user.username,
            "is_admin": user.is_admin,
            "created_at": user.created_at,
            "last_login": user.last_login,
        },
        "auth_enabled": True
    }


@app.get("/api/auth/settings")
async def api_get_user_settings(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token")
):
    """Get current user's settings."""
    if not settings.enable_auth:
        # Return localStorage-based settings if auth disabled
        return {"settings": {}, "auth_enabled": False}
    
    # Get token
    auth_token = _resolve_auth_token(request, authorization, token)
    if not auth_token:
        raise HTTPException(status_code=401, detail="Authentication required")
    
    username = get_auth_manager().validate_token(auth_token)
    if not username:
        raise HTTPException(status_code=401, detail="Invalid token")
    
    user_settings = get_auth_manager().get_user_settings(username)
    return {"settings": user_settings, "auth_enabled": True}


@app.put("/api/auth/settings")
async def api_save_user_settings(
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token")
):
    """Save user's settings."""
    if not settings.enable_auth:
        raise HTTPException(status_code=400, detail="Multi-user auth disabled")
    
    # Get token
    auth_token = _resolve_auth_token(request, authorization, token)
    if not auth_token:
        raise HTTPException(status_code=401, detail="Authentication required")
    
    username = get_auth_manager().validate_token(auth_token)
    if not username:
        raise HTTPException(status_code=401, detail="Invalid token")
    
    user_settings = payload.get("settings", {})
    success = get_auth_manager().save_user_settings(username, user_settings)
    if not success:
        raise HTTPException(status_code=500, detail="Failed to save settings")
    
    return {"success": True, "message": "Settings saved"}


@app.get("/api/voices")
async def get_voices():
    """Get available TTS voices."""
    return {"voices": list_voices()}


def _tts_owner_id(request: Request, settings_obj: Settings) -> str:
    """Resolve the persistence key for TTS settings.

    - When auth is enabled: use the authenticated username.
    - When auth is disabled: fall back to client_id/felix_session cookie.
    """

    username = get_current_user_from_cookie(request, settings_obj)
    if username:
        return username
    cookie_id = request.cookies.get("client_id") or request.cookies.get("felix_session")
    return cookie_id or "default"


def _load_tts_settings(owner_id: str) -> dict:
    data = load_local_settings(owner_id) or {}
    tts = data.get("tts") if isinstance(data, dict) else None
    return tts if isinstance(tts, dict) else {}


def _save_tts_settings(owner_id: str, tts_settings: dict) -> None:
    data = load_local_settings(owner_id) or {}
    if not isinstance(data, dict):
        data = {}
    data["tts"] = tts_settings
    save_local_settings(owner_id, data)


@app.get("/api/tts/settings")
async def api_get_tts_settings(request: Request, settings_obj: Settings = Depends(get_settings)):
    """Get current user's TTS settings."""

    # Require auth when enabled.
    require_auth_cookie(request, settings_obj)

    owner_id = _tts_owner_id(request, settings_obj)
    saved = _load_tts_settings(owner_id)

    voice = saved.get("voice") or settings_obj.tts_voice
    speed = float(saved.get("speed", 1.0))
    speed = max(0.5, min(2.0, speed))

    return {
        "tts": {
            "engine": saved.get("engine") or settings_obj.tts_engine,
            "voice": voice,
            "speed": speed,
        }
    }


class TtsSettingsPayload(BaseModel):
    engine: Optional[str] = None
    voice: Optional[str] = None
    speed: Optional[float] = None


@app.put("/api/tts/settings")
async def api_put_tts_settings(
    payload: TtsSettingsPayload,
    request: Request,
    settings_obj: Settings = Depends(get_settings),
):
    """Update current user's TTS settings."""

    require_auth_cookie(request, settings_obj)
    owner_id = _tts_owner_id(request, settings_obj)

    current = _load_tts_settings(owner_id)
    merged = dict(current)

    if payload.engine is not None:
        merged["engine"] = payload.engine

    if payload.voice is not None:
        available = {v.get("id") for v in list_voices()}
        if payload.voice not in available:
            raise HTTPException(status_code=400, detail=f"Unknown voice '{payload.voice}'")
        merged["voice"] = payload.voice

    if payload.speed is not None:
        merged["speed"] = max(0.5, min(2.0, float(payload.speed)))

    _save_tts_settings(owner_id, merged)
    return {"ok": True, "tts": merged}


class TtsPreviewPayload(BaseModel):
    text: Optional[str] = None
    voice: Optional[str] = None
    speed: Optional[float] = None


@app.post("/api/tts/preview")
async def api_tts_preview(
    payload: TtsPreviewPayload,
    request: Request,
    settings_obj: Settings = Depends(get_settings),
):
    """Synthesize a short preview clip for the current user's settings.

    Returns WAV audio bytes.
    """

    require_auth_cookie(request, settings_obj)
    owner_id = _tts_owner_id(request, settings_obj)
    saved = _load_tts_settings(owner_id)

    text = (payload.text or "Hi! This is Felix. How can I help?").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text is required")

    voice = payload.voice or saved.get("voice") or settings_obj.tts_voice
    speed = payload.speed if payload.speed is not None else saved.get("speed", 1.0)
    speed = max(0.5, min(2.0, float(speed)))

    try:
        tts = get_tts(voice)
        tts.speaking_rate = speed
        audio = await tts.synthesize(text)
    except Exception as e:
        logger.exception("tts_preview_failed", error=str(e))
        raise HTTPException(status_code=500, detail="TTS preview failed")

    if not audio:
        raise HTTPException(status_code=500, detail="TTS produced no audio")

    return StreamingResponse(iter([audio]), media_type="audio/wav")


class TtsSpeakPayload(BaseModel):
    text: str
    voice: Optional[str] = None
    speed: Optional[float] = None


@app.post("/api/tts/speak")
async def api_tts_speak(
    payload: TtsSpeakPayload,
    request: Request,
    settings_obj: Settings = Depends(get_settings),
):
    """Provider-like TTS endpoint.

    - Uses per-user persisted settings as defaults
    - Returns audio as a StreamingResponse (WAV)

    Notes:
    - Piper currently generates a full WAV, then we stream it as one chunk.
      This keeps latency low for short phrases and is browser-friendly.
    """

    require_auth_cookie(request, settings_obj)
    owner_id = _tts_owner_id(request, settings_obj)
    saved = _load_tts_settings(owner_id)

    text = (payload.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text is required")

    voice = payload.voice or saved.get("voice") or settings_obj.tts_voice
    speed = payload.speed if payload.speed is not None else saved.get("speed", 1.0)
    speed = max(0.5, min(2.0, float(speed)))

    async def _wav_stream():
        try:
            tts = get_tts(voice)
            tts.speaking_rate = speed
            async for chunk in tts.synthesize_streaming(text):
                if chunk:
                    yield chunk
        except Exception as e:
            logger.exception("tts_speak_failed", error=str(e))
            # Best-effort: surface as an empty stream (client will treat as failed)
            return

    return StreamingResponse(_wav_stream(), media_type="audio/wav")


@app.get("/api/models")
async def get_models(
    backend: str = "ollama",
    url: str = None,
    api_key: str = None
):
    """
    Get available LLM models for a backend.
    
    Args:
        backend: Backend type (ollama, lmstudio, openai, openrouter)
        url: Backend URL (uses defaults if not provided)
        api_key: API key (for OpenAI-compatible backends)
    """
    # Default URLs for each backend
    default_urls = {
        "ollama": "http://localhost:11434",
        "lmstudio": "http://localhost:1234",
        "openai": "https://api.openai.com",
        "openrouter": "https://openrouter.ai",
    }
    
    # Validate backend
    if backend not in default_urls:
        return {"models": [], "error": f"Invalid backend: {backend}"}
    
    # Use provided URL or default
    backend_url = url or default_urls[backend]
    
    try:
        models = await list_models_for_backend(
            backend=backend,
            url=backend_url,
            api_key=api_key
        )
        return {"models": models, "backend": backend}
    except Exception as e:
        # Only log a warning if the user is actually requesting this backend
        if backend == settings.llm_backend:
            logger.warning("Failed to list models (backend may be down, skipping)", backend=backend, error=str(e))
        # Otherwise, suppress the error entirely
        return {"models": [], "error": f"Backend unavailable: {backend}. {str(e)}"}


# -------------------- Memory Timeline (per-user) --------------------


def _memory_username_for_request(
    request: Request,
    authorization: Optional[str],
    token: Optional[str],
) -> str:
    """Resolve per-user bucket for memory.

    - If auth is disabled, use a shared "default" bucket.
    - If auth is enabled but the request is anonymous, use "anonymous".
    """
    if not settings.enable_auth:
        return "default"

    auth_token = _resolve_auth_token(request, authorization, token)
    if not auth_token:
        return "anonymous"

    username = get_auth_manager().validate_token(auth_token)
    return username or "anonymous"


@app.post("/api/memory/search")
async def api_memory_search(
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")

    query = payload.get("query", "")
    cursor = payload.get("cursor")
    limit_raw = payload.get("limit", 25)
    try:
        limit = int(limit_raw)
    except Exception:
        limit = 25
    limit = max(1, min(limit, 100))

    username = _memory_username_for_request(request, authorization, token)
    ensure_user_seed(username)
    store = get_memory_store_resilient()
    result = await store.search(username=username, query=str(query or ""), limit=limit, cursor=cursor)
    return result.to_dict()


@app.post("/api/memory/pin")
async def api_memory_pin(
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")
    memory_id = payload.get("id")
    pinned = payload.get("pinned")
    if not isinstance(memory_id, str) or not memory_id:
        raise HTTPException(status_code=400, detail="Payload must include 'id'")
    if not isinstance(pinned, bool):
        raise HTTPException(status_code=400, detail="Payload must include boolean 'pinned'")

    username = _memory_username_for_request(request, authorization, token)
    store = get_memory_store_resilient()
    changed = await store.pin(username=username, memory_id=memory_id, pinned=pinned)
    return {"success": True, "changed": bool(changed), "id": memory_id, "pinned": pinned}


@app.post("/api/memory/forget")
async def api_memory_forget(
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")
    memory_id = payload.get("id")
    if not isinstance(memory_id, str) or not memory_id:
        raise HTTPException(status_code=400, detail="Payload must include 'id'")

    username = _memory_username_for_request(request, authorization, token)
    store = get_memory_store_resilient()
    deleted = await store.forget(username=username, memory_id=memory_id)
    return {"success": True, "deleted": bool(deleted), "id": memory_id}


# -------------------- Skill Builder macros --------------------


@app.get("/api/macros/allowed_tools")
async def api_macros_allowed_tools(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    # Per-user for future, but currently same allowlist.
    _ = _memory_username_for_request(request, authorization, token)
    return {"tools": default_allowed_macro_tools()}


@app.get("/api/macros")
async def api_macros_list(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    username = _memory_username_for_request(request, authorization, token)
    store = MacroStore()
    macros = store.list(username)
    return {"macros": [m.to_dict() for m in macros]}


@app.post("/api/macros")
async def api_macros_upsert(
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")

    name = payload.get("name")
    description = payload.get("description", "")
    steps = payload.get("steps")
    tags = payload.get("tags")
    macro_id = payload.get("id")

    if not isinstance(name, str) or not name.strip():
        raise HTTPException(status_code=400, detail="Payload must include 'name'")
    if not isinstance(description, str):
        raise HTTPException(status_code=400, detail="'description' must be a string")
    if not isinstance(steps, list) or not steps:
        raise HTTPException(status_code=400, detail="Payload must include non-empty 'steps' array")
    if tags is not None and not isinstance(tags, list):
        raise HTTPException(status_code=400, detail="'tags' must be an array")
    if macro_id is not None and not isinstance(macro_id, str):
        raise HTTPException(status_code=400, detail="'id' must be a string")

    allowed = set(default_allowed_macro_tools())
    for s in steps:
        if not isinstance(s, dict):
            raise HTTPException(status_code=400, detail="Each step must be an object")
        tool = s.get("tool")
        args = s.get("arguments")
        if not isinstance(tool, str) or not tool:
            raise HTTPException(status_code=400, detail="Each step must include 'tool'")
        if tool not in allowed:
            raise HTTPException(status_code=400, detail=f"Tool not allowed: {tool}")
        if args is not None and not isinstance(args, dict):
            raise HTTPException(status_code=400, detail="'arguments' must be an object")

    username = _memory_username_for_request(request, authorization, token)
    store = MacroStore()
    macro = store.upsert(
        username=username,
        name=name.strip(),
        description=description,
        steps=steps,
        tags=list(tags or []),
        macro_id=macro_id,
    )
    return {"macro": macro.to_dict()}


@app.delete("/api/macros/{macro_id}")
async def api_macros_delete(
    macro_id: str,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    if not macro_id:
        raise HTTPException(status_code=400, detail="Missing macro id")
    username = _memory_username_for_request(request, authorization, token)
    store = MacroStore()
    deleted = store.delete(username, macro_id)
    return {"success": True, "deleted": bool(deleted), "id": macro_id}


@app.post("/api/macros/{macro_id}/run")
async def api_macros_run(
    macro_id: str,
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    if not isinstance(payload, dict):
        payload = {}

    username = _memory_username_for_request(request, authorization, token)
    store = MacroStore()
    macro = store.get(username, macro_id)
    if not macro:
        raise HTTPException(status_code=404, detail="Macro not found")

    runner = MacroRunner(allowed_tools=default_allowed_macro_tools())
    stop_on_error = payload.get("stop_on_error", True)
    if not isinstance(stop_on_error, bool):
        stop_on_error = True

    result = await runner.run(macro=macro.to_dict(), stop_on_error=stop_on_error)
    return {"ok": bool(result.ok), "events": list(result.events)}


# -------------------- Podcast Mode (per-user) --------------------


def _podcast_username_for_request(
    request: Request,
    authorization: Optional[str],
    token: Optional[str],
) -> str:
    """Resolve which per-user bucket to use for Podcast Mode persistence.

    Mirrors the Memory Timeline + Macros behavior: when auth is disabled we store
    in a shared "default" bucket.
    """
    return _memory_username_for_request(request, authorization, token)


async def _podcast_playback_loop(
    *,
    client_id: str,
    username: str,
    voice: str,
    voice_speed: float,
) -> None:
    """Background per-connection playback loop for Podcast Mode.

    Behavior:
    - Reads persisted playback state + episode content.
    - When `playing=True`, streams one segment at a time via the existing audio
      message protocol (`type: audio`, base64 PCM).
    - After sending audio chunks for a segment, waits for client `playback_done`
      before advancing to the next segment.
    - Stops promptly when session is interrupted (barge-in) or playback is
      paused/stopped.
    """

    svc = PodcastService()

    # We reuse the existing session state machine.
    session = manager.sessions.get(client_id)
    if not session:
        return

    # The client signals audio playback completion via the normal control message.
    playback_done_event = manager.podcast_playback_done_events.get(client_id)
    if not playback_done_event:
        playback_done_event = asyncio.Event()
        manager.podcast_playback_done_events[client_id] = playback_done_event

    logger.info("podcast_loop_started", client_id=client_id, username=username)
    try:
        while True:
            await asyncio.sleep(0.05)

            pb = svc.get_playback(username)
            if not pb.playing:
                continue

            if not pb.episode_id:
                # Nothing queued; auto-pause.
                svc.set_playing(username, False)
                continue

            ep = svc.get_episode(username, pb.episode_id)
            if not ep or not ep.segments:
                svc.set_playing(username, False)
                continue

            if pb.segment_index >= len(ep.segments):
                # Reached the end.
                svc.set_playing(username, False)
                await manager.send_json(
                    client_id,
                    {
                        "type": "podcast_status",
                        "state": "ended",
                        "episodeId": pb.episode_id,
                    },
                )
                continue

            seg = ep.segments[pb.segment_index]

            # Tell UI what we're about to play.
            await manager.send_json(
                client_id,
                {
                    "type": "podcast_status",
                    "state": "speaking",
                    "episodeId": ep.id,
                    "episodeTitle": ep.title,
                    "segmentIndex": pb.segment_index,
                    "segmentId": seg.id,
                    "segmentTitle": seg.title,
                },
            )

            # Clear any previous completion signal.
            playback_done_event.clear()

            # Enter SPEAKING mode and stream TTS.
            session.set_state(SessionState.SPEAKING)
            await manager.send_json(client_id, {"type": "state", "state": "speaking"})

            with start_tts_span(len(seg.text or ""), voice) as tts_span:
                tts = get_tts(voice)
                tts.speaking_rate = voice_speed
                audio_chunks_sent = 0
                async for audio_chunk in tts.synthesize_streaming(seg.text or ""):
                    if session.should_stop():
                        logger.info("podcast_tts_interrupted", client_id=client_id)
                        tts_span.set_attribute("interrupted", True)
                        tts.cancel()
                        break
                    audio_chunks_sent += 1
                    await manager.send_json(
                        client_id,
                        {
                            "type": "audio",
                            "data": base64.b64encode(audio_chunk).decode("utf-8"),
                        },
                    )
                tts_span.set_attribute("audio_chunks", audio_chunks_sent)

            # If we were interrupted (barge-in), pause Podcast Mode.
            if session.should_stop() or session.state == SessionState.INTERRUPTED:
                svc.set_playing(username, False)
                await manager.send_json(
                    client_id,
                    {
                        "type": "podcast_status",
                        "state": "paused",
                        "reason": "interrupted",
                    },
                )
                continue

            # Wait for the client to finish playing the audio.
            # (The client always sends playback_done, even if its local state got weird.)
            try:
                await asyncio.wait_for(playback_done_event.wait(), timeout=45.0)
            except asyncio.TimeoutError:
                logger.warning("podcast_playback_done_timeout", client_id=client_id)

            # Advance to next segment if still playing.
            pb2 = svc.get_playback(username)
            if pb2.playing and pb2.episode_id == ep.id and pb2.segment_index == pb.segment_index:
                svc.skip(username, delta=1)

    except asyncio.CancelledError:
        logger.info("podcast_loop_cancelled", client_id=client_id, username=username)
        raise
    except Exception:
        logger.exception("podcast_loop_error", client_id=client_id, username=username)
    finally:
        logger.info("podcast_loop_stopped", client_id=client_id, username=username)


@app.get("/api/podcast/episodes")
async def api_podcast_list_episodes(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    username = _podcast_username_for_request(request, authorization, token)
    svc = PodcastService()
    episodes = [e.to_dict() for e in svc.list_episodes(username)]
    playback = svc.get_playback(username).to_dict()
    return {"episodes": episodes, "playback": playback, "username": username}


@app.post("/api/podcast/episodes")
async def api_podcast_upsert_episode(
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    if not isinstance(payload, dict):
        payload = {}

    title = (payload.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="title is required")

    username = _podcast_username_for_request(request, authorization, token)
    svc = PodcastService()
    episode = svc.upsert_episode(
        username,
        episode_id=payload.get("id") if isinstance(payload.get("id"), str) else None,
        title=title,
        description=payload.get("description") if isinstance(payload.get("description"), str) else "",
        segments=payload.get("segments") if isinstance(payload.get("segments"), list) else None,
    )
    return {"episode": episode.to_dict()}


@app.delete("/api/podcast/episodes/{episode_id}")
async def api_podcast_delete_episode(
    episode_id: str,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    if not episode_id:
        raise HTTPException(status_code=400, detail="Missing episode id")
    username = _podcast_username_for_request(request, authorization, token)
    svc = PodcastService()
    deleted = svc.delete_episode(username, episode_id)
    return {"success": True, "deleted": bool(deleted), "id": episode_id}


@app.get("/api/podcast/playback")
async def api_podcast_get_playback(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    username = _podcast_username_for_request(request, authorization, token)
    svc = PodcastService()
    return {"playback": svc.get_playback(username).to_dict(), "username": username}


@app.post("/api/podcast/queue")
async def api_podcast_queue_episode(
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    if not isinstance(payload, dict):
        payload = {}
    episode_id = payload.get("episode_id")
    if not isinstance(episode_id, str) or not episode_id:
        raise HTTPException(status_code=400, detail="episode_id is required")

    start_index = payload.get("start_index", 0)
    if not isinstance(start_index, int):
        start_index = 0

    username = _podcast_username_for_request(request, authorization, token)
    svc = PodcastService()
    if not svc.get_episode(username, episode_id):
        raise HTTPException(status_code=404, detail="Episode not found")

    pb = svc.queue_episode(username, episode_id, start_index=start_index)
    return {"playback": pb.to_dict()}


@app.post("/api/podcast/play")
async def api_podcast_play(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    username = _podcast_username_for_request(request, authorization, token)
    svc = PodcastService()
    pb = svc.get_playback(username)
    if not pb.episode_id:
        raise HTTPException(status_code=400, detail="No episode queued")
    pb = svc.set_playing(username, True)
    # Note: HTTP endpoints only toggle persisted playback state.
    # The per-connection playback loop is started from the WebSocket side.
    return {"playback": pb.to_dict()}


@app.post("/api/podcast/pause")
async def api_podcast_pause(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    username = _podcast_username_for_request(request, authorization, token)
    svc = PodcastService()
    pb = svc.set_playing(username, False)
    return {"playback": pb.to_dict()}


@app.post("/api/podcast/skip")
async def api_podcast_skip(
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    if not isinstance(payload, dict):
        payload = {}
    delta = payload.get("delta", 1)
    if not isinstance(delta, int):
        delta = 1

    username = _podcast_username_for_request(request, authorization, token)
    svc = PodcastService()
    pb = svc.skip(username, delta=delta)
    return {"playback": pb.to_dict()}


# -------------------- UI modules (per-user) --------------------


def _ui_modules_catalog() -> list[dict]:
    """Built-in UI modules surfaced as flyout tabs.

    Permanent/built-in flyouts are always enabled and cannot be disabled.
    """
    modules: list[dict] = [
        {
            "id": "core.history",
            "title": "History",
            "builtin": True,
            "permanent": True,
            "defaultEnabled": True,
        },
        {
            "id": "core.audio",
            "title": "Audio",
            "builtin": True,
            "permanent": True,
            "defaultEnabled": True,
        },
        {
            "id": "core.calendar",
            "title": "Calendar",
            "builtin": True,
            "permanent": True,
            "defaultEnabled": True,
        },
        {
            "id": "core.music",
            "title": "Music",
            "builtin": True,
            "permanent": True,
            "defaultEnabled": True,
        },
    ]

    # Discover frontend-only plugins via frontend/modules/<name>/module.json.
    # No signing yet; treat as local-trust only.
    try:
        modules_dir = frontend_path / "modules"
        if modules_dir.exists():
            for module_json in modules_dir.glob("*/module.json"):
                try:
                    raw = json.loads(module_json.read_text(encoding="utf-8"))
                    if not isinstance(raw, dict):
                        continue
                    module_id = raw.get("id")
                    title = raw.get("title")
                    entry = raw.get("entry")
                    version = raw.get("version")
                    flyout = raw.get("flyout") if isinstance(raw.get("flyout"), dict) else {}

                    if not isinstance(module_id, str) or not module_id:
                        continue
                    if not isinstance(title, str) or not title:
                        continue
                    if not isinstance(entry, str) or not entry:
                        continue

                    # De-dupe in case a module is ever listed twice.
                    if any(m.get("id") == module_id for m in modules):
                        continue

                    # Compute browser URL for entrypoint.
                    entry_href = f"/modules/{module_json.parent.name}/{entry.lstrip('./')}"
                    default_enabled = bool(flyout.get("defaultEnabled", True))

                    modules.append(
                        {
                            "id": module_id,
                            "title": title,
                            "builtin": False,
                            "permanent": False,
                            "defaultEnabled": default_enabled,
                            "version": version,
                            "entry": entry_href,
                            "flyout": flyout,
                        }
                    )
                except Exception:
                    logger.exception("ui_module_manifest_parse_failed", path=str(module_json))
    except Exception:
        logger.exception("ui_module_discovery_failed")

    return modules


def _ui_modules_username_for_request(
    request: Request,
    authorization: Optional[str],
    token: Optional[str],
) -> str:
    """Resolve which per-user bucket to use for UI module persistence."""
    if not settings.enable_auth:
        return "default"

    auth_token = _resolve_auth_token(request, authorization, token)
    if not auth_token:
        raise HTTPException(status_code=401, detail="Authentication required")

    username = get_auth_manager().validate_token(auth_token)
    if not username:
        raise HTTPException(status_code=401, detail="Invalid token")
    return username


@app.get("/api/ui/modules")
async def api_list_ui_modules(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    catalog = _ui_modules_catalog()
    username = _ui_modules_username_for_request(request, authorization, token)
    persisted = load_ui_modules(username) if settings.enable_auth else {}
    enabled_overrides = persisted.get("enabled") if isinstance(persisted.get("enabled"), dict) else {}

    modules: list[dict] = []
    for m in catalog:
        module_id = m["id"]
        default_enabled = bool(m.get("defaultEnabled", True))
        enabled = bool(enabled_overrides.get(module_id, default_enabled))
        modules.append(
            {
                **m,
                "enabled": enabled,
                "source": "override" if module_id in enabled_overrides else "default",
            }
        )

    return {
        "auth_enabled": bool(settings.enable_auth),
        "user": None if not settings.enable_auth else username,
        "modules": modules,
    }


@app.put("/api/ui/modules/{module_id}")
async def api_set_ui_module_enabled(
    module_id: str,
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    if not settings.enable_auth:
        raise HTTPException(status_code=400, detail="Multi-user auth disabled")

    enabled = payload.get("enabled")
    if not isinstance(enabled, bool):
        raise HTTPException(status_code=400, detail="Payload must include boolean 'enabled'")

    catalog = _ui_modules_catalog()
    module = next((m for m in catalog if m.get("id") == module_id), None)
    if not module:
        raise HTTPException(status_code=404, detail=f"Unknown module: {module_id}")
    if module.get("permanent"):
        raise HTTPException(status_code=400, detail="This module is permanent and cannot be disabled")

    username = _ui_modules_username_for_request(request, authorization, token)
    set_module_enabled(username, module_id, enabled)
    return {"success": True, "module": {"id": module_id, "enabled": enabled}}


# -------------------- Calendar (per-user) --------------------


def _seed_us_holidays_if_empty(username: str) -> None:
    """Seed a small set of US holidays for a user if their calendar is empty.

    Goal: give new users immediate value (Apple/Google style) without asking for
    any personal data.

    Notes:
    - Idempotent: only runs when the persisted calendar is empty.
    - Lightweight: uses a curated list (no external dependencies).
    """

    try:
        existing = calendar_load(username)
        if existing:
            return

        # Curated US holiday set for the near future.
        # Times are at 00:00Z so they filter/sort predictably.
        holidays = [
            ("New Year's Day", "2026-01-01T00:00:00Z"),
            ("Martin Luther King Jr. Day", "2026-01-19T00:00:00Z"),
            ("Presidents' Day", "2026-02-16T00:00:00Z"),
            ("Memorial Day", "2026-05-25T00:00:00Z"),
            ("Independence Day", "2026-07-04T00:00:00Z"),
            ("Labor Day", "2026-09-07T00:00:00Z"),
            ("Veterans Day", "2026-11-11T00:00:00Z"),
            ("Thanksgiving Day", "2026-11-26T00:00:00Z"),
            ("Christmas Day", "2026-12-25T00:00:00Z"),
        ]

        seeded = []
        for title, day_start in holidays:
            seeded.append(
                {
                    "id": str(uuid.uuid4()),
                    "type": "appointment",
                    "title": title,
                    "description": "US holiday (seeded)",
                    "start_at": day_start,
                    "end_at": None,
                    "remind_at": None,
                    "created_by": "system",
                    "tags": ["holiday", "us"],
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }
            )

        calendar_save(username, seeded)
    except Exception:
        # Seeding should never break the core calendar API.
        logger.exception("calendar_holiday_seed_failed", username=username)


def _calendar_username_for_request(
    request: Request,
    authorization: Optional[str],
    token: Optional[str],
) -> str:
    """Resolve which per-user bucket to use for calendar persistence.

    When auth is disabled, we store everything under a shared "default" user.
    When auth is enabled, we key by username (as requested).
    """
    if not settings.enable_auth:
        return "default"

    auth_token = _resolve_auth_token(request, authorization, token)
    if not auth_token:
        raise HTTPException(status_code=401, detail="Authentication required")

    username = get_auth_manager().validate_token(auth_token)
    if not username:
        raise HTTPException(status_code=401, detail="Invalid token")
    return username


@app.get("/api/calendar")
async def api_calendar_list(
    request: Request,
    start: Optional[str] = None,
    end: Optional[str] = None,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    username = _calendar_username_for_request(request, authorization, token)
    _seed_us_holidays_if_empty(username)
    items = calendar_list_items(username, start=start, end=end)
    return {"items": items, "username": username}


@app.post("/api/calendar")
async def api_calendar_create(
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    username = _calendar_username_for_request(request, authorization, token)
    title = (payload.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="title is required")

    item = calendar_create_item(
        username,
        item_type=payload.get("type", "appointment"),
        title=title,
        description=payload.get("description", ""),
        start_at=payload.get("start_at"),
        end_at=payload.get("end_at"),
        remind_at=payload.get("remind_at"),
        created_by=payload.get("created_by", "user"),
        tags=payload.get("tags") or [],
    )
    return {"item": item}


@app.patch("/api/calendar/{item_id}")
async def api_calendar_update(
    item_id: str,
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    username = _calendar_username_for_request(request, authorization, token)
    try:
        item = calendar_update_item(username, item_id, payload)
    except KeyError:
        raise HTTPException(status_code=404, detail="Not found")
    return {"item": item}


@app.delete("/api/calendar/{item_id}")
async def api_calendar_delete(
    item_id: str,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    username = _calendar_username_for_request(request, authorization, token)
    ok = calendar_delete_item(username, item_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Not found")
    return {"success": True}


class ConnectionManager:
    """Manages WebSocket connections and their sessions."""
    
    def __init__(self):
        self.active_connections: dict[str, WebSocket] = {}
        self.sessions: dict[str, Session] = {}
        # Podcast Mode: per-connection playback loop tasks and flow control
        self.podcast_tasks: dict[str, asyncio.Task] = {}
        self.podcast_playback_done_events: dict[str, asyncio.Event] = {}
    
    async def connect(self, websocket: WebSocket, client_id: str):
        await websocket.accept()
        self.active_connections[client_id] = websocket
        self.sessions[client_id] = Session()
        self.podcast_playback_done_events[client_id] = asyncio.Event()
        # Try to restore chat history for this client (best effort)
        try:
            saved_messages = load_local_history(client_id)
            if saved_messages:
                self.sessions[client_id].conversation_history.clear()
                for msg in saved_messages:
                    role = msg.get("role")
                    content = msg.get("content", "")
                    name = msg.get("name")
                    tool_call_id = msg.get("tool_call_id")
                    tool_calls = msg.get("tool_calls")
                    if role == "user":
                        self.sessions[client_id].conversation_history.add_user_message(content)
                    elif role == "assistant":
                        self.sessions[client_id].conversation_history.add_assistant_message(content, tool_calls=tool_calls)
                    elif role == "tool":
                        self.sessions[client_id].conversation_history.add_tool_result(tool_call_id or "", name or "", content)
        except Exception:
            logger.exception("Failed to restore local chat history", client_id=client_id)
        logger.info("Client connected", client_id=client_id)
        # Record admin event for new connection
        try:
            record_event("client_connected", client_id=client_id)
        except Exception:
            # Do not let telemetry failures block connection handling
            logger.exception("Failed to record client_connected event", client_id=client_id)
        # Persist sessions (best effort, non-blocking)
        try:
            asyncio.create_task(save_sessions_to_disk())
        except Exception:
            logger.exception("Failed to persist sessions after connect", client_id=client_id)
    
    def disconnect(self, client_id: str):
        # Stop any Podcast Mode playback loop
        task = self.podcast_tasks.pop(client_id, None)
        if task:
            task.cancel()
        self.podcast_playback_done_events.pop(client_id, None)
        if client_id in self.active_connections:
            del self.active_connections[client_id]
        if client_id in self.sessions:
            del self.sessions[client_id]
        logger.info("Client disconnected", client_id=client_id)
        record_event("client_disconnected", client_id=client_id)
        # Persist sessions when a client disconnects (fire and forget)
        try:
            asyncio.create_task(save_sessions_to_disk())
        except Exception:
            logger.exception("Failed to persist sessions after disconnect", client_id=client_id)
    
    async def send_json(self, client_id: str, data: dict):
        if client_id in self.active_connections:
            try:
                await self.active_connections[client_id].send_json(data)
            except Exception as e:
                logger.error("Failed to send JSON", client_id=client_id, error=str(e))
    
    async def send_bytes(self, client_id: str, data: bytes):
        if client_id in self.active_connections:
            try:
                await self.active_connections[client_id].send_bytes(data)
            except Exception as e:
                logger.error("Failed to send bytes", client_id=client_id, error=str(e))
    
    def get_session(self, client_id: str) -> Optional[Session]:
        return self.sessions.get(client_id)


manager = ConnectionManager()

# Global VAD instance (singleton to avoid repeated loading)
_global_vad: Optional[SileroVAD] = None
_vad_thread_lock = threading.Lock()


def _run_vad_process_chunk(vad: SileroVAD, audio_chunk: bytes):
    """Thread-safe wrapper around vad.process_chunk."""
    with _vad_thread_lock:
        return vad.process_chunk(audio_chunk)


def _run_vad_reset(vad: SileroVAD):
    """Thread-safe wrapper around vad.reset."""
    with _vad_thread_lock:
        vad.reset()

def get_vad() -> SileroVAD:
    """Get or create the global VAD instance."""
    global _global_vad
    if _global_vad is None:
        # IMPORTANT: VAD must use CPU to avoid CUDA library conflicts with faster-whisper
        # PyTorch (Silero) and CTranslate2 (faster-whisper) bundle different cuDNN versions
        # that crash when loaded together on CUDA. VAD is lightweight and runs fine on CPU.
        _global_vad = create_vad(
            vad_type="silero",
            threshold=settings.barge_in_threshold,
            sample_rate=settings.audio_sample_rate,
            min_speech_ms=settings.barge_in_min_speech_ms,
            device="cpu",
            use_onnx=False,
        )
    return _global_vad


def _sessions_file_path() -> Path:
    return Path(settings.data_dir).resolve() / "sessions.json"


def load_sessions_from_disk() -> None:
    """Load sessions from data/sessions.json and restore conversation history and state."""
    try:
        path = _sessions_file_path()
        if not path.exists():
            return
        with open(path, 'r') as f:
            data = json.load(f)
        for cid, sdata in data.items():
            try:
                sess = Session()
                # restore basic fields
                state_name = sdata.get('state')
                if state_name in SessionState.__members__:
                    sess.state = SessionState[state_name]
                sess.last_activity = sdata.get('last_activity', time.time())
                sess.speaking_started = sdata.get('speaking_started', 0.0)

                # restore conversation
                messages = sdata.get('messages', [])
                # Clear any defaults
                sess.conversation_history.clear()
                for msg in messages:
                    role = msg.get('role')
                    content = msg.get('content', '')
                    name = msg.get('name')
                    tool_call_id = msg.get('tool_call_id')
                    tool_calls = msg.get('tool_calls')
                    if role == 'user':
                        sess.conversation_history.add_user_message(content)
                    elif role == 'assistant':
                        sess.conversation_history.add_assistant_message(content, tool_calls=tool_calls)
                    elif role == 'tool':
                        sess.conversation_history.add_tool_result(tool_call_id or '', name or '', content)
                manager.sessions[cid] = sess
            except Exception:
                logger.exception("Failed to restore session", client_id=cid)
    except Exception:
        logger.exception("Failed to load sessions.json")


def _save_sessions_to_disk_sync() -> None:
    """Synchronous implementation of session persistence (called via asyncio.to_thread)."""
    try:
        path = _sessions_file_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        out = {}
        for cid, sess in manager.sessions.items():
            try:
                out[cid] = {
                    'state': sess.state.name,
                    'last_activity': sess.last_activity,
                    'speaking_started': sess.speaking_started,
                    'messages': sess.conversation_history.get_messages(include_system=True),
                }
            except Exception:
                logger.exception("Failed to serialize session", client_id=cid)
        # Write atomically: write to unique tmp then replace
        unique_name = f"sessions.tmp.{uuid.uuid4().hex}"
        tmp_path = path.parent / unique_name
        try:
            with open(tmp_path, 'w') as f:
                json.dump(out, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, path)
        except Exception:
            # Clean up the specific temp file if something failed before the replace
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise
    except Exception:
        logger.exception("Failed to save sessions.json")


async def save_sessions_to_disk() -> None:
    """Save simplified sessions to data/sessions.json (async, non-blocking via thread pool)."""
    await asyncio.to_thread(_save_sessions_to_disk_sync)


def _persist_history_for_client(client_id: str, session: Session) -> None:
    """Persist conversation history to per-client JSON file (best effort)."""
    try:
        messages = session.conversation_history.get_messages(include_system=False)
        save_local_history(client_id, messages)
    except Exception:
        logger.exception("Failed to persist local chat history", client_id=client_id)


async def process_audio_pipeline(
    client_id: str,
    audio_data: bytes,
    session: Session,
    voice: str,
    model: str,
    tts_playing: bool = False,
    voice_speed: float = 1.0,
):
    """Process audio through the full pipeline."""
    if FELIX_DEBUG:
        logger.debug(
            "process_audio_pipeline",
            state=session.state.name,
            tts_playing=tts_playing,
            audio_len=len(audio_data),
            client_id=client_id,
        )
    
    # Check for speaking timeout - auto-reset to IDLE if stuck
    if session.check_speaking_timeout():
        logger.warning("auto_reset_from_speaking_timeout", client_id=client_id)
        session.set_state(SessionState.IDLE)
        await manager.send_json(client_id, {
            "type": "state",
            "state": "idle"
        })
        # Don't return - let this audio be processed normally
        tts_playing = False
    
    try:
        # Get VAD instance
        vad = get_vad()
        
    # BARGE-IN: Check for interrupts when client reports TTS is playing
        if tts_playing:
            logger.debug("barge_in_audio_received", bytes=len(audio_data), state=session.state.name)
            
            # Run VAD to detect if user is speaking
            # SileroVAD returns (speech_probability, is_speaking, speech_ended)
            is_speech_frame, is_speaking, _ = await asyncio.to_thread(
                _run_vad_process_chunk, vad, audio_data
            )
            
            logger.debug("barge_in_vad_result", is_speech_frame=is_speech_frame, is_speaking=is_speaking)
            
            # If VAD detects speech while TTS is playing = INTERRUPT
            if is_speaking:
                logger.info("BARGE-IN DETECTED!", client_id=client_id)
                
                # Trigger interrupt
                session.interrupt()
                await manager.send_json(client_id, {
                    "type": "state", 
                    "state": "interrupted"
                })
                
                # Clear buffer and reset VAD for fresh start
                session.audio_buffer.clear()
                await asyncio.to_thread(_run_vad_reset, vad)
                
                # Go back to listening immediately
                session.set_state(SessionState.LISTENING)
                await manager.send_json(client_id, {
                    "type": "state",
                    "state": "listening"
                })
            return  # Don't buffer audio while TTS is playing
        
        # Don't buffer audio while processing either
        if session.state == SessionState.PROCESSING:
            return
        
        # Only process if listening
        if session.state != SessionState.LISTENING:
            return
        
        # Add audio to buffer
        session.audio_buffer.extend(audio_data)
        
    # Process through VAD to detect end of speech
    # SileroVAD returns (speech_probability, is_speaking, speech_ended)
        is_speech, is_speaking, speech_ended = await asyncio.to_thread(
            _run_vad_process_chunk, vad, audio_data
        )
        
        if FELIX_DEBUG:
            logger.debug(
                "vad",
                is_speech=is_speech,
                is_speaking=is_speaking,
                speech_ended=speech_ended,
                buffer=len(session.audio_buffer),
                client_id=client_id,
            )
        
        # Only process when speech has ended AND we have enough audio
        if not speech_ended:
            return
        
        if FELIX_DEBUG:
            logger.debug("speech_ended", buffer=len(session.audio_buffer), client_id=client_id)

        # Need minimum audio
        if len(session.audio_buffer) < 16000 * 0.5:  # 0.5 second minimum
            logger.debug("not_enough_audio", bytes=len(session.audio_buffer))
            if FELIX_DEBUG:
                logger.debug("not_enough_audio", buffer=len(session.audio_buffer), client_id=client_id)
            return
        
        # Try to acquire lock - if already processing, skip
        if session._processing_lock.locked():
            logger.debug("pipeline_already_running", client_id=client_id)
            if FELIX_DEBUG:
                logger.debug("pipeline_already_running", client_id=client_id)
            return
        
        if FELIX_DEBUG:
            logger.debug("acquiring_pipeline_lock", client_id=client_id)
        async with session._processing_lock:
            if FELIX_DEBUG:
                logger.debug("pipeline_lock_acquired", state=str(session.state), client_id=client_id)
            # Double-check state after acquiring lock
            if session.state != SessionState.LISTENING:
                if FELIX_DEBUG:
                    logger.debug("state_mismatch", state=str(session.state), client_id=client_id)
                return
            
            if len(session.audio_buffer) < 16000:  # 0.5 sec at 16kHz, 16-bit
                if FELIX_DEBUG:
                    logger.debug("buffer_too_small", buffer=len(session.audio_buffer), client_id=client_id)
                return
            
            logger.info("processing_audio", buffer_bytes=len(session.audio_buffer))
            if FELIX_DEBUG:
                logger.debug("processing_audio", bytes=len(session.audio_buffer), client_id=client_id)
            
            # Get audio and clear buffer
            audio_bytes = bytes(session.audio_buffer)
            session.audio_buffer.clear()
            
            # Reset VAD for next utterance
            await asyncio.to_thread(_run_vad_reset, vad)
            
            # Start pipeline trace
            tracer = get_tracer()
            with tracer.start_as_current_span("voice.pipeline") as pipeline_span:
                pipeline_span.set_attribute("client_id", client_id)
                pipeline_span.set_attribute("audio_bytes", len(audio_bytes))
                
                # Transcribe using whisper.cpp (device selected by settings)
                session.set_state(SessionState.PROCESSING)
                await manager.send_json(client_id, {"type": "state", "state": "processing"})
                
                with start_stt_span(len(audio_bytes)) as stt_span:
                    stt = await get_stt()
                    transcript = await stt.transcribe(audio_bytes)
                    stt_span.set_attribute("transcript_length", len(transcript) if transcript else 0)
                
                if not transcript or not transcript.strip():
                    session.set_state(SessionState.LISTENING)
                    await manager.send_json(client_id, {"type": "state", "state": "listening"})
                    return
                
                pipeline_span.set_attribute("transcript", transcript[:100])
                logger.info("Transcribed", text=transcript[:100], client_id=client_id)
                
                # Send transcript to client
                await manager.send_json(client_id, {
                    "type": "transcript",
                    "text": transcript,
                    "is_final": True
                })
                
                # Add to conversation history
                session.conversation_history.add_user_message(transcript)
                _persist_history_for_client(client_id, session)
                
                # Get LLM client (uses backend settings from client config)
                ollama = await get_llm_client()
                ollama.model = model  # Update model from client settings
                
                # Register tools for LLM function calling
                ollama.clear_tools()  # Clear any previously registered tools
                for tool in tool_registry.list_tools():
                    ollama.register_tool(
                        tool.name,
                        tool.description,
                        tool.parameters,
                        tool.handler
                    )
                
                full_response = ""
                
                try:
                    # Prepare prompt using Tool Tutor (if enabled) and send custom messages to LLM
                    messages = session.conversation_history.get_messages(include_system=False)
                    system_prompt = session.conversation_history.system_prompt
                    if tool_tutor:
                        try:
                            enhanced_prompt, _ = tool_tutor.prepare_prompt(transcript, system_prompt, context=messages)
                        except Exception:
                            # Backward-compatible call for older interface
                            enhanced_prompt = tool_tutor.prepare_prompt(transcript, system_prompt)
                    else:
                        enhanced_prompt = system_prompt

                    llm_messages = [{"role": "system", "content": enhanced_prompt}] + messages

                    with start_llm_span(model, len(session.conversation_history.get_messages()), bool(tool_registry.list_tools())) as llm_span:
                        async for chunk in ollama.chat(
                            llm_messages
                        ):
                            if chunk["type"] == "text":
                                full_response += chunk["content"]
                                await manager.send_json(client_id, {
                                    "type": "response_chunk",
                                    "text": full_response
                                })
                        
                            elif chunk["type"] == "tool_call":
                                tool_call_id = chunk.get("id", f"call_{chunk['name']}")
                                tool_name = chunk["name"]
                                arguments = chunk["arguments"]
                                # Let tutor process the tool call decision (may override tool or args)
                                tutor_decision = None
                                if tool_tutor:
                                    try:
                                        # Provide last user message as query and accumulated response as context
                                        tutor_decision = tool_tutor.process_tool_call(
                                            transcript,
                                            full_response,
                                            context=llm_messages
                                        )
                                    except Exception:
                                        tutor_decision = None
                                if tutor_decision:
                                    # Override if different
                                    if tutor_decision.tool and tutor_decision.tool != tool_name:
                                        logger.info("tool_call_overridden_by_tutor", original=tool_name, new=tutor_decision.tool)
                                        tool_name = tutor_decision.tool
                                    if tutor_decision.args:
                                        arguments = tutor_decision.args
                            
                                logger.info("tool_call_received", tool=tool_name, args=arguments)
                            
                                await manager.send_json(client_id, {
                                    "type": "tool_call",
                                    "tool": tool_name
                                })
                            
                                # Execute tool with tracing
                                with start_tool_span(tool_name, arguments) as tool_span:
                                    result = await tool_executor.execute(tool_name, arguments)
                                    tool_span.set_attribute("success", result.success)
                                    logger.info("tool_result_raw", success=result.success, result_type=type(result.result).__name__, result=str(result.result)[:500])
                            
                                # Handle structured results with flyout data
                                result_text = ""
                                if result.success:
                                    if isinstance(result.result, dict):
                                        # Structured result with potential flyout
                                        result_text = result.result.get("text", str(result.result))
                                        flyout_data = result.result.get("flyout")
                                        if isinstance(flyout_data, dict):
                                            # Canonical flyout envelope (preferred)
                                            # Accept both the legacy shape: {type, content}
                                            # and the canonical shape: {moduleId, payload, title, focus, replace, meta}
                                            module_id = flyout_data.get("moduleId")
                                            payload = flyout_data.get("payload")
                                            title = flyout_data.get("title")
                                            focus = flyout_data.get("focus", True)
                                            replace = flyout_data.get("replace", True)

                                            # Legacy compatibility: map flyout.type/content -> moduleId/payload
                                            legacy_type = flyout_data.get("type")
                                            legacy_content = flyout_data.get("content")
                                            if not module_id and legacy_type:
                                                module_id = f"core.{legacy_type}"
                                                if legacy_type == "browser":
                                                    payload = {"url": legacy_content}
                                                    title = title or "Browser"
                                                elif legacy_type == "code":
                                                    payload = {"code": legacy_content}
                                                    title = title or "Code"
                                                elif legacy_type == "terminal":
                                                    payload = {"text": legacy_content}
                                                    title = title or "Terminal"
                                                else:
                                                    payload = {"content": legacy_content}
                                                    title = title or legacy_type

                                            # Send canonical message when we can
                                            if module_id and payload is not None:
                                                await manager.send_json(client_id, {
                                                    "type": "flyout",
                                                    "moduleId": module_id,
                                                    "title": title,
                                                    "payload": payload,
                                                    "focus": focus,
                                                    "replace": replace,
                                                    "meta": {
                                                        "tool": tool_name,
                                                        "ts": time.time(),
                                                    },
                                                })
                                            # Always send legacy message too for older clients (safe during migration)
                                            if legacy_type and legacy_content is not None:
                                                await manager.send_json(client_id, {
                                                    "type": "flyout",
                                                    "flyout_type": legacy_type,
                                                    "content": legacy_content,
                                                })
                                    else:
                                        result_text = str(result.result)
                                else:
                                    result_text = result.error
                            
                                await manager.send_json(client_id, {
                                    "type": "tool_result",
                                    "tool": tool_name,
                                    "result": result_text
                                })
                            
                                # Continue conversation with tool result
                                if result.success:
                                    logger.info("tool_result_to_llm", tool=tool_name, result_text=result_text[:300])
                                    session.conversation_history.add_tool_result(
                                        tool_call_id, tool_name, result_text
                                    )
                                    _persist_history_for_client(client_id, session)
                                # Notify tutor about result for learning
                                if tool_tutor:
                                    try:
                                        # If tutor_decision is None, build a ToolCall record
                                        from server.tools.tutor.interfaces import ToolCall as TutorToolCall
                                        tc = tutor_decision if tutor_decision is not None else TutorToolCall(tool=tool_name, args=arguments, confidence=1.0, raw_response=str(arguments))
                                        tool_tutor.record_result(
                                            transcript,
                                            tc,
                                            result.success,
                                            None if result.success else getattr(result, 'error', None)
                                        )
                                    except Exception:
                                        pass
                    
                    llm_span.set_attribute("response_length", len(full_response))

                    # If no text response but tools were called, get follow-up response from LLM.
                    # This lets the LLM generate a natural language response using the tool results.
                    if not full_response and session.conversation_history.get_messages():
                        last_msg = session.conversation_history.get_messages()[-1]
                        if last_msg.get("role") == "tool":
                            logger.info("Getting follow-up response after tool execution")
                            with start_llm_span(model, len(session.conversation_history.get_messages()), False) as followup_span:
                                followup_span.set_attribute("is_followup", True)
                                async for chunk in ollama.chat(
                                    session.conversation_history.get_messages()
                                ):
                                    if chunk["type"] == "text":
                                        full_response += chunk["content"]
                                        await manager.send_json(client_id, {
                                            "type": "response_chunk",
                                            "text": full_response
                                        })
                                followup_span.set_attribute("response_length", len(full_response))
                
                except Exception as llm_error:
                    error_msg = str(llm_error)
                    import os
                    # In E2E Playwright runs we often intentionally run without a real LLM backend.
                    # Keep logs useful but not alarming/noisy.
                    if os.getenv("FELIX_TEST_MODE") == "1" or os.getenv("PLAYWRIGHT") == "1":
                        logger.warning("LLM error", error=error_msg, model=model)
                    else:
                        logger.error("LLM error", error=error_msg, model=model)
                    
                    # Send user-friendly error
                    if "404" in error_msg or "not found" in error_msg.lower():
                        user_error = f"Model '{model}' not found. Please check Settings and use an available model like 'llama3.2'."
                    elif "500" in error_msg:
                        user_error = f"LLM server error. Make sure Ollama is running and the model '{model}' is pulled."
                    elif "connection" in error_msg.lower():
                        user_error = "Cannot connect to LLM server. Make sure Ollama is running."
                    else:
                        user_error = f"LLM error: {error_msg[:100]}"
                    
                    await manager.send_json(client_id, {
                        "type": "error",
                        "message": user_error
                    })
                    session.set_state(SessionState.LISTENING)
                    await manager.send_json(client_id, {"type": "state", "state": "listening"})
                    return
                
                if not full_response:
                    session.set_state(SessionState.LISTENING)
                    await manager.send_json(client_id, {"type": "state", "state": "listening"})
                    return
                
                pipeline_span.set_attribute("response", full_response[:200])
                
                # Add assistant response to history
                session.conversation_history.add_assistant_message(full_response)
                _persist_history_for_client(client_id, session)
                
                # Send final response
                await manager.send_json(client_id, {
                    "type": "response",
                    "text": full_response
                })
                
                # Synthesize speech using Piper (local)
                session.set_state(SessionState.SPEAKING)
                await manager.send_json(client_id, {"type": "state", "state": "speaking"})
                
                with start_tts_span(len(full_response), voice) as tts_span:
                    tts = get_tts(voice)
                    tts.speaking_rate = voice_speed  # Apply voice speed setting
                    
                    audio_chunks_sent = 0
                    async for audio_chunk in tts.synthesize_streaming(full_response):
                        # Check for interruption (barge-in)
                        if session.should_stop():
                            logger.info("TTS interrupted", client_id=client_id)
                            tts_span.set_attribute("interrupted", True)
                            tts.cancel()
                            break
                        
                        audio_chunks_sent += 1
                        # Send audio as base64
                        await manager.send_json(client_id, {
                            "type": "audio",
                            "data": base64.b64encode(audio_chunk).decode('utf-8')
                        })
                    
                    tts_span.set_attribute("audio_chunks", audio_chunks_sent)
                
                # Stay in SPEAKING state - client will send playback_done when finished
                # This allows interrupt detection while audio plays on client
                logger.info("Audio sent, waiting for playback", client_id=client_id)
                # Persist sessions after completing a spoken response (fire and forget)
                try:
                    asyncio.create_task(save_sessions_to_disk())
                except Exception:
                    logger.exception("Failed to persist sessions after pipeline")
        
    except Exception as e:
        logger.error("Pipeline error", error=str(e), client_id=client_id)
        await manager.send_json(client_id, {
            "type": "error",
            "message": str(e)
        })
        session.set_state(SessionState.IDLE)


async def process_text_message(
    client_id: str,
    text: str,
    session: Session,
    voice: str,
    model: str,
    voice_speed: float = 1.0,
):
    """Process text message through the LLM pipeline (same as audio but skips STT)."""
    try:
        async with session._processing_lock:
            logger.info("processing_text_message", text=text[:100], client_id=client_id)
            
            # Start pipeline trace
            tracer = get_tracer()
            with tracer.start_as_current_span("voice.text_pipeline") as pipeline_span:
                pipeline_span.set_attribute("client_id", client_id)
                pipeline_span.set_attribute("text_length", len(text))
                
                # Add to conversation history
                session.conversation_history.add_user_message(text)
                _persist_history_for_client(client_id, session)
                
                # Get LLM client
                ollama = await get_llm_client()
                ollama.model = model
                
                # Register tools
                ollama.clear_tools()
                for tool in tool_registry.list_tools():
                    ollama.register_tool(
                        tool.name,
                        tool.description,
                        tool.parameters,
                        tool.handler
                    )
                
                full_response = ""
                
                try:
                    messages = session.conversation_history.get_messages(include_system=False)
                    system_prompt = session.conversation_history.system_prompt
                    if tool_tutor:
                        try:
                            enhanced_prompt, _ = tool_tutor.prepare_prompt(text, system_prompt, context=messages)
                        except Exception:
                            enhanced_prompt = tool_tutor.prepare_prompt(text, system_prompt)
                    else:
                        enhanced_prompt = system_prompt

                    llm_messages = [{"role": "system", "content": enhanced_prompt}] + messages

                    with start_llm_span(model, len(session.conversation_history.get_messages()), bool(tool_registry.list_tools())) as llm_span:
                        async for chunk in ollama.chat(
                            llm_messages
                        ):
                            if chunk["type"] == "text":
                                full_response += chunk["content"]
                                await manager.send_json(client_id, {
                                    "type": "response_chunk",
                                    "text": full_response
                                })
                            
                            elif chunk["type"] == "tool_call":
                                tool_call_id = chunk.get("id", f"call_{chunk['name']}")
                                tool_name = chunk["name"]
                                arguments = chunk["arguments"]
                                # Let tutor process the tool call decision (may override tool or args)
                                tutor_decision = None
                                if tool_tutor:
                                    try:
                                        tutor_decision = tool_tutor.process_tool_call(
                                            text,
                                            full_response,
                                            context=llm_messages
                                        )
                                    except Exception:
                                        tutor_decision = None
                                if tutor_decision:
                                    if tutor_decision.tool and tutor_decision.tool != tool_name:
                                        logger.info("tool_call_overridden_by_tutor", original=tool_name, new=tutor_decision.tool)
                                        tool_name = tutor_decision.tool
                                    if tutor_decision.args:
                                        arguments = tutor_decision.args

                                logger.info("tool_call_received", tool=tool_name, args=arguments)

                                await manager.send_json(client_id, {
                                    "type": "tool_call",
                                    "tool": tool_name
                                })

                                # Execute tool with tracing
                                with start_tool_span(tool_name, arguments) as tool_span:
                                    result = await tool_executor.execute(tool_name, arguments)
                                    tool_span.set_attribute("success", result.success)
                                
                                # Handle structured results with flyout data
                                result_text = ""
                                if result.success:
                                    if isinstance(result.result, dict):
                                        result_text = result.result.get("text", str(result.result))
                                        flyout_data = result.result.get("flyout")
                                        if isinstance(flyout_data, dict):
                                            module_id = flyout_data.get("moduleId")
                                            payload = flyout_data.get("payload")
                                            title = flyout_data.get("title")
                                            focus = flyout_data.get("focus", True)
                                            replace = flyout_data.get("replace", True)

                                            legacy_type = flyout_data.get("type")
                                            legacy_content = flyout_data.get("content")
                                            if not module_id and legacy_type:
                                                module_id = f"core.{legacy_type}"
                                                if legacy_type == "browser":
                                                    payload = {"url": legacy_content}
                                                    title = title or "Browser"
                                                elif legacy_type == "code":
                                                    payload = {"code": legacy_content}
                                                    title = title or "Code"
                                                elif legacy_type == "terminal":
                                                    payload = {"text": legacy_content}
                                                    title = title or "Terminal"
                                                else:
                                                    payload = {"content": legacy_content}
                                                    title = title or legacy_type

                                            if module_id and payload is not None:
                                                await manager.send_json(client_id, {
                                                    "type": "flyout",
                                                    "moduleId": module_id,
                                                    "title": title,
                                                    "payload": payload,
                                                    "focus": focus,
                                                    "replace": replace,
                                                    "meta": {
                                                        "tool": tool_name,
                                                        "ts": time.time(),
                                                    },
                                                })
                                            if legacy_type and legacy_content is not None:
                                                await manager.send_json(client_id, {
                                                    "type": "flyout",
                                                    "flyout_type": legacy_type,
                                                    "content": legacy_content,
                                                })
                                    else:
                                        result_text = str(result.result)
                                else:
                                    result_text = result.error
                                
                                await manager.send_json(client_id, {
                                    "type": "tool_result",
                                    "tool": tool_name,
                                    "result": result_text
                                })
                                
                                if result.success:
                                    session.conversation_history.add_tool_result(
                                        tool_call_id, tool_name, result_text
                                    )
                                    _persist_history_for_client(client_id, session)
                                # Notify tutor about result
                                if tool_tutor:
                                    try:
                                        from server.tools.tutor.interfaces import ToolCall as TutorToolCall
                                        tc = tutor_decision if tutor_decision is not None else TutorToolCall(tool=tool_name, args=arguments, confidence=1.0, raw_response=str(arguments))
                                        tool_tutor.record_result(
                                            text,
                                            tc,
                                            result.success,
                                            None if result.success else getattr(result, 'error', None)
                                        )
                                    except Exception:
                                        pass
                        
                        llm_span.set_attribute("response_length", len(full_response))
                        
                        # Get follow-up response after tool execution if needed
                        if not full_response and session.conversation_history.get_messages():
                            last_msg = session.conversation_history.get_messages()[-1]
                            if last_msg.get("role") == "tool":
                                async for chunk in ollama.chat(
                                    session.conversation_history.get_messages()
                                ):
                                    if chunk["type"] == "text":
                                        full_response += chunk["content"]
                                        await manager.send_json(client_id, {
                                            "type": "response_chunk",
                                            "text": full_response
                                        })
                
                except Exception as llm_error:
                    error_msg = str(llm_error)
                    import os
                    if os.getenv("FELIX_TEST_MODE") == "1" or os.getenv("PLAYWRIGHT") == "1":
                        logger.warning("LLM error", error=error_msg, model=model)
                    else:
                        logger.error("LLM error", error=error_msg, model=model)
                    await manager.send_json(client_id, {
                        "type": "error",
                        "message": f"LLM error: {error_msg[:100]}"
                    })
                    session.set_state(SessionState.LISTENING)
                    await manager.send_json(client_id, {"type": "state", "state": "listening"})
                    return
                
                if not full_response:
                    session.set_state(SessionState.LISTENING)
                    await manager.send_json(client_id, {"type": "state", "state": "listening"})
                    return
                
                # Add assistant response to history
                session.conversation_history.add_assistant_message(full_response)
                _persist_history_for_client(client_id, session)
                
                # Send final response
                await manager.send_json(client_id, {
                    "type": "response",
                    "text": full_response
                })
                
                # Synthesize speech using Piper (local)
                session.set_state(SessionState.SPEAKING)
                await manager.send_json(client_id, {"type": "state", "state": "speaking"})
                
                with start_tts_span(len(full_response), voice) as tts_span:
                    tts = get_tts(voice)
                    tts.speaking_rate = voice_speed
                    
                    audio_chunks_sent = 0
                    async for audio_chunk in tts.synthesize_streaming(full_response):
                        if session.should_stop():
                            logger.info("TTS interrupted", client_id=client_id)
                            tts_span.set_attribute("interrupted", True)
                            tts.cancel()
                            break
                        
                        audio_chunks_sent += 1
                        await manager.send_json(client_id, {
                            "type": "audio",
                            "data": base64.b64encode(audio_chunk).decode('utf-8')
                        })
                    
                    tts_span.set_attribute("audio_chunks", audio_chunks_sent)
                
                logger.info("Text message processed, audio sent", client_id=client_id)
        
    except Exception as e:
        logger.error("Text pipeline error", error=str(e), client_id=client_id)
        await manager.send_json(client_id, {
            "type": "error",
            "message": str(e)
        })
        session.set_state(SessionState.IDLE)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """WebSocket endpoint for real-time audio communication."""
    client_id = websocket.cookies.get("felix_session") or websocket.cookies.get("client_id")
    if not client_id:
        client_id = str(uuid.uuid4())[:8]
    
    await manager.connect(websocket, client_id)
    
    # Client settings (read from actual settings)
    voice = settings.tts_voice if hasattr(settings, 'tts_voice') else 'amy'
    model = settings.ollama_model  # Read from .env properly
    voice_speed = 1.0  # Default speaking rate multiplier
    llm_backend = "ollama"
    llm_url = None
    llm_api_key = None

    # Restore locally persisted settings for this client (if any).
    # When auth is enabled, prefer settings stored under the username.
    try:
        settings_owner_id = client_id
        if settings.enable_auth:
            try:
                auth_token = websocket.cookies.get("felix_session")
                username = get_auth_manager().validate_token(auth_token) if auth_token else None
                if username:
                    settings_owner_id = username
            except Exception:
                logger.exception("ws_settings_owner_resolution_failed", client_id=client_id)

        saved_settings = load_local_settings(settings_owner_id)
        if saved_settings:
            voice = saved_settings.get("voice", voice)
            model = saved_settings.get("model", model)
            voice_speed = max(0.5, min(2.0, float(saved_settings.get("voiceSpeed", voice_speed))))
            llm_backend = saved_settings.get("llmBackend", "ollama")
            llm_url = saved_settings.get("llmUrl")
            llm_api_key = saved_settings.get("llmApiKey")
            # Apply backend config to LLM client on reconnect
            try:
                llm_client = await get_llm_client()
                llm_client.update_config(
                    backend=llm_backend,
                    base_url=llm_url,
                    model=model,
                    api_key=llm_api_key,
                )
            except Exception:
                logger.exception("Failed to apply persisted LLM settings", client_id=client_id)
    except Exception:
        logger.exception("Failed to load persisted settings", client_id=client_id)
    
    try:
        while True:
            # Receive message
            # Starlette raises RuntimeError if receive() is called after a disconnect frame.
            # Treat it as a normal disconnect to avoid noisy logs during tests.
            try:
                message = await websocket.receive()
            except RuntimeError as e:
                if 'Cannot call "receive" once a disconnect message has been received' in str(e):
                    break
                raise
            if FELIX_DEBUG:
                logger.debug("ws_message_received", keys=list(message.keys()), client_id=client_id)
            session = manager.get_session(client_id)
            
            if not session:
                if FELIX_DEBUG:
                    logger.debug("ws_no_session", client_id=client_id)
                continue
            
            if "bytes" in message:
                # Binary audio data with TTS flag
                # Format: [1 byte flag][audio data]
                raw_bytes = message["bytes"]
                
                logger.info("audio_received", bytes=len(raw_bytes), state=session.state.name)
                
                # Parse TTS playing flag (first byte)
                tts_playing = raw_bytes[0] == 1 if len(raw_bytes) > 0 else False
                audio_data = raw_bytes[1:] if len(raw_bytes) > 1 else raw_bytes
                
                # Process in background to not block
                asyncio.create_task(
                    process_audio_pipeline(
                        client_id, audio_data, session, voice, model, tts_playing, voice_speed
                    )
                )
            
            elif "text" in message:
                # JSON control message
                try:
                    data = json.loads(message["text"])
                    msg_type = data.get("type")
                    if FELIX_DEBUG:
                        logger.debug("ws_control_message", type=msg_type, client_id=client_id)
                    logger.info("control_message", type=msg_type, client_id=client_id)
                    
                    if msg_type == "start_listening":
                        session.set_state(SessionState.LISTENING)
                        session.audio_buffer.clear()
                        await manager.send_json(client_id, {
                            "type": "state",
                            "state": "listening"
                        })
                    
                    elif msg_type == "stop_listening":
                        session.set_state(SessionState.IDLE)
                        await manager.send_json(client_id, {
                            "type": "state",
                            "state": "idle"
                        })
                    
                    elif msg_type == "settings":
                        # Valid Piper voices
                        valid_voices = ['amy', 'lessac', 'ryan']
                        # Valid LLM backends
                        valid_backends = ['ollama', 'lmstudio', 'openai', 'openrouter']
                        
                        if "voice" in data:
                            new_voice = data["voice"]
                            if new_voice in valid_voices:
                                voice = new_voice
                            else:
                                logger.warning(
                                    "Invalid voice, using default",
                                    requested=new_voice,
                                    using='amy'
                                )
                                voice = 'amy'
                        if "model" in data:
                            model = data["model"]
                        if "voiceSpeed" in data:
                            # Voice speed multiplier (0.5 to 2.0)
                            voice_speed = max(0.5, min(2.0, float(data["voiceSpeed"])))
                        
                        # Handle backend settings
                        llm_backend = data.get("llmBackend", "ollama")
                        if llm_backend not in valid_backends:
                            llm_backend = "ollama"
                        
                        # Get the URL for the selected backend
                        llm_url = None
                        llm_api_key = None
                        if llm_backend == "ollama":
                            llm_url = data.get("ollamaUrl", "http://localhost:11434")
                        elif llm_backend == "lmstudio":
                            llm_url = data.get("lmstudioUrl", "http://localhost:1234")
                        elif llm_backend == "openai":
                            llm_url = data.get("openaiUrl", "https://api.openai.com")
                            llm_api_key = data.get("openaiApiKey", "")
                        elif llm_backend == "openrouter":
                            llm_url = data.get("openrouterUrl", "https://openrouter.ai")
                            llm_api_key = data.get("openrouterApiKey", "")
                        
                        # Update the LLM client configuration
                        llm_client = await get_llm_client()
                        llm_client.update_config(
                            backend=llm_backend,
                            base_url=llm_url,
                            model=model,
                            api_key=llm_api_key
                        )

                        # If using Ollama, ensure the requested model exists; fall back if missing
                        if llm_backend == "ollama":
                            try:
                                available = await llm_client.list_models()
                                names = set()
                                for m in available:
                                    for key in ("name", "model", "id"):
                                        val = m.get(key)
                                        if val:
                                            names.add(val)
                                # Ollama model naming often includes a tag suffix (e.g. "llama3.2:latest").
                                # Accept either exact match or base name match to avoid false fallbacks.
                                model_base = model.split(":", 1)[0] if isinstance(model, str) else model
                                available_bases = {n.split(":", 1)[0] for n in names if isinstance(n, str)}

                                if model not in names and model_base not in available_bases:
                                    fallback_model = settings.ollama_model
                                    logger.warning(
                                        "ollama_model_missing_fallback",
                                        requested=model,
                                        fallback=fallback_model,
                                    )
                                    requested_model = model
                                    model = fallback_model
                                    llm_client.model = fallback_model
                                    await manager.send_json(client_id, {
                                        "type": "settings_warning",
                                        "message": f"Model '{requested_model}' not found on Ollama. Switched to '{fallback_model}'."
                                    })
                            except Exception:
                                logger.exception("ollama_model_check_failed", client_id=client_id)

                        # Persist settings.
                        # When multi-user auth is enabled, store under the authenticated username
                        # so settings follow the user across sessions/devices.
                        owner_id = client_id
                        if settings.enable_auth:
                            try:
                                auth_token = websocket.cookies.get("felix_session")
                                username = get_auth_manager().validate_token(auth_token) if auth_token else None
                                if username:
                                    owner_id = username
                            except Exception:
                                logger.exception("ws_settings_owner_resolution_failed", client_id=client_id)

                        save_local_settings(owner_id, {
                            "voice": voice,
                            "model": model,
                            "voiceSpeed": voice_speed,
                            "llmBackend": llm_backend,
                            "llmUrl": llm_url,
                            "llmApiKey": llm_api_key,
                        })
                        
                        logger.info(
                            "Settings updated",
                            client_id=client_id,
                            voice=voice,
                            model=model,
                            voice_speed=voice_speed,
                            llm_backend=llm_backend,
                            llm_url=llm_url
                        )
                        await manager.send_json(client_id, {
                            "type": "settings_updated",
                            "voice": voice,
                            "model": model,
                            "voiceSpeed": voice_speed,
                            "llmBackend": llm_backend
                        })
                    
                    elif msg_type == "interrupt":
                        session.interrupt()
                        # Unblock any Podcast Mode segment wait.
                        try:
                            ev = manager.podcast_playback_done_events.get(client_id)
                            if ev:
                                ev.set()
                        except Exception:
                            pass
                        await manager.send_json(client_id, {
                            "type": "state",
                            "state": "interrupted"
                        })
                    
                    elif msg_type == "playback_done":
                        # Always unblock Podcast Mode segment wait.
                        try:
                            ev = manager.podcast_playback_done_events.get(client_id)
                            if ev:
                                ev.set()
                        except Exception:
                            pass
                        # Client finished playing audio, go back to listening
                        if session.state == SessionState.SPEAKING:
                            session.set_state(SessionState.LISTENING)
                            await manager.send_json(client_id, {
                                "type": "state",
                                "state": "listening"
                            })

                    elif msg_type == "podcast_play":
                        # WebSocket control message: resolve user via cookie when auth is enabled.
                        # When auth is disabled, everything maps to the shared "default" bucket.
                        if settings.enable_auth:
                            auth_token = websocket.cookies.get("felix_session")
                            username = get_auth_manager().validate_token(auth_token) if auth_token else None
                            if not username:
                                await manager.send_json(client_id, {"type": "podcast_status", "state": "error", "message": "Authentication required"})
                                continue
                        else:
                            username = "default"
                        svc = PodcastService()
                        pb = svc.get_playback(username)
                        if not pb.episode_id:
                            await manager.send_json(client_id, {"type": "podcast_status", "state": "error", "message": "No episode queued"})
                            continue

                        svc.set_playing(username, True)
                        if client_id not in manager.podcast_tasks or manager.podcast_tasks[client_id].done():
                            manager.podcast_tasks[client_id] = asyncio.create_task(
                                _podcast_playback_loop(
                                    client_id=client_id,
                                    username=username,
                                    voice=voice,
                                    voice_speed=voice_speed,
                                )
                            )
                        await manager.send_json(client_id, {"type": "podcast_status", "state": "playing", "episodeId": pb.episode_id})

                    elif msg_type == "podcast_pause":
                        if settings.enable_auth:
                            auth_token = websocket.cookies.get("felix_session")
                            username = get_auth_manager().validate_token(auth_token) if auth_token else None
                            if not username:
                                await manager.send_json(client_id, {"type": "podcast_status", "state": "error", "message": "Authentication required"})
                                continue
                        else:
                            username = "default"
                        svc = PodcastService()
                        svc.set_playing(username, False)
                        await manager.send_json(client_id, {"type": "podcast_status", "state": "paused"})

                    elif msg_type == "podcast_skip":
                        if settings.enable_auth:
                            auth_token = websocket.cookies.get("felix_session")
                            username = get_auth_manager().validate_token(auth_token) if auth_token else None
                            if not username:
                                await manager.send_json(client_id, {"type": "podcast_status", "state": "error", "message": "Authentication required"})
                                continue
                        else:
                            username = "default"
                        svc = PodcastService()
                        delta = data.get("delta", 1)
                        if not isinstance(delta, int):
                            delta = 1
                        pb = svc.skip(username, delta=delta)
                        # Nudge the loop forward by unblocking any segment wait.
                        try:
                            ev = manager.podcast_playback_done_events.get(client_id)
                            if ev:
                                ev.set()
                        except Exception:
                            pass
                        await manager.send_json(client_id, {"type": "podcast_status", "state": "skipped", "segmentIndex": pb.segment_index})

                    elif msg_type == "podcast_status_request":
                        if settings.enable_auth:
                            auth_token = websocket.cookies.get("felix_session")
                            username = get_auth_manager().validate_token(auth_token) if auth_token else None
                            if not username:
                                await manager.send_json(client_id, {"type": "podcast_status", "state": "error", "message": "Authentication required"})
                                continue
                        else:
                            username = "default"
                        svc = PodcastService()
                        pb = svc.get_playback(username)
                        await manager.send_json(client_id, {"type": "podcast_status", "state": "snapshot", "playback": pb.to_dict()})
                    
                    elif msg_type == "test_audio":
                        # Test audio output with TTS sample
                        test_voice = data.get("voice", voice)
                        if test_voice not in ['amy', 'lessac', 'ryan']:
                            test_voice = 'amy'
                        
                        try:
                            tts = get_tts(test_voice)
                            test_text = "Hello! This is a test of the text to speech system. I hope you can hear me clearly."
                            
                            async for audio_chunk in tts.synthesize_streaming(test_text):
                                await manager.send_json(client_id, {
                                    "type": "audio",
                                    "data": base64.b64encode(audio_chunk).decode('utf-8')
                                })
                            
                            logger.info("Test audio sent", voice=test_voice, client_id=client_id)
                        except Exception as e:
                            logger.error("Test audio failed", error=str(e))
                            await manager.send_json(client_id, {
                                "type": "error",
                                "message": f"Test audio failed: {str(e)}"
                            })
                    
                    elif msg_type == "clear_conversation":
                        # Clear conversation history
                        session.conversation_history.clear()
                        logger.info("Conversation cleared", client_id=client_id)
                    
                    elif msg_type == "text_message":
                        # Handle text input from chat box
                        text = data.get("text", "").strip()
                        if text:
                            logger.info("text_message_received", text=text[:100], client_id=client_id)
                            
                            # Set state to processing
                            session.set_state(SessionState.PROCESSING)
                            await manager.send_json(client_id, {
                                "type": "state",
                                "state": "processing"
                            })
                            
                            # Process the text message through LLM pipeline
                            asyncio.create_task(
                                process_text_message(
                                    client_id, text, session,
                                    voice, model, voice_speed
                                )
                            )
                    
                    elif msg_type == "music_command":
                        # Handle direct music commands from UI
                        command = data.get("command", "")
                        params = data.get("params", {})
                        
                        if command and command.startswith("music_"):
                            try:
                                # Execute the music tool directly
                                from server.tools.registry import tool_registry
                                
                                tool = tool_registry.get_tool(command)
                                if tool:
                                    # tool_registry returns a Tool object, not a dict
                                    result = await tool.function(**params)
                                    
                                    # Send music state update back
                                    if isinstance(result, dict):
                                        await manager.send_json(client_id, {
                                            "type": "music_state",
                                            **result
                                        })
                                    elif isinstance(result, str):
                                        # Parse status string if needed
                                        await manager.send_json(client_id, {
                                            "type": "music_state",
                                            "text": result
                                        })
                            except Exception as e:
                                logger.error("music_command_error", error=str(e), command=command)
                    
                except json.JSONDecodeError:
                    logger.warning("Invalid JSON", client_id=client_id)
    
    except WebSocketDisconnect:
        manager.disconnect(client_id)
    except Exception as e:
        logger.error("WebSocket error", error=str(e), client_id=client_id)
    finally:
        # Ensure we always clean up, including when we break out of the loop.
        manager.disconnect(client_id)


def main():
    """Run the server."""
    try:
        import importlib
        uvicorn = importlib.import_module("uvicorn")
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise RuntimeError(
            "uvicorn must be installed to run the Voice Agent server"
        ) from exc
    
    uvicorn.run(
        "server.main:app",
        host=getattr(settings, 'host', '0.0.0.0'),
        port=getattr(settings, 'port', 8000),
        reload=getattr(settings, 'debug', False),
        log_level="info",
    )


if __name__ == "__main__":
    main()
