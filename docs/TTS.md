# TTS (Text-to-Speech)

Felix is designed to run fully locally, including TTS. The current default engine is **Piper**, which produces **WAV (PCM16)** output.

This document explains:

- how TTS works end-to-end (WebSocket vs HTTP)
- how per-user voice settings are stored
- the REST endpoints (`/api/voices`, `/api/tts/settings`, `/api/tts/preview`, `/api/tts/speak`)
- how the browser UI (Audio flyout) uses those endpoints
- troubleshooting common failures (401s, missing models, no audio)

---

## Big picture

There are two ways TTS audio reaches the browser:

1. **Real-time conversation (WebSocket path)**
   - LLM produces text
   - server synthesizes it to audio
   - server sends `{"type": "audio", "data": "<base64 wav>"}` over the WebSocket
   - browser decodes + plays it, and can barge-in (interrupt)

2. **Provider-like TTS (HTTP path)**
   - UI (or another client) calls HTTP endpoints to manage settings or request speech audio
   - server returns `audio/wav`

The HTTP path is the foundation for “polished provider” features like:

- voice pickers populated from the server
- per-user settings that persist across refresh/devices
- preview buttons
- future streaming formats

---

## Auth model (important)

When `settings.enable_auth` is **true** (multi-user mode), the TTS endpoints under `/api/tts/*` require a valid cookie session.

- Cookie name: `felix_session`
- If missing/invalid: endpoints return **401**

When `settings.enable_auth` is **false**, Felix can fall back to a shared/default bucket or a cookie key (`client_id`) depending on the endpoint.

---

## Voice catalog

### `GET /api/voices`

Returns a list of voices available on this server.

Response example:

```json
{
  "voices": [
    {
      "id": "amy",
      "name": "Amy",
      "description": "American English female, natural and clear",
      "gender": "female",
      "language": "en-US",
      "quality": "medium"
    }
  ]
}
```

Notes:

- Not every voice listed in code is guaranteed to exist on disk (models must be present under the shipped `piper/` directory).
- The UI uses this endpoint to populate the dropdown in the Audio flyout.

---

## Per-user TTS settings (server-backed)

The server persists per-user TTS preferences so multiple testers can share one machine.

### `GET /api/tts/settings`

Returns the current user’s effective TTS settings:

```json
{
  "tts": {
    "engine": "piper",
    "voice": "amy",
    "speed": 1.0
  }
}
```

### `PUT /api/tts/settings`

Updates the current user’s persisted TTS settings.

Request:

```json
{
  "engine": "piper",
  "voice": "amy",
  "speed": 1.25
}
```

Rules:

- `voice` must match a voice id from `GET /api/voices`
- `speed` is clamped to **0.5–2.0**

Response:

```json
{
  "ok": true,
  "tts": {
    "engine": "piper",
    "voice": "amy",
    "speed": 1.25
  }
}
```

---

## Audio generation endpoints

### `POST /api/tts/preview`

Synthesizes a short preview clip.

Request:

```json
{
  "text": "Hi! I'm Felix. This is a voice preview.",
  "voice": "amy",
  "speed": 1.0
}
```

Response:

- `200 OK`
- `Content-Type: audio/wav`

Used by:

- **Audio flyout → Preview Voice** button

### `POST /api/tts/speak`

Synthesizes speech audio (WAV).

Request:

```json
{
  "text": "Hello there.",
  "voice": "amy",
  "speed": 1.0
}
```

Response:

- `200 OK`
- `Content-Type: audio/wav`
- returned via streaming response

Notes:

- Today Piper usually generates a whole WAV then returns it as one chunk.
- The endpoint is intentionally shaped for future improvements (true low-latency streaming, alternate formats).

---

## Curl examples (copy/paste)

These examples assume the server is reachable at `http://localhost:8000`.

### Auth (cookie) notes

When auth is enabled, `/api/tts/*` requires the `felix_session` cookie.

The easiest way to get it:

