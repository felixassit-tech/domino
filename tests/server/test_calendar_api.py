from fastapi.testclient import TestClient

from server.main import app
from server.auth import get_auth_manager
from server.config import settings


def test_calendar_crud_anonymous_defaults_to_default_user(monkeypatch):
    # In this repo, auth may be enabled by default. For this test, force it off.
    monkeypatch.setattr(settings, "enable_auth", False)
    client = TestClient(app)

    # list empty
    r = client.get("/api/calendar")
    assert r.status_code == 200
    body = r.json()
    assert body["username"] == "default"
    assert isinstance(body["items"], list)

    # create
    r = client.post(
        "/api/calendar",
        json={
            "type": "note",
            "title": "Dentist",
            "description": "Call them",
            "start_at": "2025-01-01T10:00:00Z",
            "end_at": "2025-01-01T10:30:00Z",
        },
    )
    assert r.status_code == 200
    item = r.json()["item"]
    assert item["title"] == "Dentist"
    item_id = item["id"]

    # update
    r = client.patch(f"/api/calendar/{item_id}", json={"title": "Dentist visit"})
    assert r.status_code == 200
    assert r.json()["item"]["title"] == "Dentist visit"

    # delete
    r = client.delete(f"/api/calendar/{item_id}")
    assert r.status_code == 200
    assert r.json()["success"] is True


def test_calendar_create_requires_title(monkeypatch):
    monkeypatch.setattr(settings, "enable_auth", False)
    client = TestClient(app)
    r = client.post("/api/calendar", json={"type": "note"})
    assert r.status_code == 400


def test_calendar_is_per_user_by_username(monkeypatch):
    monkeypatch.setattr(settings, "enable_auth", True)
    auth_manager = get_auth_manager()

    auth_manager.create_user("alice", "password")
    auth_manager.create_user("bob", "password")

    token_alice, _ = auth_manager.login("alice", "password")
    token_bob, _ = auth_manager.login("bob", "password")
    assert token_alice and token_bob

    client = TestClient(app)
    headers_alice = {"Authorization": f"Bearer {token_alice}"}
    headers_bob = {"Authorization": f"Bearer {token_bob}"}

    ra = client.post("/api/calendar", headers=headers_alice, json={"type": "note", "title": "Alice thing"})
    assert ra.status_code == 200

    rb = client.post("/api/calendar", headers=headers_bob, json={"type": "note", "title": "Bob thing"})
    assert rb.status_code == 200

    la = client.get("/api/calendar", headers=headers_alice)
    assert la.status_code == 200
    assert la.json()["username"] == "alice"
    titles_a = [i["title"] for i in la.json()["items"]]
    assert "Alice thing" in titles_a
    assert "Bob thing" not in titles_a

    lb = client.get("/api/calendar", headers=headers_bob)
    assert lb.status_code == 200
    assert lb.json()["username"] == "bob"
    titles_b = [i["title"] for i in lb.json()["items"]]
    assert "Bob thing" in titles_b
    assert "Alice thing" not in titles_b
