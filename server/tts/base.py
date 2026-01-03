"""TTS base interface.

Felix supports multiple TTS backends. This module defines the common contract so
the rest of the server can swap engines without knowing backend details.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import AsyncGenerator, Optional


class BaseTTS(ABC):
    """Common contract for TTS engines."""

    @abstractmethod
    async def synthesize(self, text: str) -> bytes:
        """Return a complete audio file as bytes."""

    @abstractmethod
    async def generate_audio(self, text: str) -> AsyncGenerator[bytes, None]:
        """Stream audio chunks as bytes."""

    @abstractmethod
    def set_voice(self, voice_id: str) -> None:
        """Switch voices (backend-specific voice IDs)."""

    def set_emotion(self, emotion: Optional[str]) -> None:
        """Set an emotional tone.

        Backends that don't support emotion should treat this as a no-op.
        """

    def cancel(self) -> None:
        """Cancel an in-flight synthesis (best-effort)."""
