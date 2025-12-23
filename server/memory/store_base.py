from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from .models import MemorySearchResult


class MemoryStore(ABC):
    """Abstract memory store interface."""

    @abstractmethod
    async def search(self, username: str, query: str, limit: int = 25, cursor: Optional[str] = None) -> MemorySearchResult:
        raise NotImplementedError

    @abstractmethod
    async def pin(self, username: str, memory_id: str, pinned: bool) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def forget(self, username: str, memory_id: str) -> bool:
        raise NotImplementedError
