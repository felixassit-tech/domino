from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional


@dataclass
class MemoryItem:
    id: str
    text: str
    created_at: str  # ISO8601
    source: str = "memory"
    tags: List[str] = None
    pinned: bool = False
    meta: Dict[str, Any] = None

    def __post_init__(self) -> None:
        if self.tags is None:
            self.tags = []
        if self.meta is None:
            self.meta = {}
        if not self.created_at:
            self.created_at = datetime.utcnow().isoformat() + "Z"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "text": self.text,
            "created_at": self.created_at,
            "source": self.source,
            "tags": list(self.tags or []),
            "pinned": bool(self.pinned),
            "meta": dict(self.meta or {}),
        }


@dataclass
class MemorySearchResult:
    items: List[MemoryItem]
    cursor: Optional[str] = None
    backend: str = "local"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "items": [i.to_dict() for i in self.items],
            "cursor": self.cursor,
            "backend": self.backend,
        }
