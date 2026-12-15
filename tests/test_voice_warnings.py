"""Fish test request, Whisper warm-up, hands-free/mic warnings,
Whisper download control, short holds, and CD face presence."""
from __future__ import annotations
import shutil, subprocess, textwrap, time
from pathlib import Path

import httpx, pytest
from fastapi.testclient import TestClient

import cdlite.server.app as app_module
from cdlite.secrets import SecretStore
from cdlite.server.app import create_app
from cdlite.voice import stt as stt_mod

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "cdlite" / "web"
TOKEN = "test-token-7c"
AUTH = {"X-CDLite-Token": TOKEN}
FAKE_KEY = "fake-fish-key-1234"
NOT_INSTALLED = 'Local Whisper needs the voice extra. Run install.bat --voice (or ./install.sh --voice), or pick Groq below for free cloud listening.'
STT_MISSING = "Download the Whisper model in Settings > Voice first."
MIC_BLOCKED_STAGE = "Mic blocked. Allow it in the browser's site settings, then tap MIC."


def read_web(name):
    return (WEB / name).read_text(encoding="utf-8")


def seg(text, start, end):
    return text[text.index(start):text.index(end)]


def write_config(tmp_path):
    persona = tmp_path / "persona.yaml"
    persona.write_text('name: "Ada"\nsystem_prompt: "You are Ada."\ngreeting: "Hi"\n', encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        'llm:\n  base_url: "http://127.0.0.1:8080/v1"\n  model: "m1"\n  temperature: 0.7\n'
        'persona_path: "persona.yaml"\n'
        'memory:\n  db_path: "data/db.sqlite3"\n  recall_k: 5\n'
        'app:\n  llm_provider: "openrouter"\n',
        encoding="utf-8")
    return cfg


def make_app(tmp_path, handler, monkeypatch=None, whisper="not_downloaded"):
    if monkeypatch is not None:
        monkeypatch.setattr(app_module, "whisper_status", lambda: whisper)
    cfg = write_config(tmp_path)
    store = SecretStore(data_dir=tmp_path / "secrets-data", backend="memory")
    app = create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(handler))
    return TestClient(app, base_url="http://127.0.0.1:8765"), store


# ---------- 1. Fish Audio key test builds the /api/tts request ----------

def fish_client(tmp_path, monkeypatch):
    captured = {"requests": []}

    def handler(request):
        captured["requests"].append(request)
        return httpx.Response(200, content=b"fake-audio")

    client, store = make_app(tmp_path, handler, monkeypatch)
    store.set("fish", FAKE_KEY)
    return client, captured


def test_fish_test_request_matches_tts_request(tmp_path, monkeypatch):
    client, captured = fish_client(tmp_path, monkeypatch)
    assert client.put("/api/settings", json={"tts_provider": "fish", "tts_model": "", "tts_voice": ""}, headers=AUTH).status_code == 200
    test_resp = client.post("/api/test/fish", headers=AUTH)
    assert test_resp.json()["ok"] is True
    tts_resp = client.post("/api/tts", json={"text": "hello fish"}, headers=AUTH)
    assert tts_resp.status_code == 200

    test_req, tts_req = captured["requests"]
    assert str(test_req.url) == str(tts_req.url) == "https://api.fish.audio/v1/tts"
    for name in ("authorization", "model", "content-type"):
        assert test_req.headers[name] == tts_req.headers[name], name
    assert test_req.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert test_req.headers["model"] == "s3-pro-free"
    import json as _json
    test_payload, tts_payload = _json.loads(test_req.content), _json.loads(tts_req.content)
    assert "model" not in test_payload and "model" not in tts_payload
    assert test_payload == {**tts_payload, "text": "Hi"}
    assert test_payload["latency"] == "balanced"
    assert FAKE_KEY not in test_resp.text


def test_fish_test_uses_selected_model_like_tts(tmp_path, monkeypatch):
    client, captured = fish_client(tmp_path, monkeypatch)
    client.put("/api/settings", json={"tts_provider": "fish", "tts_model": "s2.1-pro-free", "tts_voice": ""}, headers=AUTH)
    assert client.post("/api/test/fish", headers=AUTH).json()["ok"] is True
    assert client.post("/api/tts", json={"text": "hi"}, headers=AUTH).status_code == 200
    test_req, tts_req = captured["requests"]
    assert test_req.headers["model"] == tts_req.headers["model"] == "s2.1-pro-free"


