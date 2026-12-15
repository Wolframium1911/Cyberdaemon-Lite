"""Secret store, provider catalog, settings, server, WebSocket."""
from __future__ import annotations
import asyncio, json, logging, sys
from pathlib import Path
import httpx, pytest, yaml
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from cdlite import __main__ as main_module
from cdlite.doctor import run_doctor
from cdlite.secrets import SecretStore, redact
from cdlite.server.app import create_app
from cdlite.settings import load_settings, save_settings

TOKEN = "test-token-123"
SECRET = "sk-secret-wxyz9876"
ROOT = Path(__file__).resolve().parents[1]
WS_HEADERS = {"Host": "127.0.0.1:8765"}


def write_config(tmp_path, app_section='app:\n  llm_provider: "openrouter"\n'):
    persona = tmp_path / "persona.yaml"
    persona.write_text('name: "Ada"\nsystem_prompt: "You are Ada."\ngreeting: "Hi"\n', encoding="utf-8")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        'llm:\n  base_url: "http://127.0.0.1:8080/v1"\n  model: "m1"\n  temperature: 0.7\n'
        'persona_path: "persona.yaml"\n'
        'memory:\n  db_path: "data/db.sqlite3"\n  recall_k: 5\n' + app_section,
        encoding="utf-8")
    return cfg


def sse(chunks):
    lines = []
    for chunk in chunks:
        lines.append("data: " + json.dumps({"choices": [{"delta": {"content": chunk}}]}) + "\n\n")
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


def make_handler(captured, *, ollama_up=False, stream_chunks=("Hello",), chat_status=200, slow_first=False):
    state = {"chat_calls": 0}

    async def slow_stream():
        yield ("data: " + json.dumps({"choices": [{"delta": {"content": "First"}}]}) + "\n\n").encode()
        await asyncio.sleep(30)
        yield ("data: " + json.dumps({"choices": [{"delta": {"content": "Late"}}]}) + "\n\n").encode()

    def handler(request: httpx.Request) -> httpx.Response:
        captured.setdefault("requests", []).append(request)
        url, path = request.url, request.url.path
        auth = request.headers.get("authorization", "")
        if path.endswith("/api/tags"):
            if ollama_up:
                return httpx.Response(200, json={"models": [{"name": "ollama-model"}]})
            raise httpx.ConnectError("refused", request=request)
        if url.port in (1234, 8880) or (url.port == 8080 and path.endswith("/models")):
            raise httpx.ConnectError("refused", request=request)
        if "api.fish.audio" in str(url):
            captured["fish_payload"] = json.loads(request.content or b"{}")
            captured.setdefault("fish_requests", []).append(request)
            return httpx.Response(200, content=b"fake-audio")
        if path.endswith("/audio/speech"):
            captured["speech_payload"] = json.loads(request.content or b"{}")
            return httpx.Response(200, content=b"fake-audio")
        if path.endswith("/chat/completions"):
            state["chat_calls"] += 1
            captured.setdefault("chat_bodies", []).append(json.loads(request.content or b"{}"))
            if chat_status == 401:
                return httpx.Response(401, json={"error": f"bad key {auth}"})
            if slow_first and state["chat_calls"] == 1:
                return httpx.Response(200, content=slow_stream(), headers={"Content-Type": "text/event-stream"})
            return httpx.Response(200, content=sse(stream_chunks), headers={"Content-Type": "text/event-stream"})
        if path.endswith("/models"):
            if "openrouter" in str(url):
                if "bad-secret" in auth:
                    return httpx.Response(401, json={"error": f"no: {auth}"})
                return httpx.Response(200, json={"data": [{"id": "a:free"}, {"id": "b:paid"}, {"id": "c:free"}]})
            return httpx.Response(200, json={"data": [{"id": "stub-model"}]})
        return httpx.Response(404, json={})

    return handler


