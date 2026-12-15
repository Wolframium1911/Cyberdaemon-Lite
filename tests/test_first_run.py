"""First run without dead ends: honest readiness, a fix on every brain error.

The page may only say "ready" when the chosen brain can answer, a brain
error carries the one fix that applies, setup preselects a brain that can
answer, and Finish warns once before saving a brain that cannot.
"""
from __future__ import annotations
import json, shutil, subprocess, textwrap
from pathlib import Path
import httpx, pytest
from fastapi.testclient import TestClient
from cdlite.secrets import SecretStore
from cdlite.server.app import create_app

TOKEN = "first-run-token"
WS_HEADERS = {"Host": "127.0.0.1:8765"}
ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not available")


def read_web(name):
    return (ROOT / "cdlite" / "web" / name).read_text(encoding="utf-8")


def seg(text, start, end):
    return text[text.index(start):text.index(end, text.index(start))]


def make_client(tmp_path, app_section, handler):
    (tmp_path / "persona.yaml").write_text('name: "Ada"\nsystem_prompt: "You are Ada."\ngreeting: "Hi"\n', encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        'llm:\n  base_url: "http://127.0.0.1:8080/v1"\n  model: "m1"\n  temperature: 0.7\n'
        'persona_path: "persona.yaml"\n'
        'memory:\n  db_path: "data/db.sqlite3"\n  recall_k: 5\n' + app_section,
        encoding="utf-8")
    store = SecretStore(data_dir=tmp_path / "secrets-data", backend="memory")
    app = create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(handler))
    return TestClient(app, base_url="http://127.0.0.1:8765"), store


def recording_handler(seen, *, refuse_chat=False):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if refuse_chat:
            raise httpx.ConnectError("refused", request=request)
        body = "data: " + json.dumps({"choices": [{"delta": {"content": "Hi"}}]}) + "\n\ndata: [DONE]\n\n"
        return httpx.Response(200, content=body.encode(), headers={"Content-Type": "text/event-stream"})
    return handler


def first_ws_message(client, text="hi"):
    with client.websocket_connect(f"/ws?token={TOKEN}", headers=WS_HEADERS) as ws:
        ws.send_json({"type": "user_text", "text": text})
        return ws.receive_json()


# ---------- server: brain errors name their fix ----------

def test_cloud_brain_without_key_fails_fast_with_fix_and_no_upstream_call(tmp_path):
    seen: list = []
    client, _ = make_client(tmp_path, 'app:\n  llm_provider: "openrouter"\n  llm_model: "a:free"\n', recording_handler(seen))
    msg = first_ws_message(client)
    assert msg == {"type": "error", "message": "No OpenRouter key is saved yet. Add one in Settings > Brain.", "fix": "brain"}
    # The old path sent a keyless request and blamed a "rejected" key.
    assert not any("chat/completions" in url for url in seen)


def test_unreachable_local_brain_error_carries_brain_fix(tmp_path):
    seen: list = []
    client, _ = make_client(tmp_path, 'app:\n  llm_provider: "llamacpp"\n  llm_model: "stub"\n', recording_handler(seen, refuse_chat=True))
    msg = first_ws_message(client)
    assert msg["type"] == "error" and msg["fix"] == "brain"
    assert msg["message"] == "Could not reach llama.cpp at http://127.0.0.1:8080/v1. Start it and try again."
    audit = (tmp_path / "logs" / "turns.jsonl").read_text(encoding="utf-8")
    assert "model error" in audit


def test_cloud_brain_with_key_still_streams(tmp_path):
    seen: list = []
    client, store = make_client(tmp_path, 'app:\n  llm_provider: "openrouter"\n  llm_model: "a:free"\n', recording_handler(seen))
    store.set("openrouter", "sk-or-dummy-1234")
    assert first_ws_message(client) == {"type": "delta", "text": "Hi"}


# ---------- page: readiness logic, run in Node ----------

def run_node(tmp_path, source):
    script = tmp_path / "check.mjs"
    script.write_text(textwrap.dedent(source), encoding="utf-8")
    result = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


READINESS = """
let settings = null, providersById = {}, detect = {};
const local = (id, label, available) => ({ id, label, hosting: "local", needs_key: false, available });
const cloud = (id, label, set) => ({ id, label, hosting: "cloud", needs_key: true, key: { set } });
"""


@needs_node
def test_brain_readiness_and_first_run_suggestion(tmp_path):
    js = read_web("app.js")
    readiness = seg(js, "function brainReadiness(", "function brainIsReady()")
    suggest = seg(js, "function suggestedBrain()", "// Re-probe the local apps")
    run_node(tmp_path, READINESS + readiness + suggest + """
    const assert = (cond, msg) => { if (!cond) { console.error(msg); process.exit(1); } };
    const catalog = (llamaUp, ollamaUp, orKey) => ({
      ollama: local("ollama", "Ollama", ollamaUp), lmstudio: local("lmstudio", "LM Studio", false),
      llamacpp: local("llamacpp", "llama.cpp", llamaUp), openrouter: cloud("openrouter", "OpenRouter", orKey),
    });
    // Not running is never "ready".
    providersById = catalog(false, false, false);
    settings = { llm_provider: "llamacpp", onboarded: false };
    let r = brainReadiness();
    assert(!r.ready && r.reason === "llama.cpp isn't running", "llama down: " + JSON.stringify(r));
    // A cloud brain needs its key.
    assert(brainReadiness("openrouter").reason === "No OpenRouter key yet", "keyless cloud");
    providersById.openrouter.key.set = true;
    assert(brainReadiness("openrouter").ready, "cloud with key");
    // First run: dead default -> a running local app, else OpenRouter.
    providersById = catalog(false, true, false);
    assert(suggestedBrain() === "ollama", "running Ollama wins: " + suggestedBrain());
    providersById = catalog(false, false, false);
    assert(suggestedBrain() === "openrouter", "nothing running -> OpenRouter: " + suggestedBrain());
    providersById = catalog(true, true, false);
    assert(suggestedBrain() === "llamacpp", "a working saved choice stands");
    // Once onboarded, the saved choice stands even when it is down.
    providersById = catalog(false, true, false);
    settings = { llm_provider: "llamacpp", onboarded: true };
    assert(suggestedBrain() === "llamacpp", "onboarded keeps saved choice");
    // detect from a later re-probe counts too.
    providersById = catalog(false, false, false);
    detect = { llamacpp: true };
    assert(brainReadiness().ready, "detect re-probe");
    """)


