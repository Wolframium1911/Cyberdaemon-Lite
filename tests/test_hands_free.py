"""Duplex settings, WAV speech-to-text naming, and web hands-free wiring."""
from __future__ import annotations
from pathlib import Path
import httpx, pytest
from fastapi.testclient import TestClient
import cdlite.voice.stt as stt_mod
from cdlite.secrets import SecretStore
from cdlite.server.app import create_app
from cdlite.settings import save_settings

TOKEN = "test-token-123"
FAKE_KEY = "sk-test-fake-key-9999"
AUTH = {"X-CDLite-Token": TOKEN}
ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "cdlite" / "web"
WAV_AUDIO = b"RIFFfake-wav-audio"


def make_client(tmp_path, handler=None, app_settings=None, keys=None):
    persona = tmp_path / "persona.yaml"
    persona.write_text('name: "Ada"\nsystem_prompt: "You are Ada."\ngreeting: "Hi"\n', encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        'llm:\n  base_url: "http://127.0.0.1:8080/v1"\n  model: "m1"\n  temperature: 0.7\n'
        'persona_path: "persona.yaml"\n'
        'memory:\n  db_path: "data/db.sqlite3"\n  recall_k: 5\n',
        encoding="utf-8")
    if app_settings:
        save_settings(cfg, app_settings)
    store = SecretStore(data_dir=tmp_path / "secrets-data", backend="memory")
    for provider, key in (keys or {}).items():
        store.set(provider, key)
    if handler is None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={})
    app = create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(handler))
    return TestClient(app, base_url="http://127.0.0.1:8765"), cfg


def capturing_handler(captured, *, json_body=None):
    def handler(request: httpx.Request) -> httpx.Response:
        captured.setdefault("requests", []).append(request)
        return httpx.Response(200, json=json_body or {"text": "hello there"})
    return handler


# ---------- duplex setting ----------

@pytest.mark.parametrize("value", ["half", "full"])
def test_duplex_accepts_half_and_full(tmp_path, value):
    client, cfg = make_client(tmp_path)
    resp = client.put("/api/settings", json={"duplex": value}, headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["duplex"] == value
    assert client.get("/api/settings").json()["duplex"] == value


@pytest.mark.parametrize("value", ["banana", "", "full-duplex", "on", 123, True, None])
def test_duplex_rejects_other_values(tmp_path, value):
    client, _ = make_client(tmp_path)
    resp = client.put("/api/settings", json={"duplex": value}, headers=AUTH)
    assert resp.status_code == 400


# ---------- /api/stt WAV handling ----------

def test_stt_wav_passes_wav_suffix_to_local_whisper(tmp_path, monkeypatch):
    seen = {}

    def fake_transcribe(body, suffix):
        seen["body"] = body
        seen["suffix"] = suffix
        return "wav hello"

    monkeypatch.setattr(stt_mod, "transcribe_local", fake_transcribe)
    client, _ = make_client(tmp_path, app_settings={"stt_provider": "whisper_local"})
    resp = client.post("/api/stt", content=WAV_AUDIO, headers={**AUTH, "Content-Type": "audio/wav"})
    assert resp.status_code == 200
    assert resp.json() == {"text": "wav hello"}
    assert seen == {"body": WAV_AUDIO, "suffix": ".wav"}


@pytest.mark.parametrize("content_type,suffix,body", [
    ("audio/webm", ".webm", b"fake-webm-audio"),
    ("audio/webm;codecs=opus", ".webm", b"fake-opus-audio"),
])
def test_stt_non_wav_passes_webm_suffix_to_local_whisper(tmp_path, monkeypatch, content_type, suffix, body):
    seen = {}

    def fake_transcribe(received, received_suffix):
        seen["suffix"] = received_suffix
        return "webm hello"

    monkeypatch.setattr(stt_mod, "transcribe_local", fake_transcribe)
    client, _ = make_client(tmp_path, app_settings={"stt_provider": "whisper_local"})
    resp = client.post("/api/stt", content=body, headers={**AUTH, "Content-Type": content_type})
    assert resp.status_code == 200
    assert resp.json() == {"text": "webm hello"}
    assert seen["suffix"] == suffix


def test_stt_wav_names_openai_upload_speech_wav(tmp_path):
    captured = {}
    client, _ = make_client(
        tmp_path,
        handler=capturing_handler(captured, json_body={"text": "openai wav hello"}),
        app_settings={"stt_provider": "openai_stt"},
        keys={"openai": FAKE_KEY})
    resp = client.post("/api/stt", content=WAV_AUDIO, headers={**AUTH, "Content-Type": "audio/wav"})
    assert resp.status_code == 200
    assert resp.json() == {"text": "openai wav hello"}
    (request,) = captured["requests"]
    assert request.url.path.endswith("/audio/transcriptions")
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert b"speech.wav" in request.content
    assert b"speech.webm" not in request.content
    assert b"audio/wav" in request.content
    assert WAV_AUDIO in request.content


def test_stt_webm_still_names_openai_upload_speech_webm(tmp_path):
    captured = {}
    client, _ = make_client(
        tmp_path,
        handler=capturing_handler(captured, json_body={"text": "openai webm hello"}),
        app_settings={"stt_provider": "openai_stt"},
        keys={"openai": FAKE_KEY})
    resp = client.post("/api/stt", content=b"fake-webaudio", headers={**AUTH, "Content-Type": "audio/webm"})
    assert resp.status_code == 200
    (request,) = captured["requests"]
    assert b"speech.webm" in request.content
    assert b"speech.wav" not in request.content


# ---------- web wiring ----------

def test_duplex_js_exists_and_exports_create_listener():
    path = WEB_DIR / "duplex.js"
    assert path.is_file()
    js = path.read_text(encoding="utf-8")
    assert "export function createListener" in js
    assert "echoCancellation: true" in js
    assert "noiseSuppression: true" in js
    assert "autoGainControl: true" in js
    assert "createScriptProcessor(2048" in js
    assert "getUserMedia" in js
    assert "isOutputActive" in js


def test_index_html_has_no_hands_free_or_talk_buttons():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="handsFreeBtn"' not in html
    assert 'id="micBtn"' not in html
    assert 'id="micMuteBtn"' in html and "pocket-btn" in html
    assert 'id="state"' not in html
    assert 'id="stageStatus"' in html


def test_app_js_hands_free_wiring():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert 'from "./duplex.js"' in js
    assert "createListener" in js
    for token in ('"full"', '"half"', "interrupted", "Hearing you", "Listening", "syncAvatarState", "setState"):
        assert token in js, token
    assert 'id="handsFreeBtn"' not in (WEB_DIR / "index.html").read_text(encoding="utf-8")


def test_duplex_js_served_as_static_asset(tmp_path):
    client, _ = make_client(tmp_path)
    resp = client.get("/static/duplex.js")
    assert resp.status_code == 200
    assert "javascript" in resp.headers["content-type"]
    assert resp.content == (WEB_DIR / "duplex.js").read_bytes()
