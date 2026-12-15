"""Groq as a free cloud speech-to-text choice.

Upstream HTTP is stubbed with httpx.MockTransport and every key is fake;
the real Groq API is never called.
"""
from __future__ import annotations
import shutil, subprocess, textwrap
from pathlib import Path
from urllib.parse import urlparse

import httpx, pytest
from fastapi.testclient import TestClient

from cdlite.guards.egress import refused_command
from cdlite.providers import get_provider
from cdlite.secrets import SecretStore
from cdlite.server.app import create_app
from cdlite.settings import load_settings, save_settings, validate_settings

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "cdlite" / "web"
TOKEN = "test-token-7d"
AUTH = {"X-CDLite-Token": TOKEN}
GROQ_KEY = "fake-groq-key-9876"
OPENAI_KEY = "sk-test-fake-key-9999"
AUDIO = b"fake-audio-bytes"
GROQ_LIMIT_MESSAGE = "Groq's free limit was reached. Try again in a minute, or switch to local Whisper."


def read_web(name):
    return (WEB / name).read_text(encoding="utf-8")


def seg(text, start, end):
    return text[text.index(start):text.index(end)]


def make_client(tmp_path, handler, app_settings=None, keys=None):
    persona = tmp_path / "persona.yaml"
    persona.write_text('name: "Ada"\nsystem_prompt: "You are Ada."\ngreeting: "Hi"\n', encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        'llm:\n  base_url: "http://127.0.0.1:8080/v1"\n  model: "m1"\n  temperature: 0.7\n'
        'persona_path: "persona.yaml"\n'
        'memory:\n  db_path: "data/db.sqlite3"\n'
        'app:\n  llm_provider: "llamacpp"\n',
        encoding="utf-8")
    if app_settings:
        save_settings(cfg, app_settings)
    store = SecretStore(data_dir=tmp_path / "secrets-data", backend="memory")
    for provider, key in (keys or {}).items():
        store.set(provider, key)
    app = create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(handler))
    return TestClient(app, base_url="http://127.0.0.1:8765"), cfg, store


def capturing_handler(captured, *, status=200, json_body=None, text_body=None):
    def handler(request: httpx.Request) -> httpx.Response:
        captured.setdefault("requests", []).append(request)
        if text_body is not None:
            return httpx.Response(status, text=text_body)
        if json_body is not None:
            return httpx.Response(status, json=json_body)
        return httpx.Response(status, json={"text": "hello groq"})
    return handler


def groq_client(tmp_path, handler, **settings_overrides):
    settings = {"stt_provider": "groq_stt"}
    settings.update(settings_overrides)
    return make_client(tmp_path, handler, settings, keys={"groq": GROQ_KEY})


# ---------- 1. Provider catalog ----------

def test_groq_provider_catalog_entry():
    provider = get_provider("groq_stt")
    assert provider is not None
    assert provider.label == "Groq Whisper (cloud, free tier)"
    assert provider.kind == "stt"
    assert provider.is_local is False
    assert provider.needs_key is True
    assert provider.canonical_key_provider == "groq"
    assert provider.base_url == "https://api.groq.com/openai/v1"
    assert urlparse(provider.base_url).hostname == "api.groq.com"
    assert provider.models == ("whisper-large-v3-turbo",)
    assert provider.default_model == "whisper-large-v3-turbo"
    assert provider.key_url == "https://console.groq.com/keys"
    assert provider.summary == "Fast cloud speech-to-text. Free plan: 100 clips a day."
    entry = provider.as_dict()
    assert entry["hosting"] == "cloud"
    assert entry["badge"] == "Free"
    assert entry["models"] == ["whisper-large-v3-turbo"]


def test_groq_provider_listed_by_api(tmp_path):
    captured = {}
    client, _cfg, _store = make_client(tmp_path, capturing_handler(captured))
    by_id = {p["id"]: p for p in client.get("/api/providers").json()["providers"]}
    groq = by_id["groq_stt"]
    assert groq["label"] == "Groq Whisper (cloud, free tier)"
    assert groq["kind"] == "stt" and groq["hosting"] == "cloud"
    assert groq["base_url"] == "https://api.groq.com/openai/v1"
    assert groq["key_url"] == "https://console.groq.com/keys"
    assert groq["key"]["set"] is False