1. Log in via the Felix web UI
2. Copy cookies from your browser (DevTools → Application/Storage → Cookies)
3. Pass the cookie value into curl as `felix_session=<value>`

Examples below show two patterns:

- Inline cookie header: `-H 'Cookie: felix_session=…'`
- Cookie jar file (recommended): `-c cookies.txt` and `-b cookies.txt`

### List voices

```bash
curl -sS http://localhost:8000/api/voices | jq
```

### Read current user TTS settings (auth-enabled servers)

```bash
curl -sS \
  -H 'Cookie: felix_session=REPLACE_ME' \
  http://localhost:8000/api/tts/settings | jq
```

### Update current user TTS settings

```bash
curl -sS \
  -X PUT \
  -H 'Content-Type: application/json' \
  -H 'Cookie: felix_session=REPLACE_ME' \
  -d '{"voice":"amy","speed":1.25}' \
  http://localhost:8000/api/tts/settings | jq
```

### Preview voice (save WAV to a file)

```bash
curl -sS \
  -X POST \
  -H 'Content-Type: application/json' \
  -H 'Cookie: felix_session=REPLACE_ME' \
  -d '{"text":"Hi! I am Felix.","voice":"amy","speed":1.0}' \
  http://localhost:8000/api/tts/preview \
  -o preview.wav
```

### Speak (generate WAV for any text)

```bash
curl -sS \
  -X POST \
  -H 'Content-Type: application/json' \
  -H 'Cookie: felix_session=REPLACE_ME' \
  -d '{"text":"Hello there.","voice":"amy","speed":1.0}' \
  http://localhost:8000/api/tts/speak \
  -o speak.wav
```

### Using a cookie jar file

If you already have a cookies.txt from a prior login flow, reuse it:

```bash
curl -sS -b cookies.txt http://localhost:8000/api/tts/settings | jq
```

If you don’t, you can still use `cookies.txt` as a convenient place to store cookies you paste in.
For example, put a single line like this in `cookies.txt` (Netscape cookie format is expected by curl),
or keep using the `-H 'Cookie: …'` approach above.


---

## Browser UI: Audio flyout behavior

The Audio flyout is implemented in `frontend/static/app.module.js` and is designed to feel like a provider UI.

What it does:

- Loads the voice catalog from `GET /api/voices` and renders metadata (language/gender/quality)
- Loads per-user settings from `GET /api/tts/settings` and applies:
  - `tts.voice` → dropdown selection
  - `tts.speed` (0.5–2.0) → UI slider value (`speed * 100`)
- Persists changes back to the server via `PUT /api/tts/settings`
- Preview button calls `POST /api/tts/preview` and plays the returned WAV
- Reset button resets voice to `amy` and speed to `1.0` (best effort, persists to server)

If auth is enabled and the user isn’t logged in:

- `/api/tts/*` returns **401**
- the UI falls back to local defaults and shows an error on preview

---

## Troubleshooting

### 401 (Authentication required)

Symptoms:

- preview button says login required
- voice list may still load (since `/api/voices` is not auth-gated)

Fix:

- log in in the Felix UI to obtain the `felix_session` cookie

### “TTS produced no audio”

This usually means Piper failed to synthesize.

Common causes:

- Piper binary missing
- Voice model file missing
- Timeout / subprocess error

Where to look:

- server logs will include `piper_failed`, `piper_timeout`, or `tts_preview_failed`

### No sound in browser

Usually client-side:

- volume set to 0
- OS audio output device misconfigured
- playback muted

Try:

- Audio flyout → “Test Audio”
- Audio flyout → set Speaker Volume > 0

---

## Related code

- Piper engine: `server/tts/piper_tts.py`
- TTS HTTP API: `server/main.py` (routes under `/api/tts/*`)
- Voice list API: `server/main.py` → `GET /api/voices`
- UI controls: `frontend/static/app.module.js` (Audio flyout)
- Persistent storage: `server/storage/local_persistence.py` (per-user `settings.json`)
