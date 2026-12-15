"""/api/stt, /api/tts, Whisper download state machine, web voice wiring.

No network and no real model: upstream HTTP is stubbed with an
httpx.MockTransport handler and every download entry point is monkeypatched.
"""
from __future__ import annotations
import json, threading, time
from pathlib import Path
import httpx, pytest
from fastapi.testclient import TestClient
import cdlite.models as models_mod
import cdlite.voice.stt as stt_mod
from cdlite.secrets import SecretStore
from cdlite.server.app import create_app
from cdlite.settings import save_settings

TOKEN = "test-token-123"
FAKE_KEY = "sk-test-fake-key-9999"
AUTH = {"X-CDLite-Token": TOKEN}
ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "cdlite" / "web"
AUDIO = b"fake-audio-bytes"


def make_client(tmp_path, handler, app_settings=None, keys=None):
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
    app = create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(handler))
    return TestClient(app, base_url="http://127.0.0.1:8765"), cfg, store, app


def capturing_handler(captured, *, status=200, json_body=None, content=AUDIO):
    def handler(request: httpx.Request) -> httpx.Response:
        captured.setdefault("requests", []).append(request)
        if json_body is not None:
            return httpx.Response(status, json=json_body)
        return httpx.Response(status, content=content, headers={"Content-Type": "audio/mpeg"})
    return handler


def stub_download(monkeypatch, snapshot):
    monkeypatch.setattr(models_mod, "snapshot_download", snapshot)
    monkeypatch.setattr(
        models_mod, "model_info",
        lambda *args, **kwargs: {"siblings": [{"size": 1024 * 1024}, {"size": 1024 * 1024}]})


def poll_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    value = predicate()
    while not value and time.monotonic() < deadline:
        time.sleep(0.05)
        value = predicate()
    return value


# ---------- /api/stt ----------

def test_stt_whisper_model_missing_returns_409(tmp_path, monkeypatch):
    def missing(*args, **kwargs):
        raise RuntimeError("no local snapshot")
    monkeypatch.setattr(stt_mod, "snapshot_download", missing)
    captured = {}
    client, *_ = make_client(tmp_path, capturing_handler(captured), {"stt_provider": "whisper_local"})
    resp = client.post("/api/stt", content=b"fake-audio", headers={**AUTH, "Content-Type": "audio/webm"})
    assert resp.status_code == 409
    assert resp.json()["error"] == "model_missing"
    assert captured.get("requests", []) == []


def test_stt_openai_sends_model_and_authorization(tmp_path):
    captured = {}
    client, *_ = make_client(
        tmp_path, capturing_handler(captured, json_body={"text": "hello there"}),
        {"stt_provider": "openai_stt"}, keys={"openai": FAKE_KEY})
    resp = client.post("/api/stt", content=b"fake-webaudio", headers={**AUTH, "Content-Type": "audio/webm"})
    assert resp.status_code == 200
    assert resp.json() == {"text": "hello there"}
    (request,) = captured["requests"]
    assert request.url.path.endswith("/audio/transcriptions")
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert b"gpt-4o-mini-transcribe" in request.content
    assert b"speech.webm" in request.content
    assert b"fake-webaudio" in request.content


def test_stt_body_over_25mb_returns_413(tmp_path):
    captured = {}
    client, *_ = make_client(tmp_path, capturing_handler(captured), {"stt_provider": "whisper_local"})
    resp = client.post(
        "/api/stt", content=bytes(25 * 1024 * 1024 + 1),
        headers={**AUTH, "Content-Type": "audio/webm"})
    assert resp.status_code == 413
    assert captured.get("requests", []) == []


def test_stt_missing_token_returns_403(tmp_path):
    captured = {}
    client, *_ = make_client(tmp_path, capturing_handler(captured), {"stt_provider": "whisper_local"})
    resp = client.post("/api/stt", content=b"fake-audio", headers={"Content-Type": "audio/webm"})
    assert resp.status_code == 403


# ---------- /api/tts ----------

@pytest.mark.parametrize("voice,model_setting,expected_model", [
    ("", "s2.1-pro-free", "s2.1-pro-free"),
    ("af_heart", "", "s3-pro-free"),
])
def test_tts_fish_headers_and_body(tmp_path, voice, model_setting, expected_model):
    captured = {}
    client, *_ = make_client(
        tmp_path, capturing_handler(captured),
        {"tts_provider": "fish", "tts_voice": voice, "tts_model": model_setting},
        keys={"fish": FAKE_KEY})
    resp = client.post("/api/tts", json={"text": "hello fish"}, headers=AUTH)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "audio/mpeg"
    assert resp.content == AUDIO
    (request,) = captured["requests"]
    assert request.url.path.endswith("/v1/tts")
    assert request.headers.get("model") == expected_model
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
    body = json.loads(request.content)
    assert body["text"] == "hello fish"
    assert body["format"] == "mp3"
    assert "reference_id" not in body


