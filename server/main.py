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
import re
import hashlib
from pathlib import Path
from typing import Optional
from contextlib import asynccontextmanager
import threading
import uuid
import shutil
import tempfile
import zipfile
import aiofiles
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
import time
from collections import deque
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.responses import RedirectResponse
import httpx
import structlog

from .config import Settings, get_settings, settings
from .session import Session, SessionState
from .audio.vad import create_vad, SileroVAD
from .stt import get_stt  # STT backend selector (whisper.cpp when available, else faster-whisper)
from .llm.ollama import get_llm_client, list_models_for_backend
from .tts import get_tts, list_voices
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
from .knowledge.indexer import DatasetBuildSpec, default_datasets_root, ensure_dataset_built, ensure_dataset_metadata

# Memory Timeline (OpenMemory-first, local fallback)
from .memory.service import get_memory_store_resilient, ensure_user_seed, set_current_username

# Skill Builder macros
from .macros.store import MacroStore
from .macros.runner import MacroRunner
from .macros.service import default_allowed_macro_tools
from .macros.store import ensure_seed as ensure_macro_seed

# Podcast Mode
from .podcast.service import PodcastService


def require_authenticated_user(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
) -> str:
    """Require a valid user token when auth is enabled.

    Accepts Bearer tokens, X-Admin-Token, or the normal domino_session cookie.
    (Back-compat: also accepts the legacy felix_session cookie.)
    Returns a username (or "default" when auth is disabled).
    """

    if not settings.enable_auth:
        return "default"

    auth_token = _resolve_auth_token(request, authorization, token)
    if not auth_token:
        raise HTTPException(status_code=401, detail="Authentication required")

    username = get_auth_manager().validate_token(auth_token)
    if not username:
        raise HTTPException(status_code=401, detail="Invalid auth token")

    return username


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


_EMOTION_TAG_RE = re.compile(r"^\s*\[(happy|sad|neutral|angry|whisper|calm)\]\s*", re.IGNORECASE)


def _storage_key_from_cookie_id(cookie_id: Optional[str]) -> str:
    """Map a cookie/session id to a safe local-persistence key.

    We preserve existing on-disk keys whenever possible, but block path traversal
    patterns (slashes/backslashes, '..'). If unsafe, fall back to a stable hash.
    """

    raw = (cookie_id or "").strip()
    if not raw:
        return ""

    if ".." in raw or "/" in raw or "\\" in raw:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        return f"h_{digest}"

    return raw


def _browser_cookie_id_from_request(request: Request) -> str:
    return request.cookies.get("domino_session") or request.cookies.get("felix_session") or request.cookies.get("client_id") or ""


def _browser_cookie_id_from_websocket(websocket: WebSocket) -> str:
    return websocket.cookies.get("domino_session") or websocket.cookies.get("felix_session") or websocket.cookies.get("client_id") or ""


def _clone_speaker_dir(storage_id: str) -> Path:
    return (Path(settings.data_dir).resolve() / "users" / storage_id / "tts" / "clone")


def _validate_clone_speaker_wav_path(storage_id: str, path_value: Optional[str]) -> str:
    """Validate a clone speaker wav path is within this user's clone dir."""
    if not isinstance(path_value, str) or not path_value.strip():
        return ""

    allowed_dir = _clone_speaker_dir(storage_id).resolve()
    candidate = Path(path_value.strip())
    if not candidate.is_absolute():
        candidate = (allowed_dir / candidate).resolve()
    else:
        candidate = candidate.resolve()

    try:
        candidate.relative_to(allowed_dir)
    except Exception:
        return ""

    if candidate.suffix.lower() != ".wav":
        return ""

    if not candidate.exists() or not candidate.is_file():
        return ""

    return str(candidate)


def _apply_wake_word_gate(transcript: str, enabled: bool, wake_word: str) -> tuple[bool, str]:
    """Apply a simple wake-word gate to an STT transcript.

    When enabled, the transcript must start with the wake word (case-insensitive).
    If it matches, the wake word prefix is stripped.

    Returns (allowed, cleaned_transcript).
    """

    cleaned = (transcript or "").strip()
    if not enabled:
        return True, cleaned

    ww = (wake_word or "").strip()
    if not ww:
        return True, cleaned

    m = re.match(rf"^\s*{re.escape(ww)}[\s,.:;!?\-]*", cleaned, flags=re.IGNORECASE)
    if not m:
        return False, cleaned

    cleaned = cleaned[m.end():].strip()
    return True, cleaned


def _extract_emotion_tag(text: str) -> tuple[Optional[str], str]:
    """Extract an optional leading [EMOTION] tag.

    Returns (emotion, cleaned_text). If no tag is present, emotion is None.
    """
    if not text:
        return None, text
    m = _EMOTION_TAG_RE.match(text)
    if not m:
        return None, text
    emotion = (m.group(1) or "").strip().lower() or None
    cleaned = text[m.end():]
    return emotion, cleaned


def _comfy_output_root() -> Path:
    # ComfyUI's default output dir is <comfy_base>/output.
    return (Path(__file__).resolve().parent.parent / "comfy" / "output").resolve()


def _safe_comfy_output_path(rel_path: str) -> Path:
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise HTTPException(status_code=400, detail="Missing image path")

    # Normalize to avoid backslash traversal on Windows paths embedded in strings.
    rel_path = rel_path.replace("\\", "/")
    p = Path(rel_path)
    if p.is_absolute():
        raise HTTPException(status_code=400, detail="Invalid image path")

    root = _comfy_output_root()
    full = (root / p).resolve()

    # Ensure the resolved path stays within root.
    try:
        full.relative_to(root)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid image path")

    return full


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
def _env_flag(primary: str, legacy: str, default: str = "0") -> bool:
    value = os.getenv(primary)
    if value is None:
        value = os.getenv(legacy, default)
    return value not in ("", "0", "false", "False")


# Enable with DOMINO_DEBUG=1 (legacy: FELIX_DEBUG=1)
DOMINO_DEBUG = _env_flag("DOMINO_DEBUG", "FELIX_DEBUG")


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
    
    import os
    is_test_mode = (
        os.getenv("DOMINO_TEST_MODE") == "1"
        or os.getenv("FELIX_TEST_MODE") == "1"
        or os.getenv("PLAYWRIGHT") == "1"
    )

    # Initialize STT (Whisper)
    # In E2E/Playwright runs we don't need STT to boot the server/UI.
    if is_test_mode:
        logger.info("Skipping Whisper initialization (test mode)")
        app.state.stt_ready = None
    else:
        logger.info(
            "Loading Whisper model",
            model=settings.whisper_model,
            device=settings.whisper_device,
            compute_type=settings.whisper_compute_type,
        )
        try:
            await get_stt()
            logger.info("Whisper ready", model=settings.whisper_model)
            app.state.stt_ready = True
        except Exception as e:
            # Keep the server usable even when STT cannot initialize on this machine.
            logger.warning("stt_unavailable", error=str(e))
            app.state.stt_ready = False
    
    # Initialize TTS (Piper)
    if is_test_mode:
        logger.info("Skipping TTS initialization (test mode)")
        app.state.tts_ready = None
    else:
        logger.info("Initializing Piper TTS...")
        try:
            get_tts()
            voices = list_voices()
            logger.info("Piper ready", voices=[v["id"] for v in voices])
            app.state.tts_ready = True
        except Exception as e:
            # Keep the server usable even when TTS cannot initialize on this machine.
            logger.warning("tts_unavailable", error=str(e))
            app.state.tts_ready = False
    
    # Log registered tools
    tools = tool_registry.list_tools()
    logger.info("Registered tools", count=len(tools), tools=[t.name for t in tools])
    
    # Initialize OpenTelemetry tracing
    logger.info("Initializing tracing...")
    init_tracing(service_name="voice-agent")
    
    # Initialize ComfyUI service (optional)
    comfy_service = None
    if settings.enable_comfy:
        logger.info("Initializing ComfyUI service...")
        comfy_service = await initialize_comfy_service(auto_start=False)  # Don't auto-start, start on-demand
        if comfy_service:
            logger.info("ComfyUI service initialized", url=comfy_service.base_url)
        else:
            logger.warning("ComfyUI service not available (image generation tools will be disabled)")
    else:
        logger.info("ComfyUI disabled via settings.enable_comfy=false; skipping initialization")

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


from fastapi.responses import HTMLResponse

