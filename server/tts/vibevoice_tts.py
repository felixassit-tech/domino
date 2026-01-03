"""VibeVoice TTS (sidecar).

This adapter intentionally keeps Domino's core server free of heavy TTS
dependencies (torch/transformers). A separate sidecar service hosts VibeVoice.

Expected sidecar contract (minimal):
- GET  /voices -> {"voices": [{"id": "...", ...}]}
- WS   /ws/synthesize
    - client sends JSON: {"text": "...", "voice": "...", "speed": 1.0}
    - server sends binary messages containing WAV bytes or WAV chunks

Note: Domino's WebSocket-to-browser pipeline is already streaming-friendly.
This adapter yields each binary frame as it arrives.
"""

from __future__ import annotations

from typing import AsyncGenerator, Optional

import asyncio
import json
from urllib.parse import urlparse

import httpx
import structlog
import websockets

from ..config import settings
from .base import BaseTTS

logger = structlog.get_logger()


class VibeVoiceSidecarTTS(BaseTTS):
    def __init__(
        self,
        base_url: Optional[str] = None,
        voice_id: Optional[str] = None,
        speaking_rate: float = 1.0,
    ):
        self.base_url = (base_url or getattr(settings, "vibevoice_url", "http://localhost:9010")).rstrip("/")
        self._voice_id = voice_id or "default"
        self.speaking_rate = float(speaking_rate)
        self._cancelled = False
        self._active_ws = None

    def set_voice(self, voice_id: str) -> None:
        self._voice_id = voice_id

    def set_emotion(self, emotion: Optional[str]) -> None:
        # Sidecar contract does not yet include emotion.
        return

    def cancel(self) -> None:
        self._cancelled = True
        ws = self._active_ws
        if ws is not None:
            try:
                asyncio.create_task(ws.close())
            except Exception:
                pass

    def _ws_synthesize_url(self) -> str:
        parsed = urlparse(self.base_url)
        if parsed.scheme in ("ws", "wss"):
            root = self.base_url
        elif parsed.scheme == "https":
            root = self.base_url.replace("https://", "wss://", 1)
        else:
            root = self.base_url.replace("http://", "ws://", 1)
        return f"{root.rstrip('/')}/ws/synthesize"

    async def synthesize(self, text: str) -> bytes:
        chunks: list[bytes] = []
        async for chunk in self.generate_audio(text):
            if chunk:
                chunks.append(chunk)
        return b"".join(chunks)

    async def generate_audio(self, text: str) -> AsyncGenerator[bytes, None]:
        if not text or not text.strip():
            return

        self._cancelled = False
        url = self._ws_synthesize_url()
        payload = {
            "text": text,
            "voice": self._voice_id,
            "speed": float(self.speaking_rate),
        }

        try:
            async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                self._active_ws = ws
                await ws.send(json.dumps(payload))

                while True:
                    if self._cancelled:
                        break
                    try:
                        msg = await asyncio.wait_for(ws.recv(), timeout=0.25)
                    except asyncio.TimeoutError:
                        continue
                    except websockets.ConnectionClosed:
                        break

                    if isinstance(msg, (bytes, bytearray)):
                        if msg:
                            yield bytes(msg)
                    else:
                        # Text messages are treated as status; ignore.
                        continue
        except Exception as e:
            raise RuntimeError(f"VibeVoice sidecar websocket failed: {e}") from e
        finally:
            self._active_ws = None


async def list_vibevoice_voices(base_url: Optional[str] = None) -> list[dict]:
    url_root = (base_url or getattr(settings, "vibevoice_url", "http://localhost:9010")).rstrip("/")
    url = f"{url_root}/voices"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get(url)
        if resp.status_code != 200:
            return []
        data = resp.json() if resp.content else {}
        voices = data.get("voices")
        if isinstance(voices, list):
            return [v for v in voices if isinstance(v, dict)]
        return []
    except Exception:
        logger.debug("vibevoice_list_voices_failed")
        return []
