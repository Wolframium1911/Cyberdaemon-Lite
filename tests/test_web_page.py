"""The web page, static assets, and providers key status."""
from __future__ import annotations
from pathlib import Path
import httpx
from fastapi.testclient import TestClient
from cdlite.secrets import SecretStore
from cdlite.server.app import create_app

TOKEN = "test-token-123"
SECRET = "sk-secret-wxyz9876"
WEB_DIR = Path(__file__).resolve().parents[1] / "cdlite" / "web"


def make_client(tmp_path):
    persona = tmp_path / "persona.yaml"
    persona.write_text('name: "Ada"\nsystem_prompt: "You are Ada."\ngreeting: "Hi"\n', encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        'llm:\n  base_url: "http://127.0.0.1:8080/v1"\n  model: "m1"\n  temperature: 0.7\n'
        'persona_path: "persona.yaml"\n'
        'memory:\n  db_path: "data/db.sqlite3"\n  recall_k: 5\n'
        'app:\n  llm_provider: "openrouter"\n',
        encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={})

    store = SecretStore(data_dir=tmp_path / "secrets-data", backend="memory")
    app = create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(handler))
    return TestClient(app, base_url="http://127.0.0.1:8765"), store


def test_index_page_has_token_filled(tmp_path):
    client, _ = make_client(tmp_path)
    resp = client.get("/")
    assert resp.status_code == 200
    assert f'<meta name="cdlite-token" content="{TOKEN}">' in resp.text
    assert "__CDLITE_TOKEN__" not in resp.text
    assert "/static/app.js" in resp.text and "/static/app.css" in resp.text
    assert "/static/cdorganic.png" in resp.text


def test_static_assets_served_with_right_content_types(tmp_path):
    client, _ = make_client(tmp_path)
    js = client.get("/static/app.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    css = client.get("/static/app.css")
    assert css.status_code == 200 and "text/css" in css.headers["content-type"]
    stage = client.get("/static/stage.js")
    assert stage.status_code == 200 and "javascript" in stage.headers["content-type"]
    png = client.get("/static/cdorganic.png")
    assert png.status_code == 200 and png.headers["content-type"] == "image/png"
    assert png.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert png.content == (WEB_DIR / "cdorganic.png").read_bytes()
    # Served bodies match the files on disk.
    assert js.content == (WEB_DIR / "app.js").read_bytes()
    assert css.content == (WEB_DIR / "app.css").read_bytes()


def test_static_traversal_paths_return_404(tmp_path):
    client, _ = make_client(tmp_path)
    for path in (
        "/static/../secrets.py",
        "/static/%2e%2e/secrets.py",
        "/static/%2e%2e%2fsecrets.py",
        "/static/..%2f..%2fpyproject.toml",
        "/static/../server/app.py",
        "/static/missing.js",
    ):
        resp = client.get(path)
        assert resp.status_code == 404, (path, resp.status_code, resp.text[:200])


def test_providers_key_status_includes_persistent(tmp_path):
    client, store = make_client(tmp_path)
    store.set("openai", SECRET)
    resp = client.get("/api/providers")
    assert resp.status_code == 200
    by_id = {p["id"]: p for p in resp.json()["providers"]}
    for provider in by_id.values():
        assert "persistent" in provider["key"]
        assert provider["key"]["persistent"] is False  # memory backend in tests
    assert by_id["openai"]["key"]["set"] is True
    assert SECRET not in resp.text


def test_page_contains_no_key_or_env_text(tmp_path):
    client, _ = make_client(tmp_path)
    page = client.get("/").text
    assert SECRET not in page
    assert ".env" not in page
    assert "sk-secret" not in page
    # The shipped JS must not set model/user text through markup injection.
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    stage_js = (WEB_DIR / "stage.js").read_text(encoding="utf-8")
    assert "inner" + "HTML" not in js and "inner" + "HTML" not in stage_js
    assert "setSpeaking" in stage_js and "setLevel" in stage_js
