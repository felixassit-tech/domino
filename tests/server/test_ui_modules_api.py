from fastapi.testclient import TestClient

from server.main import app
from server.auth import get_auth_manager
from server.config import settings


def test_ui_modules_list_anonymous_defaults(monkeypatch):
    monkeypatch.setattr(settings, "enable_auth", False)
    client = TestClient(app)

    r = client.get("/api/ui/modules")
    assert r.status_code == 200
    body = r.json()
    assert body["auth_enabled"] is False
    assert body["user"] is None
    assert isinstance(body["modules"], list)
    assert len(body["modules"]) >= 1

    # Built-ins are enabled by default and are permanent.
    # Plugin modules may also appear, and are not permanent.
    for m in body["modules"]:
        assert m["enabled"] is True
        if m.get("builtin"):
            assert m["permanent"] is True


def test_ui_modules_is_per_user_and_permanent_cannot_disable(monkeypatch):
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

    ra = client.get("/api/ui/modules", headers=headers_alice)
    rb = client.get("/api/ui/modules", headers=headers_bob)
    assert ra.status_code == 200
    assert rb.status_code == 200

    assert ra.json()["user"] == "alice"
    assert rb.json()["user"] == "bob"

    # Permanent modules can't be disabled
    r = client.put("/api/ui/modules/core.history", headers=headers_alice, json={"enabled": False})
    assert r.status_code == 400


def test_ui_modules_discovers_frontend_plugins(monkeypatch):
    monkeypatch.setattr(settings, "enable_auth", False)
    client = TestClient(app)

    r = client.get("/api/ui/modules")
    assert r.status_code == 200
    ids = [m["id"] for m in r.json()["modules"]]
    # Sample plugin shipped in-repo under frontend/modules/hello
    assert "plugin.hello" in ids