def make_client(tmp_path, handler=None, *, app_section='app:\n  llm_provider: "openrouter"\n'):
    cfg = write_config(tmp_path, app_section)
    store = SecretStore(data_dir=tmp_path / "secrets-data", backend="memory")
    captured: dict = {}
    app = create_app(cfg, secret_store=store, token=TOKEN, transport=httpx.MockTransport(handler or make_handler(captured)))
    return TestClient(app, base_url="http://127.0.0.1:8765"), cfg, store, captured


def auth_headers():
    return {"X-CDLite-Token": TOKEN}


def test_memory_store_bearer_strip_redact_and_log_filter(tmp_path, caplog):
    store = SecretStore(data_dir=tmp_path / "s", backend="memory")
    assert store.persistent is False
    store.set("openrouter", f"  Bearer {SECRET}  ")
    assert store.get("openrouter") == SECRET
    assert store.status("openrouter") == {"set": True, "last4": "9876"}
    assert store.redact(f"leak {SECRET} ok") == "leak [redacted] ok"
    assert redact(f"Bearer {SECRET}") == "Bearer [redacted]"
    with caplog.at_level(logging.INFO, logger="cdlite.step1"):
        logging.getLogger("cdlite.step1").info("the key is %s", SECRET)
    assert SECRET not in caplog.text and "[redacted]" in caplog.text
    store.delete("openrouter")
    assert store.status("openrouter") == {"set": False, "last4": None}


def test_key_validation_rejects_empty_and_spaces():
    store = SecretStore(backend="memory")
    for bad in ("", "   ", "has space", "line\nbreak", "Bearer "):
        with pytest.raises(ValueError):
            store.set("openai", bad)
    assert store.status("openai")["set"] is False


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="DPAPI is Windows only")
def test_dpapi_round_trip_and_env_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CDLITE_DATA_DIR", str(tmp_path / "appdata"))
    store = SecretStore()
    assert store.backend == "dpapi" and store.persistent is True
    store.set("openrouter", SECRET)
    blob = tmp_path / "appdata" / "secrets" / "openrouter.bin"
    assert blob.is_file() and SECRET.encode() not in blob.read_bytes()
    again = SecretStore()
    assert again.get("openrouter") == SECRET
    assert again.status("openai_tts") == {"set": False, "last4": None}
    again.set("openai", SECRET)
    assert again.status("openai_tts")["set"] is True  # shared OpenAI key
    again.delete("openrouter")
    assert again.get("openrouter") is None


def test_placeholder_page_has_token_and_no_cors(tmp_path):
    client, *_ = make_client(tmp_path)
    resp = client.get("/")
    assert "Cyberdaemon server is running" in resp.text
    assert f'<meta name="cdlite-token" content="{TOKEN}">' in resp.text
    assert "access-control-allow-origin" not in resp.headers


def test_foreign_host_421_and_missing_token_403(tmp_path):
    client, *_ = make_client(tmp_path)
    resp = client.get("/", headers={"Host": "evil.example.com"})
    assert resp.status_code == 421 and resp.text == "Misdirected request."
    assert client.put("/api/keys/openrouter", json={"key": SECRET}).status_code == 403
    assert client.put("/api/settings", json={"duplex": "full"}).status_code == 403
    assert client.post("/api/test/openrouter").status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws", headers=WS_HEADERS) as ws:
            ws.receive_json()
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/ws?token={TOKEN}", headers={"Host": "evil.example.com"}) as ws:
            ws.receive_json()


def test_providers_catalog_key_status_and_no_leak(tmp_path):
    client, cfg, store, _ = make_client(tmp_path)
    resp = client.put("/api/keys/openai", json={"key": f"Bearer {SECRET}"}, headers=auth_headers())
    assert resp.status_code == 200 and resp.json() == {"set": True, "last4": "9876"}
    assert SECRET not in resp.text
    data = client.get("/api/providers").json()["providers"]
    by_id = {p["id"]: p for p in data}
    assert by_id["ollama"]["base_url"] == "http://127.0.0.1:11434/v1" and by_id["ollama"]["badge"] == "Local"
    assert by_id["openrouter"]["key_url"] == "https://openrouter.ai/keys"
    assert by_id["openrouter"]["key"] == {"set": False, "last4": None, "persistent": False}
    assert by_id["openai_tts"]["key"] == {"set": True, "last4": "9876", "persistent": False}
    assert by_id["openai_stt"]["key"]["set"] is True and by_id["openai_stt"]["key"]["persistent"] is False
    assert by_id["fish"]["models"] == ["s3-pro-free", "s2.1-pro-free", "s3-pro", "s2.1-pro"]
    assert "available" in by_id["kokoro"]
    assert SECRET not in client.get("/api/providers").text
    assert SECRET not in cfg.read_text(encoding="utf-8")


