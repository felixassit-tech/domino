#!/usr/bin/env python3
"""Domino brag-ready API smoke checks.

Design goals:
- Non-destructive: doesn't start/stop the server.
- Works with auth enabled or disabled.
- Produces clear PASS/FAIL output.
- Saves tiny artifacts (headers/body/WAV) under /tmp for sharing.

Usage:
  python scripts/smoke_api.py

Environment:
    DOMINO_BASE_URL  Base URL (default: http://localhost:8000)
    DOMINO_COOKIE    Cookie header value fragment (optional), e.g. "domino_session=..."
                 If provided, endpoints requiring auth should succeed.

Legacy env vars:
    FELIX_BASE_URL, FELIX_COOKIE, FELIX_SMOKE_OUT are still accepted.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from http.cookies import SimpleCookie
from dataclasses import dataclass
from typing import Optional, Tuple


DEFAULT_BASE_URL = os.environ.get("DOMINO_BASE_URL") or os.environ.get("FELIX_BASE_URL", "http://localhost:8000")
DEFAULT_BASE_URL = DEFAULT_BASE_URL.rstrip("/")
# Optional cookie supplied by the caller (e.g. copied from browser devtools)
COOKIE_FRAGMENT = (os.environ.get("DOMINO_COOKIE") or os.environ.get("FELIX_COOKIE", "")).strip()
OUT_DIR = os.environ.get("DOMINO_SMOKE_OUT") or os.environ.get("FELIX_SMOKE_OUT", "/tmp")


@dataclass
class HttpResult:
    ok: bool
    status: int
    headers: dict
    body: bytes
    error: Optional[str] = None


def _request(
    method: str,
    path: str,
    body: Optional[bytes] = None,
    content_type: Optional[str] = None,
    timeout: float = 5.0,
) -> HttpResult:
    url = f"{DEFAULT_BASE_URL}{path}"
    headers = {
        "User-Agent": "domino-smoke/1.0",
    }
    if content_type:
        headers["Content-Type"] = content_type
    if COOKIE_FRAGMENT:
        headers["Cookie"] = COOKIE_FRAGMENT

    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return HttpResult(
                ok=200 <= resp.status < 300,
                status=resp.status,
                headers=dict(resp.headers),
                body=raw,
            )
    except urllib.error.HTTPError as e:
        raw = e.read() if hasattr(e, "read") else b""
        return HttpResult(
            ok=False,
            status=e.code,
            headers=dict(getattr(e, "headers", {}) or {}),
            body=raw,
            error=str(e),
        )
    except Exception as e:  # noqa: BLE001
        return HttpResult(ok=False, status=0, headers={}, body=b"", error=str(e))


def _extract_set_cookie(headers: dict) -> str:
    """Return the raw Set-Cookie header value if present (case-insensitive)."""
    for k, v in headers.items():
        if k.lower() == "set-cookie":
            return v
    return ""


def _cookie_fragment_from_set_cookie(set_cookie_value: str) -> str:
    """Parse Set-Cookie and return a Cookie header fragment.

    Prefers `domino_session` but accepts legacy `felix_session`.
    """
    if not set_cookie_value:
        return ""
    c = SimpleCookie()
    c.load(set_cookie_value)
    if "domino_session" in c:
        morsel = c["domino_session"]
        return f"domino_session={morsel.value}"
    if "felix_session" in c:
        morsel = c["felix_session"]
        return f"felix_session={morsel.value}"
    return ""


def _login(username: str, password: str) -> Tuple[bool, str]:
    """Login and populate COOKIE_FRAGMENT using /api/auth/login."""
    global COOKIE_FRAGMENT

    payload = json.dumps({"username": username, "password": password}).encode("utf-8")
    r = _request("POST", "/api/auth/login", body=payload, content_type="application/json")
    _write(os.path.join(OUT_DIR, "domino-smoke.login.response.json"), r.body)

    if r.status != 200:
        # Try to surface server detail if present
        detail = ""
        try:
            data = json.loads(r.body.decode("utf-8"))
            detail = data.get("detail") or data.get("message") or ""
        except Exception:  # noqa: BLE001
            pass
        return False, f"status={r.status}{(' ' + detail) if detail else ''}"

    set_cookie = _extract_set_cookie(r.headers)
    cookie_fragment = _cookie_fragment_from_set_cookie(set_cookie)
    if not cookie_fragment:
        return False, "login ok but no domino_session cookie set"

    COOKIE_FRAGMENT = cookie_fragment
    return True, "cookie acquired"


def _write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def _print_kv(label: str, value: str) -> None:
    print(f"{label}: {value}")


def check(name: str, fn) -> Tuple[bool, str]:
    try:
        ok, msg = fn()
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name} — {msg}")
        return ok, msg
    except Exception as e:  # noqa: BLE001
        print(f"[FAIL] {name} — exception: {e}")
        return False, f"exception: {e}"


def main() -> int:
    global DEFAULT_BASE_URL, COOKIE_FRAGMENT

    parser = argparse.ArgumentParser(description="Domino brag-ready API smoke checks")
    parser.add_argument("--base", default=DEFAULT_BASE_URL, help="Base URL (default: %(default)s)")
    parser.add_argument("--cookie", default=COOKIE_FRAGMENT, help="Cookie fragment, e.g. 'domino_session=...'")
    parser.add_argument(
        "--login",
        default=os.environ.get("DOMINO_LOGIN_USER", "") or os.environ.get("FELIX_LOGIN_USER", ""),
        help="Username to login with",
    )
    parser.add_argument(
        "--password",
        default=os.environ.get("DOMINO_LOGIN_PASS", "") or os.environ.get("FELIX_LOGIN_PASS", ""),
        help="Password to login with",
    )
    args = parser.parse_args()

    # Apply CLI overrides
    DEFAULT_BASE_URL = (args.base or DEFAULT_BASE_URL).rstrip("/")
    COOKIE_FRAGMENT = (args.cookie or "").strip()

    # Optional: login to obtain cookie
    if args.login and args.password and not COOKIE_FRAGMENT:
        ok, msg = _login(args.login, args.password)
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] POST /api/auth/login — {msg}")
        if not ok:
            # Can't proceed with authed checks; still run public check(s)
            print("(Continuing with unauthenticated checks.)")

    print("Domino API smoke")
    _print_kv("base", DEFAULT_BASE_URL)
    _print_kv("cookie", "present" if bool(COOKIE_FRAGMENT) else "absent")
    _print_kv("out", OUT_DIR)
    print("")

    results = []

    def voices() -> Tuple[bool, str]:
        r = _request("GET", "/api/voices")
        _write(os.path.join(OUT_DIR, "domino-smoke.voices.json"), r.body)
        if r.status != 200:
            return False, f"status={r.status}"
        try:
            data = json.loads(r.body.decode("utf-8"))
        except Exception:  # noqa: BLE001
            return False, "body not json"
        voices = data.get("voices")
        if not isinstance(voices, list) or len(voices) == 0:
            return False, "no voices returned"
        return True, f"voices={len(voices)} (saved domino-smoke.voices.json)"

    def tts_settings_get() -> Tuple[bool, str]:
        r = _request("GET", "/api/tts/settings")
        _write(os.path.join(OUT_DIR, "domino-smoke.tts-settings.get.json"), r.body)

        # If auth is enabled and we have no cookie, 401 is expected and should count as PASS.
        if not COOKIE_FRAGMENT and r.status == 401:
            return True, "401 unauthenticated (expected when auth enabled)"

        if r.status != 200:
            return False, f"status={r.status}"
        return True, "200 ok"

    def tts_preview() -> Tuple[bool, str]:
        payload = json.dumps(
            {
                "text": "Domino smoke test. This is a preview.",
                "voice": "amy",
                "speed": 1.0,
            }
        ).encode("utf-8")
        r = _request("POST", "/api/tts/preview", body=payload, content_type="application/json")

        if not COOKIE_FRAGMENT and r.status == 401:
            return True, "401 unauthenticated (expected when auth enabled)"

        if r.status != 200:
            return False, f"status={r.status}"
        ct = (r.headers.get("Content-Type") or r.headers.get("content-type") or "").lower()
        if "audio/wav" not in ct and "audio/x-wav" not in ct and "wav" not in ct:
            # Still save for inspection
            _write(os.path.join(OUT_DIR, "domino-smoke.preview.bin"), r.body)
            return False, f"unexpected content-type={ct or 'missing'}"

        wav_path = os.path.join(OUT_DIR, "domino-smoke.preview.wav")
        _write(wav_path, r.body)
        if len(r.body) < 64:
            return False, "wav too small"
        return True, f"wav={len(r.body)} bytes (saved domino-smoke.preview.wav)"

    results.append(check("GET /api/voices", voices))
    results.append(check("GET /api/tts/settings", tts_settings_get))
    results.append(check("POST /api/tts/preview", tts_preview))

    passed = sum(1 for ok, _ in results if ok)
    total = len(results)
    print("")
    print(f"Summary: {passed}/{total} checks passing")

    # Exit non-zero if any FAIL
    return 0 if passed == total else 2


if __name__ == "__main__":
    sys.exit(main())
