"""Fixes from the click-through test."""
from __future__ import annotations
import importlib.util, logging, os, sys
from pathlib import Path
from types import SimpleNamespace

import httpx, pytest
from fastapi.testclient import TestClient

import cdlite.providers as providers_mod
from cdlite.secrets import SecretStore
from cdlite.server.app import create_app
from cdlite.voice import stt as stt_mod

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "cdlite" / "web"
NOT_INSTALLED = "Local Whisper is not installed. Run install.bat --voice (or ./install.sh --voice), then restart CD Lite."
# The page's own wording for the same state: the installer the README tells people to run.
WEB_NOT_INSTALLED = 'Local Whisper needs the voice extra. Run install.bat --voice (or ./install.sh --voice), or pick Groq below for free cloud listening.'


def read_web(name):
    return (WEB / name).read_text(encoding="utf-8")


def seg(text, start, end):
    return text[text.index(start):text.index(end)]


# ---------- 1. Local Whisper ----------

def test_pyproject_voice_extras():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "av>=12,<19" in text
    try:
        import tomllib
        data = tomllib.loads(text)
    except Exception:
        data = None
    if data is not None:
        extras = data["project"]["optional-dependencies"]
        assert "av>=12,<19" in extras["voice"]
        gpu = extras["voice-gpu"]
        assert "nvidia-cublas-cu12" in gpu
        assert "nvidia-cudnn-cu12>=9,<10" in gpu
        for dep in extras["voice"]:
            assert dep in gpu
    else:
        gpu_line = [line for line in text.splitlines() if line.startswith("voice-gpu")][0]
        assert "nvidia-cublas-cu12" in gpu_line
        assert "nvidia-cudnn-cu12>=9,<10" in gpu_line


def test_stt_adds_nvidia_dll_dirs_on_windows(tmp_path, monkeypatch):
    nvidia_dir = tmp_path / "site-packages" / "nvidia"
    bins = []
    for pkg in ("cublas", "cudnn"):
        directory = nvidia_dir / pkg / "bin"
        directory.mkdir(parents=True)
        bins.append(str(directory))
    added = []
    real_find_spec = importlib.util.find_spec

    def fake_find_spec(name, *args, **kwargs):
        if name == "nvidia":
            return SimpleNamespace(submodule_search_locations=[str(nvidia_dir)])
        return real_find_spec(name, *args, **kwargs)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(importlib.util, "find_spec", fake_find_spec)
    monkeypatch.setattr(os, "add_dll_directory", lambda p: added.append(p), raising=False)
    monkeypatch.setenv("PATH", r"C:\Windows")
    monkeypatch.setattr(stt_mod, "_nvidia_dll_dirs_added", False)

    result = stt_mod._add_nvidia_dll_directories()
    assert result == bins
    assert added == bins
    assert os.environ["PATH"].split(os.pathsep)[:2] == bins
    # Second call is a no-op.
    assert stt_mod._add_nvidia_dll_directories() == []
    assert added == bins
    # Non-Windows is a no-op too.
    monkeypatch.setattr(stt_mod, "_nvidia_dll_dirs_added", False)
    monkeypatch.setattr(sys, "platform", "linux")
    assert stt_mod._add_nvidia_dll_directories() == []
    assert added == bins

    source = (ROOT / "cdlite" / "voice" / "stt.py").read_text(encoding="utf-8")
    assert 'importlib.util.find_spec("nvidia")' in source
    assert "os.add_dll_directory(str(directory))" in source
    assert 'glob("*/bin")' in source
    assert 'sys.platform != "win32"' in source
    load_seg = seg(source, "def _get_whisper_model", "def _is_cuda_error")
    assert "_add_nvidia_dll_directories()" in load_seg


def test_stt_cuda_error_falls_back_to_cpu_once(monkeypatch, caplog):
    calls = []

    def flaky(audio, suffix=".webm"):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
        return "hello"

    monkeypatch.setattr(stt_mod, "_transcribe_once", flaky)
    monkeypatch.setattr(stt_mod, "_device_compute", lambda: ("cuda", "int8_float16"))
    monkeypatch.setattr(stt_mod, "_force_cpu", False)
    with caplog.at_level(logging.WARNING, logger="cdlite.voice.stt"):
        assert stt_mod.transcribe_local(b"x") == "hello"
    assert len(calls) == 2
    assert stt_mod._force_cpu is True
    assert "falling back to CPU" in caplog.text
    assert "cublas64_12.dll" in caplog.text


def test_stt_non_cuda_error_is_not_hidden(monkeypatch):
    calls = []

    def broken(audio, suffix=".webm"):
        calls.append(1)
        raise RuntimeError("open() got an unexpected keyword argument 'metadata_errors'")

    monkeypatch.setattr(stt_mod, "_transcribe_once", broken)
    monkeypatch.setattr(stt_mod, "_device_compute", lambda: ("cuda", "int8_float16"))
    monkeypatch.setattr(stt_mod, "_force_cpu", False)
    with pytest.raises(RuntimeError, match="metadata_errors"):
        stt_mod.transcribe_local(b"x")
    assert len(calls) == 1
    assert stt_mod._force_cpu is False


