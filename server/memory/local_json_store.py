from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..config import settings
from .models import MemoryItem, MemorySearchResult
from .store_base import MemoryStore


def _user_dir(username: str) -> Path:
    return Path(settings.data_dir).resolve() / "users" / username


def _memory_path(username: str) -> Path:
    return _user_dir(username) / "memory.json"


def _seed_marker_path(username: str) -> Path:
    """Marker file indicating we've already seeded the fallback store.

    This prevents re-creating the seed item if the user deletes it.
    """

    return _user_dir(username) / ".memory_seeded"


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.flush()
    tmp.replace(path)


def _load_items(username: str) -> List[Dict[str, Any]]:
    path = _memory_path(username)
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [d for d in data if isinstance(d, dict)]
    except Exception:
        return []
    return []


def _save_items(username: str, items: List[Dict[str, Any]]) -> None:
    _atomic_write_json(_memory_path(username), items)


def _make_id(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


class LocalJsonMemoryStore(MemoryStore):
    """Simple per-user JSON memory store.

    This is a fallback/recovery mode when OpenMemory isn't usable.
    """

    async def search(self, username: str, query: str, limit: int = 25, cursor: Optional[str] = None) -> MemorySearchResult:
        q = (query or "").strip().lower()
        all_items = _load_items(username)

        # Newest-first
        all_items = list(reversed(all_items))

        results: List[MemoryItem] = []
        for raw in all_items:
            text = str(raw.get("text") or raw.get("content") or "")
            if q and q not in text.lower():
                continue
            results.append(
                MemoryItem(
                    id=str(raw.get("id") or _make_id(text)),
                    text=text,
                    created_at=str(raw.get("created_at") or raw.get("createdAt") or datetime.utcnow().isoformat() + "Z"),
                    source=str(raw.get("source") or "local"),
                    tags=list(raw.get("tags") or []),
                    pinned=bool(raw.get("pinned") or False),
                    meta=dict(raw.get("meta") or {}),
                )
            )
            if len(results) >= max(1, min(limit, 100)):
                break

        return MemorySearchResult(items=results, cursor=None, backend="local")

    async def pin(self, username: str, memory_id: str, pinned: bool) -> bool:
        items = _load_items(username)
        changed = False
        for it in items:
            if str(it.get("id")) == str(memory_id):
                it["pinned"] = bool(pinned)
                changed = True
        if changed:
            _save_items(username, items)
        return changed

    async def forget(self, username: str, memory_id: str) -> bool:
        items = _load_items(username)
        before = len(items)
        items = [it for it in items if str(it.get("id")) != str(memory_id)]
        if len(items) != before:
            _save_items(username, items)
            return True
        return False


def ensure_seed(username: str) -> None:
    """Ensure the store has at least one item so the UI feels alive."""
    marker = _seed_marker_path(username)
    if marker.exists():
        return

    path = _memory_path(username)
    if path.exists():
        # The file existing means the user already has an intentional state
        # (even if that state is an empty list after deleting everything).
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("seeded\n", encoding="utf-8")
        return

    _save_items(username, [
        {
            "id": "seed_welcome",
            "text": "Welcome to Memory Timeline. These are your local memories (fallback mode).",
            "created_at": datetime.utcnow().isoformat() + "Z",
            "source": "system",
            "tags": ["welcome"],
            "pinned": True,
            "meta": {},
        }
    ])

    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("seeded\n", encoding="utf-8")
