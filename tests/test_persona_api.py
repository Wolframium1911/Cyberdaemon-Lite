"""Persona save accepts a JSON object and rejects a JSON string."""
from __future__ import annotations
import json
import shutil
from pathlib import Path
import httpx
from fastapi.testclient import TestClient
from cdlite.persona import load_persona
from cdlite.secrets import SecretStore
from cdlite.server.app import create_app

TOKEN = "test-token-123"
AUTH = {"X-CDLite-Token": TOKEN}
ROOT = Path(__file__).resolve().parents[1]
REPO_PERSONA = ROOT / "personas" / "sample.yaml"


def make_client(tmp_path):
    persona = tmp_path / "persona.yaml"
    shutil.copyfile(REPO_PERSONA, persona)
    cfg = tmp_path / "config.yaml"
    persona_path = str(persona).replace("\\", "/")
    cfg.write_text(
        'llm:\n  base_url: "http://127.0.0.1:8080/v1"\n  model: "m1"\n  temperature: 0.7\n'
        f'persona_path: "{persona_path}"\n'
        'memory:\n  db_path: "data/db.sqlite3"\n  recall_k: 5\n',
        encoding="utf-8")
    store = SecretStore(data_dir=tmp_path / "secrets-data", backend="memory")
    app = create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(lambda request: httpx.Response(404, json={})))
    return TestClient(app, base_url="http://127.0.0.1:8765"), persona


def test_persona_put_with_object_body_works(tmp_path):
    client, persona = make_client(tmp_path)
    repo_before = REPO_PERSONA.read_text(encoding="utf-8")
    resp = client.put("/api/persona", json={
        "name": "Nova",
        "system_prompt": "You are Nova.",
        "greeting": "Hello. I am Nova.",
        "style": ["Be brief."],
    }, headers=AUTH)
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    saved = load_persona(persona)
    assert saved.name == "Nova"
    assert saved.system_prompt == "You are Nova."
    assert saved.greeting == "Hello. I am Nova."
    assert saved.style == ["Be brief."]
    got = client.get("/api/persona")
    assert got.status_code == 200
    assert got.json()["name"] == "Nova"
    assert str(persona) == got.json()["path"]
    assert REPO_PERSONA.read_text(encoding="utf-8") == repo_before


def test_persona_put_with_string_body_rejected(tmp_path):
    client, persona = make_client(tmp_path)
    before = persona.read_text(encoding="utf-8")
    payload = {
        "name": "Nova",
        "system_prompt": "You are Nova.",
        "greeting": "Hello. I am Nova.",
        "style": ["Be brief."],
    }
    resp = client.put("/api/persona", json=json.dumps(payload), headers=AUTH)
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Persona data must be an object."
    assert persona.read_text(encoding="utf-8") == before