def test_openrouter_free_only_filter_and_headers(tmp_path):
    client, cfg, store, captured = make_client(tmp_path)
    store.set("openrouter", SECRET)
    assert client.get("/api/models?provider=openrouter").json()["models"] == ["a:free", "c:free"]
    req = [r for r in captured["requests"] if "openrouter" in str(r.url)][-1]
    assert req.headers["http-referer"] == "http://localhost" and req.headers["x-title"] == "CD Lite"
    client.put("/api/settings", json={"openrouter_free_only": False}, headers=auth_headers())
    assert client.get("/api/models?provider=openrouter").json()["models"] == ["a:free", "b:paid", "c:free"]


def test_local_detect_one_up_others_down(tmp_path):
    captured: dict = {}
    client, *_ = make_client(tmp_path, make_handler(captured, ollama_up=True))
    detected = client.get("/api/local/detect").json()
    assert detected["ollama"] is True
    assert detected["lmstudio"] is False and detected["llamacpp"] is False and detected["kokoro"] is False
    by_id = {p["id"]: p for p in client.get("/api/providers").json()["providers"]}
    assert by_id["ollama"]["available"] is True and by_id["lmstudio"]["available"] is False
    assert client.get("/api/models?provider=ollama").json()["models"] == ["ollama-model"]


def test_test_endpoint_rejected_key_message_has_no_secret(tmp_path, caplog):
    client, cfg, store, _ = make_client(tmp_path)
    store.set("openrouter", "bad-secret-9999")
    with caplog.at_level(logging.INFO, logger="cdlite.server"):
        resp = client.post("/api/test/openrouter", headers=auth_headers())
    body = resp.json()
    assert body["ok"] is False
    assert body["message"] == "OpenRouter rejected the key. Paste a new one from openrouter.ai/keys."
    assert "bad-secret" not in resp.text and "bad-secret" not in caplog.text
    assert "bad-secret-9999" not in cfg.read_text(encoding="utf-8")


def test_test_endpoint_fish_free_model_uses_balanced_latency(tmp_path):
    captured: dict = {}
    client, cfg, store, _ = make_client(tmp_path, make_handler(captured))
    store.set("fish", SECRET)
    resp = client.post("/api/test/fish", headers=auth_headers())
    assert resp.json()["ok"] is True
    assert captured["fish_payload"]["text"] == "Hi"
    # Like /api/tts, the model travels in the header, not the body.
    assert "model" not in captured["fish_payload"]
    (fish_request,) = captured["fish_requests"]
    assert fish_request.headers["model"] == "s3-pro-free"
    assert captured["fish_payload"]["latency"] == "balanced"
    assert SECRET not in resp.text and SECRET not in cfg.read_text(encoding="utf-8")


def test_test_endpoint_openai_tts_speech(tmp_path):
    captured: dict = {}
    client, cfg, store, _ = make_client(tmp_path, make_handler(captured))
    store.set("openai", SECRET)
    resp = client.post("/api/test/openai_tts", headers=auth_headers())
    assert resp.json()["ok"] is True
    assert captured["speech_payload"]["input"] == "Hi"
    assert captured["speech_payload"]["voice"] == "alloy"
    assert SECRET not in resp.text


