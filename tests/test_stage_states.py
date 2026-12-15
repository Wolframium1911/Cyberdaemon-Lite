"""Avatar presence states, less UI, and the public Cyberdaemon name."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "cdlite" / "web"


def read(name):
    return (WEB / name).read_text(encoding="utf-8")


def test_avatar_state_api_and_blend():
    js = read("avatar.js")
    assert 'const AVATAR_STATES = ["idle", "listening", "hearing", "thinking", "speaking"]' in js
    assert "setState(state)" in js
    assert "this.stateChangedAt = now" in js
    assert "export function setState(state)" in js
    assert "setState: (state) => instance.setState(state)" in js
    for field in ("stateYaw", "statePitch", "stateRoll", "stateLean", "stateLookX", "stateLookY"):
        assert field in js
    assert "damp(this.stateYaw, stYaw * amp, 5.5, dt)" in js
    assert "this.reduced ? 0.25 : 1" in js


def test_avatar_per_state_animation_targets():
    js = read("avatar.js")
    # idle glances, body turn and eye follow
    assert "idleGlance" in js
    assert "6000 + Math.random() * 6000" in js
    assert "1500 + Math.random() * 1500" in js
    assert "0.18 - 0.08" in js
    assert "0.06 - 0.04" in js
    assert "Math.sin(t * 0.21) * 0.08" in js
    assert "desired.x += this.stateLookX * this.viewSpan" in js
    # listening eye contact, lean and head roll
    assert "stRoll = 0.06" in js
    assert "stLean = 0.05" in js
    assert "pitchSign * (breath + this.stateLean)" in js
    # hearing nods and relaxed expression
    assert "1500 + Math.random() * 1000" in js
    assert "0.022 * amp" in js
    assert 'this.expr("relaxed", this.relaxed)' in js
    # thinking looks up and to one side, switches once, blinks slower
    assert "0.12 * this.thinkSide" in js
    assert "stPitch = -0.07" in js
    assert "stLookX = 0.2 * this.thinkSide" in js
    assert "stLookY = 0.25" in js
    assert "now - this.stateChangedAt > 2500" in js
    assert 'this.state === "thinking" ? 1.6 : 1' in js
    # speaking gestures stay small and follow level energy
    assert "speakEnergy" in js
    assert "this.hasLevel ? this.level : this.mouth" in js
    assert "armGestureL = THREE.MathUtils.clamp" in js
    assert "-0.08, 0.08" in js
    # pointer look still wins over state glances
    assert "pointerWins" in js
    assert "this.pointer.active && this.vrm && !this.draggingOrbit" in js


def test_avatar_video_call_framing():
    js = read("avatar.js")
    assert "hipsY + span * 0.45" in js
    assert "headTopY" in js
    assert "/ 0.88" in js
    assert "resetOrbitView" in js and "clampOrbitScale" in js


def test_app_drives_avatar_state():
    js = read("app.js")
    assert "function syncAvatarState()" in js
    assert 'if (speechIsActive()) next = "speaking";' in js
    assert 'else if (streaming || handsFreeProcessing) next = "thinking";' in js
    assert 'else if (handsFreeHearing || micState.holding) next = "hearing";' in js
    assert 'else if (handsFreeOn && !micMuted && handsFreeListener && handsFreeListener.running) next = "listening";' in js
    assert "avatarModule.setState(next)" in js
    pocket = js[js.index("function syncCdPocketState()"):js.index("function refreshDuplexState()")]
    assert "syncAvatarState()" in pocket
    start = js.index("async function startMic()")
    stop = js.index("function stopMic()")
    assert "refreshDuplexState()" in js[start:stop]
    assert "refreshDuplexState()" in js[stop:js.index("const speakerBtnEl")]


def test_hands_free_starts_only_after_onboarding():
    js = read("app.js")
    apply_seg = js[js.index("function applyHandsFreeFromSettings()"):js.index("/* ---------- push-to-talk")]
    assert "settings.onboarded && settings.duplex" in apply_seg
    assert "applyHandsFreeFromSettings()" in js[js.index("function closeSetup()"):js.index("function closeSetup()") + 300]
    start_seg = js[js.index("async function startHandsFreeListener()"):js.index("function startHandsFreeAfterGesture()")]
    assert "settings.onboarded" in start_seg


def test_less_ui_and_stage_status_only():
    html = read("index.html")
    js = read("app.js")
    css = read("app.css")
    assert 'id="handsFreeBtn"' not in html
    assert 'id="micBtn"' not in html
    assert 'id="onboardChecklist"' not in html
    assert 'id="state"' not in html
    assert 'id="handsFreeBtn"' not in js and 'id="micBtn"' not in js
    assert "onboardChecklist" not in js and "onboardChecklist" not in css
    assert "handsFreeBtn" not in css and "micBtn" not in css
    order = [html.index('id="micMuteBtn"'), html.index('id="speakerBtn"'), html.index('id="shareBtn"'), html.index('id="endCallBtn"')]
    assert order == sorted(order)
    for label in ("MIC", "VOICE", "VISION", "END"):
        assert f'<span class="pocket-label">{label}</span>' in html
    assert "repeat(4, minmax(64px, 1fr))" in css
    refresh = js[js.index("function refreshDuplexState()"):js.index("function syncHandsFreeBtn()")]
    assert "stageStatus" in refresh
    assert '$("state")' not in js
    for text in ("Listening", "Hearing you", "Thinking", "Speaking", "Mic muted", "Tap the mic to start"):
        assert f'"{text}"' in refresh
    # Space hold-to-talk remains without the button, and a MIC tap starts a blocked listener.
    assert '"Space"' in js and "void startMic()" in js
    mute = js[js.index("async function toggleMicMute()"):js.index("function stopShare()")]
    # MIC is now the listening switch (test_presence.py); the blocked-retry
    # branch still runs before the switch flips.
    assert mute.index("void startHandsFreeListener()") < mute.index("micMuted = false;")


def test_public_name_is_cyberdaemon():
    html = read("index.html")
    js = read("app.js")
    assert "<title>Cyberdaemon</title>" in html
    assert 'class="brand-sub">Cyberdaemon' in html
    assert "Cyberdaemon server is running" in html
    assert "CD Lite" not in html
    assert "CD Lite" not in js
    assert "${clean} - Cyberdaemon" in js
    assert '"Cyberdaemon"' in js
    assert 'id="brandName"' in html
    name_seg = js[js.index("function companionNameValue()"):js.index("let wsConnected")]
    assert 'return "CD";' in name_seg


def test_setup_step2_vrm_dropzone_is_primary():
    js = read("app.js")
    css = read("app.css")
    seg = js[js.index("function buildLookSection()"):js.index("/* ---------- Name section")]
    assert "Drop your .vrm here, or click to choose" in seg
    assert "No VRM yet? Make one free in VRoid Studio or pick one on VRoid Hub." in seg
    assert "Use the CD face for now" in seg
    append_seg = seg[seg.rindex("lookEl.append("):]
    assert append_seg.index("drop") < append_seg.index("cdHead")
    assert ".dropzone-primary" in css
    assert ".look-secondary-choice" in css
