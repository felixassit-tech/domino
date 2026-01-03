# Domino: Codebase Flow Audit + VibeVoice Migration Plan (STT/TTS redesign)

Date: 2026-01-03

## 0) What we’re trying to achieve

### Goals
- **Stabilize the current voice loop** (flow correctness + fewer state bugs) before swapping core components.
- **Replace the current TTS stack** (Piper/clone/etc.) with **VibeVoice** while preserving:
  - “Barge-in” (user speech interrupts agent speech)
  - Streaming / low first-audio latency behavior where possible
  - Multiple voice options (as supported by VibeVoice voice presets)
- **Replace the current STT stack** as part of the redesign (see the “STT plan” section), because VibeVoice is primarily a TTS system.
- **Later cleanup pass** to delete old unused code, configs, and assets once the new pipeline is proven.

### Non-goals (for the first iteration)
- No UI redesign beyond what is necessary for new audio/voice settings.
- No sweeping refactors outside voice pipeline boundaries unless required by a flow bug.

Update (new direction): we *are* now planning an **Ambient HUD Redesign** as a first-class deliverable (see Section 7.5). The intent is still to avoid unrelated feature work, but the GUI itself is explicitly in scope.

## 1) Current architecture snapshot (what exists today)

### Critical flow
- Browser mic audio (currently **16kHz PCM16**) → WS `/ws` → server pipeline does **VAD → STT → LLM (+tools) → TTS**.
- State machine lives primarily in:
  - `domino/server/audio/pipeline.py` (VAD triggers; barge-in interrupt)
  - `domino/server/session.py` (session state + interrupt signal)
  - `domino/server/main.py` (WS endpoint, auth, app lifespan init)

### Current STT/TTS modules
- STT:
  - `domino/server/stt/whisper.py` (faster-whisper)
  - `domino/server/stt/whisper_cpp.py` (whisper.cpp path)
- TTS:
  - `domino/server/tts/piper_tts.py` (Piper)
  - `domino/server/tts/clone_tts.py` (voice cloning path)
  - `domino/server/tts/edge_tts.py` (Edge TTS)
  - `domino/server/tts/base.py` (common interface)
- Config:
  - `domino/server/config.py` controls `tts_engine`, `whisper_*`, audio rate, barge-in thresholds.

### Observability / debug
- Structured logs use `structlog`.
- Extra WS debug currently toggled by `FELIX_DEBUG=1` (legacy env name; see `domino/server/main.py`).

## 2) VibeVoice reality check (capabilities + constraints)

Based on the upstream repo `microsoft/VibeVoice`:
- VibeVoice provides **real-time streaming TTS** (example websocket demo) and voice presets.
- The VibeVoice realtime demo uses **SAMPLE_RATE = 24_000** (24kHz) audio chunks.
- Voice options appear to be **preset-based** (voice preset `.pt` files). There is a script to download “experimental voices”.
- The docs note **risk/limitations** and (at least for the realtime 0.5B model) that it supports **single speaker** and is “currently intended for English”.
- The repo README contains a note about being “disabled” at one point; we should verify the current state and licensing/usage constraints before deep integration.

Important implication:
- VibeVoice does **not** appear to be a drop-in replacement for STT.
  - So “replace STT+TTS with VibeVoice” must be interpreted as:
    1) Replace TTS with VibeVoice, and
    2) Select/implement a new STT approach separately.

## 3) Phase A — Codebase integrity + flow audit (before swapping engines)

### A1. Freeze + baseline
- Create a “known-good” baseline branch/tag in git for rollback.
- Confirm what the prior LLM “move to new dir” broke:
  - Missing files? duplicated files? renamed dirs? altered imports?
  - Ensure `domino/run.sh` still boots.
- Run smoke tests:
  - `cd domino && pytest tests/`
  - `cd domino && npm test`

### A2. Produce a “flow map” doc (truth table)
Create a short internal doc (or add to this plan later) describing:
- WS message types (binary vs JSON) and who sends what.
- State transitions and what cancels what.
- Audio format expectations on each hop:
  - mic → VAD/STT
  - TTS output → browser playback

### A3. Instrumentation for debugging flow bugs
- Add structured log events at each critical boundary:
  - WS receives chunk
  - VAD speaking starts/ends
  - STT begins/ends
  - LLM begins/ends
  - TTS begins/ends
  - interrupt requested / interrupt applied
- Add a “session trace id” that is logged in each stage.

### A4. Flow error review checklist (line item)
Review for these specific classes of issues:
- **State machine races**:
  - What happens if a second utterance arrives while `_process_speech()` is still running?
  - Does `_processing_task` get cancelled on interrupt? If not, does it keep producing TTS?