def test_groq_host_allowed_like_other_cloud_hosts():
    # Egress for model-run commands is a deny list; with the default empty
    # list the Groq host is permitted the same way api.openai.com is, and
    # the /api/stt dispatch below only sends audio there for groq_stt.
    assert refused_command("curl https://api.groq.com/openai/v1/audio/transcriptions", []) is None
    assert refused_command("curl https://api.openai.com/v1/audio/transcriptions", []) is None
    assert refused_command("curl https://api.groq.com/openai/v1/audio/transcriptions", ["groq.com"]) is not None


# ---------- 2. Settings validation ----------

def test_settings_accept_groq_stt(tmp_path):
    assert validate_settings({"stt_provider": "groq_stt"}) == {"stt_provider": "groq_stt"}
    with pytest.raises(ValueError):
        validate_settings({"llm_provider": "groq_stt"})
    captured = {}
    client, cfg, _store = make_client(tmp_path, capturing_handler(captured))
    resp = client.put("/api/settings", json={"stt_provider": "groq_stt"}, headers=AUTH)
    assert resp.status_code == 200 and resp.json()["stt_provider"] == "groq_stt"
    assert load_settings(cfg).stt_provider == "groq_stt"
    bad = client.put("/api/settings", json={"tts_provider": "groq_stt"}, headers=AUTH)
    assert bad.status_code == 400


def test_groq_models_endpoint_is_static(tmp_path):
    captured = {}
    client, _cfg, _store = make_client(tmp_path, capturing_handler(captured))
    resp = client.get("/api/models?provider=groq_stt")
    assert resp.json() == {"provider": "groq_stt", "models": ["whisper-large-v3-turbo"]}
    assert captured.get("requests", []) == []


# ---------- 3. /api/stt dispatch ----------

def test_stt_groq_sends_multipart_to_groq_endpoint(tmp_path):
    captured = {}
    client, _cfg, _store = groq_client(tmp_path, capturing_handler(captured, json_body={"text": "hello groq"}))
    resp = client.post("/api/stt", content=AUDIO, headers={**AUTH, "Content-Type": "audio/wav"})
    assert resp.status_code == 200 and resp.json() == {"text": "hello groq"}
    (request,) = captured["requests"]
    assert str(request.url) == "https://api.groq.com/openai/v1/audio/transcriptions"
    assert request.method == "POST"
    assert request.headers["authorization"] == f"Bearer {GROQ_KEY}"
    assert b"whisper-large-v3-turbo" in request.content
    assert b"response_format" in request.content and b"json" in request.content
    assert b"speech.wav" in request.content
    assert AUDIO in request.content
    assert GROQ_KEY not in resp.text


def test_stt_groq_without_key_sends_nothing(tmp_path):
    captured = {}
    client, _cfg, _store = make_client(
        tmp_path, capturing_handler(captured), {"stt_provider": "groq_stt"})
    resp = client.post("/api/stt", content=AUDIO, headers={**AUTH, "Content-Type": "audio/webm"})
    assert resp.status_code == 502
    assert resp.json()["detail"].startswith("No Groq key is saved.")
    assert "console.groq.com/keys" in resp.json()["detail"]
    assert captured.get("requests", []) == []


@pytest.mark.parametrize("status", [401, 403])
def test_stt_groq_rejected_key_maps_to_groq_message(tmp_path, status):
    captured = {}
    client, _cfg, _store = groq_client(
        tmp_path, capturing_handler(captured, status=status, text_body=f"bad key {GROQ_KEY}"))
    resp = client.post("/api/stt", content=AUDIO, headers={**AUTH, "Content-Type": "audio/webm"})
    assert resp.status_code == 502
    detail = resp.json()["detail"]
    assert "Groq rejected the key" in detail
    assert "console.groq.com/keys" in detail
    assert GROQ_KEY not in resp.text


def test_stt_groq_429_maps_to_free_limit_message(tmp_path):
    captured = {}
    client, _cfg, _store = groq_client(
        tmp_path, capturing_handler(captured, status=429, json_body={"error": "rate limited"}))
    resp = client.post("/api/stt", content=AUDIO, headers={**AUTH, "Content-Type": "audio/webm"})
    assert resp.status_code == 502
    assert resp.json()["detail"] == GROQ_LIMIT_MESSAGE
    assert GROQ_KEY not in resp.text


