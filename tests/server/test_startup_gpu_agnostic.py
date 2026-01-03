"""Regression tests for GPU-agnostic startup behavior."""

from __future__ import annotations

import os
from typing import Any

import pytest
from fastapi.testclient import TestClient


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_startup_survives_stt_init_failure(monkeypatch: pytest.MonkeyPatch):
    """Server startup should not fail if STT can't initialize (e.g., no CUDA/ROCm)."""

    # Ensure we are NOT in explicit test-mode that skips STT init.
    monkeypatch.delenv("FELIX_TEST_MODE", raising=False)
    monkeypatch.delenv("PLAYWRIGHT", raising=False)

    from server.main import app
    import server.main as main

    async def _boom_get_stt(*_args: Any, **_kwargs: Any):
        raise RuntimeError("STT backend unavailable")

    # Avoid unrelated startup failures from TTS assets.
    monkeypatch.setattr(main, "get_stt", _boom_get_stt)
    monkeypatch.setattr(main, "get_tts", lambda *args, **kwargs: None)
    monkeypatch.setattr(main, "list_voices", lambda *args, **kwargs: [])

    # Lifespan executes on TestClient startup.
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        data = r.json()
        assert data.get("status") == "ok"
