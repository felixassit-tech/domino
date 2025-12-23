from __future__ import annotations

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    # Keep persistence isolated from real data.
    from server.config import settings

    monkeypatch.setattr(settings, "data_dir", str(tmp_path))

    from server.main import app

    return TestClient(app)


def test_podcast_lists_seed_episode(client: TestClient):
    res = client.get("/api/podcast/episodes")
    assert res.status_code == 200
    body = res.json()

    assert "episodes" in body
    assert isinstance(body["episodes"], list)
    # Service should seed a demo episode when empty.
    assert len(body["episodes"]) >= 1

    titles = [e.get("title") for e in body["episodes"]]
    assert any(isinstance(t, str) and "Podcast Mode" in t for t in titles)

    assert "playback" in body
    assert body["playback"].get("playing") in (True, False)


def test_podcast_episode_crud_queue_and_controls(client: TestClient):
    # Create
    create = client.post(
        "/api/podcast/episodes",
        json={
            "title": "Test Episode",
            "description": "Just for tests",
            "segments": [
                {"title": "Intro", "text": "Hello"},
                {"title": "End", "text": "Bye"},
            ],
        },
    )
    assert create.status_code == 200
    ep = create.json()["episode"]
    assert ep["title"] == "Test Episode"
    assert isinstance(ep.get("id"), str) and ep["id"]

    # List and find
    listed = client.get("/api/podcast/episodes").json()["episodes"]
    assert any(e["id"] == ep["id"] for e in listed)

    # Queue
    q = client.post("/api/podcast/queue", json={"episode_id": ep["id"], "start_index": 0})
    assert q.status_code == 200
    pb = q.json()["playback"]
    assert pb["episode_id"] == ep["id"]
    assert pb["segment_index"] == 0
    assert pb["playing"] is False

    # Play (HTTP toggles persisted state)
    p = client.post("/api/podcast/play")
    assert p.status_code == 200
    assert p.json()["playback"]["playing"] is True

    # Skip
    s = client.post("/api/podcast/skip", json={"delta": 1})
    assert s.status_code == 200
    assert s.json()["playback"]["segment_index"] == 1

    # Pause
    pa = client.post("/api/podcast/pause")
    assert pa.status_code == 200
    assert pa.json()["playback"]["playing"] is False

    # Delete
    d = client.delete(f"/api/podcast/episodes/{ep['id']}")
    assert d.status_code == 200
    assert d.json()["deleted"] is True


def test_podcast_validation(client: TestClient):
    # Missing title
    r = client.post("/api/podcast/episodes", json={"title": ""})
    assert r.status_code == 400

    # Queue missing episode_id
    r2 = client.post("/api/podcast/queue", json={})
    assert r2.status_code == 400

    # Queue unknown episode
    r3 = client.post("/api/podcast/queue", json={"episode_id": "does-not-exist"})
    assert r3.status_code == 404

    # Play with nothing queued
    r4 = client.post("/api/podcast/play")
    assert r4.status_code == 400