- **Interrupt propagation**:
  - `session.interrupt()` should cancel current TTS playback + prevent further chunks.
  - Confirm `tts_handler` supports cancel semantics today and how it will map to VibeVoice.
- **Buffer correctness**:
  - `speech_buffer` size / clearing behavior
  - `vad.reset()` timing
- **Audio lifecycle**:
  - Ensure we never “speak” partial content that should be filtered (already some cleaning code exists).
- **Auth / test mode**:
  - `FELIX_TEST_MODE` / `PLAYWRIGHT` should skip heavy model loads without breaking UI.

Deliverable: a short list of concrete bugs found + patches, prior to VibeVoice changes.

## 4) Phase B — Target redesign architecture

### B1. Define explicit interfaces (so STT/TTS swap is safe)
- Confirm `domino/server/tts/base.py` provides a clean interface.
- If STT lacks a base interface, introduce `domino/server/stt/base.py` (or equivalent) with:
  - `initialize()`
  - `transcribe(audio_bytes, sample_rate, language)`
  - Optional `stream_transcribe(...)`

### B2. Add a “voice pipeline boundary layer”
- One module owns:
  - resampling
  - dtype conversions (PCM16 <-> float32)
  - chunking policy
  - cancellation token propagation

This is where we can adapt VibeVoice’s 24k float32 output to whatever the frontend expects.

## 5) Phase C — VibeVoice TTS integration (incremental, behind a flag)

### C1. Decide integration mode
Two viable integration approaches:

**Option 1: In-process library integration (Python import)**
- Pros: simpler deployment; fewer processes.
- Cons: heavy GPU/torch deps; potential event-loop blocking; careful threading needed.

**Option 2: Sidecar TTS service (recommended for safety)**
- Run a separate Python service hosting VibeVoice (like upstream websocket demo), and Domino calls it.
- Pros: clearer failure boundaries; can restart independently; simpler dependency isolation.
- Cons: more moving parts; network hop.

Decision criteria:
- whether Domino already pins torch/transformers versions that conflict
- GPU availability + performance
- operational simplicity for your target environment

### C2. Implement `VibeVoiceTTS` adapter
- Add `domino/server/tts/vibevoice_tts.py` implementing the existing TTS interface.
- The adapter must support:
  - `list_voices()` backed by VibeVoice voice presets
  - `synthesize_streaming(text, voice=..., …)` producing chunked PCM frames
  - cancellation (barge-in) via a stop event or cancellation token

Map features explicitly:
- Barge-in → set stop_event; stop sending chunks immediately; flush any queued audio.
- Voice selection → VibeVoice `voice_key` / preset selection.
- “Cloning” → only if VibeVoice actually supports user-provided voice prompts in this repo release.
  - If not supported, keep cloning as a separate engine temporarily (feature-flagged), or remove it later.

### C3. Audio format and resampling decision (critical)
VibeVoice demo emits 24kHz float32.
Domino currently expects 16kHz PCM16 on the input side and likely assumes 16k-ish output.
Pick ONE of these:

**Path A (minimal): keep mic/VAD/STT at 16k, TTS output at 24k**
- Pros: better VibeVoice fidelity; minimal changes to VAD/STT.
- Cons: frontend playback + WS protocol must support 24k output reliably.

**Path B: resample VibeVoice 24k → 16k before sending**
- Pros: preserves existing WS/audio playback assumptions.
- Cons: adds CPU cost + potential quality loss.

Deliverable: explicit choice + implementation plan for resampling.

### C4. Configuration + rollout
- Extend `Settings.tts_engine` to include `"vibevoice"`.
- Add VibeVoice settings (names are suggestions; finalize after testing):
  - `vibevoice_model_path` (HF model id or local path)
  - `vibevoice_device` (`cuda|cpu` etc.)
  - `vibevoice_default_voice`
  - `vibevoice_cfg_scale`, `vibevoice_steps`, etc.

### C5. Tests (must-have)
- Unit test: “interrupt stops audio within N ms / within 1 chunk”.
- E2E: start server in test mode and ensure UI still works when TTS is unavailable.
- Integration test: voice list endpoint returns VibeVoice voices.

## 6) Phase D — STT redesign (separate from VibeVoice)

Because VibeVoice focuses on TTS, we need a clear STT decision.

### D1. Define STT requirements
- Streaming vs non-streaming
- Latency budget
- GPU/CPU constraints
- Offline-only requirement
- Language support

