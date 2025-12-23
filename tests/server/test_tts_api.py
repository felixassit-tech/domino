from __future__ import annotations

from fastapi.testclient import TestClient


def _is_riff_wav(data: bytes) -> bool:
    return isinstance(data, (bytes, bytearray)) and len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def test_tts_speak_requires_auth_when_enabled(tmp_path, monkeypatch):
    # Ensure auth is enabled; this endpoint must be protected.
    from server.config import settings

    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "enable_auth", True)

    from server.main import app

    client = TestClient(app)

    resp = client.post("/api/tts/speak", json={"text": "hello"})
    assert resp.status_code == 401


def test_tts_speak_returns_wav_with_auth(tmp_path, monkeypatch):
    from server.config import settings

    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "enable_auth", True)

    import server.main as main

    # Stub auth: treat every request as authenticated.
    monkeypatch.setattr(main, "require_auth_cookie", lambda request, settings_obj=None: "tester")

    # Stub the TTS engine so the test doesn't require the piper binary/models.
    class DummyTTS:
        speaking_rate = 1.0

        async def synthesize_streaming(self, text: str):
            yield b"RIFFxxxxWAVE" + b"0" * 100

    monkeypatch.setattr(main, "get_tts", lambda voice=None: DummyTTS())

    client = TestClient(main.app)

    resp = client.post("/api/tts/speak", json={"text": "hello", "voice": "amy", "speed": 1.0})
    assert resp.status_code == 200
    assert resp.headers.get("content-type", "").startswith("audio/wav")
    assert _is_riff_wav(resp.content)


def test_tts_speak_validates_text(tmp_path, monkeypatch):
    from server.config import settings

    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "enable_auth", True)

    import server.main as main

    monkeypatch.setattr(main, "require_auth_cookie", lambda request, settings_obj=None: "tester")

    client = TestClient(main.app)

    resp = client.post("/api/tts/speak", json={"text": "   "})
    assert resp.status_code == 400


def test_tts_settings_requires_auth_when_enabled(tmp_path, monkeypatch):
    from server.config import settings

    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "enable_auth", True)

    from server.main import app

    client = TestClient(app)

    resp = client.get("/api/tts/settings")
    assert resp.status_code == 401


def test_tts_settings_get_put_persists_for_user(tmp_path, monkeypatch):
    from server.config import settings

    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "enable_auth", True)

    import server.main as main

    # Auth stub: we always act as a specific username.
    monkeypatch.setattr(main, "require_auth_cookie", lambda request, settings_obj=None: "tester")
    monkeypatch.setattr(main, "get_current_user_from_cookie", lambda request, settings_obj=None: "tester")

    client = TestClient(main.app)

    # PUT persists settings
    put = client.put("/api/tts/settings", json={"voice": "amy", "speed": 1.25})
    assert put.status_code == 200
    body = put.json()
    assert body.get("ok") is True
    assert body.get("tts", {}).get("voice") == "amy"
    assert body.get("tts", {}).get("speed") == 1.25

    # GET returns persisted values
    get1 = client.get("/api/tts/settings")
    assert get1.status_code == 200
    tts = get1.json().get("tts")
    assert tts["voice"] == "amy"
    assert tts["speed"] == 1.25

    # PUT clamps speed to [0.5, 2.0]
    put2 = client.put("/api/tts/settings", json={"speed": 99})
    assert put2.status_code == 200
    assert put2.json().get("tts", {}).get("speed") == 2.0


def test_tts_preview_requires_auth_when_enabled(tmp_path, monkeypatch):
    from server.config import settings

    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "enable_auth", True)

    from server.main import app

    client = TestClient(app)
    resp = client.post("/api/tts/preview", json={"text": "hello"})
    assert resp.status_code == 401


def test_tts_preview_returns_wav_when_authenticated(tmp_path, monkeypatch):
    from server.config import settings

    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "enable_auth", True)

    import server.main as main

    # Stub auth.
    monkeypatch.setattr(main, "require_auth_cookie", lambda request, settings_obj=None: "tester")
    monkeypatch.setattr(main, "get_current_user_from_cookie", lambda request, settings_obj=None: "tester")

    # Stub TTS synthesize and streaming.
    class DummyTTS:
        speaking_rate = 1.0

        async def synthesize(self, text: str) -> bytes:
            return b"RIFFxxxxWAVE" + b"0" * 100

        async def synthesize_streaming(self, text: str):
            yield b"RIFFxxxxWAVE" + b"0" * 100

    monkeypatch.setattr(main, "get_tts", lambda voice=None: DummyTTS())

    client = TestClient(main.app)
    resp = client.post("/api/tts/preview", json={"text": "hello", "voice": "amy", "speed": 1.0})
    assert resp.status_code == 200
    assert resp.headers.get("content-type", "").startswith("audio/wav")
    assert _is_riff_wav(resp.content)
