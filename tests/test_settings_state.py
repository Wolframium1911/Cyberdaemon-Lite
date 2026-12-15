"""Stuck Space hold, keys surviving restart, unsaved Settings,
setup Skip label, missing avatar file, stage/call-bar overlap, gitignore."""
from __future__ import annotations
import shutil, subprocess, sys, textwrap
from pathlib import Path

import httpx, pytest
from fastapi.testclient import TestClient

from cdlite.secrets import SecretStore
from cdlite.server.app import create_app

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "cdlite" / "web"
WIN = sys.platform.startswith("win")
TOKEN = "test-token-7e"
AUTH = {"X-CDLite-Token": TOKEN}
KEYS = {
    "openai": "sk-openai-step7e-1111",
    "openrouter": "sk-or-step7e-2222",
    "groq": "gsk-step7e-3333",
    "fish": "fish-step7e-4444",
}
AVATAR_MISSING = "Your avatar file is missing. Drop a .vrm here to load it again."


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


def not_found_handler(request):
    return httpx.Response(404, json={})


# ---------- 1. Space hold-to-talk (Node) ----------

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not available")


def run_node_script(tmp_path, source):
    script = tmp_path / "harness.mjs"
    script.write_text(textwrap.dedent(source), encoding="utf-8")
    proc = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "HARNESS_OK" in proc.stdout


@needs_node
def test_hold_space_gate_starts_only_on_body_or_stage(tmp_path):
    hold_url = (WEB / "holdtotalk.js").as_uri()
    run_node_script(tmp_path, f"""
        const mod = await import("{hold_url}");
        function fakeEl({{ tag = "DIV", id = "", editable = false, inStage = false, inButton = false, inLink = false, inEditable = false }} = {{}}) {{
          return {{
            tagName: tag, id, isContentEditable: editable,
            closest(sel) {{
              if (sel === "#stage" && inStage) return {{ id: "stage" }};
              if (sel === "[contenteditable]" && inEditable) return {{}};
              if (sel.startsWith("button") && (inButton || inLink)) return {{}};
              return null;
            }},
          }};
        }}
        const allowed = mod.spaceHoldAllowed;
        const cases = [
          [fakeEl({{ tag: "BODY" }}), true, "page body"],
          [fakeEl({{ tag: "HTML" }}), true, "html root"],
          [fakeEl({{ id: "stage" }}), true, "stage itself"],
          [fakeEl({{ tag: "CANVAS", inStage: true }}), true, "canvas inside stage"],
          [fakeEl({{ tag: "IMG", inStage: true }}), true, "image inside stage"],
          [fakeEl({{ tag: "INPUT" }}), false, "input"],
          [fakeEl({{ tag: "TEXTAREA" }}), false, "textarea"],
          [fakeEl({{ tag: "SELECT" }}), false, "select"],
          [fakeEl({{ editable: true }}), false, "contenteditable element"],
          [fakeEl({{ inEditable: true }}), false, "inside contenteditable"],
          [fakeEl({{ tag: "BUTTON" }}), false, "button"],
          [fakeEl({{ tag: "SPAN", inButton: true }}), false, "inside button"],
          [fakeEl({{ tag: "A" }}), false, "link"],
          [fakeEl({{ tag: "SPAN", inLink: true }}), false, "inside link"],
          [fakeEl({{}}), false, "plain div outside stage"],
          [null, false, "no target"],
          [undefined, false, "undefined target"],
        ];
        for (const [target, want, label] of cases) {{
          const got = allowed(target);
          if (got !== want) throw new Error("space gate wrong for " + label + ": " + got);
        }}
        console.log("HARNESS_OK");
    """)