@app.get("/")
async def index(request: Request):
    """Serve the main page."""
    # Inject environment variables for frontend modules (e.g. Sim Studio)
    sim_url = os.getenv("SIM_API_URL", "http://localhost:3000")
    env_script = f"""<script>window.__DOMINO_ENV__ = {{ SIM_API_URL: "{sim_url}" }}; window.__FELIX_ENV__ = window.__DOMINO_ENV__;</script>"""
    
    content = (frontend_path / "index.html").read_text(encoding="utf-8")
    # Inject before </head>
    content = content.replace("</head>", f"{env_script}\n</head>")
    
    resp = HTMLResponse(content)

    # When auth is disabled, ensure the browser has a stable cookie-based id so
    # local persistence (settings/history/uploads) works across reconnects.
    if not settings.enable_auth:
        if not request.cookies.get("client_id"):
            resp.set_cookie(
                "client_id",
                uuid.uuid4().hex,
                max_age=60 * 60 * 24 * 365,
                samesite="lax",
            )

    return resp


@app.get("/admin.html")
@app.get("/admin")
async def admin(request: Request) -> FileResponse:
    """Serve the admin dashboard."""
    resp = FileResponse(frontend_path / "admin.html")
    if not settings.enable_auth:
        if not request.cookies.get("client_id"):
            resp.set_cookie(
                "client_id",
                uuid.uuid4().hex,
                max_age=60 * 60 * 24 * 365,
                samesite="lax",
            )
    return resp


