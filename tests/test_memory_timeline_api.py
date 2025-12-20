from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client() -> TestClient:
    # Import inside fixture so tests pick up local edits
    from server.main import app

    return TestClient(app)


def test_memory_search_never_500_on_openmemory_failure(monkeypatch: pytest.MonkeyPatch, client: TestClient):
    """If the OpenMemory backend is selected but fails at runtime, we must still return 200.

    This protects Felix boot/runtime even when OpenMemory is "up" but misconfigured.
    """

    # Force primary store to raise, so resilient wrapper must use local fallback.
    from server.memory import service

    class BoomStore:
        async def search(self, *args: Any, **kwargs: Any):
            raise RuntimeError("boom")

        async def pin(self, *args: Any, **kwargs: Any):
            raise RuntimeError("boom")

        async def forget(self, *args: Any, **kwargs: Any):
            raise RuntimeError("boom")

    monkeypatch.setattr(service, "get_memory_store", lambda: BoomStore())

    res = client.post("/api/memory/search", json={"query": "welcome", "limit": 5})
    assert res.status_code == 200
    body = res.json()
    assert body.get("backend") == "local"
    assert "items" in body


def test_local_seed_only_when_file_missing(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Local fallback should seed only once and not re-seed after user deletes everything."""

    from server.memory.local_json_store import _memory_path, _seed_marker_path, ensure_seed, LocalJsonMemoryStore
    from server.config import settings

    # Point data dir at tmp
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))

    username = "anonymous"

    # First call: file missing => seed created
    ensure_seed(username)
    assert _memory_path(username).exists()
    assert _seed_marker_path(username).exists()

    # Delete everything via store
    store = LocalJsonMemoryStore()

    import asyncio

    asyncio.run(store.forget(username, "seed_welcome"))

    # File exists but is intentionally empty => do NOT re-seed
    ensure_seed(username)

    res = asyncio.run(store.search(username, query="welcome", limit=5, cursor=None))
    assert res.backend == "local"
    assert res.items == []
