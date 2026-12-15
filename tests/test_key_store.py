"""API key persistence across instances/restarts, masked status, delete.

Dummy keys only. DPAPI-backed tests run on Windows, where the default
SecretStore backend is persistent.
"""
from __future__ import annotations
import sys
from pathlib import Path
import httpx, pytest
from fastapi.testclient import TestClient
from cdlite.secrets import SecretStore
from cdlite.server.app import create_app

TOKEN = "test-token-123"
DUMMY = "sk-dummy-overhaul-9876"
ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "cdlite" / "web"
WIN = sys.platform.startswith("win")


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


def auth():
    return {"X-CDLite-Token": TOKEN}


def make_app(cfg, data_dir):
    store = SecretStore(data_dir=data_dir)
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={})
    return TestClient(create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(handler)), base_url="http://127.0.0.1:8765"), store


@pytest.mark.skipif(not WIN, reason="DPAPI is Windows only")
def test_dpapi_persists_across_new_instances_no_plaintext_then_delete(tmp_path):
    data_dir = tmp_path / "data"
    first = SecretStore(data_dir=data_dir)
    assert first.backend == "dpapi" and first.persistent is True
    first.set("openrouter", DUMMY)
    blob = data_dir / "secrets" / "openrouter.bin"
    assert blob.is_file(), "DPAPI blob must exist on disk"
    assert DUMMY.encode() not in blob.read_bytes(), "key must never be plaintext on disk"
    # Restart simulation: a brand-new store instance over the same data dir.
    second = SecretStore(data_dir=data_dir)
    assert second.get("openrouter") == DUMMY
    masked = second.status("openrouter")
    assert masked == {"set": True, "last4": "9876"}
    assert DUMMY not in str(masked)
    second.delete("openrouter")
    assert not blob.exists()
    third = SecretStore(data_dir=data_dir)
    assert third.get("openrouter") is None
    assert third.status("openrouter") == {"set": False, "last4": None}


@pytest.mark.skipif(not WIN, reason="DPAPI is Windows only")
def test_http_key_survives_new_app_instance_and_delete_removes_it(tmp_path):
    cfg = write_config(tmp_path)
    data_dir = tmp_path / "data"
    client1, _ = make_app(cfg, data_dir)
    resp = client1.put("/api/keys/openrouter", json={"key": DUMMY}, headers=auth())
    assert resp.status_code == 200 and resp.json() == {"set": True, "last4": "9876"}
    assert DUMMY not in resp.text
    assert DUMMY not in cfg.read_text(encoding="utf-8")
    # Restart simulation: new app + new store instance, same data dir.
    client2, _ = make_app(cfg, data_dir)
    listed = client2.get("/api/providers")
    by_id = {p["id"]: p for p in listed.json()["providers"]}
    assert by_id["openrouter"]["key"]["set"] is True
    assert by_id["openrouter"]["key"]["last4"] == "9876"
    assert by_id["openrouter"]["key"]["persistent"] is True
    assert DUMMY not in listed.text
    gone = client2.delete("/api/keys/openrouter", headers=auth())
    assert gone.status_code == 200 and gone.json() == {"set": False, "last4": None}
    client3, _ = make_app(cfg, data_dir)
    by_id = {p["id"]: p for p in client3.get("/api/providers").json()["providers"]}
    assert by_id["openrouter"]["key"] == {"set": False, "last4": None, "persistent": True}


def test_openai_alias_put_then_delete_via_canonical_id(tmp_path):
    cfg = write_config(tmp_path)
    store = SecretStore(data_dir=tmp_path / "mem", backend="memory")
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={})
    client = TestClient(create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(handler)), base_url="http://127.0.0.1:8765")
    saved = client.put("/api/keys/openai_tts", json={"key": DUMMY}, headers=auth())
    assert saved.status_code == 200 and saved.json() == {"set": True, "last4": "9876"}
    by_id = {p["id"]: p for p in client.get("/api/providers").json()["providers"]}
    assert by_id["openai"]["key"]["set"] is True and by_id["openai_tts"]["key"]["set"] is True
    removed = client.delete("/api/keys/openai", headers=auth())
    assert removed.json() == {"set": False, "last4": None}
    by_id = {p["id"]: p for p in client.get("/api/providers").json()["providers"]}
    assert by_id["openai"]["key"]["set"] is False and by_id["openai_tts"]["key"]["set"] is False


def test_app_js_flushes_typed_keys_on_finish_save_and_test():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "async function savePendingKeys()" in js
    # Finish (onboarding step 3) and Save changes must flush typed keys first.
    assert js.index("async function savePendingKeys()") < js.index("function openSetup")
    finish = js[js.index('$("setupNext")'):]
    assert "savePendingKeys()" in finish[:1200]
    settings_save = js[js.index('$("settingsSave")'):]
    assert "savePendingKeys()" in settings_save[:1200]
    test_helper = js[js.index("async function runTest("):js.index("async function runTest(") + 800]
    assert "savePendingKeys()" in test_helper
    # Same discard pattern on the other exits from a key-entry step:
    # Skip on step 3 and "Run setup again" from Settings must flush too.
    skip_start = js.index('$("setupSkip").addEventListener')
    skip = js[skip_start:js.index('$("setupNext").addEventListener')]
    assert "savePendingKeys()" in skip
    run_setup = js[js.index('$("runSetupAgain")'):]
    assert "savePendingKeys()" in run_setup[:400]


def test_index_html_call_bar_and_chat_toggle_present():
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    for element_id in ("micMuteBtn", "shareBtn", "endCallBtn", "chatToggleBtn", "chatPanel", "sharePreview"):
        assert f'id="{element_id}"' in html, element_id
    assert 'aria-label="End call"' in html
    assert 'id="chatPanel"' in html and "aria-expanded" in html


def test_app_js_call_controls_wired():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    for token in ("micMuteBtn", "toggleMicMute", "shareBtn", "getDisplayMedia", "endCallBtn", "function endCall(", "chatToggleBtn", "chat-collapsed"):
        assert token in js, token


def _contrast(fg: str, bg: str) -> float:
    def lum(value: str) -> float:
        channels = [int(value[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    hi, lo = sorted((lum(fg), lum(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_css_end_call_and_speaker_off_meet_wcag_aa():
    css = (WEB_DIR / "app.css").read_text(encoding="utf-8")
    import re
    danger = re.search(r"--danger:\s*(#[0-9a-fA-F]{6})", css).group(1)
    danger_hover = re.search(r"--danger-hover:\s*(#[0-9a-fA-F]{6})", css).group(1)
    # End call is white text on the danger fill, normal and hover.
    assert _contrast("#ffffff", danger) >= 4.5
    assert _contrast("#ffffff", danger_hover) >= 4.5
    assert ".call-btn.danger" in css and "var(--danger-hover)" in css
    # Speaker-off must not dim the muted label below AA with an opacity rule.
    assert '#speakerBtn[aria-pressed="false"]' not in css
    muted = re.search(r"--muted:\s*(#[0-9a-fA-F]{6})", css).group(1)
    assert _contrast(muted, "#0d0202") >= 4.5


def test_pyproject_package_data_includes_every_web_module():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    for module in sorted(WEB_DIR.glob("*.js")):
        assert f'"{module.name}"' in pyproject, module.name