# ---------- page: wiring ----------

def test_status_never_says_ready_without_a_brain():
    js = read_web("app.js")
    idle = seg(js, "function idleStageText()", "// The empty chat says what to do next")
    assert "brainIsReady()" in idle
    assert idle.index("brainIsReady()") < idle.index("is ready — just talk")
    # A brain problem outranks the listening message: without a brain, typing fails too.
    refresh = seg(js, "function refreshDuplexState()", "function syncHandsFreeBtn()")
    assert refresh.index("!brainIsReady()") < refresh.index("else if (sttUnavailable)")
    # Evidence beats the probe: a reply proves it, a brain error disproves it.
    handler = seg(js, "function handleSocketMessage(event)", "let consecutiveFailedAttempts")
    assert "brainProven = true" in handler and "brainProven = false" in handler


def test_brain_error_and_empty_chat_offer_the_fix():
    js = read_web("app.js")
    handler = seg(js, "function handleSocketMessage(event)", "let consecutiveFailedAttempts")
    assert 'msg.fix === "brain"' in handler and 'openSettings("brain")' in handler
    append = seg(js, "function appendSystem(text, kind, action)", "function ensureAssistantBubble()")
    assert '"system-action"' in append and "action.run" in append
    hint = seg(js, "function renderLogHint()", "// One place to repaint")
    assert '"Choose a brain"' in hint and 'openSettings("brain")' in hint
    opener = seg(js, "async function openSettings(tab, slot)", '$("settingsBtn").addEventListener')
    assert "selectTab(startTab)" in opener and 'typeof tab === "string"' in opener
    css = read_web("app.css")
    assert ".system-action" in css and ".log-hint-text" in css


def test_finish_warns_once_before_saving_a_dead_brain():
    js = read_web("app.js")
    finish = seg(js, '$("setupNext").addEventListener("click"', '$("setupDialog").addEventListener("cancel"')
    assert finish.index("savePendingKeys()") < finish.index("brainReadiness(selectedBrain)")
    assert "await refreshBrainDetect()" in finish
    assert '"Finish anyway"' in finish and "finishWarned = true" in finish
    # Picking another brain clears the warning.
    select = seg(js, "function selectBrain(id)", "async function loadModels(")
    assert "finishWarned = false" in select


def test_key_fields_only_on_the_chosen_provider():
    js = read_web("app.js")
    select_brain = seg(js, "function selectBrain(id)", "async function loadModels(")
    assert "refs.keyRow.hidden = pid !== id" in select_brain
    select_tts = seg(js, "function selectTTS(id, fromSettings)", "function selectSTT(id)")
    assert "entry.keyRow.hidden = pid !== id" in select_tts
    assert "refs.testRow.hidden = isNone" in select_tts
    voice = seg(js, "function buildVoiceSection()", "function selectTTS(")
    assert 'provider.id !== "none"' in voice


def test_mic_is_grey_and_opens_setup_when_nothing_can_listen():
    js = read_web("app.js")
    sync = seg(js, "function syncMicMuteBtn()", "async function toggleMicMute()")
    assert '"OFF"' in sync and "is-off" in sync and "deaf" in sync
    stt = seg(js, "function syncSttReadiness()", "function recheckSttUnavailable()")
    assert '"not_installed"' in stt and "needs_key" in stt
    controls = seg(js, "function initCallControls()", "/* ---------- init ----------")
    assert 'openSettings("voice", "asr")' in controls  # straight to the listening slot
    # Hands-free asks for the microphone only when something can transcribe.
    start = seg(js, "async function startHandsFreeListener()", "function startHandsFreeAfterGesture()")
    assert start.index("if (sttUnavailable) return;") < start.index("listener.start()")
    assert "startHandsFreeListener()" in stt
    assert "syncSttReadiness();" in seg(js, "function recheckSttUnavailable()", "function setMicBlocked(")


def test_one_name_not_two():
    js = read_web("app.js")
    persona = seg(js, "function buildPersonaSection()", "function buildLookSection()")
    assert "name.hidden = true" in persona and "paintPersonaNameNote()" in persona
    note = seg(js, "function paintPersonaNameNote()", "function buildPersonaSection()")
    assert "Rename her on the Look tab" in note
    # "Later in Settings" shows only during setup.
    assert "nameSetupNote.hidden = true" in seg(js, "function moveSectionsToSettings()", "function setSetupStep(")