### D2. Candidate STT options
- Keep Whisper family but restructure:
  - `whisper.cpp` (already present) for portability
  - `faster-whisper` for GPU speed
- Alternative local STT (only if needed) based on deployment constraints.

### D3. Implementation steps
- Implement STT behind `server/stt/base.py`.
- Ensure test mode (`FELIX_TEST_MODE` / `PLAYWRIGHT`) can skip STT load.
- If you want to fully remove Whisper, do it only after VibeVoice TTS is stable.

## 7) Phase E — UI/UX adjustments (minimal, only for new capabilities)

Line items:
- Add a VibeVoice voice selector populated from server voice list.
- Expose only the parameters we actually support (e.g., steps/cfg) and hide everything else.
- Ensure the “interrupt” button reliably cancels both:
  - browser playback
  - server-side generation

### 7.5 Ambient HUD Redesign (new primary UI direction)

Goal: replace the “traditional app layout” (chat history panel + flyout navigation) with a **fixed-position, glass HUD overlay** that communicates the agent’s state ambiently.

Constraints
- **No UI mockups** unless explicitly requested/approved; implement by directly refactoring real UI files.
- Use existing theme primitives / CSS variables already present in `frontend/static/style.css` (no new hard-coded palette).
- Prefer **Shadow DOM / scoped styles** for the HUD so it doesn’t fight the existing CSS.
- Keep the backend WS protocol and the voice loop intact; this is a UI refactor, not a pipeline rewrite.

Core HUD elements
- **Status orb + activity ring** (idle/listening/processing/speaking/interrupted/error).
- **Nudge cards** (small, dismissible/status-driven hints) for:
  - connection state (“Connecting…”, “Disconnected”)
  - current mode (“Listening…”, “Thinking…”, “Speaking…”) and keyboard hints
  - tool activity (“Using browser”, “Running tool: …”) when the server indicates.

State mapping (initial)
- `connecting` → nudge “Connecting…” (neutral)
- `idle` → orb calm (neutral)
- `listening` → orb active + ring (success)
- `processing` → orb thinking + ring (info)
- `speaking` → orb speaking + ring (accent)
- `interrupted` → orb warn + short nudge (“Interrupted”)
- `error` → danger

Implementation notes (incremental + test-safe)
- Implement HUD behind a runtime gate so Playwright can continue to use the classic UI without rewriting tests immediately.
  - Recommended: server injects `window.__DOMINO_ENV__.PLAYWRIGHT` when `PLAYWRIGHT=1` so the frontend can disable the HUD.
- Initial step can be additive (HUD overlay) before fully hiding/removing legacy UI.
- Later step: hide/disable the chat bubbles/history and the flyout menu in HUD mode.

## 8) Phase F — Cleanup: remove unused/legacy code safely

### F1. Criteria for deletion
Delete legacy STT/TTS code only when:
- VibeVoice TTS is the default and has passed soak testing.
- A/B toggle is no longer needed.
- All production workflows that depended on old engines are replaced.

### F2. Cleanup checklist (line item)
- Remove old engines behind feature flags:
  - `domino/server/tts/piper_tts.py`
  - `domino/server/tts/edge_tts.py`
  - `domino/server/tts/clone_tts.py` (only when VibeVoice replacement exists)
  - `domino/server/stt/whisper.py` / `whisper_cpp.py` (only after STT replacement is shipped)
- Remove unused settings from `domino/server/config.py`.
- Remove unused assets/binaries (e.g., Piper models) only after confirming nothing references them.
- Update docs and READMEs to reflect new engines.

### F3. How we’ll detect “unused”
- Static grep for imports/usage.
- Run test suites after each deletion batch.
- Optional: add a temporary “import-time warning” in old modules to catch unexpected runtime use before deletion.

## 9) Rollback strategy (non-negotiable)
- Keep feature flags for at least 1–2 releases:
  - `tts_engine=piper|vibevoice` and `stt_engine=...`
- Keep “known-good” docker/venv lockfiles or pinned requirements for the old system until new system is stable.

## 10) Open questions (need answers before implementation)

1) When you say “do away with current STT/TTS”, do you mean:
   - (A) Replace both STT and TTS immediately, or
   - (B) Replace TTS first (VibeVoice), then STT next?

2) Voice cloning: do you require user-provided voice cloning as a must-have?
   - VibeVoice realtime model appears preset-based; cloning may not be available in-repo.

3) Audio format: are we allowed to move the whole system to 24kHz output (TTS side), or must the browser/server stay 16kHz end-to-end?

---

If you want, next I can turn this plan into actionable GitHub issues (one issue per phase + per checklist chunk) inside the repo.