def test_resolve_whisper_path_distinguishes_not_installed(monkeypatch):
    monkeypatch.setattr(stt_mod, "_whisper_dependencies_installed", lambda: False)
    with pytest.raises(stt_mod.ModelMissingError) as excinfo:
        stt_mod.resolve_whisper_path()
    assert str(excinfo.value) == NOT_INSTALLED

    monkeypatch.setattr(stt_mod, "_whisper_dependencies_installed", lambda: True)

    def missing_snapshot(*args, **kwargs):
        raise RuntimeError("no local snapshot")

    monkeypatch.setattr(stt_mod, "snapshot_download", missing_snapshot)
    with pytest.raises(stt_mod.ModelMissingError) as excinfo:
        stt_mod.resolve_whisper_path()
    assert str(excinfo.value) == "whisper model is not downloaded"


def test_whisper_status_distinguishes_not_installed(tmp_path, monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a, **k: None)
    assert providers_mod.whisper_status() == "not_installed"

    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a, **k: SimpleNamespace())
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    assert providers_mod.whisper_status() != "not_installed"

    js = seg(read_web("app.js"), "function refreshLocalDots()", "/* ---------- Brain section")
    assert "not_installed" in js
    # The status dot stays short; the fix is spelled out once, in the download box.
    assert '"Not installed"' in js
    assert WEB_NOT_INSTALLED in seg(read_web("app.js"), "async function refreshWhisperDownload()", "async function startWhisperDownload()")
    assert '"Not downloaded"' in js


def test_readme_local_whisper_section():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = seg(readme, "## Local Whisper", "## Project layout")
    # CD Lite is not on PyPI: a pip hint by package name would install a stranger's package.
    assert "install.bat --voice" in section and "./install.sh --voice" in section and "--voice-gpu" in section
    assert 'pip install "cd-lite' not in section


# ---------- 2. Reconnect token refresh ----------

def test_reconnect_refreshes_token_after_rejection():
    js = read_web("app.js")
    assert 'let TOKEN = document.querySelector' in js
    refresh = seg(js, "async function refreshToken()", "function connect()")
    assert 'fetch("/"' in refresh
    assert "DOMParser" in refresh
    assert 'meta[name="cdlite-token"]' in refresh
    assert "TOKEN = fresh" in refresh

    connect_seg = seg(js, "function connect()", "function cancelReply()")
    assert "consecutiveFailedAttempts" in connect_seg
    assert "!opened" in connect_seg
    assert "consecutiveFailedAttempts >= 2" in connect_seg
    assert "refreshToken()" in connect_seg
    assert "Math.min(5000, reconnectDelay * 2)" in connect_seg
    # Conversation and mute state are untouched by a reconnect.
    assert "logEl" not in connect_seg
    assert "micMuted" not in connect_seg
    assert "clearChatHistory" not in connect_seg


def test_fresh_token_is_served_in_index_meta_after_restart(tmp_path):
    persona = tmp_path / "persona.yaml"
    persona.write_text('name: "Ada"\nsystem_prompt: "You are Ada."\ngreeting: "Hi"\n', encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        'llm:\n  base_url: "http://127.0.0.1:8080/v1"\n  model: "m1"\n  temperature: 0.7\n'
        'persona_path: "persona.yaml"\n'
        'memory:\n  db_path: "data/db.sqlite3"\n  recall_k: 5\n'
        'app:\n  llm_provider: "openrouter"\n',
        encoding="utf-8")

    def handler(request):
        return httpx.Response(404, json={})

    def make(token):
        store = SecretStore(data_dir=tmp_path / "secrets-data", backend="memory")
        app = create_app(cfg, secret_store=store, token=token, transport=httpx.MockTransport(handler))
        return TestClient(app, base_url="http://127.0.0.1:8765")

    first = make("token-before-restart")
    second = make("token-after-restart")
    assert 'content="token-before-restart"' in first.get("/").text
    # A restarted server serves a new token at GET /, which refreshToken() reads.
    assert 'content="token-after-restart"' in second.get("/").text


# ---------- 3. Chat ----------

def test_chat_markdown_rendering_is_safe_and_live():
    js = read_web("app.js")
    renderer = seg(js, "function appendInlineMarkdown", "let lastSystemText")
    assert 'el("strong")' in renderer
    assert 'el("em")' in renderer
    assert 'el("code"' in renderer
    assert 'el("pre")' in renderer
    assert '"ul"' in renderer and '"ol"' in renderer
    assert 'el("p")' in renderer
    assert 'el("a"' in renderer
    assert "noopener noreferrer" in renderer
    assert '"_blank"' in renderer
    assert "https?" in renderer
    assert "createTextNode" in renderer
    assert 'el("code", null,' in renderer and 'el("a", null, linkText)' in renderer
    helper = seg(js, "function el(tag, className, text)", "function radioInput")
    assert "node.textContent = text" in helper
    assert ("inner" + "HTML") not in js
    assert "```" in renderer

    handler = seg(js, "function handleSocketMessage", "let consecutiveFailedAttempts")
    # Rendering happens during streaming, replacement and completion.
    assert handler.count("renderMarkdownInto(bubble, assistantText)") >= 3

    css = read_web("app.css")
    assert ".bubble pre" in css and ".bubble code" in css and ".bubble a" in css


