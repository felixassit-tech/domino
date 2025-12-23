from pathlib import Path

from fastapi.testclient import TestClient

import server.auth as auth_mod
from server.main import app
from server.auth import get_auth_manager
from server.config import settings


def test_calendar_seeds_us_holidays_once(monkeypatch, tmp_path: Path):
    # Use an isolated data dir.
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "enable_auth", True)
    monkeypatch.setattr(auth_mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(auth_mod, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(auth_mod, "SESSIONS_FILE", tmp_path / "sessions.json")

    # Ensure we don't reuse a cached AuthManager that pointed at the real data dir.
    auth_mod._auth_manager = None

    auth = get_auth_manager()
    ok, msg = auth.create_user("holiday_tester", "pw1234")
    assert ok, msg
    token, _ = auth.login("holiday_tester", "pw1234")
    assert token

    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}

    # First list should seed.
    r1 = client.get("/api/calendar", headers=headers)
    assert r1.status_code == 200
    items1 = r1.json()["items"]
    assert len(items1) >= 5
    assert any("holiday" in (i.get("tags") or []) for i in items1)

    # Second list should not duplicate.
    r2 = client.get("/api/calendar", headers=headers)
    assert r2.status_code == 200
    items2 = r2.json()["items"]
    assert len(items2) == len(items1)
