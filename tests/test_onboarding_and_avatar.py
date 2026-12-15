"""Companion name, onboarding order, avatar framing and lip sync wiring."""
from __future__ import annotations
import copy, json
from pathlib import Path
import httpx, pytest
from fastapi.testclient import TestClient
from cdlite.agent import Agent
from cdlite.config import Config, LLMConfig, MemoryConfig
from cdlite.llm import ChatResult
from cdlite.memory import Memory
from cdlite.persona import Persona
from cdlite.secrets import SecretStore
from cdlite.server.app import create_app
from cdlite.settings import AppSettings, load_settings, save_settings, validate_settings

TOKEN = "test-token-123"
AUTH = {"X-CDLite-Token": TOKEN}
WS_HEADERS = {"Host": "127.0.0.1:8765"}
ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "cdlite" / "web"


def sse(chunks):
    lines = []
    for chunk in chunks:
        lines.append("data: " + json.dumps({"choices": [{"delta": {"content": chunk}}]}) + "\n\n")
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


def make_handler(captured):
    def handler(request: httpx.Request) -> httpx.Response:
        captured.setdefault("requests", []).append(request)
        path = request.url.path
        if path.endswith("/chat/completions"):
            captured.setdefault("chat_bodies", []).append(json.loads(request.content or b"{}"))
            return httpx.Response(200, content=sse(("Hello",)), headers={"Content-Type": "text/event-stream"})
        if path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "stub-model"}]})
        if path.endswith("/api/tags"):
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(404, json={})
    return handler


def make_client(tmp_path, app_section=""):
    persona = tmp_path / "persona.yaml"
    persona.write_text('name: "Ada"\nsystem_prompt: "You are Ada."\ngreeting: "Hello. I am Ada."\n', encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        'llm:\n  base_url: "http://127.0.0.1:8080/v1"\n  model: "m1"\n  temperature: 0.7\n'
        'persona_path: "persona.yaml"\n'
        'memory:\n  db_path: "data/db.sqlite3"\n  recall_k: 5\n' + app_section,
        encoding="utf-8")
    store = SecretStore(data_dir=tmp_path / "secrets-data", backend="memory")
    captured: dict = {}
    app = create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(make_handler(captured)))
    return TestClient(app, base_url="http://127.0.0.1:8765"), cfg, captured


# ---------- companion_name validation ----------

def test_companion_name_default_is_cd():
    assert AppSettings().companion_name == "CD"
    assert "companion_name" not in validate_settings({})


def test_companion_name_strips_whitespace():
    assert validate_settings({"companion_name": "  Nova  "}) == {"companion_name": "Nova"}


@pytest.mark.parametrize("value", ["", "   "])
def test_companion_name_empty_falls_back_to_cd(value):
    assert validate_settings({"companion_name": value}) == {"companion_name": "CD"}


def test_companion_name_exactly_32_chars_ok():
    name = "x" * 32
    assert validate_settings({"companion_name": name}) == {"companion_name": name}


def test_companion_name_over_32_chars_rejected():
    with pytest.raises(ValueError, match="32"):
        validate_settings({"companion_name": "x" * 33})


@pytest.mark.parametrize("value", ["No\nva", "No\rva", "Nova\n", "\nNova"])
def test_companion_name_newline_rejected(value):
    with pytest.raises(ValueError, match="newline"):
        validate_settings({"companion_name": value})


@pytest.mark.parametrize("value", [123, None, True, "Nova\x00", "Nova\tStar"])
def test_companion_name_non_text_or_non_printable_rejected(value):
    with pytest.raises(ValueError):
        validate_settings({"companion_name": value})


def test_companion_name_saved_and_loaded_from_config(tmp_path):
    cfg = tmp_path / "config.yaml"
    saved = save_settings(cfg, {"companion_name": "  Nova  "})
    assert saved.companion_name == "Nova"
    assert load_settings(cfg).companion_name == "Nova"