def test_tts_openai_body_shape(tmp_path):
    captured = {}
    client, *_ = make_client(
        tmp_path, capturing_handler(captured),
        {"tts_provider": "openai_tts", "tts_model": "tts-1", "tts_voice": "alloy"},
        keys={"openai": FAKE_KEY})
    resp = client.post("/api/tts", json={"text": "speak this"}, headers=AUTH)
    assert resp.status_code == 200
    assert resp.content == AUDIO
    (request,) = captured["requests"]
    assert request.url.path.endswith("/audio/speech")
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert json.loads(request.content) == {
        "model": "tts-1", "voice": "alloy", "input": "speak this", "response_format": "mp3"}


def test_tts_kokoro_body_shape(tmp_path):
    captured = {}
    client, *_ = make_client(
        tmp_path, capturing_handler(captured),
        {"tts_provider": "kokoro", "tts_model": "kokoro", "tts_voice": "af_heart"})
    resp = client.post("/api/tts", json={"text": "local voice"}, headers=AUTH)
    assert resp.status_code == 200
    assert resp.content == AUDIO
    (request,) = captured["requests"]
    assert request.headers.get("authorization") is None
    assert json.loads(request.content) == {
        "model": "kokoro", "voice": "af_heart", "input": "local voice", "response_format": "wav"}


def test_tts_none_returns_204_without_upstream_call(tmp_path):
    captured = {}
    client, *_ = make_client(tmp_path, capturing_handler(captured), {"tts_provider": "none"})
    resp = client.post("/api/tts", json={"text": "stay silent"}, headers=AUTH)
    assert resp.status_code == 204
    assert resp.content == b""
    assert captured.get("requests", []) == []


def test_tts_upstream_500_returns_502_and_redacts_key(tmp_path):
    captured = {}
    client, *_ = make_client(
        tmp_path,
        capturing_handler(captured, status=500, content=f"boom {FAKE_KEY} boom".encode()),
        {"tts_provider": "fish", "tts_voice": "", "tts_model": ""},
        keys={"fish": FAKE_KEY})
    resp = client.post("/api/tts", json={"text": "hello fish"}, headers=AUTH)
    assert resp.status_code == 502
    assert FAKE_KEY not in resp.text


def test_tts_text_over_1000_chars_returns_413(tmp_path):
    captured = {}
    client, *_ = make_client(
        tmp_path, capturing_handler(captured),
        {"tts_provider": "fish", "tts_voice": "", "tts_model": ""},
        keys={"fish": FAKE_KEY})
    resp = client.post("/api/tts", json={"text": "x" * 1001}, headers=AUTH)
    assert resp.status_code == 413
    assert captured.get("requests", []) == []


# ---------- Whisper download state machine ----------

def test_whisper_download_idle_running_done_and_single_job(tmp_path, monkeypatch):
    gate = threading.Event()
    calls = []

    def snapshot(*args, **kwargs):
        calls.append(args)
        gate.wait(timeout=10)
        return "/tmp/fake-whisper"

    stub_download(monkeypatch, snapshot)
    captured = {}
    client, *_ = make_client(tmp_path, capturing_handler(captured))
    try:
        assert client.get("/api/models/whisper/download").json()["state"] == "idle"
        first = client.post("/api/models/whisper/download", headers=AUTH)
        assert first.status_code == 200
        assert first.json()["state"] == "running"
        second = client.post("/api/models/whisper/download", headers=AUTH)
        assert second.json()["state"] == "running"
        assert poll_until(lambda: calls), "download stub was never called"
        assert len(calls) == 1
        gate.set()
        done = poll_until(
            lambda: client.get("/api/models/whisper/download").json()
            if client.get("/api/models/whisper/download").json()["state"] == "done" else None)
        assert done is not None and done["state"] == "done"
        assert len(calls) == 1
    finally:
        gate.set()


