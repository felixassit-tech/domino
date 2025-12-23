#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

OPEN_UI=1
RELOAD=1

for arg in "$@"; do
  case "$arg" in
    --no-ui) OPEN_UI=0 ;;
    --no-reload) RELOAD=0 ;;
    *) ;;
  esac
done

RUN_ARGS=("--foreground")
if [[ "$RELOAD" -eq 1 ]]; then
  RUN_ARGS+=("--reload")
fi

# Start server in background so we can optionally open the UI
./run.sh "${RUN_ARGS[@]}" &
SERVER_PID=$!

cleanup() {
  kill "$SERVER_PID" 2>/dev/null || true
  wait "$SERVER_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

# Wait for server to respond
python - <<'PY'
import time
import urllib.request

url = "http://localhost:8000/"
for _ in range(80):
    try:
        with urllib.request.urlopen(url, timeout=0.5) as r:
            print(f"Felix up: {url} (status {r.status})")
            raise SystemExit(0)
    except Exception:
        time.sleep(0.25)

raise SystemExit("Timed out waiting for Felix at " + url)
PY

if [[ "$OPEN_UI" -eq 1 ]]; then
  # Launch the app window (non-blocking). Ignore failure if chromium isn't available.
  ./launch.sh >/dev/null 2>&1 || true
fi

# Keep script alive while server runs
wait "$SERVER_PID"
