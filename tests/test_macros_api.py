from __future__ import annotations

from fastapi.testclient import TestClient


def test_macros_crud_and_run(tmp_path, monkeypatch):
    from server.config import settings

    monkeypatch.setattr(settings, "data_dir", str(tmp_path))

    from server.main import app

    client = TestClient(app)

    # Allowed tools endpoint
    allowed = client.get("/api/macros/allowed_tools")
    assert allowed.status_code == 200
    tools = allowed.json().get("tools")
    assert isinstance(tools, list)
    assert "get_current_time" in tools

    # Create macro
    res = client.post(
        "/api/macros",
        json={
            "name": "Time",
            "description": "Get time",
            "steps": [{"tool": "get_current_time", "arguments": {}}],
        },
    )
    assert res.status_code == 200
    macro = res.json()["macro"]
    mid = macro["id"]

    # List
    res = client.get("/api/macros")
    assert res.status_code == 200
    assert any(m["id"] == mid for m in res.json().get("macros", []))

    # Run
    res = client.post(f"/api/macros/{mid}/run", json={})
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert any(ev.get("type") == "step_result" and ev.get("success") is True for ev in body.get("events", []))

    # Delete
    res = client.delete(f"/api/macros/{mid}")
    assert res.status_code == 200
    assert res.json().get("deleted") is True


def test_macros_reject_disallowed_tool(tmp_path, monkeypatch):
    from server.config import settings

    monkeypatch.setattr(settings, "data_dir", str(tmp_path))

    from server.main import app

    client = TestClient(app)

    res = client.post(
        "/api/macros",
        json={
            "name": "Bad",
            "description": "Should fail",
            "steps": [{"tool": "open_url", "arguments": {"url": "http://example.com"}}],
        },
    )
    assert res.status_code == 400
    assert "not allowed" in (res.json().get("detail") or "")