def test_whisper_download_error_state(tmp_path, monkeypatch):
    def failing(*args, **kwargs):
        raise RuntimeError("boom download")

    stub_download(monkeypatch, failing)
    captured = {}
    client, *_ = make_client(tmp_path, capturing_handler(captured))
    resp = client.post("/api/models/whisper/download", headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["state"] == "running"
    error = poll_until(
        lambda: client.get("/api/models/whisper/download").json()
        if client.get("/api/models/whisper/download").json()["state"] == "error" else None)
    assert error is not None and error["state"] == "error"
    assert "Download failed" in error["message"]


# ---------- web wiring ----------

def test_web_voice_wiring_present():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert 'id="micBtn"' not in html and "$(\"micBtn\")" not in js
    assert '"Space"' in js and "startMic" in js
    assert "speakerBtn" in html and "speakerBtn" in js
    for token in ("MediaRecorder", "/api/stt", "/api/tts", "createAnalyser"):
        assert token in js, token


# ---------- local servers on their own address (tested against a real one) ----------

def _wav_server(captured, voices=None, refuse=None):
    def handler(request: httpx.Request) -> httpx.Response:
        captured.setdefault("requests", []).append(request)
        if request.url.path.endswith("/audio/voices"):
            return httpx.Response(200, json=voices if voices is not None else {"voices": []})
        if refuse:
            return httpx.Response(400, json={"error": {"message": refuse, "type": "server_error"}})
        return httpx.Response(200, content=b"RIFFfake", headers={"Content-Type": "audio/wav"})
    return handler


def test_local_voice_server_on_its_own_address_speaks_wav(tmp_path):
    captured = {}
    client, *_ = make_client(tmp_path, _wav_server(captured), {
        "tts_provider": "kokoro", "tts_voice": "ember", "local_urls": {"kokoro": "http://127.0.0.1:8083/v1/"}})
    resp = client.post("/api/tts", json={"text": "hi"}, headers=AUTH)
    assert resp.status_code == 200 and resp.content == b"RIFFfake"
    assert resp.headers["content-type"] == "audio/wav"
    (request,) = captured["requests"]
    assert str(request.url) == "http://127.0.0.1:8083/v1/audio/speech"
    assert json.loads(request.content)["response_format"] == "wav"
    listed = {p["id"]: p for p in client.get("/api/providers").json()["providers"]}
    assert listed["kokoro"]["base_url"] == "http://127.0.0.1:8083/v1"
    assert listed["kokoro"]["default_base_url"] == "http://127.0.0.1:8880/v1"


def test_local_voice_server_lists_its_voices_in_either_shape(tmp_path):
    for shape in ({"voices": [{"name": "aurora", "kind": "registered"}, {"name": "ember"}]}, {"voices": ["aurora", "ember"]}, ["aurora", "ember"]):
        captured = {}
        client, *_ = make_client(tmp_path, _wav_server(captured, voices=shape), {"local_urls": {"kokoro": "http://127.0.0.1:8083/v1"}})
        data = client.get("/api/voices?provider=kokoro").json()
        assert data["voices"] == ["aurora", "ember"], shape
        assert str(captured["requests"][-1].url) == "http://127.0.0.1:8083/v1/audio/voices"


def test_test_button_tries_the_voice_on_screen_and_says_why_it_was_refused(tmp_path):
    captured = {}
    client, *_ = make_client(tmp_path, _wav_server(captured, refuse="unknown voice 'af_heart'"), {"tts_provider": "kokoro", "tts_voice": "af_heart"})
    bad = client.post("/api/test/kokoro", headers=AUTH).json()
    assert bad["ok"] is False and "unknown voice 'af_heart'" in bad["message"]
    captured.clear()
    client2, *_ = make_client(tmp_path, _wav_server(captured), {"tts_provider": "kokoro", "tts_voice": "af_heart"})
    good = client2.post("/api/test/kokoro", json={"voice": "ember"}, headers=AUTH).json()
    assert good["ok"] is True
    assert json.loads(captured["requests"][-1].content)["voice"] == "ember"


def test_server_addresses_are_checked():
    from cdlite.settings import validate_settings
    assert validate_settings({"local_urls": {"llamacpp": " http://192.168.1.20:8080/v1/ ", "kokoro": ""}}) == {"local_urls": {"llamacpp": "http://192.168.1.20:8080/v1"}}
    for bad in ({"openai": "http://x"}, {"llamacpp": "ftp://x"}, {"llamacpp": "http://user:pw@x/v1"}, {"llamacpp": "not a url"}, ["http://x"]):
        try:
            validate_settings({"local_urls": bad})
        except ValueError:
            continue
        raise AssertionError(bad)


def test_sample_plays_the_voice_on_screen_not_the_saved_one(tmp_path):
    captured = {}
    client, *_ = make_client(tmp_path, _wav_server(captured), {"tts_provider": "none", "local_urls": {"kokoro": "http://127.0.0.1:8083/v1"}})
    assert client.post("/api/tts", json={"text": "hi"}, headers=AUTH).status_code == 204
    resp = client.post("/api/tts", json={"text": "hi", "preview": {"provider": "kokoro", "model": "kokoro", "voice": "willow"}}, headers=AUTH)
    assert resp.status_code == 200
    sent = json.loads(captured["requests"][-1].content)
    assert sent["voice"] == "willow" and str(captured["requests"][-1].url).startswith("http://127.0.0.1:8083/v1/")
    # A preview cannot name a provider that is not a voice.
    assert client.post("/api/tts", json={"text": "hi", "preview": {"provider": "openrouter"}}, headers=AUTH).status_code == 204


def test_page_wires_address_voice_list_and_on_screen_test():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert 'runTest(selectedBrain, testBtn, testMsg, { model: brainModelValue() })' in js
    assert 'if (await runTest(selectedTTS, testBtn, testMsg, shown)) await playTTSSample(shown);' in js
    assert 'api(`/api/voices?provider=${encodeURIComponent(id)}`)' in js
    assert 'const ADDRESS_PROVIDERS = ["ollama", "lmstudio", "llamacpp", "kokoro"];' in js
    assert 'saveSettings({ local_urls: urls })' in js


def test_next_sentence_is_made_while_this_one_plays():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    pump = js[js.index("async function pumpSpeech() {"):js.index("async function playTTSSample(")]
    # The look-ahead starts before playback is awaited, never after it.
    assert "speechAhead();\n      await playAudioBuffer(audioBuffer);" in pump
    assert "if (speechState.pumping) { speechAhead(); return; }" in pump
    assert "speechState.ahead = null;" in js[js.index("function stopSpeechPlayback() {"):]
