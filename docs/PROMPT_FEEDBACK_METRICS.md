# Prompt feedback metrics (LM Studio-style)

Felix shows an optional “prompt feedback” row under assistant messages (TPS / TTFT / tokens / stop reason).

This doc explains **all the ways it’s an option** depending on (a) which backend you’ve selected in Settings, and (b) what data the backend actually returns.

## TL;DR contract

Felix can display a prompt feedback row from two sources:

1) **Client-derived metrics** (works for all backends today)
- Inputs: WebSocket stream events (`response_chunk` and final `response`) and their timestamps.
- Output: TTFT + approximate tokens + approximate tokens/sec.
- Pros: zero server changes; works immediately across all backends.
- Cons: token counts are estimates; stop reason may be unknown unless the server forwards it.

2) **Provider-supplied metrics** (optional, more accurate)
- Inputs: backend response metadata (usage + finish/stop reason + durations/eval counts).
- Output: exact tokens and better stop reason.
- Pros: accurate; aligns with LM Studio / provider dashboards.
- Cons: requires server plumbing; not all providers expose all fields (especially in streaming).

## What Felix displays

The UI renderer (`frontend/static/app.module.js`) can show:

- **TTFT** (time to first token): `firstChunkAtMs - startedAtMs`
- **Generated tokens**:
  - default: approximated from characters (rough heuristic), because the server currently only streams text.
  - optional: exact from server-provided fields if we forward `usage`.
- **TPS** (tokens per second): `tokens / generation_seconds`
- **Stop reason**:
  - best-effort from any of: `stop_reason`, `finish_reason`, `done_reason` if present.
  - otherwise shown as “—”.

## Settings-driven behavior

In the Settings modal UI, the row is controlled by:

- `showPromptFeedback` (default ON)
  - If OFF: Felix does not render/update the feedback row.
  - If ON: Felix computes metrics client-side and renders them.

Backend selection affects what can be *sourced* accurately (see below), but the toggle is the user-facing control.

## Backend-by-backend: what we can reliably show

### 1) Ollama (local)

**What the UI can do today (no server changes):**
- TTFT: yes (from `response_chunk` timestamp)
- TPS/tokens: approximate (chars/4 heuristic)
- Stop reason: usually unknown

**What the server could forward for “real” metrics (optional):**
- Many Ollama APIs expose counts/durations such as:
  - `prompt_eval_count`, `eval_count`
  - `prompt_eval_duration`, `eval_duration`
  - plus a `done_reason`/finish reason depending on endpoint

**How it would be wired:**
- Capture these fields during the LLM call in `server/main.py` and include them in the final WS message:
  - `type: "response"`, plus `metrics: { ... }`.

### 2) LM Studio (OpenAI-compatible server)

LM Studio’s local server implements an OpenAI-compatible API.

**What the UI can do today:**
- TTFT: yes
- TPS/tokens: approximate
- Stop reason: sometimes available in OpenAI-style responses (`finish_reason`) but Felix currently isn’t forwarding it.

**What the server could forward (optional):**
- `finish_reason` from final choice.
- `usage` object when present (commonly `prompt_tokens`, `completion_tokens`, `total_tokens`).

### 3) OpenAI-compatible (custom URL)

**What the UI can do today:**
- TTFT: yes
- TPS/tokens: approximate
- Stop reason: unknown (unless forwarded)

**What the server could forward (optional):**
- `finish_reason`
- `usage` (when the provider returns it; may only appear in the non-stream final response).

### 4) OpenRouter (OpenAI-style gateway)

**What the UI can do today:**
- TTFT: yes
- TPS/tokens: approximate
- Stop reason: unknown (unless forwarded)

**What the server could forward (optional):**
- `finish_reason`
- `usage` (varies by model/provider; often returned in final response)

## Presence-driven fallback strategy (recommended)

Felix should follow this presence-first order when rendering:

1) If WS `response` contains `metrics.usage.completion_tokens`, use it.
2) Else approximate completion tokens from text.
3) If WS `response` contains `metrics.stop_reason`, show it.
4) Else show “—”.

This makes the feature robust across all providers and avoids hard-coding backend-specific assumptions in the frontend.

## Where to implement accurate server-side forwarding (optional)

- `server/main.py` is the WS bridge that sends:
  - `type: "response_chunk"` during generation
  - `type: "response"` at the end

A backward-compatible path:

- Keep `text` exactly as-is.
- Add an optional `metrics` field on the final “response” message:

```json
{
  "type": "response",
  "text": "...",
  "metrics": {
    "ttft_ms": 123,
    "stop_reason": "stop",
    "usage": {
      "prompt_tokens": 12,
      "completion_tokens": 34,
      "total_tokens": 46
    },
    "timing": {
      "prompt_eval_count": 12,
      "eval_count": 34,
      "prompt_eval_duration_ms": 100,
      "eval_duration_ms": 900
    }
  }
}
```

Frontend should treat `metrics` as optional.

## Why do it this way?

- Default experience stays “just works” for every backend.
- Providers that expose usage/stop reasons can enrich the UX without breaking older clients.
- It matches the reality of streaming APIs: exact usage often arrives only at the end.