def test_stt_groq_other_errors_redact_key_in_excerpt(tmp_path):
    captured = {}
    client, _cfg, _store = groq_client(
        tmp_path, capturing_handler(captured, status=400, text_body=f"oops {GROQ_KEY} happened"))
    resp = client.post("/api/stt", content=AUDIO, headers={**AUTH, "Content-Type": "audio/webm"})
    assert resp.status_code == 502
    assert "status 400" in resp.json()["detail"]
    assert GROQ_KEY not in resp.text
    assert "[redacted]" in resp.json()["detail"]


def test_stt_groq_size_limit_is_25mb(tmp_path):
    captured = {}
    client, _cfg, _store = groq_client(tmp_path, capturing_handler(captured))
    resp = client.post(
        "/api/stt", content=bytes(25 * 1024 * 1024 + 1),
        headers={**AUTH, "Content-Type": "audio/webm"})
    assert resp.status_code == 413
    assert captured.get("requests", []) == []


def test_stt_openai_unchanged_and_never_calls_groq(tmp_path):
    captured = {}
    client, _cfg, _store = make_client(
        tmp_path, capturing_handler(captured, json_body={"text": "hello openai"}),
        {"stt_provider": "openai_stt"}, keys={"openai": OPENAI_KEY})
    resp = client.post("/api/stt", content=b"fake-webaudio", headers={**AUTH, "Content-Type": "audio/webm"})
    assert resp.status_code == 200 and resp.json() == {"text": "hello openai"}
    (request,) = captured["requests"]
    assert str(request.url) == "https://api.openai.com/v1/audio/transcriptions"
    assert "api.groq.com" not in str(request.url)
    assert request.headers["authorization"] == f"Bearer {OPENAI_KEY}"
    assert b"gpt-4o-mini-transcribe" in request.content
    assert b"response_format" not in request.content
    assert b"speech.webm" in request.content


# ---------- 4. /api/test/groq_stt ----------

def test_groq_key_test_without_key(tmp_path):
    captured = {}
    client, _cfg, _store = make_client(tmp_path, capturing_handler(captured))
    resp = client.post("/api/test/groq_stt", headers=AUTH)
    body = resp.json()
    assert body["ok"] is False
    assert body["message"].startswith("No Groq key is saved.")
    assert "console.groq.com/keys" in body["message"]
    assert captured.get("requests", []) == []


def test_groq_key_test_ok_uses_cheap_models_get(tmp_path):
    captured = {}
    client, _cfg, _store = groq_client(tmp_path, capturing_handler(captured, json_body={"data": []}))
    resp = client.post("/api/test/groq_stt", headers=AUTH)
    assert resp.json()["ok"] is True
    (request,) = captured["requests"]
    assert request.method == "GET"
    assert str(request.url) == "https://api.groq.com/openai/v1/models"
    assert request.headers["authorization"] == f"Bearer {GROQ_KEY}"
    assert not request.content
    assert GROQ_KEY not in resp.text


@pytest.mark.parametrize("status,expected", [
    (401, "Groq rejected the key"),
    (403, "Groq rejected the key"),
    (429, GROQ_LIMIT_MESSAGE),
])
def test_groq_key_test_reports_rejected_and_rate_limited(tmp_path, status, expected):
    captured = {}
    client, _cfg, _store = groq_client(
        tmp_path, capturing_handler(captured, status=status, text_body=f"no {GROQ_KEY}"))
    resp = client.post("/api/test/groq_stt", headers=AUTH)
    body = resp.json()
    assert body["ok"] is False
    assert expected in body["message"]
    assert GROQ_KEY not in resp.text


# ---------- 5. Keys under the groq key id ----------