@needs_node
def test_hold_session_escape_blur_and_autostop(tmp_path):
    hold_url = (WEB / "holdtotalk.js").as_uri()
    run_node_script(tmp_path, f"""
        const mod = await import("{hold_url}");
        if (mod.HOLD_AUTO_STOP_MS !== 60000) throw new Error("auto-stop delay is " + mod.HOLD_AUTO_STOP_MS);
        let timers = [];
        const fakeSetTimeout = (fn, ms) => {{ const t = {{ fn, ms, cleared: false }}; timers.push(t); return t; }};
        const fakeClearTimeout = (t) => {{ if (t) t.cleared = true; }};
        function newSession(outcomes) {{
          return mod.createHoldSession({{ onFinish: (m) => outcomes.push(m), setTimeoutFn: fakeSetTimeout, clearTimeoutFn: fakeClearTimeout }});
        }}
        // Auto-stop: fires after exactly its armed delay and sends.
        let outcomes = [];
        let s = newSession(outcomes);
        if (!s.start() || !s.isActive()) throw new Error("session did not start");
        if (s.start()) throw new Error("second start while active accepted");
        if (timers.length !== 1 || timers[0].ms !== 60000) throw new Error("auto-stop not armed at 60 s");
        timers[0].fn();
        if (outcomes.join(",") !== "send") throw new Error("auto-stop outcome: " + outcomes);
        if (s.isActive()) throw new Error("session still active after auto-stop");
        timers[0].fn();
        if (outcomes.length !== 1) throw new Error("auto-stop fired twice");
        // Escape: cancels, sends nothing, and clears the pending timer.
        timers = []; outcomes = [];
        s = newSession(outcomes);
        s.start();
        if (!s.cancel()) throw new Error("cancel returned false on a live hold");
        if (outcomes.join(",") !== "cancel") throw new Error("escape outcome: " + outcomes);
        if (!timers[0].cleared) throw new Error("cancel did not clear the auto-stop timer");
        timers[0].fn();
        if (outcomes.length !== 1) throw new Error("timer fired after cancel");
        if (s.cancel()) throw new Error("cancel on idle session accepted");
        // Keyup release (also used for blur and visibilitychange-to-hidden).
        timers = []; outcomes = [];
        s = newSession(outcomes);
        s.start();
        if (!s.stop()) throw new Error("release returned false on a live hold");
        if (outcomes.join(",") !== "send") throw new Error("release outcome: " + outcomes);
        // Abort (failed start / direct stopMic): no outcome now or later.
        timers = []; outcomes = [];
        s = newSession(outcomes);
        s.start();
        s.abort();
        timers[0].fn();
        if (outcomes.length !== 0 || s.isActive()) throw new Error("abort left a live session");
        console.log("HARNESS_OK");
    """)


def test_hold_wiring_in_app_js():
    js = read_web("app.js")

    # Escape cancels a live hold before any reply handling.
    escape = seg(js, 'if (event.key !== "Escape") return;', "/* ---------- voice: push-to-talk")
    assert escape.index("cancelMic()") < escape.index("cancelReply()")

    # Space keydown starts only where the gate allows, keyup always releases.
    keydown = seg(js, 'document.addEventListener("keydown", (event) => {\n  if (event.key !== " " && event.code !== "Space") return;\n  if (event.repeat', 'document.addEventListener("keyup"')
    assert "spaceHoldAllowed(event.target || document.activeElement)" in keydown
    assert "void startMic()" in keydown
    keyup = seg(js, 'document.addEventListener("keyup"', "/* ---------- call controls")
    assert "holdSession.stop()" in keyup
    assert "focusIsTextField()" not in keyup

    # Window blur and a hidden tab release like keyup (send path).
    assert 'window.addEventListener("blur", () => holdSession.stop());' in keyup
    assert 'document.addEventListener("visibilitychange"' in keyup
    assert "if (document.hidden) holdSession.stop();" in keyup

    # The 60 s timer starts with the hold and is dropped by stopMic/abort,
    # including every startMic failure path (no live session may leak).
    start = seg(js, "async function startMic()", "function stopMic()")
    assert "holdSession.start()" in start
    assert start.count("holdSession.abort()") >= 4
    stop = seg(js, "function stopMic()", "const speakerBtnEl")
    assert "holdSession.abort()" in stop
    assert "function cancelMic()" in stop

    # A cancelled hold is discarded before any audio is sent.
    stopped = seg(js, "async function handleMicStopped()", "async function startMic()")
    assert "const discarded = micState.discarded;" in stopped
    assert "if (discarded) return;" in stopped
    assert stopped.index("if (discarded) return;") < stopped.index('fetch("/api/stt"')
    assert "if (mode === \"cancel\") micState.discarded = true;" in js


