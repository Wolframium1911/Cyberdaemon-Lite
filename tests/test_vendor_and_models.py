"""Vendored three.js/three-vrm, import map, /api/models fallback."""
from __future__ import annotations
from pathlib import Path
import httpx
from fastapi.testclient import TestClient
from cdlite.secrets import SecretStore
from cdlite.server.app import create_app

TOKEN = "test-token-123"
ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "cdlite" / "web"
VENDOR = WEB_DIR / "vendor"

VENDOR_FILES = [
    "three.module.min.js",
    "three.core.min.js",
    "three-vrm.module.min.js",
    "addons/loaders/GLTFLoader.js",
    "addons/utils/BufferGeometryUtils.js",
    "addons/utils/SkeletonUtils.js",
    "LICENSE-three.txt",
    "LICENSE-three-vrm.txt",
    "README.md",
]


def make_client(tmp_path, handler=None):
    persona = tmp_path / "persona.yaml"
    persona.write_text('name: "Ada"\nsystem_prompt: "You are Ada."\ngreeting: "Hi"\n', encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        'llm:\n  base_url: "http://127.0.0.1:8080/v1"\n  model: "m1"\n  temperature: 0.7\n'
        'persona_path: "persona.yaml"\n'
        'memory:\n  db_path: "data/db.sqlite3"\n  recall_k: 5\n'
        'app:\n  llm_provider: "ollama"\n',
        encoding="utf-8")
    if handler is None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("no provider there", request=request)
    store = SecretStore(data_dir=tmp_path / "secrets-data", backend="memory")
    app = create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(handler))
    return TestClient(app, base_url="http://127.0.0.1:8765"), app


def test_vendor_files_present(tmp_path):
    for name in VENDOR_FILES:
        path = VENDOR / name
        assert path.is_file(), name
        assert path.stat().st_size > 0, name
    assert "MIT" in (VENDOR / "LICENSE-three.txt").read_text(encoding="utf-8", errors="replace")
    assert "MIT" in (VENDOR / "LICENSE-three-vrm.txt").read_text(encoding="utf-8", errors="replace")
    readme = (VENDOR / "README.md").read_text(encoding="utf-8")
    assert "three 0.185.1" in readme and "three-vrm 3.5.5" in readme and "MIT" in readme


def test_vendor_served_with_javascript_content_types(tmp_path):
    client, _ = make_client(tmp_path)
    for name in VENDOR_FILES:
        if not name.endswith(".js"):
            continue
        resp = client.get(f"/static/vendor/{name}")
        assert resp.status_code == 200, name
        assert "javascript" in resp.headers["content-type"], (name, resp.headers["content-type"])
        assert resp.content == (VENDOR / name).read_bytes(), name
    avatar = client.get("/static/avatar.js")
    assert avatar.status_code == 200 and "javascript" in avatar.headers["content-type"]
    assert avatar.content == (WEB_DIR / "avatar.js").read_bytes()


def test_import_map_and_favicon_in_index(tmp_path):
    client, _ = make_client(tmp_path)
    page = client.get("/").text
    assert '"three":"/static/vendor/three.module.min.js"' in page.replace(" ", "")
    assert '"three/addons/":"/static/vendor/addons/"' in page.replace(" ", "")
    assert 'type="importmap"' in page
    assert 'rel="icon"' in page and "data:image/svg+xml" in page


def test_package_data_includes_vendor():
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "vendor/**" in text
    assert "avatar.js" in text


def test_models_unreachable_provider_returns_200_empty(tmp_path):
    client, _ = make_client(tmp_path)
    resp = client.get("/api/models?provider=ollama")
    assert resp.status_code == 200
    body = resp.json()
    assert body["models"] == []
    assert body["message"]


def test_no_inner_html_in_web_files():
    for path in sorted(WEB_DIR.rglob("*")):
        if path.is_file() and path.suffix in (".js", ".html"):
            assert "inner" + "HTML" not in path.read_text(encoding="utf-8", errors="replace"), path


def test_no_vrm_upload_endpoint(tmp_path):
    client, app = make_client(tmp_path)
    routes = [getattr(r, "path", "") for r in app.routes]
    for route in routes:
        lowered = route.lower()
        assert "upload" not in lowered and "vrm" not in lowered and "avatar" not in lowered, route
    for path in ("/api/avatar", "/api/vrm", "/api/upload"):
        resp = client.post(path, json={})
        assert resp.status_code in (403, 404, 405), (path, resp.status_code)


def test_avatar_frontend_wiring():
    avatar = (WEB_DIR / "avatar.js").read_text(encoding="utf-8")
    assert "export async function loadVrm" in avatar or "export function loadVrm" in avatar
    assert "export function unloadVrm" in avatar
    assert "export function setSpeaking" in avatar and "export function setLevel" in avatar
    assert "VRMLoaderPlugin" in avatar and "rotateVRM0" in avatar
    assert "ResizeObserver" in avatar
    app_js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    assert "indexedDB" in app_js
    assert "Your avatar stays in this browser and is never uploaded." in app_js
    assert "Remove avatar" in app_js and "My VRM" in app_js and "CD face" in app_js
    assert "200 * 1024 * 1024" in app_js
    assert '"glTF"' in app_js
    stage = (WEB_DIR / "stage.js").read_text(encoding="utf-8")
    assert "setAvatarApi" in stage and "vrm-active" in stage
    css = (WEB_DIR / "app.css").read_text(encoding="utf-8")
    assert "vrm-active" in css and "vrm-canvas" in css