def test_fish_test_defaults_model_when_fish_not_selected(tmp_path, monkeypatch):
    client, captured = fish_client(tmp_path, monkeypatch)
    client.put("/api/settings", json={"tts_provider": "openai_tts", "tts_model": "gpt-4o-mini-tts", "tts_voice": "alloy"}, headers=AUTH)
    assert client.post("/api/test/fish", headers=AUTH).json()["ok"] is True
    (test_req,) = captured["requests"]
    assert test_req.headers["model"] == "s3-pro-free"


# ---------- 2. Local Whisper warm-up ----------

def wait_warming_clear():
    deadline = time.monotonic() + 5
    while stt_mod._whisper_warming and time.monotonic() < deadline:
        time.sleep(0.01)


def test_warm_up_loads_model_on_background_thread(monkeypatch):
    import threading
    started = threading.Event()
    release = threading.Event()
    seen = {}
    monkeypatch.setattr(stt_mod, "_whisper_warming", False)
    monkeypatch.setattr(stt_mod, "_whisper_cache", {})
    monkeypatch.setattr(stt_mod, "resolve_whisper_path", lambda: "/fake/whisper-model")

    def fake_get(path):
        seen["path"] = path
        seen["thread"] = threading.current_thread()
        started.set()
        release.wait(5)
        return object()

    monkeypatch.setattr(stt_mod, "_get_whisper_model", fake_get)
    main_thread = threading.current_thread()
    assert stt_mod.warm_up_local_whisper() is True
    assert started.wait(5)
    assert not release.is_set()  # the caller was not blocked on the load
    assert seen["path"] == "/fake/whisper-model"
    assert seen["thread"] is not main_thread
    assert seen["thread"].daemon is True
    assert seen["thread"].name == "cdlite-whisper-warmup"
    # A second call while warming does not start another loader.
    assert stt_mod.warm_up_local_whisper() is False
    release.set()
    wait_warming_clear()
    assert stt_mod._whisper_warming is False


def test_warm_up_missing_model_starts_nothing(monkeypatch):
    calls = []
    monkeypatch.setattr(stt_mod, "_whisper_warming", False)

    def missing():
        raise stt_mod.ModelMissingError("whisper model is not downloaded")

    monkeypatch.setattr(stt_mod, "resolve_whisper_path", missing)
    monkeypatch.setattr(stt_mod, "_get_whisper_model", lambda path: calls.append(path))
    assert stt_mod.warm_up_local_whisper() is False
    assert calls == []
    assert stt_mod._whisper_warming is False


def test_warm_up_load_error_is_logged_and_swallowed(monkeypatch, caplog):
    import logging, threading
    attempted = threading.Event()
    monkeypatch.setattr(stt_mod, "_whisper_warming", False)
    monkeypatch.setattr(stt_mod, "_whisper_cache", {})
    monkeypatch.setattr(stt_mod, "resolve_whisper_path", lambda: "/fake/whisper-model")

    def broken(path):
        attempted.set()
        raise RuntimeError("no cuda libraries here")

    monkeypatch.setattr(stt_mod, "_get_whisper_model", broken)
    with caplog.at_level(logging.WARNING, logger="cdlite.voice.stt"):
        assert stt_mod.warm_up_local_whisper() is True
        assert attempted.wait(5)
        wait_warming_clear()
    assert "Whisper warm-up failed" in caplog.text
    assert "no cuda libraries here" in caplog.text
    assert stt_mod._whisper_warming is False