# ---------- 2. Saved keys survive a restart ----------

@pytest.mark.skipif(not WIN, reason="DPAPI persistence is Windows only")
def test_saved_keys_for_four_providers_survive_restart(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    monkeypatch.setenv("CDLITE_DATA_DIR", str(data_dir))
    store = SecretStore()
    assert store.backend == "dpapi" and store.persistent is True
    cfg = write_config(tmp_path)
    app = create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(not_found_handler))
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    for provider, key in KEYS.items():
        resp = client.put(f"/api/keys/{provider}", json={"key": key}, headers=AUTH)
        assert resp.status_code == 200, (provider, resp.text)
        assert resp.json() == {"set": True, "last4": key[-4:]}, provider
        assert key not in resp.text
        blob = data_dir / "secrets" / f"{provider}.bin"
        assert blob.is_file(), provider
        assert key.encode() not in blob.read_bytes()

    # A fresh store (an app restart) reads every key back, aliases included.
    fresh = SecretStore()
    for provider, key in KEYS.items():
        assert fresh.get(provider) == key, provider
    assert fresh.get("openai_tts") == KEYS["openai"]
    assert fresh.get("groq_stt") == KEYS["groq"]

    listed = TestClient(create_app(cfg, secret_store=fresh, token=TOKEN, transport=httpx.MockTransport(not_found_handler)), base_url="http://127.0.0.1:8765").get("/api/providers")
    by_id = {p["id"]: p for p in listed.json()["providers"]}
    listed_ids = {"openai": "openai", "openrouter": "openrouter", "groq": "groq_stt", "fish": "fish"}
    for provider, listed_id in listed_ids.items():
        assert by_id[listed_id]["key"]["set"] is True, provider
        assert by_id[listed_id]["key"]["persistent"] is True, provider


def test_failed_key_test_and_empty_put_never_delete_a_key(tmp_path):
    def rejected(request):
        return httpx.Response(401, json={"error": "invalid key"})

    cfg = write_config(tmp_path)
    store = SecretStore(data_dir=tmp_path / "mem", backend="memory")
    client = TestClient(
        create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(rejected)),
        base_url="http://127.0.0.1:8765")
    key = KEYS["openai"]
    assert client.put("/api/keys/openai", json={"key": key}, headers=AUTH).status_code == 200

    # The post-save provider test fails, but the saved key stays.
    test_resp = client.post("/api/test/openai", headers=AUTH)
    assert test_resp.json()["ok"] is False
    assert store.get("openai") == key

    # An empty PUT is refused and cannot overwrite the saved key either.
    empty = client.put("/api/keys/openai", json={"key": ""}, headers=AUTH)
    assert empty.status_code == 400
    assert store.get("openai") == key


# ---------- 3. Unsaved Settings changes ----------

def test_settings_unsaved_bar_markup_and_styles():
    html = read_web("index.html")
    bar = seg(html, 'id="settingsUnsaved"', 'id="runSetupAgain"')
    assert "You have unsaved changes." in bar
    assert 'id="settingsKeepEditing"' in bar and ">Keep editing<" in bar
    assert 'id="settingsDiscard"' in bar and ">Discard<" in bar
    assert ".unsaved-bar" in read_web("app.css")