def test_settings_reject_unknown_and_atomic_write(tmp_path):
    client, cfg, store, _ = make_client(tmp_path)
    bad = client.put("/api/settings", json={"llm_provider": "nope"}, headers=auth_headers())
    assert bad.status_code == 400 and "Unknown llm_provider" in bad.json()["detail"]
    bad_kind = client.put("/api/settings", json={"llm_provider": "fish"}, headers=auth_headers())
    assert bad_kind.status_code == 400
    defaults = client.get("/api/settings").json()
    assert defaults["openrouter_free_only"] is True and defaults["duplex"] == "full" and defaults["onboarded"] is False
    ok = client.put("/api/settings", json={"llm_provider": "llamacpp", "duplex": "full", "onboarded": True}, headers=auth_headers())
    assert ok.status_code == 200 and ok.json()["duplex"] == "full"
    text = cfg.read_text(encoding="utf-8")
    assert "http://127.0.0.1:8080/v1" in text  # old llm section preserved
    assert yaml.safe_load(text)["app"]["llm_provider"] == "llamacpp"
    assert not list(tmp_path.glob("*.tmp")) and not list(tmp_path.glob("config.yaml.*.tmp"))
    direct = save_settings(cfg, {"tts_provider": "kokoro", "tts_voice": "af_heart"})
    assert direct.tts_provider == "kokoro" and load_settings(cfg).tts_voice == "af_heart"


def test_delete_key_endpoint(tmp_path):
    client, cfg, store, _ = make_client(tmp_path)
    client.put("/api/keys/openrouter", json={"key": SECRET}, headers=auth_headers())
    assert store.status("openrouter")["set"] is True
    resp = client.delete("/api/keys/openrouter", headers=auth_headers())
    assert resp.json() == {"set": False, "last4": None}
    assert store.get("openrouter") is None


def ws_client(tmp_path, handler, app_section):
    client, cfg, store, captured = make_client(tmp_path, handler, app_section=app_section)
    return client, cfg, captured


def test_streaming_deltas_done_memory_and_audit(tmp_path):
    captured: dict = {}
    app_section = 'app:\n  llm_provider: "llamacpp"\n  llm_model: "stub-model"\n'
    client, cfg, _ = ws_client(tmp_path, make_handler(captured, stream_chunks=("Hel", "lo")), app_section)
    with client.websocket_connect(f"/ws?token={TOKEN}", headers=WS_HEADERS) as ws:
        ws.send_json({"type": "user_text", "text": "hello"})
        assert ws.receive_json() == {"type": "delta", "text": "Hel"}
        assert ws.receive_json() == {"type": "delta", "text": "lo"}
        assert ws.receive_json() == {"type": "done", "text": "Hello"}
    assert captured["chat_bodies"][0]["stream"] is True
    import sqlite3
    rows = sqlite3.connect(tmp_path / "data" / "db.sqlite3").execute("SELECT role, text FROM turns ORDER BY id").fetchall()
    assert rows == [("user", "hello"), ("assistant", "Hello")]
    audit = json.loads((tmp_path / "logs" / "turns.jsonl").read_text(encoding="utf-8").strip())
    assert audit["guard_reason"] is None and audit["allowed"] is True


def test_guard_replace_before_done(tmp_path):
    captured: dict = {}
    app_section = 'app:\n  llm_provider: "llamacpp"\n  llm_model: "stub-model"\n'
    client, cfg, _ = ws_client(tmp_path, make_handler(captured, stream_chunks=("I just saved that note for you.",)), app_section)
    with client.websocket_connect(f"/ws?token={TOKEN}", headers=WS_HEADERS) as ws:
        ws.send_json({"type": "user_text", "text": "remember this"})
        assert ws.receive_json()["type"] == "delta"
        replaced = ws.receive_json()
        assert replaced["type"] == "replace" and "have not completed" in replaced["text"]
        assert ws.receive_json() == {"type": "done", "text": replaced["text"]}


def test_cancel_mid_stream_then_next_turn_works(tmp_path):
    captured: dict = {}
    app_section = 'app:\n  llm_provider: "llamacpp"\n  llm_model: "stub-model"\n'
    client, cfg, _ = ws_client(tmp_path, make_handler(captured, stream_chunks=("Again",), slow_first=True), app_section)
    with client.websocket_connect(f"/ws?token={TOKEN}", headers=WS_HEADERS) as ws:
        ws.send_json({"type": "user_text", "text": "slow please"})
        assert ws.receive_json() == {"type": "delta", "text": "First"}
        ws.send_json({"type": "cancel"})
        assert ws.receive_json() == {"type": "cancelled"}
        ws.send_json({"type": "user_text", "text": "again"})
        assert ws.receive_json() == {"type": "delta", "text": "Again"}
        assert ws.receive_json() == {"type": "done", "text": "Again"}