def test_groq_key_put_delete_by_key_id_and_provider_id(tmp_path):
    captured = {}
    client, _cfg, store = make_client(tmp_path, capturing_handler(captured))
    saved = client.put("/api/keys/groq", json={"key": GROQ_KEY}, headers=AUTH)
    assert saved.status_code == 200 and saved.json() == {"set": True, "last4": "9876"}
    assert store.get("groq") == GROQ_KEY
    # The provider id resolves to the same stored groq key.
    assert store.get("groq_stt") == GROQ_KEY
    assert store.status("groq_stt")["set"] is True
    by_id = {p["id"]: p for p in client.get("/api/providers").json()["providers"]}
    assert by_id["groq_stt"]["key"]["set"] is True
    removed = client.delete("/api/keys/groq", headers=AUTH)
    assert removed.json() == {"set": False, "last4": None}
    assert store.get("groq") is None

    saved2 = client.put("/api/keys/groq_stt", json={"key": GROQ_KEY}, headers=AUTH)
    assert saved2.status_code == 200 and saved2.json()["set"] is True
    assert store.get("groq") == GROQ_KEY
    removed2 = client.delete("/api/keys/groq_stt", headers=AUTH)
    assert removed2.json() == {"set": False, "last4": None}
    assert store.get("groq") is None
    assert GROQ_KEY not in saved.text and GROQ_KEY not in saved2.text


# ---------- 5 (web). Setup Providers step and Settings > Voice share the voice section ----------

def test_voice_section_shows_groq_choice_with_key_field():
    js = read_web("app.js")
    build = seg(js, "function buildVoiceSection()", "function selectTTS(id, fromSettings)")
    assert 'radioInput("sttProvider", id, () => selectSTT(id))' in build and 'sttCard("groq_stt"' in build
    assert "Groq Whisper (cloud, free tier)" in build
    assert 'buildKeyControls(groqProvider, "voice-groq-key")' in build
    # The Groq key field sits inside the Groq card (Settings v2 ASR slot).
    assert "groq.card.append(groqKeyWrap)" in build
    refs_line = [line for line in build.splitlines() if "voiceRefs = {" in line][0]
    assert "groqKeyWrap" in refs_line
    # The key field link for Groq says "Get a free key" and points at its key_url.
    keys = seg(js, "function buildKeyControls(provider, prefix)", "const KEY_ALIASES")
    assert 'provider.id === "groq_stt" ? "Get a free key" : "Get a key"' in keys
    assert "link.href = provider.key_url" in keys
    assert 'groq_stt: "groq"' in js

    select = seg(js, "function selectSTT(id)", "function collectVoice()")
    assert 'voiceRefs.sttRadios.groq_stt.checked = id === "groq_stt"' in select
    assert 'voiceRefs.groqKeyWrap.hidden = id !== "groq_stt"' in select

    # The same built section serves setup step 3 (Providers) and Settings > Voice.
    assert '$("setupStep3").append(brainEl, voiceEl)' in js
    assert '$("tabVoice").append(voiceEl)' in js

    # The step 7b post-save provider test runs for any saved key, Groq included.
    save = seg(js, "async function saveKeyEntry(entry)", "// Flush every")
    assert "api(`/api/test/${encodeURIComponent(entry.providerId)}`" in save
    assert '"Key saved and working"' in save


# ---------- 7. Hands-free: short Groq segments and the 429 message ----------

def test_handsfree_drops_short_groq_segments_before_sending():
    js = read_web("app.js")
    helper = seg(js, "function groqSegmentTooShort(blob, speechSeconds)", "function noteGroqRateLimited(message)")
    assert 'settings.stt_provider !== "groq_stt"' in helper
    assert "seconds < 0.4" in helper

    enqueue = seg(js, "function enqueueHandsFreeUtterance(blob, speechSeconds)", "function getHandsFreeListener()")
    assert enqueue.index("if (sttUnavailable) return;") < enqueue.index("if (groqSegmentTooShort(blob, speechSeconds)) return;")
    assert enqueue.index("groqSegmentTooShort(blob, speechSeconds)") < enqueue.index("handsFreeQueue = handsFreeQueue")
    assert "processHandsFreeUtterance(blob, speechSeconds)" in enqueue

    process = seg(js, "async function processHandsFreeUtterance(blob, speechSeconds)", "function enqueueHandsFreeUtterance")
    assert process.index("groqSegmentTooShort(blob, speechSeconds)") < process.index('fetch("/api/stt"')

    duplex = read_web("duplex.js")
    assert "onUtterance(blob, (endMs - startedAt) / 1000)" in duplex


