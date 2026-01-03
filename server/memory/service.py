from __future__ import annotations

from typing import Optional
from contextvars import ContextVar, Token

import structlog

from ..config import settings
from .local_json_store import LocalJsonMemoryStore, ensure_seed
from .openmemory_store import OpenMemoryStore
from .store_base import MemoryStore
from .models import MemorySearchResult

logger = structlog.get_logger()

_store: Optional[MemoryStore] = None

# Context variable for tracking current username across async calls
_current_username: ContextVar[str] = ContextVar("current_username", default="default")


def set_current_username(username: str) -> Token[str]:
    """Set the current username in context. Returns a token for resetting."""
    return _current_username.set(username)


def reset_current_username(token: Token[str]) -> None:
    """Reset username context to previous value using the token."""
    _current_username.reset(token)


def get_current_username() -> str:
    """Get the current username from context."""
    return _current_username.get()


def get_memory_store() -> MemoryStore:
    """Return the best available MemoryStore.

    Preference order:
    1) OpenMemory SDK (local mode)
    2) Local JSON fallback per user
    """
    global _store
    if _store is not None:
        return _store

    # Try OpenMemory first.
    try:
        # Import check only; construction happens lazily.
        import openmemory  # type: ignore  # noqa: F401

        _store = OpenMemoryStore()
        logger.info("memory_store_selected", backend="openmemory")
        return _store
    except Exception:
        logger.info("memory_store_selected", backend="local")
        _store = LocalJsonMemoryStore()
        return _store


class ResilientMemoryStore(MemoryStore):
    """Wrapper that falls back to local store when the primary store fails."""

    def __init__(self, primary: MemoryStore, fallback: MemoryStore):
        self.primary = primary
        self.fallback = fallback

    async def search(self, username: str, query: str, limit: int = 25, cursor: Optional[str] = None) -> MemorySearchResult:
        try:
            return await self.primary.search(username=username, query=query, limit=limit, cursor=cursor)
        except Exception as e:
            logger.warning("memory_store_primary_failed", error=str(e))
            return await self.fallback.search(username=username, query=query, limit=limit, cursor=cursor)

    async def pin(self, username: str, memory_id: str, pinned: bool) -> bool:
        try:
            changed = await self.primary.pin(username=username, memory_id=memory_id, pinned=pinned)
            if changed:
                return True
        except Exception as e:
            logger.warning("memory_pin_primary_failed", error=str(e))
        return await self.fallback.pin(username=username, memory_id=memory_id, pinned=pinned)

    async def forget(self, username: str, memory_id: str) -> bool:
        try:
            deleted = await self.primary.forget(username=username, memory_id=memory_id)
            if deleted:
                return True
        except Exception as e:
            logger.warning("memory_forget_primary_failed", error=str(e))
        return await self.fallback.forget(username=username, memory_id=memory_id)


def username_bucket(username: Optional[str]) -> str:
    if not settings.enable_auth:
        return "default"
    return username or "anonymous"


def ensure_user_seed(username: str) -> None:
    # Only seed local store.
    try:
        ensure_seed(username)
    except Exception:
        pass


def get_memory_store_resilient() -> MemoryStore:
    """Preferred accessor for API + tools.

    If OpenMemory is available but fails at runtime (e.g. embeddings endpoint mismatch),
    we transparently fall back to the local JSON store.
    """
    primary = get_memory_store()
    fallback = LocalJsonMemoryStore()
    if isinstance(primary, LocalJsonMemoryStore):
        return primary
    return ResilientMemoryStore(primary=primary, fallback=fallback)