def test_settings_close_paths_are_guarded():
    js = read_web("app.js")
    assert '$("settingsClose").addEventListener("click", requestSettingsClose);' in js

    cancel = seg(js, '$("settingsDialog").addEventListener("cancel"', '$("settingsDialog").addEventListener("click"')
    assert "settingsIsDirty()" in cancel
    assert "event.preventDefault()" in cancel
    assert "showUnsavedBar()" in cancel

    backdrop = seg(js, '$("settingsDialog").addEventListener("click"', '$("settingsDialog").addEventListener("input"')
    assert "getBoundingClientRect()" in backdrop
    assert "requestSettingsClose()" in backdrop

    # No native confirm/alert anywhere in the web app script.
    assert "window.confirm" not in js and "confirm(" not in js
    assert "alert(" not in js


def test_settings_dirty_compare_capture_and_discard():
    js = read_web("app.js")
    block = seg(js, "function settingsPayloadNow()", "function showUnsavedBar()")
    assert "collectCompanionName()" in block and "...collectBrain()" in block and "...collectVoice()" in block
    assert "pendingKey" in block
    assert "persona: personaFieldsNow()" in block
    assert block.count("keyControls.some") >= 1
    # Partial saves (Free-only toggle) re-baseline only the values sent, and
    # never adopt a typed key or a later edit as saved.
    assert "function recaptureSettingsBaseline(payload)" in block
    assert "baseline.payload[key] = payload[key];" in block
    assert "now.pendingKey" not in block
    assert "function recapturePersonaBaseline(sentPersona)" in block

    # Baseline is captured when Settings opens, before the dialog shows.
    open_seg = seg(js, "async function openSettings(tab, slot)", '$("settingsBtn").addEventListener')
    assert open_seg.index("captureSettingsBaseline()") < open_seg.index("dialog.showModal()")

    # A successful save re-baselines, so closing right after Save is instant.
    save_fn = seg(js, "async function saveSettings(payload, sentSnapshot)", "/* ---------- key controls")
    assert "sentSnapshot" in save_fn
    assert "recaptureSettingsBaseline(payload)" in save_fn
    # A partial save preserves a typed, unsaved companion name.
    assert "typedName" in save_fn
    save_handler = seg(js, '$("settingsSave")', '$("runSetupAgain")')
    assert "saveSettings(payload, sentSnapshot)" in save_handler
    # Settings v2: one Save button; it saves a dirty persona first.
    persona_save = seg(js, "async function savePersonaFields()", "function personaIsDirty()")
    assert "recapturePersonaBaseline(sentPersona)" in persona_save
    assert "if (personaIsDirty()) {" in save_handler and "await savePersonaFields()" in save_handler

    # Models landing after open re-baseline only when the user has not edited.
    load_models = seg(js, "async function loadModels(providerId)", "function brainModelValue()")
    assert "if (!settingsEditedSinceOpen) captureSettingsBaseline();" in load_models

    # Discard clears typed keys, restores saved fields, then closes.
    discard = seg(js, "async function discardSettingsChanges()", "let currentTab")
    assert 'entry.input.value = "";' in discard
    assert 'applyPersonaFields(await api("/api/persona"))' in discard
    # If the persona cannot be restored, Discard aborts instead of closing.
    assert "catch { showUnsavedBar(); return; }" in discard
    assert "await applySettings();" in discard
    assert 'captureSettingsBaseline();' in discard
    assert '$("settingsDialog").close();' in discard

    # Clean close stays instant: guarded close only shows the bar when dirty.
    request = seg(js, "function requestSettingsClose()", "async function discardSettingsChanges()")
    assert "if (!settingsIsDirty())" in request and "showUnsavedBar()" in request


# ---------- 4. Setup Skip label ----------

def test_setup_skip_step_label_only_advances_steps_1_and_2():
    html = read_web("index.html")
    assert 'id="setupSkip" type="button">Skip this step<' in html
    js = read_web("app.js")
    step_fn = seg(js, "function setSetupStep(step)", "function openSetup")
    assert '$("setupSkip").textContent = step < 3 ? "Skip this step" : "Skip";' in step_fn


# ---------- 5. Missing avatar file ----------