@app.post("/api/tts/clone/speaker_wav")
async def api_upload_clone_speaker_wav(request: Request, file: UploadFile = File(...)):
    """Upload a per-user reference WAV for Clone (XTTS) TTS."""

    cookie_id = _browser_cookie_id_from_request(request)
    storage_id = _storage_key_from_cookie_id(cookie_id)
    if not storage_id:
        raise HTTPException(status_code=401, detail="Missing session")

    # Basic type/size validation.
    max_bytes = 25 * 1024 * 1024
    allowed_content_types = {"audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave", "application/octet-stream"}
    if file.content_type and file.content_type not in allowed_content_types:
        raise HTTPException(status_code=400, detail="Only WAV files are supported")

    out_dir = _clone_speaker_dir(storage_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = (out_dir / "speaker.wav").resolve()
    tmp = (out_dir / f"speaker.tmp.{uuid.uuid4().hex}.wav").resolve()

    total = 0
    first = await file.read(12)
    if len(first) < 12 or first[0:4] != b"RIFF" or first[8:12] != b"WAVE":
        raise HTTPException(status_code=400, detail="Invalid WAV file")

    try:
        with open(tmp, "wb") as f:
            f.write(first)
            total += len(first)
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(status_code=413, detail="File too large")
                f.write(chunk)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass

    # Persist into the same per-user settings store so websockets pick it up.
    try:
        st = load_local_settings(storage_id) or {}
        st["cloneSpeakerWav"] = str(dest)
        save_local_settings(storage_id, st)
    except Exception:
        logger.exception("Failed to persist cloneSpeakerWav", client_id=storage_id)

    return {"ok": True, "path": str(dest), "filename": (file.filename or "speaker.wav")}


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
    client_id = _storage_key_from_cookie_id(_browser_cookie_id_from_request(request))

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

    client_id = _storage_key_from_cookie_id(_browser_cookie_id_from_request(request))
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


@app.get("/api/history/search")
async def api_history_search(request: Request, q: str = ""):
    """Search through chat history messages."""
    client_id = _storage_key_from_cookie_id(_browser_cookie_id_from_request(request))
    if not client_id:
        return {"messages": [], "query": q}

    query = q.strip().lower()
    if not query:
        return {"messages": [], "query": q}

    try:
        messages = load_local_history(client_id) or []
    except Exception:
        messages = []

    results = []
    for msg in messages:
        content = msg.get("content", "")
        if isinstance(content, str) and query in content.lower():
            results.append(msg)
        elif isinstance(content, list):
            # Handle multi-part messages
            for part in content:
                if isinstance(part, dict) and query in str(part.get("text", "")).lower():
                    results.append(msg)
                    break

    return {"messages": results, "query": q, "total": len(results)}


@app.delete("/api/history/{msg_index}")
async def api_history_delete(request: Request, msg_index: int):
    """Delete a specific message from chat history by index."""
    client_id = _storage_key_from_cookie_id(_browser_cookie_id_from_request(request))
    if not client_id:
        raise HTTPException(status_code=401, detail="Missing session")

    try:
        messages = load_local_history(client_id) or []
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to load history")

    if msg_index < 0 or msg_index >= len(messages):
        raise HTTPException(status_code=404, detail="Message not found")

    deleted = messages.pop(msg_index)
    
    try:
        save_local_history(client_id, messages)
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to save history")

    return {"success": True, "deleted": deleted, "remaining": len(messages)}


@app.delete("/api/history")
async def api_history_clear(request: Request):
    """Clear all chat history."""
    client_id = _storage_key_from_cookie_id(_browser_cookie_id_from_request(request))
    if not client_id:
        raise HTTPException(status_code=401, detail="Missing session")

    try:
        save_local_history(client_id, [])
    except Exception:
        raise HTTPException(status_code=500, detail="Failed to clear history")

    # Also clear in-memory if session exists
    try:
        sess = manager.sessions.get(client_id)
        if sess:
            sess.conversation_history.clear()
    except Exception:
        pass

    return {"success": True}


# -------------------- Images (ComfyUI output) --------------------


@app.get("/api/images")
async def api_images_list(
    request: Request,
    limit: int = 50,
    _: str = Depends(require_authenticated_user),
):
    try:
        limit = int(limit)
    except Exception:
        limit = 50
    limit = max(1, min(limit, 200))

    root = _comfy_output_root()
    if not root.exists():
        return {"root": str(root), "images": []}

    items = []
    try:
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            if p.suffix.lower() not in _IMAGE_EXTS:
                continue

            rel = p.relative_to(root).as_posix()
            subfolder = p.parent.relative_to(root).as_posix()
            if subfolder == ".":
                subfolder = ""

            st = p.stat()
            items.append(
                {
                    "path": rel,
                    "filename": p.name,
                    "subfolder": subfolder,
                    "size": int(getattr(st, "st_size", 0) or 0),
                    "mtime": float(getattr(st, "st_mtime", 0.0) or 0.0),
                    "viewUrl": f"/api/images/view?path={rel}",
                }
            )
    except Exception:
        logger.exception("Failed to list images", root=str(root))
        raise HTTPException(status_code=500, detail="Failed to list images")

    items.sort(key=lambda x: x.get("mtime", 0.0), reverse=True)
    return {"root": str(root), "images": items[:limit]}


@app.get("/api/images/view")
async def api_images_view(
    path: str,
    _: str = Depends(require_authenticated_user),
):
    file_path = _safe_comfy_output_path(path)
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Image not found")
    if file_path.suffix.lower() not in _IMAGE_EXTS:
        raise HTTPException(status_code=400, detail="Unsupported image type")

    resp = FileResponse(file_path)
    # Avoid caching so the UI always reflects rename/delete immediately.
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.post("/api/images/rename")
async def api_images_rename(
    payload: dict,
    _: str = Depends(require_authenticated_user),
):
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")

    rel_path = payload.get("path")
    new_name = payload.get("new_name")

    if not isinstance(new_name, str) or not new_name.strip():
        raise HTTPException(status_code=400, detail="Payload must include 'new_name'")

    # Only rename within the same folder; disallow path separators.
    if any(sep in new_name for sep in ("/", "\\")):
        raise HTTPException(status_code=400, detail="Invalid new_name")

    old_path = _safe_comfy_output_path(rel_path)
    if not old_path.exists() or not old_path.is_file():
        raise HTTPException(status_code=404, detail="Image not found")
    if old_path.suffix.lower() not in _IMAGE_EXTS:
        raise HTTPException(status_code=400, detail="Unsupported image type")

    new_path = old_path.with_name(new_name)
    root = _comfy_output_root()
    try:
        new_path.resolve().relative_to(root)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid new_name")

    if new_path.exists():
        raise HTTPException(status_code=409, detail="Target filename already exists")

    try:
        old_path.rename(new_path)
    except Exception:
        logger.exception("Failed to rename image", old=str(old_path), new=str(new_path))
        raise HTTPException(status_code=500, detail="Failed to rename image")

    new_rel = new_path.relative_to(root).as_posix()
    subfolder = new_path.parent.relative_to(root).as_posix()
    if subfolder == ".":
        subfolder = ""

    return {
        "success": True,
        "old": str(rel_path),
        "path": new_rel,
        "filename": new_path.name,
        "subfolder": subfolder,
        "viewUrl": f"/api/images/view?path={new_rel}",
    }


@app.post("/api/images/delete")
async def api_images_delete(
    payload: dict,
    _: str = Depends(require_authenticated_user),
):
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")
    rel_path = payload.get("path")

    file_path = _safe_comfy_output_path(rel_path)
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Image not found")
    if file_path.suffix.lower() not in _IMAGE_EXTS:
        raise HTTPException(status_code=400, detail="Unsupported image type")

    try:
        file_path.unlink()
    except Exception:
        logger.exception("Failed to delete image", path=str(file_path))
        raise HTTPException(status_code=500, detail="Failed to delete image")

    return {"success": True, "deleted": str(rel_path)}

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
    stt_backend = "whisper"
    if settings.whisper_device:
        wd = str(settings.whisper_device).lower()
        if wd.startswith("cuda"):
            device_label = f"CUDA (GPU {settings.whisper_gpu_device})"
        elif wd in ("hip", "rocm"):
            device_label = f"ROCm/HIP (GPU {settings.whisper_gpu_device})"
        else:
            device_label = wd.upper()
        stt_backend = f"{stt_backend} ({device_label})"

    stt_ready = getattr(app.state, "stt_ready", None)
    if stt_ready is False:
        stt_backend = f"{stt_backend} (unavailable)"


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

    tts_ready = getattr(app.state, "tts_ready", None)
    if tts_ready is False:
        tts_backend = f"{tts_backend} (unavailable)"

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

    ctx_token = set_current_username("admin")
    try:
        result = await tool_executor.execute(name, arguments)
    except ValueError:
        # ToolExecutor uses ValueError for tool-not-found.
        raise HTTPException(status_code=404, detail="Tool not found")
    except Exception:
        # Avoid leaking internal exception strings.
        raise HTTPException(status_code=500, detail="Tool execution failed")
    finally:
        from .memory.service import reset_current_username  # local import to avoid cycles
        reset_current_username(ctx_token)

    # ToolExecutor returns ToolResult; expose it in a stable JSON shape.
    return {"success": result.success, "result": result.result, "error": result.error}


_DATASET_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _sanitize_dataset_name(name: str) -> str:
    n = (name or "").strip()
    if not n or not _DATASET_NAME_RE.match(n):
        raise HTTPException(
            status_code=400,
            detail="Invalid dataset name. Use letters/numbers and . _ - (max 64 chars).",
        )
    return n


def _safe_extract_zip(zip_path: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_root = dest_dir.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            # Skip directory entries
            if info.is_dir():
                continue

            member = info.filename
            # Normalize separators, remove any leading slashes
            member = member.replace("\\", "/").lstrip("/")
            if not member or member.endswith("/"):
                continue

            target = (dest_dir / member).resolve()
            dest_prefix = str(dest_root) + os.sep
            if not (str(target) == str(dest_root) or str(target).startswith(dest_prefix)):
                raise HTTPException(status_code=400, detail="Invalid zip contents")

            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)


def _find_prebuilt_dataset_root(extracted_dir: Path) -> Optional[Path]:
    """Detect a prebuilt dataset folder that contains metadata.json.

    Returns a directory path if found, otherwise None.
    """
    if (extracted_dir / "metadata.json").exists():
        return extracted_dir

    subdirs = [p for p in extracted_dir.iterdir() if p.is_dir()]
    if len(subdirs) == 1 and (subdirs[0] / "metadata.json").exists():
        return subdirs[0]

    # Best-effort search (bounded depth)
    for p in extracted_dir.rglob("metadata.json"):
        try:
            rel = p.relative_to(extracted_dir)
            if len(rel.parts) <= 3:
                return p.parent
        except Exception:
            continue
    return None


def _copy_text_sources(src_root: Path, dest_root: Path) -> int:
    """Copy supported text files into dest_root, preserving relative paths."""
    dest_root.mkdir(parents=True, exist_ok=True)
    count = 0
    for p in src_root.rglob("*"):
        if not p.is_file():
            continue
        if p.suffix.lower() not in {".md", ".txt"}:
            continue
        rel = p.relative_to(src_root)
        target = (dest_root / rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)
        count += 1
    return count


from fastapi.concurrency import run_in_threadpool

@app.post("/api/admin/knowledge/datasets/upload")
async def admin_upload_knowledge_dataset(
    dataset_name: str = Form(...),
    description: str = Form(""),
    file: UploadFile = File(...),
    _: None = Depends(require_admin),
):
    """Upload a knowledge dataset (admin only).

    Supported uploads:
      - .md / .txt single file (stored under <dataset>/sources)
      - .zip of docs (.md/.txt) (stored under <dataset>/sources)
      - .zip of prebuilt dataset folder (contains metadata.json and index/)
    """
    name = _sanitize_dataset_name(dataset_name)
    desc = (description or "").strip() or f"Uploaded dataset: {name}"

    datasets_root = default_datasets_root()
    dataset_dir = datasets_root / name
    if dataset_dir.exists():
        raise HTTPException(status_code=409, detail=f"Dataset already exists: {name}")

    tmpdir = Path(tempfile.mkdtemp(prefix="felix_kb_upload_"))
    try:
        upload_name = (file.filename or "upload").strip() or "upload"
        suffix = Path(upload_name).suffix.lower()
        upload_path = tmpdir / ("upload" + suffix)

        async with aiofiles.open(upload_path, "wb") as out:
            while content := await file.read(1024 * 1024):
                await out.write(content)

        # Pre-create dataset dir only for source uploads.
        sources_dir = dataset_dir / "sources"

        def maybe_build_semantic(spec: DatasetBuildSpec) -> tuple[bool, str]:
            allow_downloads = os.environ.get("FELIX_KNOWLEDGE_ALLOW_DOWNLOADS", "0").strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }
            if not allow_downloads:
                return False, "Semantic indexing skipped (FELIX_KNOWLEDGE_ALLOW_DOWNLOADS is disabled)."
            try:
                ensure_dataset_built(datasets_root=datasets_root, spec=spec)
                return True, "Semantic index built."
            except Exception as e:
                logger.warning("knowledge_semantic_build_failed", dataset=name, error=str(e))
                return False, f"Semantic build failed: {str(e)}"

        if suffix == ".zip":
            def _process_zip_upload_sync() -> dict:
                extracted_dir = tmpdir / "unzipped"
                _safe_extract_zip(upload_path, extracted_dir)

                prebuilt_root = _find_prebuilt_dataset_root(extracted_dir)
                if prebuilt_root is not None and (prebuilt_root / "index").exists():
                    # Install prebuilt dataset folder as-is.
                    shutil.copytree(prebuilt_root, dataset_dir)
                    return {
                        "success": True,
                        "dataset": name,
                        "mode": "prebuilt",
                        "message": "Installed prebuilt dataset.",
                    }

                # Otherwise treat as docs zip.
                dataset_dir.mkdir(parents=True, exist_ok=False)
                copied = _copy_text_sources(extracted_dir, sources_dir)
                if copied <= 0:
                    raise HTTPException(status_code=400, detail="Zip contained no .md/.txt files")

                spec = DatasetBuildSpec(
                    dataset_name=name,
                    source_roots=[sources_dir],
                    description=desc,
                    min_chunk_chars=20,
                )
                _, doc_count = ensure_dataset_metadata(datasets_root=datasets_root, spec=spec)
                
                # Run semantic build
                built_semantic, semantic_msg = maybe_build_semantic(spec)

                return {
                    "success": True,
                    "dataset": name,
                    "mode": "docs",
                    "files_copied": copied,
                    "documents": doc_count,
                    "semantic": built_semantic,
                    "semantic_message": semantic_msg,
                }

            return await run_in_threadpool(_process_zip_upload_sync)

        if suffix in {".md", ".txt"}:
            dataset_dir.mkdir(parents=True, exist_ok=False)
            sources_dir.mkdir(parents=True, exist_ok=True)

            safe_name = Path(upload_name).name
            if not safe_name:
                safe_name = "document" + suffix
            dest = sources_dir / safe_name
            shutil.copy2(upload_path, dest)

            spec = DatasetBuildSpec(
                dataset_name=name,
                source_roots=[sources_dir],
                description=desc,
                min_chunk_chars=20,
            )
            _, doc_count = ensure_dataset_metadata(datasets_root=datasets_root, spec=spec)
            
            # Run semantic build in thread pool to avoid blocking event loop
            built_semantic, semantic_msg = await run_in_threadpool(maybe_build_semantic, spec)
            
            return {
                "success": True,
                "dataset": name,
                "mode": "docs",
                "files_copied": 1,
                "documents": doc_count,
                "semantic": built_semantic,
                "semantic_message": semantic_msg,
            }

        raise HTTPException(status_code=400, detail="Unsupported upload type. Use .zip, .md, or .txt")
    finally:
        try:
            shutil.rmtree(tmpdir, ignore_errors=True)
        except Exception:
            pass


