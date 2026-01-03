# Testing Mocks vs Real Features

This document explains what is mocked in tests vs what uses real functionality.

## Overview

The test suite uses mocks primarily for **WebSocket connections** and **auth stubs** to enable deterministic, fast UI testing without requiring the full backend stack.

---

## Mocked Components

### 1. WebSocket (Frontend/E2E Tests)

**File:** `tests/mockups/mock_websocket.js`

**What it does:**
- Replaces the browser's native WebSocket with a controllable mock
- Allows tests to inject arbitrary WS messages (state changes, transcripts, TTS events)
- Tests can drive the voice interaction UI deterministically

**Used in:**
- `tests/phase1.spec.js` – Voice interaction happy path (STT → LLM → TTS)
- `tests/images.spec.js` – Image generation flow

**Example:**
```javascript
import { installMockWebSocketInitScript, emitWsJson } from './mockups/mock_websocket.js';

// Inject mock before page loads
await page.addInitScript(installMockWebSocketInitScript({ globalName: '__FelixMockWebSocket' }));

// Simulate server sending a state change
await emitWsJson(page, { type: 'state', state: 'listening' }, { globalName: '__FelixMockWebSocket' });
```

---

### 2. Authentication (Python API Tests)

**File:** `tests/server/test_tts_api.py`

**What it does:**
- Stubs auth middleware to always authenticate as a specific user
- Avoids needing real cookies/sessions for API tests

**Example:**
```python
# Stub auth: treat every request as authenticated
# Auth stub: we always act as a specific username
```

---

### 3. TTS Engine (Python API Tests)

**File:** `tests/server/test_tts_api.py`

**What it does:**
- Stubs the Piper TTS engine so tests don't require:
  - The `piper` binary
  - Model files on disk
  - Audio processing

---

### 4. Async Persistence (Python Tests)

**File:** `tests/server/test_async_persistence.py`

**What it does:**
- Mocks `asyncio.to_thread` and `_save_sessions_to_disk_sync`
- Tests persistence queue behavior without actual file I/O

---

## Real (Not Mocked) Components

The following are tested with real implementations:

| Component | What's Real | Notes |
|-----------|-------------|-------|
| **UI/DOM** | All HTML, CSS, JS | Playwright loads real frontend |
| **Settings** | LocalStorage read/write | Real browser storage |
| **Theme System** | CSS variables, swatch clicks | Real theme application |
| **Flyouts** | Open/close behavior | Real animations and state |
| **History Panel** | Conversation list rendering | Real DOM manipulation |
| **Music Panel** | MPD client (when server runs) | Requires `python-mpd2` |
| **Calendar** | ICS parsing | Real file parsing |
| **Image Gen** | ComfyUI integration | Requires ComfyUI server |

---

## Test Files Summary

| File | Uses Mocks | What It Tests |
|------|------------|---------------|
| `phase1.spec.js` | ✅ WebSocket | UI states, voice flow, settings, flyouts |
| `images.spec.js` | ✅ WebSocket | Image generation UI with mocked WS |
| `new_chat.spec.js` | ❌ | New conversation button |
| `new_features.spec.js` | ❌ | Feature discovery |
| `flyouts_hard_reload.spec.js` | ❌ | Flyout persistence |
| `admin_knowledge_upload.spec.js` | ❌ | Admin panel upload |
| `phase_calendar.spec.js` | ❌ | Calendar flyout |
| `rebuild.spec.js` | ❌ | General rebuild tests |
| `test_tts_api.py` | ✅ Auth + TTS | TTS streaming endpoints |
| `test_async_persistence.py` | ✅ asyncio | Background save queue |
| `test_local_persistence.py` | ❌ | File-based session storage |
| `test_macros_api.py` | ❌ | Macros CRUD |
| `test_memory_timeline_api.py` | ❌ | Memory timeline API |
| `test_podcast_mode_api.py` | ❌ | Podcast mode API |

---

## Running Tests

```bash
# All E2E tests (Playwright)
npm test

# Specific test file
npx playwright test tests/phase1.spec.js

# Python unit tests
pytest tests/server/

# With visible browser
npx playwright test --headed
```

---

## Notes

- **Cache busting**: HTML has versioned CSS/JS (`style.css?v=25`, `app.module.js?v=20`)
- **Hard refresh**: Tests that need fresh state use page reload patterns
- **Server requirement**: Some tests need the FastAPI server running (`./run.sh`)
