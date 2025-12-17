# Notes for next session (AMD server) — 2025-12-16

## What changed (high level)

- Radial menu UI removed and navigation standardized on flyout tabs.
- Playwright tests updated + stabilized so `tests/phase1.spec.js` is green on Chromium.
- Added VS Code multi-agent setup docs + agent profiles.
- Added UI modules persistence backing + API tests (new server module + tests).

## Playwright status (last known)

- `npx playwright test tests/phase1.spec.js --project=chromium`
  - **PASS**: 24 passed, 1 skipped

Note: Server may log noisy WebSocket errors like:

- `Cannot call "receive" once a disconnect message has been received.`

These appeared during Playwright runs but did **not** fail tests.

## Key test stability improvements

- Login modal interception hardening in tests (hide modal / prevent click interception).
- Binary audio protocol test now captures ArrayBuffer sends by wrapping `WebSocket.prototype.send` early.
- Admin dashboard assertions updated to match current `frontend/admin.html` DOM (overview/services/events IDs).

## What to do next on AMD server

1. Re-run the full Playwright suite to confirm nothing else regressed.
2. If anything flakes, check `test-results/` traces and look for modal overlay or timing issues.
3. Optional: consider cleaning up the server-side WebSocket disconnect log spam.

## Branch

- Working branch: `copilot-dev-playwright-mockups`
