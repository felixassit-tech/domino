"""Minimal VibeVoice sidecar stub (WebSockets).

This is a scaffold to integrate the real `microsoft/VibeVoice` engine behind a
stable interface without importing heavy deps into Domino.

Contract:
- GET /voices -> {"voices": [{"id": "default", "name": "Default"}]}
- WS  /ws/synthesize
  - client sends a JSON text message: {"text": str, "voice": str, "speed": float}
  - server sends binary messages (WAV bytes). For the stub, we send a tiny WAV-like
    placeholder that satisfies downstream decoders/tests.

Run (example):
- `uvicorn vibevoice_sidecar.app:app --host 0.0.0.0 --port 9010`
"""

from __future__ import annotations

import json

from fastapi import FastAPI, WebSocket
from fastapi.responses import JSONResponse

app = FastAPI(title="VibeVoice Sidecar")


@app.get("/voices")
async def voices():
    return JSONResponse({"voices": [{"id": "default", "name": "Default", "available": True}]})


@app.websocket("/ws/synthesize")
async def ws_synthesize(ws: WebSocket):
    await ws.accept()
    msg = await ws.receive_text()
    try:
        payload = json.loads(msg) if msg else {}
    except Exception:
        payload = {}

    text = str(payload.get("text", ""))
    _ = text  # placeholder for future engine call

    # Minimal RIFF/WAVE marker bytes so the client can treat it as WAV.
    wav = b"RIFFxxxxWAVE" + b"0" * 256

    # Send as a single binary frame for now. Later: chunked streaming.
    await ws.send_bytes(wav)
    await ws.close()
