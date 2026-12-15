"""Presence fixes: gaze follows the cursor in every direction, the mouth
moves with the voice you hear, MIC starts listening, the stage fills its
column, and screen share is a corner chip.
"""
from __future__ import annotations
import json, re, shutil, subprocess, textwrap
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "cdlite" / "web"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not available")


def read_web(name):
    return (WEB / name).read_text(encoding="utf-8")


def seg(text, start, end):
    i = text.index(start)
    return text[i:text.index(end, i)]


def run_node(tmp_path, source):
    script = tmp_path / "probe.mjs"
    script.write_text(source, encoding="utf-8")
    proc = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


# ---------- gaze ----------

@needs_node
def test_gaze_follows_cursor_up_down_left_right(tmp_path):
    """Runs the real updateLookTarget against a real three.js camera.

    The old code measured the cursor against the window and put the target
    on her own face plane, so it landed beside or behind her eyes and the
    gaze clamped (mostly downwards).
    """
    avatar = read_web("avatar.js")
    method = seg(avatar, "  updateLookTarget(dt) {", "\n  step() {")
    three = (WEB / "vendor" / "three.module.min.js").as_uri()
    source = textwrap.dedent(f"""
        import * as THREE from "{three}";
        const damp = (c, t, l, dt) => THREE.MathUtils.damp(c, t, l, dt);
        class Probe {{
          {method}
        }}
        const head = new THREE.Object3D(); head.position.set(0, 1.4, 0); head.updateMatrixWorld(true);
        function make(cx, cy) {{
          const p = new Probe();
          p.camera = new THREE.PerspectiveCamera(30, 0.85, 0.05, 50);
          p.camera.position.set(0, 1.3, 1.6); p.camera.lookAt(0, 1.3, 0); p.camera.updateMatrixWorld(true);
          p.renderer = {{ domElement: {{ getBoundingClientRect: () => ({{ left: 100, top: 50, width: 600, height: 700 }}) }} }};
          p.vrm = {{}}; p.draggingOrbit = false; p.viewSpan = 0.6; p.viewTarget = new THREE.Vector3(0, 1.3, 0);
          p.boneNode = (n) => n === "head" ? head : null;
          p.lookTarget = new THREE.Object3D(); p.lookTarget.position.copy(p.camera.position);
          p.pointer = {{ clientX: cx, clientY: cy, x: 0, y: 0, active: true }};
          p.stateLookX = 0; p.stateLookY = 0; p.saccadeOffset = new THREE.Vector3();
          p.state = "idle"; p.reduced = false;
          for (const k of ["_desired", "_headPos", "_ray", "_camFwd", "_camRight", "_camUp", "_hit", "_off", "_tmp"]) p[k] = new THREE.Vector3();
          for (let i = 0; i < 400; i += 1) p.updateLookTarget(1 / 60);
          const t = p.lookTarget.position;
          return {{ x: t.x, y: t.y, z: t.z, yaw: p.gazeYaw, pitch: p.gazePitch }};
        }}
        // Canvas is 600x700 at (100, 50); her head projects near its centre.
        console.log(JSON.stringify({{
          up: make(400, 60), down: make(400, 740), left: make(110, 300), right: make(690, 300),
        }}));
    """)
    out = run_node(tmp_path, source)
    up, down, left, right = out["up"], out["down"], out["left"], out["right"]
    assert up["y"] > 1.4 + 0.05, up          # cursor above her: she looks UP
    assert down["y"] < 1.4 - 0.05, down
    assert left["x"] < -0.05 and right["x"] > 0.05, (left, right)
    for t in (up, down, left, right):          # out of the screen, toward the viewer
        assert t["z"] > 1.0, t
    assert up["pitch"] > 0 > down["pitch"] and right["yaw"] > 0 > left["yaw"]


def test_gaze_uses_canvas_rect_and_head_follows_same_angles():
    avatar = read_web("avatar.js")
    method = seg(avatar, "  updateLookTarget(dt) {", "\n  step() {")
    assert "getBoundingClientRect()" in method
    assert "window.innerWidth" not in method
    assert "addScaledVector(fwd, -depth)" in method
    assert "this.gazeYaw * 0.4" in avatar and "-this.gazePitch * 0.4" in avatar


# ---------- lip sync ----------

