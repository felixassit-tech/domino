"""TTS package.

Exports `get_tts()` and `list_voices()` used by `server/main.py`.

Engines:
- `piper` (local)
- `clone` (optional, heavy deps)
- `vibevoice` (sidecar)
"""

from __future__ import annotations

from typing import Optional

from ..config import settings

from .base import BaseTTS
from .clone_tts import CloneTTS
from .piper_tts import PiperTTS
from .vibevoice_tts import VibeVoiceSidecarTTS


class _PiperAdapter(BaseTTS):
	def __init__(self, voice: str = "amy"):
		self._tts = PiperTTS(voice=voice)

	@property
	def speaking_rate(self) -> float:
		return float(getattr(self._tts, "speaking_rate", 1.0))

	@speaking_rate.setter
	def speaking_rate(self, value: float) -> None:
		self._tts.speaking_rate = max(0.5, min(2.0, float(value)))

	def set_voice(self, voice_id: str) -> None:
		self._tts.set_voice(voice_id)

	def set_emotion(self, emotion: Optional[str]) -> None:
		return

	def cancel(self) -> None:
		self._tts.cancel()

	async def synthesize(self, text: str) -> bytes:
		return await self._tts.synthesize(text)

	async def generate_audio(self, text: str):
		async for chunk in self._tts.synthesize_streaming(text):
			if chunk:
				yield chunk


_piper_instance: Optional[_PiperAdapter] = None
_vibevoice_instance: Optional[VibeVoiceSidecarTTS] = None
_clone_instance: Optional[CloneTTS] = None


def get_tts(
	voice: Optional[str] = None,
	engine: Optional[str] = None,
	speaker_wav: Optional[str] = None,
) -> BaseTTS:
	"""Return a TTS engine instance.

	Signature matches the call sites in `server/main.py`.
	"""

	resolved_engine = (engine or getattr(settings, "tts_engine", "piper") or "piper").strip().lower()

	if resolved_engine == "clone":
		global _clone_instance
		if _clone_instance is None:
			_clone_instance = CloneTTS(speaker_wav=speaker_wav)
		if voice:
			_clone_instance.set_voice(voice)
		return _clone_instance

	if resolved_engine == "vibevoice":
		global _vibevoice_instance
		if _vibevoice_instance is None:
			_vibevoice_instance = VibeVoiceSidecarTTS(voice_id=(voice or "default"))
		elif voice:
			_vibevoice_instance.set_voice(voice)
		return _vibevoice_instance

	# Default: piper
	global _piper_instance
	resolved_voice = voice or getattr(settings, "tts_voice", "amy")
	if _piper_instance is None:
		_piper_instance = _PiperAdapter(voice=resolved_voice)
	else:
		if resolved_voice:
			_piper_instance.set_voice(resolved_voice)
	return _piper_instance


def list_voices(engine: Optional[str] = None) -> list[dict]:
	"""List available voices for the active engine.

	Returns a list of dicts including at least `id` and `available`.
	"""

	resolved_engine = (engine or getattr(settings, "tts_engine", "piper") or "piper").strip().lower()

	if resolved_engine == "vibevoice":
		# Sidecar listing is optional; if unavailable, fall back to empty list.
		# This must stay synchronous because call sites expect a normal function.
		import httpx

		url_root = getattr(settings, "vibevoice_url", "http://localhost:9010").rstrip("/")
		url = f"{url_root}/voices"
		try:
			with httpx.Client(timeout=2.0) as client:
				resp = client.get(url)
			if resp.status_code != 200:
				return []
			data = resp.json() if resp.content else {}
			voices = data.get("voices")
			if not isinstance(voices, list):
				return []
		except Exception:
			return []

		out: list[dict] = []
		for v in voices:
			if not isinstance(v, dict):
				continue
			vid = v.get("id")
			if not vid:
				continue
			out.append({**v, "id": vid, "available": True})
		return out

	# Piper voices are local-installed voices.
	out: list[dict] = []
	for v in PiperTTS.list_voices():
		if not isinstance(v, dict):
			continue
		vid = v.get("id")
		if not vid:
			continue
		out.append({**v, "id": vid, "available": True})
	return out


__all__ = [
	"BaseTTS",
	"PiperTTS",
	"CloneTTS",
	"VibeVoiceSidecarTTS",
	"get_tts",
	"list_voices",
]