def test_handsfree_groq_429_shows_once_in_stage_status():
    js = read_web("app.js")
    process = seg(js, "async function processHandsFreeUtterance(blob, speechSeconds)", "function enqueueHandsFreeUtterance")
    handling = process[process.index('includes("Groq\'s free limit was reached")') - 200:process.index("if (!ok && !text)")]
    assert "noteGroqRateLimited" in handling
    assert "appendSystem" not in handling
    assert 'status === 429 || errorDetail.includes("Groq\'s free limit was reached")' in process

    note = seg(js, "function noteGroqRateLimited(message)", "function clearGroqRateLimit()")
    assert "groqRateLimited = true" in note
    assert "const alreadyShown = groqRateLimited" in note
    assert "statusEl.textContent = groqRateLimitMessage" in note

    refresh = seg(js, "function refreshDuplexState()", "function syncHandsFreeBtn()")
    assert "else if (groqRateLimited) statusEl.textContent = groqRateLimitMessage" in refresh

    # A later successful segment clears the limit note; switching settings does too.
    assert "clearGroqRateLimit();" in process
    recheck = seg(js, "function recheckSttUnavailable()", "function setMicBlocked(blocked)")
    assert "groqRateLimited = false" in recheck


NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not available")


@needs_node
def test_duplex_passes_speech_duration_to_on_utterance(tmp_path):
    duplex_url = (WEB / "duplex.js").as_uri()
    script = tmp_path / "harness.mjs"
    script.write_text(textwrap.dedent(f"""
        let fakeNow = 0;
        let lastCtx = null;
        class FakeCtx {{
          constructor() {{ this.state = "running"; this.sampleRate = 48000; lastCtx = this; }}
          createMediaStreamSource() {{ return {{ connect() {{}} }}; }}
          createScriptProcessor() {{ this.proc = {{ connect() {{}}, disconnect() {{}} }}; return this.proc; }}
          resume() {{ return Promise.resolve(); }}
          close() {{ return Promise.resolve(); }}
        }}
        globalThis.window = {{ AudioContext: FakeCtx }};
        Object.defineProperty(globalThis, "navigator", {{ value: {{ mediaDevices: {{ getUserMedia: async () => ({{ getTracks: () => [] }}) }} }}, configurable: true }});
        globalThis.document = {{ addEventListener() {{}}, removeEventListener() {{}} }};
        Object.defineProperty(globalThis, "performance", {{ value: {{ now: () => fakeNow }}, configurable: true }});
        const mod = await import("{duplex_url}");
        async function utter(loudChunks) {{
          const seen = [];
          const listener = mod.createListener({{
            onSpeechStart: () => {{}},
            onSpeechEnd: () => {{}},
            onUtterance: (blob, seconds) => seen.push(seconds),
            onLevel: () => {{}},
            isOutputActive: () => false,
          }});
          await listener.start();
          const feed = (v) => {{
            fakeNow += 200;
            lastCtx.proc.onaudioprocess({{ inputBuffer: {{ getChannelData: () => new Float32Array(2048).fill(v) }} }});
          }};
          for (let i = 0; i < loudChunks; i += 1) feed(0.5);
          for (let i = 0; i < 6; i += 1) feed(0);
          listener.stop();
          return seen;
        }}
        const long = await utter(5);
        if (long.length !== 1 || !(long[0] > 0.8)) throw new Error("long utterance duration wrong: " + long.join(","));
        const boundary = await utter(2);
        if (boundary.length !== 1 || Math.abs(boundary[0] - 0.4) > 0.001) throw new Error("boundary utterance duration wrong: " + boundary.join(","));
        console.log("HARNESS_OK");
    """), encoding="utf-8")
    proc = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "HARNESS_OK" in proc.stdout


# ---------- 6. README ----------

def test_readme_lists_groq_stt_choice_with_free_limits():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "Groq Whisper (cloud, free tier)" in readme
    assert "100 transcription requests a day" in readme
    assert "https://console.groq.com/keys" in readme
    assert "whisper-large-v3-turbo" in readme