def test_ws_upstream_401_friendly_error_no_secret(tmp_path):
    captured: dict = {}
    app_section = 'app:\n  llm_provider: "openrouter"\n  llm_model: "a:free"\n'
    client, cfg, store, _ = make_client(tmp_path, make_handler(captured, chat_status=401), app_section=app_section)
    store.set("openrouter", "bad-secret-4242")
    with client.websocket_connect(f"/ws?token={TOKEN}", headers=WS_HEADERS) as ws:
        ws.send_json({"type": "user_text", "text": "hi"})
        msg = ws.receive_json()
    assert msg["type"] == "error"
    assert msg["message"] == "OpenRouter rejected the key. Paste a new one from openrouter.ai/keys."
    assert "bad-secret" not in msg["message"]


def test_doctor_provider_lines(tmp_path, monkeypatch, capsys):
    data_dir = tmp_path / "doctor-data"
    monkeypatch.setenv("CDLITE_DATA_DIR", str(data_dir))
    store = SecretStore()
    if not store.persistent:  # doctor reads keys from another store instance
        pytest.skip("no persistent key store here (no DPAPI, no usable keyring)")
    store.set("openrouter", SECRET)
    store.set("openai", SECRET)
    cfg = write_config(tmp_path, 'app:\n  llm_provider: "openrouter"\n  tts_provider: "none"\n  stt_provider: "openai_stt"\n')

    class Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"data":[{"id":"m1"}]}'

    rc = run_doctor(cfg, opener=lambda request, timeout=None: Resp())
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "OpenRouter: key is saved." in out
    assert "None (text only):" in out
    assert "OpenAI STT: key is saved." in out
    assert SECRET not in out


def test_serve_cli_dispatch(monkeypatch):
    seen = {}
    import cdlite.server.app as server_app
    monkeypatch.setattr(server_app, "serve", lambda port, config_path, open_browser: seen.update(port=port, config_path=config_path, open_browser=open_browser))
    assert main_module.main(["serve", "--port", "8877", "--open"]) == 0
    assert seen == {"port": 8877, "config_path": "config.yaml", "open_browser": True}


def test_start_scripts_run_serve():
    assert "cd-lite.exe serve --open" in (ROOT / "start.bat").read_text(encoding="utf-8")
    assert "cd-lite serve --open" in (ROOT / "start.sh").read_text(encoding="utf-8")


def test_doctor_says_when_keys_live_in_memory_only(tmp_path, monkeypatch, capsys):
    import cdlite.secrets as secrets_mod
    real = secrets_mod.SecretStore
    monkeypatch.setattr(secrets_mod, "SecretStore", lambda *a, **k: real(tmp_path / "mem", backend="memory"))
    cfg = write_config(tmp_path, 'app:\n  llm_provider: "openrouter"\n  tts_provider: "none"\n  stt_provider: "openai_stt"\n')

    class Resp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"data":[{"id":"m1"}]}'

    assert run_doctor(cfg, opener=lambda request, timeout=None: Resp()) == 1
    out = capsys.readouterr().out
    assert "OpenRouter: keys can only be kept in memory on this system" in out
    assert 'pip install "cd-lite[keyring]"' in out


def test_stream_turn_catches_asyncio_timeout_on_every_python():
    # Before 3.11, asyncio.wait_for raises asyncio.TimeoutError, which is not
    # the builtin TimeoutError: catching the builtin crashed the chat on 3.10.
    src = (Path(__file__).resolve().parents[1] / "cdlite" / "server" / "app.py").read_text(encoding="utf-8")
    assert "except asyncio.TimeoutError:" in src
    assert "except TimeoutError:" not in src