def test_enter_cuts_in_and_escape_only_stops():
    js = read_web("app.js")
    send_seg = seg(js, "function sendCurrent()", '$("chatForm").addEventListener')
    assert "cancelReply()" in send_seg
    assert "waitForStreamEnd()" in send_seg
    assert "sendText(text)" in send_seg
    assert send_seg.index("cancelReply()") < send_seg.index("sendText(text)")
    assert "if (!text) return;" in send_seg

    escape_start = js.index('if (event.key !== "Escape") return;')
    escape_seg = js[escape_start:escape_start + 400]
    assert "cancelReply()" in escape_seg
    assert "sendText" not in escape_seg and "sendCurrent" not in escape_seg

    enter_start = js.index('chatInput.addEventListener("keydown"')
    enter_seg = js[enter_start:js.index("document.addEventListener", enter_start)]
    assert 'event.key === "Enter"' in enter_seg
    assert "sendCurrent()" in enter_seg


def test_chat_history_persistence_and_clear_on_setup_again():
    js = read_web("app.js")
    assert 'const CHAT_HISTORY_KEY = "cdlite-chat-history";' in js
    history_seg = seg(js, "function saveChatHistory()", "/* ---------- safe markdown")
    assert "chatHistory.slice(-50)" in history_seg
    assert "localStorage.setItem(CHAT_HISTORY_KEY" in history_seg
    assert "localStorage.getItem(CHAT_HISTORY_KEY" in history_seg
    assert "localStorage.removeItem(CHAT_HISTORY_KEY)" in history_seg
    # Only who said it, what, and when: never keys or settings.
    assert "{ role, text: value, ts: Date.now() }" in history_seg
    assert "renderMarkdownInto(bubble, message.text)" in history_seg

    finish_seg = seg(js, "function finishStream", "function handleSocketMessage")
    assert 'rememberChatMessage("assistant", assistantText)' in finish_seg
    send_seg = seg(js, "function sendText(text)", "function sendCurrent()")
    assert 'rememberChatMessage("user", text)' in send_seg

    init_seg = js[js.index("/* ---------- init ---------- */"):]
    assert init_seg.index("restoreChatHistory();") < init_seg.index("connect();")

    setup_again = js[js.index('$("runSetupAgain").addEventListener'):]
    assert "clearChatHistory()" in setup_again[:500]


# ---------- 4. Setup box ----------

def test_setup_name_enter_acts_like_next():
    js = read_web("app.js")
    enter_start = js.index('event.key !== "Enter" || !nameInput')
    enter_seg = js[enter_start - 200:enter_start + 400]
    assert "setupStep !== 1" in enter_seg
    assert '$("setupNext").click()' in enter_seg


def test_setup_box_scrolls_with_actions_visible():
    css = read_web("app.css")
    setup_css = seg(css, "#setupDialog[open]", ".error-text")
    assert "display: flex" in setup_css
    assert "flex-direction: column" in setup_css
    assert "overflow: hidden" in setup_css
    step_seg = seg(css, "#setupDialog .step-body", ".error-text") if ".step-body" in css[css.index("#setupDialog .step-body"):] else ""
    assert "overflow-y: auto" in step_seg
    assert "min-height: 0" in step_seg
    assert "#setupDialog .dialog-actions" in css
    assert "flex: none" in css[css.index("#setupDialog .dialog-head"):css.index("#setupDialog .step-body")]


def test_saved_key_is_tested_without_blocking_save():
    js = read_web("app.js")
    save_seg = seg(js, "async function saveKeyEntry", "// Flush every typed-but-unsaved key.")
    put_at = save_seg.index("/api/keys/")
    test_at = save_seg.index("/api/test/${encodeURIComponent(entry.providerId)}")
    assert put_at < test_at
    assert '"Key saved and working"' in save_seg
    assert "`Key saved, but ${test.message" in save_seg
    assert "testErr.message" in save_seg
    # The test failure path still returns true: saving is not blocked.
    assert save_seg.rindex("return true;") > test_at


# ---------- 5. Status line names ----------

def test_status_line_always_uses_current_name():
    js = read_web("app.js")
    idle_seg = seg(js, "function idleStageText()", "function setPocketState")
    assert "companionNameValue()" in idle_seg
    assert "is ready" in idle_seg

    sync_seg = seg(js, "function syncCompanionNameUI()", "function collectCompanionName")
    assert "/is ready/" in sync_seg
    assert "/is ready$/" not in sync_seg
    assert "idleStageText()" in sync_seg

    name_seg = seg(js, "function buildNameSection()", "/* ---------- shared test button")
    assert 'nameInput.addEventListener("input"' in name_seg
    assert "syncCompanionNameUI()" in name_seg

    assert "CD is ready" not in js
