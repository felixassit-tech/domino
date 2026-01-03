"""Voice cloning TTS backend (optional).

This backend is intentionally implemented with *lazy imports* so Felix can run
without heavy dependencies (PyTorch/Coqui TTS). If the dependency is missing,
it raises a clear error at runtime when selected.
"""

from __future__ import annotations

from typing import AsyncGenerator, Optional

import structlog

from .base import BaseTTS
from ..config import settings

logger = structlog.get_logger()


class CloneTTS(BaseTTS):
    """Voice cloning engine using Coqui TTS (XTTS v2)."""

    def __init__(
        self,
        model_name: Optional[str] = None,
        device: Optional[str] = None,
        speaker_wav: Optional[str] = None,
        language: Optional[str] = None,
    ):
        self._emotion: Optional[str] = None
        self._voice_id: str = "default"

        self.model_name = model_name or getattr(settings, "clone_model", "tts_models/multilingual/multi-dataset/xtts_v2")
        self.device = device or getattr(settings, "clone_device", "cpu")
        self.speaker_wav = speaker_wav or getattr(settings, "clone_speaker_wav", "")
        self.language = language or getattr(settings, "clone_language", "en")
        self.emotion_reference_dir = getattr(settings, "clone_emotion_reference_dir", "")

        self._tts = None

    def _ensure_loaded(self) -> None:
        if self._tts is not None:
            return

        try:
            from TTS.api import TTS  # type: ignore
        except Exception as e:  # pragma: no cover
            raise RuntimeError(
                "Clone TTS selected but Coqui TTS is not installed. "
                "Install it (and PyTorch) to use tts_engine=clone."
            ) from e

        logger.info("clone_tts_loading", model=self.model_name, device=self.device)

        # PyTorch 2.6+ changed torch.load default `weights_only` to True.
        # Coqui XTTS checkpoints include pickled objects and will fail to load
        # unless `weights_only=False` is used. We patch torch.load locally so
        # downstream Coqui code continues to work.
        # SECURITY NOTE: `weights_only=False` can execute pickled code; only use
        # Clone with models you trust.
        try:
            import torch  # type: ignore

            _orig_torch_load = getattr(torch, "load", None)
            if callable(_orig_torch_load) and not getattr(torch.load, "_felix_patched", False):
                def _felix_torch_load(*args, **kwargs):  # type: ignore
                    if "weights_only" not in kwargs:
                        kwargs["weights_only"] = False
                    return _orig_torch_load(*args, **kwargs)

                _felix_torch_load._felix_patched = True  # type: ignore
                torch.load = _felix_torch_load  # type: ignore
        except Exception:
            # If torch isn't available or patching fails, Coqui will raise a clear error.
            pass

        tts = TTS(self.model_name)

        # Coqui uses torch device strings; many ROCm setups still accept "cuda".
        if self.device and hasattr(tts, "to"):
            tts = tts.to(self.device)

        self._tts = tts

    def set_voice(self, voice_id: str) -> None:
        # XTTS voice is primarily provided via speaker_wav, but we keep a logical
        # voice_id to support future voice registries.
        self._voice_id = voice_id

    def set_emotion(self, emotion: Optional[str]) -> None:
        self._emotion = (emotion or None)

    def _resolve_speaker_wav(self) -> str:
        # If emotion reference dir is configured, allow emotion to override speaker_wav.
        if self._emotion and self.emotion_reference_dir:
            import os

            candidate = os.path.join(self.emotion_reference_dir, f"{self._emotion}.wav")
            return candidate
        return self.speaker_wav

    async def synthesize(self, text: str) -> bytes:
        if not text or not text.strip():
            return b""

        self._ensure_loaded()
        speaker_wav = self._resolve_speaker_wav()
        if not speaker_wav:
            raise RuntimeError(
                "CloneTTS requires a reference wav. Set FELIX_CLONE_SPEAKER_WAV (or Settings.clone_speaker_wav)."
            )

        # Coqui returns a waveform array; we need to encode WAV bytes.
        wav = self._tts.tts(text=text, speaker_wav=speaker_wav, language=self.language)

        import io
        import numpy as np
        import soundfile as sf

        buf = io.BytesIO()
        audio = np.asarray(wav)
        sf.write(buf, audio, samplerate=22050, format="WAV")
        return buf.getvalue()

    async def generate_audio(self, text: str) -> AsyncGenerator[bytes, None]:
        # XTTS streaming APIs vary; keep it simple and yield the full WAV.
        audio = await self.synthesize(text)
        if audio:
            yield audio