def test_companion_name_saved_and_returned_by_settings_api(tmp_path):
    client, cfg, _ = make_client(tmp_path)
    resp = client.put("/api/settings", json={"companion_name": "Nova"}, headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["companion_name"] == "Nova"
    assert client.get("/api/settings").json()["companion_name"] == "Nova"
    resp = client.put("/api/settings", json={"companion_name": ""}, headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["companion_name"] == "CD"
    resp = client.put("/api/settings", json={"companion_name": "Bad\nName"}, headers=AUTH)
    assert resp.status_code == 400
    assert load_settings(cfg).companion_name == "CD"


# ---------- agent system message ----------

class FakeLLM:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def complete(self, messages, tools=None):
        self.calls.append({"messages": copy.deepcopy(messages), "tools": copy.deepcopy(tools)})
        return self.responses.pop(0)


def make_agent(tmp_path, responses, **kwargs):
    config = Config(llm=LLMConfig(base_url="http://127.0.0.1:8080/v1", model="fake"),
                    memory=MemoryConfig(db_path=":memory:", recall_k=5))
    memory = Memory(tmp_path / "data" / "agent.sqlite3")
    persona = Persona(name="Ada", system_prompt="You are Ada.", greeting="Hello. I am Ada.", style=["Be brief."])
    agent = Agent(config, persona, memory, FakeLLM(responses), root=tmp_path, **kwargs)
    return agent


def system_content(agent, llm):
    agent.turn("hello")
    return llm.calls[0]["messages"][0]["content"]


def test_system_message_starts_with_companion_name(tmp_path):
    agent = make_agent(tmp_path, [ChatResult(text="Hello.")], companion_name="Nova")
    content = system_content(agent, agent.llm)
    assert content.startswith("Your name is Nova.")
    assert "You are Nova." in content
    assert "Hello. I am" not in content
    assert "Ada" not in content


def test_system_message_default_name_is_cd(tmp_path):
    agent = make_agent(tmp_path, [ChatResult(text="Hello.")])
    assert system_content(agent, agent.llm).startswith("Your name is CD.")


def test_system_message_uses_name_set_after_construction(tmp_path):
    agent = make_agent(tmp_path, [ChatResult(text="Hello.")])
    agent.companion_name = "Nova"
    assert system_content(agent, agent.llm).startswith("Your name is Nova.")


def test_websocket_turn_uses_saved_companion_name(tmp_path):
    app_section = 'app:\n  llm_provider: "llamacpp"\n  llm_model: "stub-model"\n  companion_name: "Nova"\n'
    client, _cfg, captured = make_client(tmp_path, app_section)
    with client.websocket_connect(f"/ws?token={TOKEN}", headers=WS_HEADERS) as ws:
        ws.send_json({"type": "user_text", "text": "hello"})
        assert ws.receive_json()["type"] == "delta"
        assert ws.receive_json() == {"type": "done", "text": "Hello"}
    messages = captured["chat_bodies"][0]["messages"]
    assert messages[0]["content"].startswith("Your name is Nova.")


# ---------- web wiring (static checks) ----------

def test_index_html_name_step_order_brand_and_title():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert html.index('data-title="Name"') < html.index('data-title="Avatar"') < html.index('data-title="Providers"')
    assert 'id="brandName"' in html
    assert "<title>Cyberdaemon</title>" in html
    assert 'id="stageStatus"' in html and "Connecting..." in html


def test_app_js_onboarding_order_and_name_step():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert 'const STEP_TITLES = ["Name", "Avatar", "Providers"]' in js
    assert "What should she be called?" in js
    assert "You can change it later in Settings." in js
    assert "nameInput.maxLength = 32" in js
    setup_segment = js[js.index("function moveSectionsToSetup()"):js.index("function setSetupStep")]
    assert setup_segment.index('setupStep1")') < setup_segment.index("nameEl")
    assert setup_segment.index("nameEl") < setup_segment.index('setupStep2")')
    assert setup_segment.index("lookEl") < setup_segment.index('setupStep3")')
    assert setup_segment.index("brainEl") < setup_segment.index("voiceEl")
    settings_segment = js[js.index("function moveSectionsToSettings()"):js.index("function setSetupStep")]
    assert settings_segment.index("nameEl") < settings_segment.index("lookEl")


def test_app_js_name_ui_and_setup_finish():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "brandName" in js
    assert "${clean} - Cyberdaemon" in js
    assert "is ready" in js
    assert "companion_name: collectCompanionName()" in js
    assert "...collectBrain(), ...collectVoice(), onboarded: true" in js


def test_app_js_hands_free_microphone_blocked_message():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "NotAllowedError" in js
    assert "SecurityError" in js
    assert "Microphone blocked. Allow it in the browser's site settings, then tap MIC." in js
    assert "Tap the mic to start listening." in js


def test_avatar_js_orbit_damping_and_framing():
    js = (WEB_DIR / "avatar.js").read_text(encoding="utf-8")
    for token in (
        "orbitYawTarget", "ORBIT_YAW_LIMIT", "degToRad(70)", "degToRad(20)",
        "dblclick", "pointerdown", '"wheel"', "pinchDistance",
        "ORBIT_DAMP_PER_FRAME = 0.12", "Math.pow(1 - ORBIT_DAMP_PER_FRAME, dt * 60)",
        "Math.min(1.8, Math.max(0.6", "resetOrbitView",
        'boneNode("head")', 'boneNode("hips")', "headTopY", "/ 0.88",
        "orbitCenter", "updateCamera",
    ):
        assert token in js, token


def test_avatar_js_rim_light_tone_mapping_and_idle():
    js = (WEB_DIR / "avatar.js").read_text(encoding="utf-8")
    for token in (
        "rimLight", "0xff3b26", "ACESFilmicToneMapping", "SRGBColorSpace",
        "antialias: true", "Math.min(window.devicePixelRatio || 1, 2)",
        "document.hidden", "idleTilt", "saccadeOffset", "weightShift", "nodStart",
        'expr("happy"', "0.25",
    ):
        assert token in js, token


def test_avatar_js_normalized_lip_sync():
    js = (WEB_DIR / "avatar.js").read_text(encoding="utf-8")
    for token in (
        "lipPeak", "LIP_PEAK_DECAY_PER_FRAME = 0.995", "this.level / this.lipPeak",
        '["oh", "ih", "ee", "ou"]', "80 + Math.random() * 80", "mouthLambda",
    ):
        assert token in js, token


def test_css_tall_stage_and_light_scanlines_for_vrm():
    css = (WEB_DIR / "app.css").read_text(encoding="utf-8")
    assert ".stage.vrm-active" in css
    assert "aspect-ratio: 3 / 4" in css
    assert "calc(100vh - 64px - 150px)" in css
    assert "56vh" in css
    assert ".stage.vrm-active .stage-scanlines" in css
    assert "opacity: .32" in css
    assert ".stage.vrm-active .stage-vignette" in css
    assert "width: min(320px, 100%)" in css


def test_stage_js_skips_work_when_hidden():
    js = (WEB_DIR / "stage.js").read_text(encoding="utf-8")
    assert "document.hidden" in js
