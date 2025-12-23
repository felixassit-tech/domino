from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Optional

import structlog

from .models import MemoryItem, MemorySearchResult
from .store_base import MemoryStore

logger = structlog.get_logger()


class OpenMemoryStore(MemoryStore):
    """OpenMemory-backed store.

    This uses the Python SDK if installed. We keep it best-effort so Felix still runs when memory is degraded.
    """

    def __init__(self) -> None:
        self._memory = None

    def _get_memory(self):
        if self._memory is not None:
            return self._memory
        from openmemory import OpenMemory  # type: ignore

        # Mirror existing tool config (local mode + sqlite + ollama embeddings)
        from pathlib import Path
        from ..tools.builtin.memory_tools import MEMORY_DB_PATH

        self._memory = OpenMemory(
            mode="local",
            path=str(Path(MEMORY_DB_PATH)),
            tier="smart",
            embeddings={
                "provider": "ollama",
                "ollama": {"url": "http://localhost:11434"},
                "model": "nomic-embed-text",
            },
        )
        logger.info("openmemory_store_ready", path=str(MEMORY_DB_PATH))
        return self._memory

    async def search(self, username: str, query: str, limit: int = 25, cursor: Optional[str] = None) -> MemorySearchResult:
        # OpenMemory local store isn't per-user in this repo today; we namespace via tags.
        q = (query or "").strip()

        def _run():
            mem = self._get_memory()
            # Query returns scored memory dicts.
            return mem.query(q or "*", k=max(1, min(limit, 50)))

        loop = asyncio.get_event_loop()
        raw = await loop.run_in_executor(None, _run)
        items = []
        for r in (raw or []):
            text = r.get("content") or r.get("text") or ""
            mem_id = str(r.get("id") or "")
            items.append(
                MemoryItem(
                    id=mem_id,
                    text=str(text),
                    created_at=str(r.get("created_at") or r.get("createdAt") or datetime.utcnow().isoformat() + "Z"),
                    source="openmemory",
                    tags=list(r.get("tags") or []),
                    pinned=bool(r.get("pinned") or False),
                    meta={"score": r.get("score")},
                )
            )
        return MemorySearchResult(items=items, cursor=None, backend="openmemory")

    async def pin(self, username: str, memory_id: str, pinned: bool) -> bool:
        # SDK doesn't expose pin; emulate with no-op for now.
        return False

    async def forget(self, username: str, memory_id: str) -> bool:
        def _run():
            return self._get_memory().delete(memory_id)

        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, _run)
        return True