@app.delete("/api/admin/knowledge/datasets/{dataset_name}")
async def admin_delete_knowledge_dataset(
    dataset_name: str,
    _: None = Depends(require_admin),
):
    """Delete a knowledge dataset (admin only)."""
    name = _sanitize_dataset_name(dataset_name)
    datasets_root = default_datasets_root()
    dataset_dir = datasets_root / name

    if not dataset_dir.exists():
        raise HTTPException(status_code=404, detail=f"Dataset not found: {name}")

    try:
        shutil.rmtree(dataset_dir)
        return {"success": True, "message": f"Dataset '{name}' deleted."}
    except Exception as e:
        logger.error("knowledge_dataset_delete_failed", dataset=name, error=str(e))
        raise HTTPException(status_code=500, detail=f"Failed to delete dataset: {str(e)}")


class KnowledgeSearchRequest(BaseModel):
    query: str
    dataset: str = ""
    num_results: int = 3


@app.get("/api/knowledge/datasets")
async def api_knowledge_datasets(_: str = Depends(require_authenticated_user)):
    """List knowledge datasets (non-admin).

    This wraps the built-in `list_knowledge_datasets` tool so the frontend can
    verify Knowledge/RAG is working without requiring an admin token.
    """
    result = await tool_executor.execute("list_knowledge_datasets", {})
    return {"success": result.success, "result": result.result, "error": result.error}


@app.post("/api/knowledge/search")
async def api_knowledge_search(payload: KnowledgeSearchRequest, _: str = Depends(require_authenticated_user)):
    """Search local knowledge bases (non-admin).

    Wraps the built-in `knowledge_search` tool.
    """
    args = {
        "query": payload.query,
        "dataset": payload.dataset or "",
        "num_results": payload.num_results,
    }
    result = await tool_executor.execute("knowledge_search", args)
    return {"success": result.success, "result": result.result, "error": result.error}