def test_missing_avatar_falls_back_and_reports_on_stage():
    js = read_web("app.js")
    assert f'const AVATAR_MISSING_TEXT = "{AVATAR_MISSING}";' in js

    apply_fn = seg(js, "async function applyAvatarChoice(choice, bufferIn)", "async function handleVrmFile")
    assert "avatarFileMissing = true;" in apply_fn
    assert 'storeAvatarChoice("cd");' in apply_fn
    assert '$("stageStatus").textContent = AVATAR_MISSING_TEXT;' in apply_fn
    # A successful load clears the notice again.
    assert "avatarFileMissing = false;" in apply_fn
    # A stale load must never unload the newer choice's avatar, and picking
    # the CD face refreshes the status line right away.
    assert "mod.unloadVrm(); return false" not in apply_fn
    assert "refreshDuplexState();" in apply_fn

    handle_fn = seg(js, "async function handleVrmFile(file)", "function buildPersonaSection()")
    assert handle_fn.count("vrmFileError(") >= 5
    persona_build = seg(js, "function buildPersonaSection()", "function buildLookSection()")
    assert "if (!settingsEditedSinceOpen) captureSettingsBaseline();" in persona_build
    assert 'event.target.name === "lookChoice"' in js

    # Idle status refresh keeps the line instead of overwriting it.
    refresh = seg(js, "function refreshDuplexState()", "function syncHandsFreeBtn()")
    assert "else if (avatarFileMissing) statusEl.textContent = AVATAR_MISSING_TEXT;" in refresh


def test_vrm_drop_on_stage_loads_and_saves_like_setup():
    js = read_web("app.js")
    drop = seg(js, 'stageEl.addEventListener("dragover"', "function buildPersonaSection()")
    assert 'stageEl.addEventListener("drop"' in drop
    assert "handleVrmFile(file)" in drop
    assert ".stage.drag" in read_web("app.css")


# ---------- 6. Stage never over the call bar ----------

def test_stage_row_reserves_status_and_call_bar():
    """Phone: status and dock are grid rows under the stage. Desktop (stage v2,
    test_presence.py): the stage fills the column and the dock floats over a
    strip that avatar.js keeps clear of her face via --frame-bottom-inset."""
    import re
    css = read_web("app.css")
    rows = re.findall(r"grid-template-rows:\s*minmax\(0,\s*1fr\)\s+auto\s+auto", css)
    assert len(rows) == 2, rows
    assert re.search(r"min-height:\s*360px", css) is None
    assert "max-height: calc(100vh - 190px)" not in css
    assert "max-height: none" not in css

    # Every VRM stage rule is clamped into its box and may shrink to 0.
    for body in re.findall(r"\.stage\.vrm-active\s*\{([^}]*)\}", css):
        flat = body.replace(" ", "")
        assert "max-height:100%" in flat, body
        assert "min-height:0" in flat, body
        assert "height:min(100%," in flat, body

    stage_body = re.search(r"(?<![\w.-])\.stage\s*\{([^}]*)\}", css).group(1).replace(" ", "")
    assert "max-height:100%" in stage_body and "min-height:0" in stage_body

    # Phone height is a cap against the row; the phone hud wrapper vanishes.
    assert "height:min(100%,56vh)" in css.replace(" ", "")
    assert ".stage-hud { display: contents; }" in css
    # Desktop reserves the dock strip in the camera framing.
    assert "--frame-bottom-inset:150px" in css


# ---------- 7. gitignore ----------

def test_gitignore_keeps_local_state_out():
    lines = [line.strip() for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines() if line.strip()]
    # Memories, logs, local config and build output never reach the repo.
    for required in (".pytest-basetemp*/", "/data/", "*.log", "*.sqlite3", "config.yaml", ".env", "logs/", "build/", "*.egg-info/"):
        assert required in lines, required
    # Only the top-level data folder is ignored, never a package folder.
    assert "data/" not in lines


def test_holdtotalk_module_is_packaged():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"holdtotalk.js"' in pyproject