def test_mouth_waits_for_the_voice_and_hears_what_you_hear():
    js = read_web("app.js")
    delta = seg(js, 'if (msg.type === "delta") {', 'feedSpeech(msg.text || "");')
    assert "if (!voiceWillPlay()) {" in delta
    assert delta.index("if (!voiceWillPlay()) {") < delta.index("stageApi.setSpeaking(true)")
    send = seg(js, 'sendBtn.classList.add("stopping");', 'socket.send(JSON.stringify(frame ?')
    assert "setSpeaking(true)" not in send
    audio = seg(js, "function ensureAudioContext() {", "function rmsFromAnalyser(")
    assert "createDelay(" in audio and "smoothingTimeConstant = 0.2" in audio
    assert "fftSize = 1024" in audio
    assert "outputLatency" in audio and "baseLatency" in audio
    play = seg(js, "function playAudioBuffer(buffer) {", "async function pumpSpeech()")
    assert "source.connect(speechState.output)" in play and "source.connect(speechState.analysisDelay)" in play
    avatar = read_web("avatar.js")
    assert "if (value && this.speaking) return;" in avatar


# ---------- MIC is the listening switch ----------

def test_mic_turns_hands_free_on_and_off_and_end_does_not_save_off():
    js = read_web("app.js")
    toggle = seg(js, "async function toggleMicMute()", "function stopShare()")
    tail = toggle[toggle.index("micMuted = false;"):]
    assert "await setHandsFree(false);" in tail and "await setHandsFree(true);" in tail
    end = seg(js, "function endCall() {", "let chatCollapsed")
    assert "setHandsFree(false)" not in end and "handsFreeOn = false;" in end
    sync = seg(js, "function syncMicMuteBtn()", "async function toggleMicMute()")
    assert "const listening = handsFreeOn" in sync
    idle = seg(js, "function idleStageText()", "\n}\n")
    assert "type, or tap MIC to talk" in idle
    assert 'void saveSettings({ duplex: "half" });' not in js


# ---------- stage and share ----------

def test_stage_fills_column_and_frames_above_the_dock():
    css = read_web("app.css")
    desktop = seg(css, "@media (min-width: 761px){", "\n}\n")
    assert ".stage-hud{position:absolute" in desktop
    assert "--frame-bottom-inset:" in desktop
    assert "aspect-ratio:auto" in desktop
    avatar = read_web("avatar.js")
    assert '"--frame-bottom-inset"' in avatar
    html = read_web("index.html")
    hud = seg(html, '<div class="stage-hud">', "<noscript>")
    assert 'id="stageStatus"' in hud and 'id="endCallBtn"' in hud


def test_share_is_a_corner_chip():
    html = read_web("index.html")
    chip = seg(html, '<div id="shareChip"', "</div>")
    assert 'id="sharePreview"' in chip and "hidden" in chip.split(">")[0]
    css = read_web("app.css")
    assert re.search(r"\.share-preview \{[^}]*width: 84px", css)
    assert ".share-chip:hover .share-preview" in css
    js = read_web("app.js")
    assert '$("shareChip")' in seg(js, "async function toggleShare()", "function endCall()")


# ---------- memory you can see ----------