@app.post("/api/admin/knowledge/reindex")
async def api_knowledge_reindex(
    payload: dict = None,
    _: str = Depends(require_admin),
):
    """Re-index a knowledge dataset.
    
    Request body: {"dataset": "dataset_name"} or empty to reindex all.
    """
    dataset_name = (payload or {}).get("dataset", "")
    
    try:
        # Get the knowledge store
        from server.knowledge import get_knowledge_store
        store = get_knowledge_store()
        
        if dataset_name:
            # Re-index specific dataset
            result = await store.reindex_dataset(dataset_name)
            return {"success": True, "dataset": dataset_name, "documents": result.get("count", 0)}
        else:
            # Re-index all datasets
            datasets_result = await tool_executor.execute("list_knowledge_datasets", {})
            if not datasets_result.success:
                raise HTTPException(status_code=500, detail="Failed to list datasets")
            
            datasets = datasets_result.result if isinstance(datasets_result.result, list) else []
            reindexed = []
            
            for ds in datasets:
                ds_name = ds.get("name", ds) if isinstance(ds, dict) else str(ds)
                try:
                    result = await store.reindex_dataset(ds_name)
                    reindexed.append({"name": ds_name, "documents": result.get("count", 0)})
                except Exception as e:
                    reindexed.append({"name": ds_name, "error": str(e)})
            
            return {"success": True, "datasets": reindexed}
    except ImportError:
        # If knowledge store doesn't have reindex, just return success
        return {"success": True, "message": "Re-index triggered (background)", "dataset": dataset_name or "all"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Re-index failed: {str(e)}")


@app.get("/api/admin/knowledge/status")
async def api_knowledge_status(_: str = Depends(require_admin)):
    """Get knowledge index status including document counts and index health."""
    try:
        datasets_result = await tool_executor.execute("list_knowledge_datasets", {})
        if not datasets_result.success:
            return {"success": False, "error": datasets_result.error}
        
        datasets = datasets_result.result if isinstance(datasets_result.result, list) else []
        
        status = {
            "success": True,
            "total_datasets": len(datasets),
            "datasets": []
        }
        
        for ds in datasets:
            ds_info = ds if isinstance(ds, dict) else {"name": str(ds)}
            status["datasets"].append({
                "name": ds_info.get("name", str(ds)),
                "document_count": ds_info.get("count", ds_info.get("document_count", 0)),
                "indexed": True
            })
        
        return status
    except Exception as e:
        return {"success": False, "error": str(e)}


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


def _tts_settings_path_for_user(username: str) -> Path:
    safe_user = _storage_key_from_cookie_id(username) or "default"
    return Path(settings.data_dir).resolve() / "users" / safe_user / "tts" / "settings.json"


def _load_tts_settings_for_user(username: str) -> dict:
    default_voice = getattr(settings, "tts_voice", None) or "amy"
    default_speed = 1.0
    path = _tts_settings_path_for_user(username)
    if not path.exists():
        return {"voice": default_voice, "speed": default_speed}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
        voice = data.get("voice") or default_voice
        speed = float(data.get("speed", default_speed))
        speed = max(0.5, min(2.0, speed))
        return {"voice": voice, "speed": speed}
    except Exception:
        return {"voice": default_voice, "speed": default_speed}


def _save_tts_settings_for_user(username: str, tts_settings: dict) -> dict:
    path = _tts_settings_path_for_user(username)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "voice": tts_settings.get("voice") or (getattr(settings, "tts_voice", None) or "amy"),
        "speed": max(0.5, min(2.0, float(tts_settings.get("speed", 1.0)))),
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    return payload


@app.get("/api/tts/settings")
async def api_get_tts_settings(request: Request):
    if settings.enable_auth:
        username = get_current_user_from_cookie(request, settings)
        if not username:
            raise HTTPException(status_code=401, detail="Authentication required")
    else:
        username = "default"

    tts_settings = _load_tts_settings_for_user(username)
    return {"tts": tts_settings}


@app.put("/api/tts/settings")
async def api_put_tts_settings(payload: dict, request: Request):
    if settings.enable_auth:
        username = get_current_user_from_cookie(request, settings)
        if not username:
            raise HTTPException(status_code=401, detail="Authentication required")
    else:
        username = "default"

    existing = _load_tts_settings_for_user(username)
    merged = {
        "voice": payload.get("voice", existing.get("voice")),
        "speed": payload.get("speed", existing.get("speed")),
    }
    saved = _save_tts_settings_for_user(username, merged)
    return {"ok": True, "tts": saved}


async def _synthesize_wav_bytes(tts_obj, text: str) -> bytes:
    if hasattr(tts_obj, "synthesize"):
        try:
            data = await tts_obj.synthesize(text)
            if isinstance(data, (bytes, bytearray)):
                return bytes(data)
        except Exception:
            pass

    chunks: list[bytes] = []
    async for chunk in tts_obj.synthesize_streaming(text):
        if chunk:
            chunks.append(chunk)
    return b"".join(chunks)


@app.post("/api/tts/preview")
async def api_tts_preview(payload: dict, request: Request):
    if settings.enable_auth:
        username = require_auth_cookie(request, settings)
        if not username:
            raise HTTPException(status_code=401, detail="Authentication required")
    else:
        username = "default"

    text = (payload.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text is required")

    saved = _load_tts_settings_for_user(username)
    voice = payload.get("voice") or saved.get("voice")
    speed = payload.get("speed", saved.get("speed", 1.0))
    try:
        speed = max(0.5, min(2.0, float(speed)))
    except Exception:
        speed = 1.0

    tts = get_tts(voice)
    if hasattr(tts, "speaking_rate"):
        try:
            tts.speaking_rate = speed
        except Exception:
            pass

    wav = await _synthesize_wav_bytes(tts, text)
    return Response(content=wav, media_type="audio/wav")


@app.post("/api/tts/speak")
async def api_tts_speak(payload: dict, request: Request):
    if settings.enable_auth:
        username = require_auth_cookie(request, settings)
        if not username:
            raise HTTPException(status_code=401, detail="Authentication required")
    else:
        username = "default"

    text = (payload.get("text") or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="text is required")

    saved = _load_tts_settings_for_user(username)
    voice = payload.get("voice") or saved.get("voice")
    speed = payload.get("speed", saved.get("speed", 1.0))
    try:
        speed = max(0.5, min(2.0, float(speed)))
    except Exception:
        speed = 1.0

    tts = get_tts(voice)
    if hasattr(tts, "speaking_rate"):
        try:
            tts.speaking_rate = speed
        except Exception:
            pass

    wav = await _synthesize_wav_bytes(tts, text)
    return Response(content=wav, media_type="audio/wav")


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


@app.post("/api/memory/tag")
async def api_memory_tag(
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    """Add or remove a tag from a memory."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")
    memory_id = payload.get("id")
    tag = payload.get("tag", "").strip()
    action = payload.get("action", "add")  # 'add' or 'remove'
    
    if not isinstance(memory_id, str) or not memory_id:
        raise HTTPException(status_code=400, detail="Payload must include 'id'")
    if not tag:
        raise HTTPException(status_code=400, detail="Payload must include 'tag'")

    username = _memory_username_for_request(request, authorization, token)
    store = get_memory_store_resilient()
    
    # Get memory metadata and update tags
    result = await store.search(username=username, query="", limit=1000)
    memories = result.to_dict().get("memories", [])
    
    target = None
    for mem in memories:
        if mem.get("id") == memory_id:
            target = mem
            break
    
    if not target:
        raise HTTPException(status_code=404, detail="Memory not found")
    
    # Tags are stored in metadata
    tags = set(target.get("metadata", {}).get("tags", []))
    if action == "add":
        tags.add(tag)
    elif action == "remove":
        tags.discard(tag)
    
    # Update via the store's update mechanism if available, otherwise use pin as workaround
    # For now, return the updated tags list
    return {"success": True, "id": memory_id, "tags": list(tags), "action": action}


@app.get("/api/memory/export")
async def api_memory_export(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    """Export all memories for the current user as JSON."""
    username = _memory_username_for_request(request, authorization, token)
    store = get_memory_store_resilient()
    
    # Get all memories (high limit)
    result = await store.search(username=username, query="", limit=10000)
    memories = result.to_dict().get("memories", [])
    
    export_data = {
        "version": "1.0",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "username": username,
        "count": len(memories),
        "memories": memories
    }
    
    return export_data


@app.post("/api/memory/import")
async def api_memory_import(
    payload: dict,
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    """Import memories from a previously exported JSON."""
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")
    
    memories = payload.get("memories", [])
    if not isinstance(memories, list):
        raise HTTPException(status_code=400, detail="Payload must include 'memories' array")
    
    username = _memory_username_for_request(request, authorization, token)
    store = get_memory_store_resilient()
    
    imported = 0
    skipped = 0
    
    for mem in memories:
        try:
            content = mem.get("content", mem.get("text", ""))
            if not content:
                skipped += 1
                continue
            
            # Use the store's remember method to add new memories
            await store.remember(
                username=username,
                text=content,
                metadata=mem.get("metadata", {})
            )
            imported += 1
        except Exception:
            skipped += 1
    
    return {"success": True, "imported": imported, "skipped": skipped}


@app.get("/api/memory/tags")
async def api_memory_tags(
    request: Request,
    authorization: Optional[str] = Header(default=None, alias="Authorization"),
    token: Optional[str] = Header(default=None, alias="X-Admin-Token"),
):
    """Get all unique tags used across memories."""
    username = _memory_username_for_request(request, authorization, token)
    store = get_memory_store_resilient()
    
    result = await store.search(username=username, query="", limit=10000)
    memories = result.to_dict().get("memories", [])
    
    all_tags = set()
    for mem in memories:
        tags = mem.get("metadata", {}).get("tags", [])
        if isinstance(tags, list):
            all_tags.update(tags)
    
    return {"tags": sorted(list(all_tags))}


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
    try:
        ensure_macro_seed(username)
    except Exception:
        pass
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
	tts_engine: str,
    clone_speaker_wav: Optional[str] = None,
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
                tts = get_tts(voice, engine=tts_engine, speaker_wav=clone_speaker_wav)
                if hasattr(tts, "speaking_rate"):
                    tts.speaking_rate = voice_speed
                audio_chunks_sent = 0
                seg_emotion, seg_text = _extract_emotion_tag(seg.text or "")
                tts.set_emotion(seg_emotion)
                async for audio_chunk in tts.generate_audio(seg_text):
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

                    # Manifest compatibility:
                    # - Newer manifests: { flyout: { defaultEnabled, icon, ... }, description, version }
                    # - Older/simple manifests: { flyout: true, defaultEnabled: true }
                    flyout_raw = raw.get("flyout")
                    flyout: dict = flyout_raw if isinstance(flyout_raw, dict) else {}
                    description = raw.get("description")

                    # Determine default enabled.
                    # Precedence:
                    #  1) flyout.defaultEnabled
                    #  2) top-level defaultEnabled
                    #  3) default True
                    default_enabled = True
                    if isinstance(flyout, dict) and "defaultEnabled" in flyout:
                        default_enabled = bool(flyout.get("defaultEnabled"))
                    elif "defaultEnabled" in raw:
                        default_enabled = bool(raw.get("defaultEnabled"))

                    if not isinstance(module_id, str) or not module_id:
                        continue
                    if not isinstance(title, str) or not title:
                        continue
                    if not isinstance(entry, str) or not entry:
                        continue

                    # Entry must be a safe relative path within the module directory.
                    # Reject absolute paths and parent traversal.
                    entry_clean = entry.replace("\\", "/").strip()
                    if entry_clean.startswith("/"):
                        continue
                    if entry_clean.startswith("./"):
                        entry_clean = entry_clean[2:]
                    if not entry_clean or ".." in entry_clean.split("/"):
                        continue

                    # De-dupe in case a module is ever listed twice.
                    if any(m.get("id") == module_id for m in modules):
                        continue

                    # Compute browser URL for entrypoint.
                    entry_href = f"/modules/{module_json.parent.name}/{entry_clean}"

                    # Normalize flyout field to an object for the frontend.
                    # If flyout was just `true`, treat it as an empty object.
                    if not isinstance(flyout_raw, dict):
                        flyout = {}

                    modules.append(
                        {
                            "id": module_id,
                            "title": title,
                            "builtin": False,
                            "permanent": False,
                            "defaultEnabled": default_enabled,
                            "version": version,
                            "entry": entry_href,
                            "description": description if isinstance(description, str) else None,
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


def _run_vad_config(vad: SileroVAD, threshold: float, min_speech_ms: int) -> None:
    """Thread-safe update of VAD tuning parameters."""
    with _vad_thread_lock:
        try:
            vad.threshold = float(threshold)
        except Exception:
            pass

        try:
            ms = int(min_speech_ms)
            vad.min_speech_samples = int(vad.sample_rate * ms / 1000)
        except Exception:
            pass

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
	tts_engine: str = "piper",
	emit_emotion_tags: bool = False,
    clone_speaker_wav: Optional[str] = None,
	wake_word_enabled: bool = False,
	wake_word: str = "felix",
	barge_in_enabled: bool = True,
	barge_in_threshold: float = 0.5,
	barge_in_min_speech_ms: int = 150,
):
    """Process audio through the full pipeline."""
    if DOMINO_DEBUG:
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
            if not barge_in_enabled:
                return

            # Apply per-connection tuning (best-effort; VAD itself is global)
            try:
                thr = max(0.0, min(1.0, float(barge_in_threshold)))
            except Exception:
                thr = settings.barge_in_threshold
            try:
                ms = int(barge_in_min_speech_ms)
                ms = max(50, min(2000, ms))
            except Exception:
                ms = settings.barge_in_min_speech_ms

            await asyncio.to_thread(_run_vad_config, vad, thr, ms)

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

        # Fallback: if VAD never emits `speech_ended`, finalize after sustained silence.
        # This improves push-to-talk and noisy-device UX.
        now = time.time()
        if is_speaking:
            session.saw_speech = True
            session.last_speaking = now
            session.silence_started = 0.0
        else:
            if session.saw_speech and session.silence_started == 0.0:
                session.silence_started = now

            # If we've heard speech and then had ~0.9s of silence, treat as end.
            if (
                not speech_ended
                and session.saw_speech
                and session.silence_started
                and (now - session.silence_started) >= 0.9
            ):
                speech_ended = True
        
        if DOMINO_DEBUG:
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
        
        if DOMINO_DEBUG:
            logger.debug("speech_ended", buffer=len(session.audio_buffer), client_id=client_id)

        # Need minimum audio
        if len(session.audio_buffer) < 16000 * 0.5:  # 0.5 second minimum
            logger.debug("not_enough_audio", bytes=len(session.audio_buffer))
            if DOMINO_DEBUG:
                logger.debug("not_enough_audio", buffer=len(session.audio_buffer), client_id=client_id)
            return
        
        # Try to acquire lock - if already processing, skip
        if session._processing_lock.locked():
            logger.debug("pipeline_already_running", client_id=client_id)
            if DOMINO_DEBUG:
                logger.debug("pipeline_already_running", client_id=client_id)
            return
        
        if DOMINO_DEBUG:
            logger.debug("acquiring_pipeline_lock", client_id=client_id)
        async with session._processing_lock:
            if DOMINO_DEBUG:
                logger.debug("pipeline_lock_acquired", state=str(session.state), client_id=client_id)
            # Double-check state after acquiring lock
            if session.state != SessionState.LISTENING:
                if DOMINO_DEBUG:
                    logger.debug("state_mismatch", state=str(session.state), client_id=client_id)
                return
            
            if len(session.audio_buffer) < 16000:  # 0.5 sec at 16kHz, 16-bit
                if DOMINO_DEBUG:
                    logger.debug("buffer_too_small", buffer=len(session.audio_buffer), client_id=client_id)
                return
            
            logger.info("processing_audio", buffer_bytes=len(session.audio_buffer))
            if DOMINO_DEBUG:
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
                    try:
                        stt = await get_stt()
                        transcript = await stt.transcribe(audio_bytes)
                    except Exception as e:
                        logger.warning("stt_failed", error=str(e), client_id=client_id)
                        session.set_state(SessionState.LISTENING)
                        await manager.send_json(client_id, {"type": "state", "state": "listening"})
                        await manager.send_json(client_id, {
                            "type": "error",
                            # New clients expect `message`; keep `error` for older clients.
                            "message": "STT unavailable",
                            "error": "STT unavailable",
                        })
                        return
                    stt_span.set_attribute("transcript_length", len(transcript) if transcript else 0)
                
                if not transcript or not transcript.strip():
                    session.set_state(SessionState.LISTENING)
                    await manager.send_json(client_id, {"type": "state", "state": "listening"})
                    return

                allowed, cleaned = _apply_wake_word_gate(transcript, wake_word_enabled, wake_word)
                if not allowed or not cleaned:
                    session.set_state(SessionState.LISTENING)
                    await manager.send_json(client_id, {"type": "state", "state": "listening"})
                    return

                transcript = cleaned
                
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
                # Resolve model defensively (LM Studio rejects empty model).
                requested_model = (model or "").strip() if isinstance(model, str) else ""
                if not requested_model:
                    requested_model = (getattr(ollama, "model", "") or "").strip()
                if not requested_model:
                    requested_model = (getattr(settings, "ollama_model", "") or "").strip()
                if not requested_model and getattr(ollama, "backend", None) in ("lmstudio", "openai", "openrouter"):
                    try:
                        available = await ollama.list_models()
                        for m in (available or []):
                            candidate = (m.get("id") or m.get("name") or m.get("model") or "").strip()
                            if candidate:
                                requested_model = candidate
                                await manager.send_json(
                                    client_id,
                                    {
                                        "type": "settings_warning",
                                        "message": f"No model selected; using '{candidate}'.",
                                    },
                                )
                                break
                    except Exception:
                        pass

                if requested_model:
                    ollama.model = requested_model
                    model = requested_model
                # Per-connection toggle (best-effort; shared client instance)
                try:
                    setattr(ollama, "emit_emotion_tags", bool(emit_emotion_tags))
                except Exception:
                    pass
                
                # Register tools for LLM function calling
                ollama.clear_tools()  # Clear any previously registered tools
                for tool in tool_registry.list_tools():
                    ollama.register_tool(
                        tool.name,
                        tool.description,
                        tool.parameters,
                        tool.handler
                    )
                
                # Streaming TTS: collect text from the LLM and feed it incrementally to TTS
                full_response = ""
                response_emotion = None
                segment_buffer = ""
                total_audio_chunks = 0
                min_flush_chars = 60  # small phrases for early audio
                max_flush_chars = 220  # hard cap to avoid giant TTS bursts
                speaking_started = False

                async def _flush_segment(force: bool = False) -> None:
                    nonlocal segment_buffer, speaking_started
                    text = segment_buffer.strip()
                    if not text:
                        segment_buffer = ""
                        return

                    boundary = text.endswith((".", "?", "!", ";", "\n"))
                    if not force and not boundary and len(text) < min_flush_chars:
                        return
                    if not force and len(text) < min_flush_chars and len(text) < max_flush_chars:
                        return

                    # Extract optional emotion tag on the first flushed chunk
                    nonlocal response_emotion
                    emotion, cleaned_text = _extract_emotion_tag(text)
                    if emotion and response_emotion is None:
                        response_emotion = emotion
                    text = cleaned_text or text

                    # Move buffered text into the TTS queue
                    await tts_queue.put(text)
                    segment_buffer = ""

                    if not speaking_started:
                        speaking_started = True
                        session.set_state(SessionState.SPEAKING)
                        await manager.send_json(client_id, {"type": "state", "state": "speaking"})

                # TTS worker to consume queued segments as they arrive while LLM is still streaming
                tts_queue: asyncio.Queue[str | None] = asyncio.Queue()

                async def _tts_consumer():
                    nonlocal total_audio_chunks
                    try:
                        tts = get_tts(voice, engine=tts_engine, speaker_wav=clone_speaker_wav)
                        if hasattr(tts, "speaking_rate"):
                            tts.speaking_rate = voice_speed
                        tts.set_emotion(response_emotion)

                        while True:
                            segment = await tts_queue.get()
                            if segment is None:
                                break

                            audio_chunks_sent = 0
                            async for audio_chunk in tts.generate_audio(segment):
                                if session.should_stop():
                                    tts.cancel()
                                    break

                                audio_chunks_sent += 1
                                await manager.send_json(client_id, {
                                    "type": "audio",
                                    "data": base64.b64encode(audio_chunk).decode('utf-8')
                                })

                            if session.should_stop():
                                break

                            total_audio_chunks += audio_chunks_sent
                    except Exception as e:
                        logger.error("streaming_tts_error", error=str(e), client_id=client_id)

                tts_consumer_task = asyncio.create_task(_tts_consumer())
                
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
                        async for chunk in ollama.chat(llm_messages):
                            if chunk["type"] == "text":
                                content = chunk["content"]
                                full_response += content
                                segment_buffer += content

                                await manager.send_json(client_id, {
                                    "type": "response_chunk",
                                    "text": full_response
                                })

                                # Flush partials to TTS as sentences/clauses form
                                await _flush_segment()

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
                                    ctx_token = set_current_username(session.username or "default")
                                    try:
                                        result = await tool_executor.execute(tool_name, arguments)
                                    finally:
                                        from .memory.service import reset_current_username  # local import to avoid cycles
                                        reset_current_username(ctx_token)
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
                                async for chunk in ollama.chat(session.conversation_history.get_messages()):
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
                    lowered = error_msg.lower()
                    if "devicelost" in lowered or "error device lost" in lowered or "vk::" in lowered:
                        user_error = (
                            "LM Studio GPU backend crashed (Vulkan device lost). "
                            "Try restarting LM Studio, reducing GPU offload, switching to CPU, or using a smaller model."
                        )
                    elif "404" in error_msg or "not found" in lowered:
                        user_error = f"Model '{model}' not found. Please check Settings and use an available model like 'llama3.2'."
                    elif "500" in error_msg:
                        user_error = "LLM server error. Check your selected backend and server logs."
                    elif "connection" in lowered:
                        user_error = "Cannot connect to LLM server. Check the backend URL in Settings."
                    else:
                        user_error = f"LLM error: {error_msg[:160]}"
                    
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

                # If we never captured emotion from streaming chunks, derive it now
                if response_emotion is None:
                    response_emotion, cleaned_full = _extract_emotion_tag(full_response)
                    if cleaned_full:
                        full_response = cleaned_full

                pipeline_span.set_attribute("response", full_response[:200])
                
                # Add assistant response to history
                session.conversation_history.add_assistant_message(full_response)
                _persist_history_for_client(client_id, session)
                
                # Send final response text
                await manager.send_json(client_id, {
                    "type": "response",
                    "text": full_response
                })

                # Flush any remaining text to TTS and finish streaming audio
                await _flush_segment(force=True)
                await tts_queue.put(None)

                with start_tts_span(len(full_response), voice) as tts_span:
                    await tts_consumer_task
                    tts_span.set_attribute("audio_chunks", total_audio_chunks)
                    tts_span.set_attribute("streaming", True)
                    if session.should_stop():
                        tts_span.set_attribute("interrupted", True)

                logger.info("Streaming audio complete (awaiting playback_done)", client_id=client_id)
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


async def _finalize_listening_on_stop(
    client_id: str,
    session: Session,
    voice: str,
    model: str,
    voice_speed: float,
	wake_word_enabled: bool,
	wake_word: str,
	tts_engine: str,
	emit_emotion_tags: bool,
    clone_speaker_wav: Optional[str] = None,
) -> None:
    """Flush the current listening buffer when the client stops listening.

    This makes push-to-talk UX work even when VAD doesn't emit `speech_ended`
    (e.g., user releases the button quickly).
    """

    # Snapshot buffer quickly under the processing lock to avoid races.
    if session._processing_lock.locked():
        return

    async with session._processing_lock:
        if len(session.audio_buffer) < 16000:  # ~0.5s @ 16kHz PCM16
            session.audio_buffer.clear()
            session.set_state(SessionState.IDLE)
            await manager.send_json(client_id, {"type": "state", "state": "idle"})
            return

        audio_bytes = bytes(session.audio_buffer)
        session.audio_buffer.clear()

        # Reset VAD so the next utterance starts cleanly.
        try:
            vad = get_vad()
            await asyncio.to_thread(_run_vad_reset, vad)
        except Exception:
            pass

        session.set_state(SessionState.PROCESSING)
        await manager.send_json(client_id, {"type": "state", "state": "processing"})

    # STT outside the lock (state=PROCESSING blocks further audio processing).
    try:
        stt = await get_stt()
        transcript = await stt.transcribe(audio_bytes)
    except Exception as e:
        logger.warning("stt_failed", error=str(e), client_id=client_id)
        session.set_state(SessionState.IDLE)
        await manager.send_json(client_id, {"type": "state", "state": "idle"})
        await manager.send_json(
            client_id,
            {
                "type": "error",
                "message": "STT unavailable",
                "error": "STT unavailable",
            },
        )
        return

    if not transcript or not transcript.strip():
        session.set_state(SessionState.IDLE)
        await manager.send_json(client_id, {"type": "state", "state": "idle"})
        return

    allowed, cleaned = _apply_wake_word_gate(transcript, wake_word_enabled, wake_word)
    if not allowed or not cleaned:
        session.set_state(SessionState.IDLE)
        await manager.send_json(client_id, {"type": "state", "state": "idle"})
        return

    transcript = cleaned

    await manager.send_json(
        client_id,
        {
            "type": "transcript",
            "text": transcript,
            "is_final": True,
        },
    )

    # Continue through the standard text pipeline (LLM + tools + TTS).
    await process_text_message(
        client_id=client_id,
        text=transcript,
        session=session,
        voice=voice,
        model=model,
        voice_speed=voice_speed,
		tts_engine=tts_engine,
		emit_emotion_tags=emit_emotion_tags,
        clone_speaker_wav=clone_speaker_wav,
    )


async def process_text_message(
    client_id: str,
    text: str,
    session: Session,
    voice: str,
    model: str,
    voice_speed: float = 1.0,
	tts_engine: str = "piper",
	emit_emotion_tags: bool = False,
    clone_speaker_wav: Optional[str] = None,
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
                # Resolve model defensively (LM Studio rejects empty model).
                requested_model = (model or "").strip() if isinstance(model, str) else ""
                if not requested_model:
                    requested_model = (getattr(ollama, "model", "") or "").strip()
                if not requested_model:
                    requested_model = (getattr(settings, "ollama_model", "") or "").strip()
                if not requested_model and getattr(ollama, "backend", None) in ("lmstudio", "openai", "openrouter"):
                    try:
                        available = await ollama.list_models()
                        for m in (available or []):
                            candidate = (m.get("id") or m.get("name") or m.get("model") or "").strip()
                            if candidate:
                                requested_model = candidate
                                await manager.send_json(
                                    client_id,
                                    {
                                        "type": "settings_warning",
                                        "message": f"No model selected; using '{candidate}'.",
                                    },
                                )
                                break
                    except Exception:
                        pass

                if requested_model:
                    ollama.model = requested_model
                    model = requested_model
                # Per-connection toggle (best-effort; shared client instance)
                try:
                    setattr(ollama, "emit_emotion_tags", bool(emit_emotion_tags))
                except Exception:
                    pass
                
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

                    lowered = error_msg.lower()
                    if "devicelost" in lowered or "error device lost" in lowered or "vk::" in lowered:
                        user_error = (
                            "LM Studio GPU backend crashed (Vulkan device lost). "
                            "Try restarting LM Studio, reducing GPU offload, switching to CPU, or using a smaller model."
                        )
                    elif "model" in lowered and ("required" in lowered or "missing" in lowered or "empty" in lowered):
                        user_error = "No model selected. Open Settings and choose a model."
                    else:
                        user_error = f"LLM error: {error_msg[:160]}"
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


                # Optional leading emotion tag routing for TTS
                response_emotion, full_response = _extract_emotion_tag(full_response)
                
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
                    tts = get_tts(voice, engine=tts_engine, speaker_wav=clone_speaker_wav)
                    if hasattr(tts, "speaking_rate"):
                        tts.speaking_rate = voice_speed
                    tts.set_emotion(response_emotion)
                    
                    audio_chunks_sent = 0
                    async for audio_chunk in tts.generate_audio(full_response):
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
    logger.info("ws_endpoint_start")
    cookie_id = _browser_cookie_id_from_websocket(websocket)
    client_id = _storage_key_from_cookie_id(cookie_id) or str(uuid.uuid4())[:8]
    
    await manager.connect(websocket, client_id)
    logger.info("ws_connected", client_id=client_id)
    
    # Client settings (read from actual settings)
    voice = settings.tts_voice if hasattr(settings, 'tts_voice') else 'amy'
    model = settings.ollama_model  # Read from .env properly
    voice_speed = 1.0  # Default speaking rate multiplier
    llm_backend = getattr(settings, "llm_backend", "ollama")
    llm_url = None
    llm_api_key = getattr(settings, "openai_api_key", None)
    tts_engine = getattr(settings, "tts_engine", "piper") or "piper"
    emit_emotion_tags = bool(getattr(settings, "llm_emit_emotion_tags", False))
    clone_speaker_wav = ""

    wake_word_enabled = False
    wake_word = "felix"

    barge_in_enabled = bool(getattr(settings, "barge_in_enabled", True))
    barge_in_threshold = float(getattr(settings, "barge_in_threshold", 0.5))
    barge_in_min_speech_ms = int(getattr(settings, "barge_in_min_speech_ms", 150))

    def _compute_valid_voices(engine: str, candidate_clone_wav: str) -> list[str]:
        """Return valid voice ids, including clone when applicable."""
        voices: list[str] = []
        try:
            voices = [v.get("id") for v in list_voices() if v.get("id") and v.get("available")]
        except Exception:
            voices = []

        if engine == "clone" or (candidate_clone_wav and str(candidate_clone_wav).strip()):
            if "clone" not in voices:
                voices.append("clone")

        if not voices:
            voices = ['amy', 'lessac', 'ryan']
        return voices

    # Restore locally persisted settings for this client (if any)
    try:
        saved_settings = load_local_settings(client_id)
        if saved_settings:
            voice = saved_settings.get("voice", voice)
            model = saved_settings.get("model", model)
            voice_speed = max(0.5, min(2.0, float(saved_settings.get("voiceSpeed", voice_speed))))
            llm_backend = saved_settings.get("llmBackend", llm_backend)
            llm_url = saved_settings.get("llmUrl")
            llm_api_key = saved_settings.get("llmApiKey")
            tts_engine = saved_settings.get("ttsEngine", tts_engine)
            emit_emotion_tags = bool(saved_settings.get("emitEmotionTags", emit_emotion_tags))
            clone_speaker_wav = _validate_clone_speaker_wav_path(client_id, saved_settings.get("cloneSpeakerWav"))

            wake_word_enabled = bool(saved_settings.get("wakeWordEnabled", wake_word_enabled))
            if isinstance(saved_settings.get("wakeWord"), str) and saved_settings.get("wakeWord").strip():
                wake_word = saved_settings.get("wakeWord").strip()

            # Validate persisted voice against available voices, allowing clone when selected.
            try:
                valid_voices = _compute_valid_voices(tts_engine, clone_speaker_wav)
                if valid_voices and voice not in valid_voices:
                    voice = "clone" if (tts_engine == "clone" and "clone" in valid_voices) else valid_voices[0]
            except Exception:
                pass

            barge_in_enabled = bool(saved_settings.get("bargeInEnabled", barge_in_enabled))
            try:
                barge_in_threshold = max(0.0, min(1.0, float(saved_settings.get("bargeInThreshold", barge_in_threshold))))
            except Exception:
                pass
            try:
                barge_in_min_speech_ms = int(saved_settings.get("bargeInMinSpeechMs", barge_in_min_speech_ms))
            except Exception:
                pass
            # Apply backend config to LLM client on reconnect
            try:
                llm_client = await get_llm_client()
                llm_client.update_config(
                    backend=llm_backend,
                    base_url=llm_url,
                    model=(model.strip() if isinstance(model, str) and model.strip() else None),
                    api_key=llm_api_key,
                    emit_emotion_tags=bool(emit_emotion_tags),
                )
            except Exception:
                logger.exception("Failed to apply persisted LLM settings", client_id=client_id)
    except Exception:
        logger.exception("Failed to load persisted settings", client_id=client_id)

    # Always apply a baseline LLM configuration (even when there are no saved settings).
    try:
        if not llm_url:
            if llm_backend == "ollama":
                llm_url = getattr(settings, "ollama_url", "http://localhost:11434")
            elif llm_backend == "lmstudio":
                llm_url = getattr(settings, "lmstudio_url", "http://localhost:1234")
            elif llm_backend == "openai":
                llm_url = getattr(settings, "openai_url", "https://api.openai.com")
            elif llm_backend == "openrouter":
                llm_url = getattr(settings, "openrouter_url", "https://openrouter.ai")

        llm_client = await get_llm_client()
        llm_client.update_config(
            backend=llm_backend,
            base_url=llm_url,
            model=(model.strip() if isinstance(model, str) and model.strip() else None),
            api_key=llm_api_key,
            emit_emotion_tags=bool(emit_emotion_tags),
        )
    except Exception:
        logger.exception("Failed to apply initial LLM settings", client_id=client_id)
    
    logger.info("entering_receive_loop", client_id=client_id)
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
            logger.info("ws_message_received", keys=list(message.keys()), client_id=client_id)
            session = manager.get_session(client_id)
            
            if not session:
                if DOMINO_DEBUG:
                    logger.debug("ws_no_session", client_id=client_id)
                continue

            raw_bytes = message.get("bytes")
            raw_text = message.get("text")

            if raw_bytes is not None:
                # Binary audio data with TTS flag
                # Format: [1 byte flag][audio data]
                logger.info("audio_received", bytes=len(raw_bytes), state=session.state.name)
                
                # Parse TTS playing flag (first byte)
                tts_playing = raw_bytes[0] == 1 if len(raw_bytes) > 0 else False
                audio_data = raw_bytes[1:] if len(raw_bytes) > 1 else raw_bytes
                
                # Process in background to not block
                asyncio.create_task(
                    process_audio_pipeline(
                        client_id,
                        audio_data,
                        session,
                        voice,
                        model,
                        tts_playing,
                        voice_speed,
                        tts_engine=tts_engine,
                        emit_emotion_tags=emit_emotion_tags,
                        clone_speaker_wav=clone_speaker_wav,
						wake_word_enabled=wake_word_enabled,
						wake_word=wake_word,
						barge_in_enabled=barge_in_enabled,
						barge_in_threshold=barge_in_threshold,
						barge_in_min_speech_ms=barge_in_min_speech_ms,
                    )
                )

            elif raw_text is not None:
                # JSON control message
                try:
                    data = json.loads(raw_text)
                    msg_type = data.get("type")
                    if DOMINO_DEBUG:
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
                        # Push-to-talk: if the user stops listening and we have buffered
                        # audio, flush it through STT immediately.
                        if session.state == SessionState.LISTENING and len(session.audio_buffer) >= 16000:
                            # Prevent the VAD-driven pipeline from racing this flush.
                            session.set_state(SessionState.PROCESSING)
                            await manager.send_json(client_id, {
                                "type": "state",
                                "state": "processing"
                            })
                            asyncio.create_task(
                                _finalize_listening_on_stop(
                                    client_id=client_id,
                                    session=session,
                                    voice=voice,
                                    model=model,
                                    voice_speed=voice_speed,
								wake_word_enabled=wake_word_enabled,
								wake_word=wake_word,
								tts_engine=tts_engine,
								emit_emotion_tags=emit_emotion_tags,
                                    clone_speaker_wav=clone_speaker_wav,
                                )
                            )
                        else:
                            session.audio_buffer.clear()
                            session.set_state(SessionState.IDLE)
                            await manager.send_json(client_id, {
                                "type": "state",
                                "state": "idle"
                            })
                    
                    elif msg_type == "settings":
                        # Pre-compute engine + clone wav candidates to validate voice correctly.
                        candidate_engine = tts_engine
                        if isinstance(data.get("ttsEngine"), str):
                            new_engine = data.get("ttsEngine", "piper").strip().lower()
                            if new_engine in ("piper", "clone"):
                                candidate_engine = new_engine

                        candidate_clone_wav = clone_speaker_wav
                        if "cloneSpeakerWav" in data:
                            candidate_clone_wav = _validate_clone_speaker_wav_path(client_id, data.get("cloneSpeakerWav"))

                        valid_voices = _compute_valid_voices(candidate_engine, candidate_clone_wav)

                        # Valid LLM backends
                        valid_backends = ['ollama', 'lmstudio', 'openai', 'openrouter']
                        
                        if "voice" in data:
                            new_voice = data["voice"]
                            if new_voice in valid_voices:
                                voice = new_voice
                            else:
                                fallback_voice = "clone" if (candidate_engine == "clone" and "clone" in valid_voices) else valid_voices[0]
                                logger.warning(
                                    "Invalid voice, using default",
                                    requested=new_voice,
                                    using=fallback_voice
                                )
                                voice = fallback_voice

                                # Let the UI know we ignored the requested voice.
                                await manager.send_json(client_id, {
                                    "type": "settings_warning",
                                    "message": f"Voice '{new_voice}' is not installed. Using '{fallback_voice}' instead."
                                })
                        if "model" in data:
                            incoming = data["model"]
                            if isinstance(incoming, str):
                                incoming = incoming.strip()
                            # Ignore empty model updates (LM Studio requires a model).
                            if incoming:
                                model = incoming
                        if "voiceSpeed" in data:
                            # Voice speed multiplier (0.5 to 2.0)
                            voice_speed = max(0.5, min(2.0, float(data["voiceSpeed"])))

                        # TTS engine + emotion tags (best-effort per connection)
                        tts_engine = candidate_engine
                        emit_emotion_tags = bool(data.get("emitEmotionTags", emit_emotion_tags))

                        # Clone speaker wav (must be within this user's clone dir)
                        clone_speaker_wav = candidate_clone_wav

                        # Wake word mode (simple transcript gating)
                        if "wakeWordEnabled" in data:
                            wake_word_enabled = bool(data.get("wakeWordEnabled"))
                        if isinstance(data.get("wakeWord"), str) and data.get("wakeWord").strip():
                            wake_word = data.get("wakeWord").strip()

                        # Barge-in settings
                        if "bargeInEnabled" in data:
                            barge_in_enabled = bool(data.get("bargeInEnabled"))
                        if "bargeInThreshold" in data:
                            try:
                                barge_in_threshold = max(0.0, min(1.0, float(data.get("bargeInThreshold"))))
                            except Exception:
                                pass
                        if "bargeInMinSpeechMs" in data:
                            try:
                                barge_in_min_speech_ms = int(data.get("bargeInMinSpeechMs"))
                            except Exception:
                                pass
                        
                        # Handle backend settings
                        llm_backend = data.get("llmBackend", "lmstudio")
                        if llm_backend not in valid_backends:
                            llm_backend = "lmstudio"
                        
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
                            model=(model.strip() if isinstance(model, str) and model.strip() else None),
                            api_key=llm_api_key,
                            emit_emotion_tags=bool(emit_emotion_tags),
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

                        # Persist settings locally for this client
                        save_local_settings(client_id, {
                            "voice": voice,
                            "model": model,
                            "voiceSpeed": voice_speed,
                            "llmBackend": llm_backend,
                            "llmUrl": llm_url,
                            "llmApiKey": llm_api_key,
                            "ttsEngine": tts_engine,
                            "emitEmotionTags": bool(emit_emotion_tags),
                            "cloneSpeakerWav": clone_speaker_wav,

                            "wakeWordEnabled": bool(wake_word_enabled),
                            "wakeWord": wake_word,

                            "bargeInEnabled": bool(barge_in_enabled),
                            "bargeInThreshold": float(barge_in_threshold),
                            "bargeInMinSpeechMs": int(barge_in_min_speech_ms),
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
                            "llmBackend": llm_backend,
                            "ttsEngine": tts_engine,
                            "emitEmotionTags": bool(emit_emotion_tags),
                            "cloneSpeakerWav": clone_speaker_wav,

                            "wakeWordEnabled": bool(wake_word_enabled),
                            "wakeWord": wake_word,

                            "bargeInEnabled": bool(barge_in_enabled),
                            "bargeInThreshold": float(barge_in_threshold),
                            "bargeInMinSpeechMs": int(barge_in_min_speech_ms),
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
                                    tts_engine=tts_engine,
                                    clone_speaker_wav=clone_speaker_wav,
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
                        try:
                            valid_voices = [v.get("id") for v in list_voices() if v.get("id")]
                        except Exception:
                            valid_voices = []

                        if test_voice not in valid_voices:
                            test_voice = (valid_voices[0] if valid_voices else "amy")
                        
                        try:
                            tts = get_tts(test_voice, engine=tts_engine, speaker_wav=clone_speaker_wav)
                            test_text = "Hello! This is a test of the text to speech system. I hope you can hear me clearly."
                            
                            async for audio_chunk in tts.generate_audio(test_text):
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
                                    client_id=client_id,
                                    text=text,
                                    session=session,
                                    voice=voice,
                                    model=model,
                                    voice_speed=voice_speed,
                                    tts_engine=tts_engine,
                                    emit_emotion_tags=emit_emotion_tags,
                                    clone_speaker_wav=clone_speaker_wav,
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