def test_server_warms_on_startup_and_when_stt_switches_to_whisper(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(stt_mod, "warm_up_local_whisper", lambda: calls.append(1) or True)

    def handler(request):
        return httpx.Response(404, json={})

    client, _store = make_app(tmp_path, handler, monkeypatch, whisper="ready")
    # Startup only warms when the saved STT provider is local Whisper.
    assert client.put("/api/settings", json={"stt_provider": "openai_stt"}, headers=AUTH).status_code == 200
    assert calls == []
    with client:
        assert calls == []  # startup skipped: STT is OpenAI, not whisper_local
        assert client.put("/api/settings", json={"stt_provider": "whisper_local"}, headers=AUTH).status_code == 200
        assert calls == [1]
        assert client.put("/api/settings", json={"stt_provider": "openai_stt"}, headers=AUTH).status_code == 200
        assert calls == [1]  # switching away does not warm
        monkeypatch.setattr(app_module, "whisper_status", lambda: "not_downloaded")
        assert client.put("/api/settings", json={"stt_provider": "whisper_local"}, headers=AUTH).status_code == 200
        assert calls == [1]  # not ready: nothing warmed, nothing downloaded


def test_server_startup_warms_when_whisper_is_selected(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(stt_mod, "warm_up_local_whisper", lambda: calls.append(1) or True)

    def handler(request):
        return httpx.Response(404, json={})

    client, _store = make_app(tmp_path, handler, monkeypatch, whisper="ready")
    with client:
        assert calls == [1]


# ---------- 3. Hands-free when Whisper is missing ----------

def test_hands_free_409_warns_once_and_stops_sending_segments():
    js = read_web("app.js")

    process = seg(js, "async function processHandsFreeUtterance(blob, speechSeconds)", "function enqueueHandsFreeUtterance")
    assert process.index("if (sttUnavailable)") < process.index('fetch("/api/stt"')
    assert process.index("status === 409") < process.index("if (!ok && !text)")
    assert "noteSttUnavailable((data && data.message) || undefined)" in process
    # The 409 path returns through the helper instead of the per-segment chat line.
    assert process[process.index("status === 409"):process.index("if (!ok && !text)")].count("appendSystem") == 0

    helper = seg(js, "function noteSttUnavailable(message)", "function recheckSttUnavailable()")
    assert 'statusEl.textContent = sttUnavailableMessage' in helper
    assert helper.index("if (!sttMissingWarnedInChat)") < helper.index("appendSystem(sttUnavailableMessage")
    assert "sttMissingWarnedInChat = true" in helper

    enqueue = seg(js, "function enqueueHandsFreeUtterance(blob, speechSeconds)", "function getHandsFreeListener()")
    assert enqueue.index("if (sttUnavailable) return;") < enqueue.index("handsFreeQueue = handsFreeQueue")

    refresh = seg(js, "function refreshDuplexState()", "function syncHandsFreeBtn()")
    assert "else if (sttUnavailable)" in refresh
    assert 'sttUnavailableMessage || "Download the Whisper model in Settings > Voice first."' in refresh


def test_stt_unavailable_rechecked_when_settings_change():
    js = read_web("app.js")
    save = seg(js, "async function saveSettings(payload, sentSnapshot)", "/* ---------- key controls")
    assert '"stt_provider" in payload' in save
    assert "recheckSttUnavailable()" in save
    apply_seg = seg(js, "function applySettings()", "/* ---------- setup dialog")
    assert "recheckSttUnavailable()" in apply_seg
    recheck = seg(js, "function recheckSttUnavailable()", "function setMicBlocked(blocked)")
    assert "sttUnavailable = false" in recheck
    assert 'sttUnavailableMessage = ""' in recheck
    # The chat warning stays once-per-session even after a recheck.
    assert "sttMissingWarnedInChat" not in recheck


# ---------- 4. Whisper download control in Settings > Voice ----------

def test_whisper_download_control_shown_in_voice_section():
    js = read_web("app.js")
    build = seg(js, "function buildVoiceSection()", "function selectTTS(id, fromSettings)")
    # Settings v2: the download box lives inside the Whisper card, in the
    # "Your voice" (ASR) slot, before the Groq and OpenAI cards.
    assert "whisper.card.append(whisperBox)" in build
    assert build.index('sttCard("whisper_local"') < build.index('sttCard("groq_stt"') < build.index('sttCard("openai_stt"')
    refs_line = [line for line in build.splitlines() if "voiceRefs = {" in line][0]
    for token in ("whisperBox", "whisperDownloadMsg", "whisperDownloadBtn", "downloadBar", "downloadFill"):
        assert token in refs_line, token
    # The button drives the same download flow setup uses.
    download = seg(js, "async function startWhisperDownload()", "function buildVoiceSection()")
    assert 'api("/api/models/whisper/download", { method: "POST" })' in download

    select = seg(js, "function selectSTT(id)", "function collectVoice()")
    assert 'voiceRefs.whisperBox.hidden = id !== "whisper_local"' in select
    assert 'if (id === "whisper_local") void refreshWhisperDownload();' in select


def test_whisper_download_hidden_for_ready_and_not_installed():
    js = read_web("app.js")
    refresh = seg(js, "async function refreshWhisperDownload()", "async function startWhisperDownload()")
    not_installed = refresh[refresh.index('detect.whisper_status === "not_installed"'):refresh.index("try {", refresh.index('detect.whisper_status === "not_installed"'))]
    assert NOT_INSTALLED in not_installed
    assert "refs.whisperDownloadBtn.hidden = true" in not_installed
    assert "refs.downloadBar.hidden = true" in not_installed
    assert refresh.index('detect.whisper_status === "not_installed"') < refresh.index('api("/api/models/whisper")')
    # Ready hides the button; idle (not downloaded) shows it again.
    assert refresh.count("refs.whisperDownloadBtn.hidden = true") >= 2
    assert "refs.whisperDownloadBtn.hidden = false" in refresh
    # Switching STT away stops the download poll instead of leaking it.
    assert 'if (selectedSTT !== "whisper_local") { stopWhisperPoll(); return; }' in refresh
    # Finishing a download rechecks the hands-free 409 gate in both ready branches.
    assert refresh.count("recheckSttUnavailable()") >= 2


# ---------- 5. Blocked microphone shows on MIC ----------

def test_mic_button_blocked_state_and_stage_text():
    js = read_web("app.js")
    css = read_web("app.css")
    sync = seg(js, "function syncMicMuteBtn()", "async function toggleMicMute()")
    assert '"BLOCKED"' in sync
    assert "String(!micMuted && !blocked && !deaf && listening)" in sync
    assert 'btn.classList.toggle("is-blocked", blocked)' in sync
    assert 'class="pocket-label">MIC<' in read_web("index.html")

    refresh = seg(js, "function refreshDuplexState()", "function syncHandsFreeBtn()")
    assert f'"{MIC_BLOCKED_STAGE}"' in refresh

    start = seg(js, "async function startHandsFreeListener()", "function startHandsFreeAfterGesture()")
    assert '"NotAllowedError"' in start and '"SecurityError"' in start
    assert start.index("setMicBlocked(true)") > start.index('"SecurityError"')
    assert "setMicBlocked(false)" in start
    assert "Microphone blocked. Allow it in the browser's site settings, then tap MIC." in start

    ptt = seg(js, "async function startMic()", "function stopMic()")
    assert "setMicBlocked(true)" in ptt and "setMicBlocked(false)" in ptt
    assert '"Could not access the microphone."' in ptt

    assert ".pocket-btn.is-blocked .pocket-circle" in css
    assert ".pocket-btn.is-blocked .pocket-state" in css


def test_tapping_mic_while_blocked_retries_once():
    js = read_web("app.js")
    toggle = seg(js, "async function toggleMicMute()", "function stopShare()")
    # A push-to-talk block retries with one probe and does not force hands-free on.
    probe_branch = toggle[:toggle.index("if (!micMuted && micBlocked) {")]
    assert "navigator.mediaDevices.getUserMedia({ audio: true })" in probe_branch
    assert "handsFreeOn = true" not in probe_branch
    # A hands-free block retries exactly once through the listener.
    handsfree_branch = toggle[toggle.index("if (!micMuted && micBlocked) {"):toggle.index("if (!micMuted && handsFreeOn && handsFreeBlocked")]
    assert "handsFreeOn = true" in handsfree_branch
    assert handsfree_branch.count("startHandsFreeListener()") == 1
    assert "await startHandsFreeListener();" in handsfree_branch


# ---------- 6. Hold-to-talk drops no short holds ----------

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not available")


def run_node_script(tmp_path, source):
    script = tmp_path / "harness.mjs"
    script.write_text(textwrap.dedent(source), encoding="utf-8")
    proc = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "HARNESS_OK" in proc.stdout


@needs_node
def test_duplex_listener_pause_keeps_stream_and_blocks_detection(tmp_path):
    duplex_url = (WEB / "duplex.js").as_uri()
    run_node_script(tmp_path, f"""
        let fakeNow = 0;
        let lastCtx = null;
        let trackStopped = false;
        const fakeStream = {{ getTracks: () => [{{ stop() {{ trackStopped = true; }} }}] }};
        class FakeCtx {{
          constructor() {{ this.state = "running"; this.sampleRate = 48000; lastCtx = this; }}
          createMediaStreamSource() {{ return {{ connect() {{}} }}; }}
          createScriptProcessor() {{ this.proc = {{ connect() {{}}, disconnect() {{}} }}; return this.proc; }}
          resume() {{ return Promise.resolve(); }}
          close() {{ return Promise.resolve(); }}
        }}
        globalThis.window = {{ AudioContext: FakeCtx }};
        Object.defineProperty(globalThis, "navigator", {{ value: {{ mediaDevices: {{ getUserMedia: async () => fakeStream }} }}, configurable: true }});
        globalThis.document = {{ addEventListener() {{}}, removeEventListener() {{}} }};
        Object.defineProperty(globalThis, "performance", {{ value: {{ now: () => fakeNow }}, configurable: true }});
        const mod = await import("{duplex_url}");
        let starts = 0;
        const listener = mod.createListener({{
          onSpeechStart: () => {{ starts += 1; }},
          onSpeechEnd: () => {{}},
          onUtterance: () => {{}},
          onLevel: () => {{}},
          isOutputActive: () => false,
        }});
        const feed = () => {{
          fakeNow += 200;
          lastCtx.proc.onaudioprocess({{ inputBuffer: {{ getChannelData: () => new Float32Array(2048).fill(0.5) }} }});
        }};
        await listener.start();
        if (!listener.running || listener.stream !== fakeStream) throw new Error("listener did not keep its stream");
        feed(); feed();
        if (starts !== 1) throw new Error("speech start not detected resuming: " + starts);
        listener.pause();
        if (!listener.paused || listener.stream !== fakeStream || trackStopped) throw new Error("pause dropped the stream");
        feed(); feed(); feed();
        if (starts !== 1) throw new Error("paused listener still detected speech");
        listener.resume();
        feed(); feed();
        if (starts !== 2) throw new Error("resumed listener did not detect speech: " + starts);
        listener.stop();
        if (listener.running || !trackStopped) throw new Error("stop did not tear down");
        console.log("HARNESS_OK");
    """)


def test_hold_to_talk_starts_recording_without_waiting_for_new_stream():
    js = read_web("app.js")
    start = seg(js, "async function startMic()", "function stopMic()")
    assert "handsFreeListener.stream" in start
    assert "liveStream(listenerStream)" in start
    assert "liveStream(micState.cachedStream)" in start
    # Released while getUserMedia is in flight: recorder still starts, then stops.
    assert "if (!micState.holding) {" not in start
    assert "if (micState.pendingStop || !micState.holding) stopMic();" in start
    assert "if (micMuted) {" in start  # muting mid-flight still wins
    # Chunks stream in every 250 ms; the clock starts with the recording.
    assert "recorder.start(250)" in start
    recorder_at = start.index("new MediaRecorder")
    clock_at = start.index("micState.startedAt = Date.now();", recorder_at)
    assert recorder_at < clock_at < start.index("recorder.start(250)")
    assert "micState.starting" in start

    # If even the fallback MediaRecorder constructor throws, the starting
    # flag is reset instead of wedging every later hold.
    fallback_at = start.index("recorder = new MediaRecorder(stream);")
    assert "micState.starting = false" in start[fallback_at:]

    stop = seg(js, "function stopMic()", "const speakerBtnEl")
    assert "if (!recorder)" in stop and "micState.pendingStop = true" in stop
    assert "micState.releasedAt = Date.now()" in stop

    stopped = seg(js, "async function handleMicStopped()", "async function startMic()")
    assert "micState.releasedAt - micState.holdStartedAt" in stopped
    assert "effectiveMs < 250" in stopped  # very short taps still ignored
    assert "stream.getTracks" not in stopped  # the kept-open stream is not stopped per hold

    pause = seg(js, "function pauseHandsFreeForPTT()", "function resumeHandsFreeAfterPTT()")
    assert "handsFreeListener.pause()" in pause and "handsFreeListener.stop()" not in pause
    resume = seg(js, "function resumeHandsFreeAfterPTT()", "async function setHandsFree(on)")
    assert "handsFreeListener.resume()" in resume


# ---------- 7. CD face presence ----------

@needs_node
def test_cd_face_glow_states(tmp_path):
    stage_url = (WEB / "stage.js").as_uri()
    run_node_script(tmp_path, f"""
        let pending = null;
        let reduced = false;
        function makeRoot() {{
          const classes = new Set();
          const vars = new Map();
          return {{
            dataset: {{}},
            vars,
            style: {{ setProperty(k, v) {{ vars.set(k, v); }} }},
            classList: {{
              add: (c) => classes.add(c),
              remove: (c) => classes.delete(c),
              toggle: (c, force) => {{ if (force === undefined ? !classes.has(c) : force) classes.add(c); else classes.delete(c); }},
              contains: (c) => classes.has(c),
            }},
          }};
        }}
        globalThis.window = {{
          matchMedia: () => ({{ matches: reduced }}),
          setTimeout: () => 1,
        }};
        globalThis.document = {{ hidden: false }};
        globalThis.requestAnimationFrame = (cb) => {{ pending = cb; return 1; }};
        function step(ts) {{ const cb = pending; pending = null; cb(ts); }}
        function settle(api, ts, frames) {{
          const values = [];
          for (let i = 0; i < frames; i += 1) {{ step(ts); values.push(parseFloat(api.__root.vars.get("--glow"))); ts += 100; }}
          return [values, ts];
        }}
        const mod = await import("{stage_url}");
        const root = makeRoot();
        const api = mod.initStage(root);
        api.__root = root;
        if (!root.classList.contains("cd-face")) throw new Error("stage did not start as the CD face");
        // Idle breathing: the glow moves slowly over a 5 s span.
        let [idleValues, ts] = settle(api, 0, 60);
        const idleTail = idleValues.slice(-30);
        const idleRange = Math.max(...idleTail) - Math.min(...idleTail);
        if (!(idleRange > 0.02)) throw new Error("idle glow does not breathe: " + idleRange);
        if (Math.max(...idleTail) > 0.4) throw new Error("idle glow too strong");
        // Thinking: steady, calm glow.
        api.setState("thinking");
        if (root.dataset.cdState !== "thinking" || !root.classList.contains("thinking")) throw new Error("thinking state not recorded");
        let pair = settle(api, ts, 40); ts = pair[1];
        const thinkTail = pair[0].slice(-10);
        if (Math.max(...thinkTail) - Math.min(...thinkTail) > 0.02) throw new Error("thinking glow is not steady");
        const thinkLevel = thinkTail[thinkTail.length - 1];
        if (!(thinkLevel > 0.15 && thinkLevel < 0.3)) throw new Error("thinking glow level off: " + thinkLevel);
        // Speaking: driven by the same setLevel the avatar receives.
        api.setState("speaking");
        api.setSpeaking(true);
        api.setLevel(1);
        pair = settle(api, ts, 40); ts = pair[1];
        const loud = pair[0][pair[0].length - 1];
        if (!(loud > 0.8)) throw new Error("speaking glow does not follow level 1: " + loud);
        api.setLevel(0);
        pair = settle(api, ts, 40);
        const quiet = pair[0][pair[0].length - 1];
        if (!(quiet < loud - 0.25)) throw new Error("speaking glow does not drop with level: " + loud + " -> " + quiet);
        // With a VRM API present, state routes to it instead of the face.
        const seen = [];
        mod.setAvatarApi({{ setState: (s) => seen.push(s), setSpeaking: () => {{}}, setLevel: () => {{}} }});
        if (root.classList.contains("cd-face")) throw new Error("cd-face class stayed with a VRM");
        api.setState("hearing");
        if (seen.join(",") !== "hearing" || root.dataset.cdState !== "speaking") throw new Error("state did not route to the VRM");
        mod.setAvatarApi(null);
        if (!root.classList.contains("cd-face")) throw new Error("cd-face class not restored");
        // Reduced motion: no breathing variation.
        reduced = true;
        const mod2 = await import("{stage_url}?reduced=1");
        const root2 = makeRoot();
        const api2 = mod2.initStage(root2);
        api2.__root = root2;
        pair = settle(api2, 0, 50);
        const reducedTail = pair[0].slice(-15);
        if (Math.max(...reducedTail) - Math.min(...reducedTail) > 0.011) throw new Error("reduced-motion glow still pulses");
        // Reduced-motion speaking is steady too: level 1 and level 0 settle alike.
        api2.setState("speaking");
        api2.setSpeaking(true);
        api2.setLevel(1);
        pair = settle(api2, pair[1], 50);
        const reducedLoud = pair[0][pair[0].length - 1];
        api2.setLevel(0);
        pair = settle(api2, pair[1], 50);
        const reducedQuiet = pair[0][pair[0].length - 1];
        if (Math.abs(reducedLoud - reducedQuiet) > 0.011) throw new Error("reduced-motion speaking glow follows level");
        console.log("HARNESS_OK");
    """)


def test_cd_face_css_and_app_routing():
    css = read_web("app.css")
    js = read_web("app.js")
    glow = css[css.index(".stage-glow {"):css.index(".stage-img.glitch-layer")]
    assert "calc(.34 + var(--glow) * .66)" in glow
    assert ".stage.thinking .stage-glow { animation: none; }" in css
    assert "brightness(calc(1 + var(--glow) * .38))" in css
    assert ".stage.cd-face { cursor: default; }" in css
    assert ".stage.cd-face .orbit-hint, .stage.cd-face .stage-hint { display: none; }" in css
    assert ".stage.cd-face .vrm-canvas { display: none; cursor: default; }" in css
    reduced = css[css.index("@media (prefers-reduced-motion: reduce) {"):css.index("/* Call bar control language")]
    assert ".stage-glow { animation: none; }" in reduced
    assert 'class="stage cd-face"' in read_web("index.html")

    sync = seg(js, "function syncAvatarState()", "function syncCdPocketState()")
    assert sync.index("stageApi.setState(next)") < sync.index("avatarModule.setState(next)")
    stage_js = read_web("stage.js")
    assert "function routedState(value)" in stage_js
    assert "setState: routedState" in stage_js
    assert 'stageRoot.classList.toggle("cd-face", !avatarApi)' in stage_js


def test_warm_up_proves_the_gpu_and_falls_back_before_the_first_sentence(monkeypatch):
    """Loading on CUDA succeeds without cuBLAS; only running fails. Warm-up runs
    one second of silence so the fallback happens there, not on a sentence."""
    loads = []

    class GpuWithoutCublas:
        def transcribe(self, audio, **kwargs):
            raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")

    monkeypatch.setattr(stt_mod, "_force_cpu", False)
    monkeypatch.setattr(stt_mod, "_device_compute", lambda: ("cpu", "int8") if stt_mod._force_cpu else ("cuda", "int8_float16"))
    monkeypatch.setattr(stt_mod, "_get_whisper_model", lambda path: loads.append(stt_mod._device_compute()[0]) or GpuWithoutCublas())
    stt_mod._prove_device("/fake/whisper-model", GpuWithoutCublas())
    assert stt_mod._force_cpu is True and loads == ["cpu"]


def test_cpu_whisper_uses_every_physical_core(monkeypatch):
    monkeypatch.setattr(stt_mod.os, "cpu_count", lambda: 16)
    assert stt_mod._cpu_threads() == 8
    monkeypatch.setattr(stt_mod.os, "cpu_count", lambda: 4)
    assert stt_mod._cpu_threads() == 4
    src = (ROOT / "cdlite" / "voice" / "stt.py").read_text(encoding="utf-8")
    assert 'options["cpu_threads"] = _cpu_threads()' in src


def test_asr_card_says_when_whisper_runs_on_the_cpu():
    js = (ROOT / "cdlite" / "web" / "app.js").read_text(encoding="utf-8")
    assert 'const onCpu = ready && detect.whisper_device === "cpu";' in js
    assert "voiceRefs.whisperCpuNote.hidden = !onCpu;" in js
    assert "install.bat --voice-gpu" in js