def _memory_client(tmp_path):
    import httpx
    from fastapi.testclient import TestClient
    from cdlite.secrets import SecretStore
    from cdlite.server.app import create_app
    (tmp_path / "persona.yaml").write_text('name: "CD"\nsystem_prompt: "You are CD."\n', encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    persona_abs = str(tmp_path / "persona.yaml").replace("\\", "/")  # absolute: never the repo root
    cfg.write_text(
        'llm:\n  base_url: "http://127.0.0.1:8080/v1"\n  model: "m1"\n'
        f'persona_path: "{persona_abs}"\nmemory:\n  db_path: "data/db.sqlite3"\n  recall_k: 5\n'
        'app:\n  llm_provider: openrouter\n  llm_model: m1\n  onboarded: true\n', encoding="utf-8")
    store = SecretStore(data_dir=tmp_path / "secrets", backend="memory")
    calls = []
    def handler(request):
        calls.append(request)
        body = 'data: {"choices":[{"delta":{"content":"Got it."}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})
    app = create_app(cfg, secret_store=store, token="t", transport=httpx.MockTransport(handler))
    return TestClient(app, base_url="http://127.0.0.1:8765"), store, calls


def test_explicit_memory_matcher():
    from cdlite.server.app import explicit_memory as e
    assert e("remember that I take my coffee black") == "I take my coffee black"
    assert e("Recuerda que mi gato se llama Kafka.") == "mi gato se llama Kafka"
    assert e("please remember: tea, no sugar") == "tea, no sugar"
    assert e("hey, remember I like jazz") == "I like jazz"
    for text in ("remember this", "I remember that day", "remember", "remember to call mom", "what do you remember?"):
        assert e(text) is None, text


def test_memory_api_add_list_forget(tmp_path):
    client, _store, _calls = _memory_client(tmp_path)
    h = {"X-CDLite-Token": "t"}
    assert client.get("/api/memory").status_code in (401, 403)
    added = client.post("/api/memory", json={"text": "I take my coffee black"}, headers=h).json()["fact"]
    assert added["source"] == "you taught her" and added["id"]
    pinned = client.post("/api/memory", json={"text": "Kafka is my cat", "from": "chat"}, headers=h).json()["fact"]
    assert pinned["source"] == "you pinned it in chat"
    facts = client.get("/api/memory", headers=h).json()["facts"]
    assert [f["text"] for f in facts] == ["Kafka is my cat", "I take my coffee black"]
    assert all(f["ts"] for f in facts)
    assert client.post("/api/memory", json={"text": "  "}, headers=h).status_code == 400
    assert client.delete(f"/api/memory/{added['id']}", headers=h).json() == {"ok": True}
    assert client.delete(f"/api/memory/{added['id']}", headers=h).status_code == 404
    assert [f["text"] for f in client.get("/api/memory", headers=h).json()["facts"]] == ["Kafka is my cat"]


def test_remember_that_is_saved_before_recall_and_reply_lists_sources(tmp_path):
    client, store, calls = _memory_client(tmp_path)
    store.set("openrouter", "sk-or-test-not-real")
    with client.websocket_connect("/ws?token=t", headers={"Host": "127.0.0.1:8765"}) as ws:
        ws.send_json({"type": "user_text", "text": "remember that Kafka is my cat"})
        first = ws.receive_json()
        assert first["type"] == "remembered" and first["fact"]["text"] == "Kafka is my cat"
        seen = [ws.receive_json() for _ in range(2)]
        done = seen[-1]
        assert done["type"] == "done"
        # Saved before recall: this very reply already drew on it.
        assert done["recalled"][0]["text"] == "Kafka is my cat"
        assert done["recalled"][0]["source"] == "you said"
    prompt = calls[-1].content.decode("utf-8")
    assert "Kafka is my cat" in prompt


# ---------- personas ----------

def test_personas_api_lists_presets_cd_first_and_saves_preset(tmp_path):
    import shutil as _sh
    client, _store, _calls = _memory_client(tmp_path)
    presets_dir = tmp_path / "presets"
    _sh.copytree(ROOT / "personas" / "presets", presets_dir)
    h = {"X-CDLite-Token": "t"}
    presets = client.get("/api/personas").json()["presets"]
    ids = [p["id"] for p in presets]
    assert ids[0] == "cd" and {"study", "coach", "gm"} <= set(ids)
    assert all(p["title"] and p["tagline"] and "{name}" in p["system_prompt"] for p in presets)
    cd = presets[0]
    resp = client.put("/api/persona", json={"name": "CD", "system_prompt": cd["system_prompt"], "greeting": cd["greeting"],
                                            "style": cd["style"], "preset": "cd", "title": cd["title"]}, headers=h)
    assert resp.status_code == 200
    got = client.get("/api/persona").json()
    assert got["preset"] == "cd" and got["title"] == cd["title"]


def test_agent_swaps_name_placeholder_and_reloads_persona_each_turn(tmp_path):
    from cdlite.agent import Agent
    from cdlite.persona import Persona
    from cdlite.memory import Memory
    from cdlite.config import Config
    agent = Agent(Config(), Persona("CD", "You are {name}, warm."), Memory(":memory:"), None, companion_name="Alya")
    system = agent._build_messages([])[0]["content"]
    assert "You are Alya, warm." in system and "{name}" not in system
    app_py = (ROOT / "cdlite" / "server" / "app.py").read_text(encoding="utf-8")
    turn = seg(app_py, "async def stream_turn(", "messages = agent._build_messages(recalled)")
    assert "agent.persona = load_persona(chat_persona_path(cfg))" in turn


# ---------- vision: a shared screen reaches the brain ----------

def test_shared_screen_frame_reaches_the_model_and_the_guard(tmp_path):
    import json as _json
    client, store, calls = _memory_client(tmp_path)
    store.set("openrouter", "sk-or-test-not-real")
    frame = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQ=="
    with client.websocket_connect("/ws?token=t", headers={"Host": "127.0.0.1:8765"}) as ws:
        ws.send_json({"type": "user_text", "text": "what's on my screen?", "image": frame})
        while ws.receive_json()["type"] != "done":
            pass
        ws.send_json({"type": "user_text", "text": "and now?", "image": "javascript:alert(1)"})
        while ws.receive_json()["type"] != "done":
            pass
    first = _json.loads(calls[0].content.decode("utf-8"))["messages"][-1]
    assert first["role"] == "user" and first["content"][0]["text"] == "what's on my screen?"
    assert first["content"][1] == {"type": "image_url", "image_url": {"url": frame}}
    # Only data-URL images are forwarded, and only on the turn that sent one.
    second = _json.loads(calls[1].content.decode("utf-8"))["messages"]
    assert all(isinstance(m["content"], str) for m in second)
    app_py = (ROOT / "cdlite" / "server" / "app.py").read_text(encoding="utf-8")
    assert '"analyzed" if image else "none"' in app_py
    js = (ROOT / "cdlite" / "web" / "app.js").read_text(encoding="utf-8")
    send = seg(js, "function sendText(text)", "function sendCurrent()")
    assert "captureShareFrame()" in send and "image: frame" in send
    # VISION reads ON while sharing, like MIC and VOICE.
    sync = seg(js, "function syncShareBtn(on) {", "async function toggleShare() {")
    assert 'state.textContent = on ? "ON" : "OFF"' in sync
    assert "syncShareBtn(true)" in js and "syncShareBtn(false)" in js


# ---------- call bar and persona note ----------

def test_listening_meter_never_reflows_the_call_bar():
    css = read_web("app.css")
    # As a fifth item in the 4-column grid, the meter pushed END to a 2nd row.
    rule = seg(css, ".pocket-card .mic-meter {", "}")
    assert "position: absolute" in rule
    assert ".pocket-card { position: relative; }" in css


def test_persona_name_note_follows_her_name_live():
    js = read_web("app.js")
    note = seg(js, "function paintPersonaNameNote()", "function buildPersonaSection()")
    assert "personaNameNow()" in note and "{name} becomes" in note
    now = seg(js, "function personaNameNow()", "function paintPersonaNameNote()")
    assert "nameInput.value" in now and "companionNameValue()" in now
    assert "paintPersonaNameNote();" in seg(js, "function syncCompanionNameUI()", "syncBrainChip();")
    assert 'if (name === "persona") paintPersonaNameNote();' in seg(js, "function selectTab(name, focus = false)", "for (const btn of")


# ---------- local brains (tested against a real llama.cpp-style server) ----------

def test_local_brain_asks_for_no_hidden_reasoning_cloud_does_not(tmp_path):
    import json as _json
    client, store, calls = _memory_client(tmp_path)
    store.set("openrouter", "sk-or-test-not-real")
    with client.websocket_connect("/ws?token=t", headers={"Host": "127.0.0.1:8765"}) as ws:
        ws.send_json({"type": "user_text", "text": "hi"})
        while ws.receive_json()["type"] != "done":
            pass
    assert "chat_template_kwargs" not in _json.loads(calls[-1].content.decode("utf-8"))
    from cdlite.server import app as app_mod
    src = (ROOT / "cdlite" / "server" / "app.py").read_text(encoding="utf-8")
    body = seg(src, "def chat_body(", "def screen_frame(")
    assert "if provider.is_local:" in body and 'body["chat_template_kwargs"] = {"enable_thinking": False}' in body


def test_fact_saved_this_message_reads_just_now():
    from cdlite.agent import Agent
    from cdlite.persona import Persona
    from cdlite.memory import Memory
    from cdlite.config import Config
    mem = Memory(":memory:")
    old = mem.remember("I live near the sea", source="you taught her")
    new = mem.remember("my favourite tea is genmaicha", source="you said")
    agent = Agent(Config(), Persona("CD", "You are {name}."), mem, None)
    agent.just_saved_ids = {new}
    block = agent._evidence_block(list(mem.facts()))
    fresh_head = block.index("saved just now from the user's latest message")
    known_head = block.index("what you remember from before")
    assert fresh_head < block.index("- my favourite tea is genmaicha [you said, just now]") < known_head
    # Stored in UTC, shown as the user's day.
    assert "- I live near the sea [you taught her, today]" in block
    from cdlite.agent import _when
    assert _when("2001-02-03T12:00:00+00:00") == "2001-02-03" and _when("") == "unknown"


def test_brain_on_its_own_address_is_used_for_chat(tmp_path):
    from cdlite.settings import save_settings
    client, store, calls = _memory_client(tmp_path)
    save_settings(tmp_path / "config.yaml", {"llm_provider": "llamacpp", "llm_model": "m1", "local_urls": {"llamacpp": "http://127.0.0.1:9191/v1"}})
    with client.websocket_connect("/ws?token=t", headers={"Host": "127.0.0.1:8765"}) as ws:
        ws.send_json({"type": "user_text", "text": "hi"})
        while ws.receive_json()["type"] not in ("done", "error"):
            pass
    assert str(calls[-1].url) == "http://127.0.0.1:9191/v1/chat/completions"
