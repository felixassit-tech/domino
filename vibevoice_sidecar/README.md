# VibeVoice sidecar (stub)

This is a minimal scaffold that exposes a **WebSocket synthesize** endpoint for Domino to call when `tts_engine=vibevoice`.

## API
- `GET /voices` → `{ "voices": [{"id":"default", ...}] }`
- `WS /ws/synthesize`
  - client sends JSON: `{ "text": "...", "voice": "...", "speed": 1.0 }`
  - server sends binary messages containing WAV bytes

## Run
From `domino/`:
- `./venv/bin/python -m uvicorn vibevoice_sidecar.app:app --host 0.0.0.0 --port 9010`

## Configure Domino
- Set `TTS_ENGINE=vibevoice`
- Set `VIBEVOICE_URL=http://localhost:9010`

Then Domino will connect to `ws://localhost:9010/ws/synthesize`.
