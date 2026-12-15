import http.client, io, json, re, socket, sys, threading, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdlite import __main__ as main_module
from cdlite.agent import Agent
from cdlite.config import Config, LLMConfig, MemoryConfig, load_config
from cdlite.doctor import run_doctor
from cdlite.face.server import FaceServer
from cdlite.llm import ChatClient, ChatResult, LLMError
from cdlite.memory import Memory
from cdlite.persona import Persona, load_persona
from cdlite.voice.tts import OpenAITTS

ROOT = Path(__file__).resolve().parent.parent
BASE_URL = "http://127.0.0.1:18080/v1"


class FakeMainAgent:
    def __init__(self, exc=None, face_enabled=False, face_port=8765):
        self.config = SimpleNamespace(
            llm=SimpleNamespace(base_url=BASE_URL, model="fake", timeout_s=7),
            api_key=None,
            memory=SimpleNamespace(recall_k=5),
            voice=SimpleNamespace(stt="none", tts="print", tts_voice="alloy", tts_base_url="", tts_model="tts-1"),
            face=SimpleNamespace(enabled=face_enabled, port=face_port),
        )
        self.llm = SimpleNamespace(base_url=BASE_URL, api_key=None, model="fake", timeout_s=7)
        self.persona = SimpleNamespace(name="Ada", greeting="Hello.")
        self.stt = None
        self.tts = None
        self.exc = exc
        self.turns = []
        self.audits = []
        self.last_turn_id = 7
        self.last_fact_ids = []
        self.last_recalled = []

    def _audit(self, *args, **kwargs):
        self.audits.append((args, kwargs))

    def turn(self, text):
        self.turns.append(text)
        if self.exc is not None:
            raise self.exc
        return SimpleNamespace(text="reply", guard_reason=None, turn_id=7)


def run_once(monkeypatch, agent, text="hello"):
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: agent)
    monkeypatch.delenv("CDLITE_DEBUG", raising=False)
    return main_module.main(["--once", text])


def test_l1_5xx_message_is_first_200_chars():
    def transport(url, headers, body):
        raise urllib.error.HTTPError(url, 503, "down", {}, io.BytesIO(b"x" * 300))
    with pytest.raises(LLMError) as excinfo:
        ChatClient("http://x/v1", "m", transport=transport).complete([])
    assert excinfo.value.status == 503
    assert str(excinfo.value) == "The model server returned an error (status 503): " + "x" * 200


def test_l1_main_5xx_wording_from_legacy_internal_message(monkeypatch, capsys):
    agent = FakeMainAgent(exc=LLMError("LLM request failed with status 500: boom", status=500))
    assert run_once(monkeypatch, agent) == 3
    assert capsys.readouterr().err == "The model server returned an error (status 500): boom\n"


def test_l1_main_connection_failure_keeps_could_not_reach(monkeypatch, capsys):
    agent = FakeMainAgent(exc=LLMError("LLM request failed: [WinError 10061] Connection refused"))
    assert run_once(monkeypatch, agent) == 3
    err = capsys.readouterr().err
    assert err.startswith(f"Could not reach the model at {BASE_URL}:")
    assert "Is the server running?" in err


def test_l1_invalid_json_kind_and_main_wording(monkeypatch, capsys):
    class FakeResponse:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def read(self): return b"not json"
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout=None: FakeResponse())
    with pytest.raises(LLMError) as excinfo:
        ChatClient("http://x/v1", "m").complete([])
    assert excinfo.value.kind == "invalid_json"
    # The CLI prints the L1 sentence for this internal error.
    agent = FakeMainAgent(exc=excinfo.value)
    assert run_once(monkeypatch, agent) == 3
    assert capsys.readouterr().err == "The model server sent a reply that isn't valid JSON.\n"


def test_l1_non_object_message(monkeypatch, capsys):
    def transport(url, headers, body):
        return ["not", "an", "object"]
    with pytest.raises(LLMError) as excinfo:
        ChatClient("http://x/v1", "m", transport=transport).complete([])
    assert str(excinfo.value) == "The model server sent an unexpected reply (not a JSON object)."
    agent = FakeMainAgent(exc=excinfo.value)
    assert run_once(monkeypatch, agent) == 3
    assert capsys.readouterr().err == "The model server sent an unexpected reply (not a JSON object).\n"


class FakeLLM:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []
    def complete(self, messages, tools=None):
        self.calls.append(messages)
        return self.responses.pop(0)


def test_l2_remember_tool_ids_go_in_audit_fact_ids(tmp_path):
    memory = Memory(tmp_path / "data.sqlite3")
    config = Config(llm=LLMConfig(base_url="http://x/v1", model="fake"), memory=MemoryConfig(db_path=":memory:", recall_k=5))
    persona = Persona(name="Ada", system_prompt="You are Ada.")
    audit = tmp_path / "logs" / "turns.jsonl"
    responses = [
        ChatResult(tool_calls=[{"id": "c1", "name": "remember", "arguments": {"text": "Ada likes geology"}}]),
        ChatResult(text="I saved that fact."),
    ]
    agent = Agent(config, persona, memory, FakeLLM(responses), root=tmp_path, audit_log=audit)
    result = agent.turn("remember that Ada likes geology")
    assert result.text == "I saved that fact."
    saved_id = memory.recall("geology", 5)[0].id
    record = json.loads(audit.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert record["fact_ids"] == [saved_id]


@pytest.mark.parametrize("text", ["", "   "])
def test_l3_empty_once_sends_nothing(monkeypatch, capsys, text):
    agent = FakeMainAgent()
    built = []
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: built.append(config_arg) or agent)
    assert main_module.main(["--once", text]) == 2
    captured = capsys.readouterr()
    assert captured.err == "Nothing to send.\n"
    assert captured.out == ""
    assert agent.turns == []
    assert built == []


def test_l4_config_tab_yaml_error(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text("llm:\n\tmodel: x\n", encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        load_config(config_file)
    message = str(excinfo.value)
    assert message == "Could not start CD Lite: config.yaml is not valid YAML (line 2, column 1). Use spaces, not tabs, for indentation."
    assert "found character" not in message


def test_l4_persona_yaml_error_and_main(tmp_path, monkeypatch, capsys):
    persona_file = tmp_path / "persona.yaml"
    persona_file.write_text("name: [unclosed\n", encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        load_persona(persona_file)
    message = str(excinfo.value)
    assert re.search(r"^Could not start CD Lite: persona\.yaml is not valid YAML \(line \d+, column \d+\)\.$", message)
    assert "found character" not in message and "expected" not in message
    config_file = tmp_path / "config.yaml"
    config_file.write_text("llm:\n\tmodel: x\n", encoding="utf-8")
    assert main_module.main(["--config", str(config_file)]) == 2
    captured = capsys.readouterr()
    assert captured.err.strip() == "Could not start CD Lite: config.yaml is not valid YAML (line 2, column 1). Use spaces, not tabs, for indentation."
    assert captured.out == ""


def test_voice_and_face_config_defaults_and_overrides(tmp_path, monkeypatch):
    monkeypatch.delenv("CDLITE_API_KEY", raising=False)
    config_file = tmp_path / "config.yaml"
    config_file.write_text('llm:\n  base_url: "http://llm.example/v1"\n  model: "m"\n', encoding="utf-8")
    config = load_config(config_file)
    assert config.voice.tts_base_url == "http://llm.example/v1"
    assert config.voice.tts_model == "tts-1"
    assert config.face.enabled is False and config.face.port == 8765
    config_file.write_text(
        'llm:\n  base_url: "http://llm.example/v1"\n  model: "m"\n'
        'voice:\n  tts: "openai"\n  tts_base_url: "http://127.0.0.1:8880/v1"\n  tts_model: "kokoro"\n  tts_voice: "af_heart"\n'
        'face:\n  enabled: true\n  port: 9999\n',
        encoding="utf-8",
    )
    config = load_config(config_file)
    assert config.voice.tts_base_url == "http://127.0.0.1:8880/v1"
    assert config.voice.tts_model == "kokoro" and config.voice.tts_voice == "af_heart"
    assert config.face.enabled is True and config.face.port == 9999


def test_tts_fetch_uses_configured_base_and_model():
    seen = {}
    def transport(url, headers, body):
        seen.update(url=url, body=json.loads(body.decode("utf-8")))
        return b"wav-bytes"
    tts = OpenAITTS("http://127.0.0.1:8880/v1", voice="af_heart", model="kokoro", transport=transport)
    assert tts.fetch("hello") == b"wav-bytes"
    assert seen["url"] == "http://127.0.0.1:8880/v1/audio/speech"
    assert seen["body"] == {"model": "kokoro", "voice": "af_heart", "input": "hello", "response_format": "wav"}


class DoctorResponse:
    def __init__(self, payload):
        self.payload = payload
    def __enter__(self): return self
    def __exit__(self, *exc): return False
    def read(self): return json.dumps(self.payload).encode("utf-8")


def doctor_config(tmp_path, extra=""):
    config_file = tmp_path / "config.yaml"
    config_file.write_text('llm:\n  base_url: "http://model.invalid/v1"\n  model: "m1"\n' + extra, encoding="utf-8")
    return config_file


def test_doctor_ok_and_never_prints_key(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("CDLITE_API_KEY", "doctor-secret")
    def opener(request, timeout=None):
        assert timeout == 5
        return DoctorResponse({"data": [{"id": "m1"}]})
    assert run_doctor(doctor_config(tmp_path), opener=opener) == 0
    out = capsys.readouterr().out
    lines = out.strip().splitlines()
    assert len(lines) == 3 and all(line.startswith("OK") for line in lines)
    assert "doctor-secret" not in out


def test_doctor_missing_model_names_at_most_five(tmp_path, capsys):
    models = [{"id": f"other{i}"} for i in range(10)]
    def opener(request, timeout=None):
        return DoctorResponse({"data": models})
    assert run_doctor(doctor_config(tmp_path), opener=opener) == 1
    out = capsys.readouterr().out
    fix_lines = [line for line in out.splitlines() if line.startswith("FIX")]
    assert len(fix_lines) == 1 and "saw: other0, other1, other2, other3, other4" in fix_lines[0]
    assert "other5" not in fix_lines[0]


def test_doctor_tts_and_busy_face_port_are_fix_lines(tmp_path, capsys):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    try:
        def opener(request, timeout=None):
            if "tts.invalid" in request.full_url:
                raise urllib.error.URLError("down")
            return DoctorResponse({"data": [{"id": "m1"}]})
        config_file = doctor_config(tmp_path, 'voice:\n  tts: "openai"\n  tts_base_url: "http://tts.invalid/v1"\nface:\n  enabled: true\n  port: %d\n' % port)
        assert run_doctor(config_file, opener=opener) == 1
    finally:
        sock.close()
    out = capsys.readouterr().out
    assert "FIX  TTS server is not reachable" in out
    assert f"FIX  Port {port} is already in use. Close what uses it or set face.port in config.yaml." in out


def test_doctor_stt_imports_and_input_device(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace())
    fake_sd = SimpleNamespace(query_devices=lambda: [{"max_input_channels": 0}, {"max_input_channels": 2}])
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
    def opener(request, timeout=None):
        return DoctorResponse({"data": [{"id": "m1"}]})
    config_file = doctor_config(tmp_path, 'voice:\n  stt: "faster-whisper"\n')
    assert run_doctor(config_file, opener=opener) == 0
    out = capsys.readouterr().out
    assert "OK   faster-whisper and sounddevice are importable." in out
    assert "OK   At least one audio input device is available." in out
    fake_sd.query_devices = lambda: []
    assert run_doctor(config_file, opener=opener) == 1
    assert "FIX  No audio input device found" in capsys.readouterr().out


def test_doctor_missing_config_and_main_subcommand(tmp_path, monkeypatch, capsys):
    assert run_doctor(tmp_path / "missing.yaml") == 1
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("OK")
    assert "FIX  Config not found" in out
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout=None: DoctorResponse({"data": [{"id": "m1"}]}))
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: (_ for _ in ()).throw(AssertionError("doctor must not build an agent")))
    assert main_module.main(["doctor", "--config", str(doctor_config(tmp_path))]) == 0
    assert all(line.startswith("OK") for line in capsys.readouterr().out.strip().splitlines())
    assert main_module.main(["--config", str(tmp_path / "config.yaml"), "doctor"]) == 0
    assert all(line.startswith("OK") for line in capsys.readouterr().out.strip().splitlines())


@pytest.fixture
def face_server():
    calls = []
    def handler(text):
        calls.append(text)
        if text == "quiet":
            return {"turn_id": 99, "text": "quiet reply", "audio_bytes": None}
        return {"turn_id": 42, "text": f"reply to {text}", "audio_bytes": b"RIFF-fake-wav"}
    server = FaceServer(port=0, persona_name="Ada", turn_handler=handler)
    server.start()
    yield server, calls
    server.stop()


def http_req(server, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
    finally:
        conn.close()


def say(server, text, token=True):
    headers = {"Content-Type": "application/json"}
    if token is True:
        headers["X-CDLite-Token"] = server.token
    elif token:
        headers["X-CDLite-Token"] = token
    return http_req(server, "POST", "/say", body=json.dumps({"text": text}).encode("utf-8"), headers=headers)


def test_face_index_has_token_and_persona(face_server):
    server, _calls = face_server
    assert server.port > 0
    status, headers, body = http_req(server, "GET", "/")
    assert status == 200 and headers["content-type"].startswith("text/html")
    assert server.token.encode("utf-8") in body
    assert b"Ada" in body and b"__CDLITE_TOKEN__" not in body


def test_face_say_requires_token(face_server):
    server, calls = face_server
    assert say(server, "hello", token=False)[0] == 403
    assert say(server, "hello", token="wrong-token")[0] == 403
    assert calls == []


def test_face_say_turn_and_latest_audio_only(face_server):
    server, calls = face_server
    status, _headers, body = say(server, "hello")
    assert status == 200 and json.loads(body.decode("utf-8")) == {"ok": True}
    assert calls == ["hello"]
    status, headers, body = http_req(server, "GET", "/audio/1.wav")
    assert status == 200 and headers["content-type"] == "audio/wav" and body == b"RIFF-fake-wav"
    assert http_req(server, "GET", "/audio/999.wav")[0] == 404
    assert http_req(server, "GET", "/audio/../config.yaml")[0] == 404
    assert http_req(server, "GET", "/nope")[0] == 404
    assert say(server, "quiet")[0] == 200
    assert http_req(server, "GET", "/audio/1.wav")[0] == 404


def test_face_say_rejects_oversize_and_bad_bodies(face_server):
    server, calls = face_server
    big = json.dumps({"text": "x" * 9000}).encode("utf-8")
    status, _h, _b = http_req(server, "POST", "/say", body=big, headers={"Content-Type": "application/json", "X-CDLite-Token": server.token})
    assert status == 413
    status, _h, _b = http_req(server, "POST", "/say", body=b"hello", headers={"Content-Type": "text/plain", "X-CDLite-Token": server.token})
    assert status == 415
    status, _h, _b = http_req(server, "POST", "/say", body=b"not json", headers={"Content-Type": "application/json", "X-CDLite-Token": server.token})
    assert status == 400
    assert say(server, "   ")[0] == 400
    assert calls == []


def test_face_sse_event_format(face_server):
    server, _calls = face_server
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        conn.request("GET", "/events")
        response = conn.getresponse()
        assert response.status == 200
        assert response.getheader("Content-Type") == "text/event-stream"
        result = server.run_turn("hello")
        assert result == {"turn_id": 42, "text": "reply to hello", "audio": "/audio/1.wav"}
        first = response.readline()
        assert first.startswith(b"data: ")
        assert json.loads(first[len(b"data: "):].decode("utf-8")) == {"status": "thinking"}
        assert response.readline() == b"\n"
        second = response.readline()
        assert second.startswith(b"data: ")
        assert json.loads(second[len(b"data: "):].decode("utf-8")) == {"turn_id": 42, "text": "reply to hello", "audio": "/audio/1.wav"}
        assert response.readline() == b"\n"
    finally:
        conn.close()


def test_face_lock_serializes_turns():
    state = {"active": 0, "max_active": 0}
    state_lock = threading.Lock()
    def handler(text):
        with state_lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
        try:
            threading.Event().wait(0.05)
            return {"turn_id": 1, "text": text, "audio_bytes": None}
        finally:
            with state_lock:
                state["active"] -= 1
    server = FaceServer(port=0, turn_handler=handler)
    server.start()
    try:
        threads = [threading.Thread(target=server.run_turn, args=(text,)) for text in ("one", "two")]
        for thread in threads: thread.start()
        for thread in threads: thread.join(timeout=5)
    finally:
        server.stop()
    assert state["max_active"] == 1


def test_face_flag_repl_keeps_working(monkeypatch, capsys):
    agent = FakeMainAgent(face_enabled=False, face_port=0)
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: agent)
    inputs = iter(["hello", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    assert main_module.main(["--face"]) == 0
    out = capsys.readouterr().out
    assert "Face page: http://127.0.0.1:" in out
    assert "[Ada] reply" in out
    assert agent.turns == ["hello"]


def test_face_main_end_to_end_with_fake_backend(tmp_path, monkeypatch, capsys):
    backend_calls = []
    class BackendHandler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def _reply(self, body, content_type="application/json"):
            self.send_response(200); self.send_header("Content-Type", content_type); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def do_GET(self):
            backend_calls.append(("GET", self.path))
            self._reply(json.dumps({"data": [{"id": "fake-model"}]}).encode("utf-8"))
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length: self.rfile.read(length)
            backend_calls.append(("POST", self.path))
            if self.path.endswith("/audio/speech"):
                self._reply(b"RIFF-fake-tts", "audio/wav")
            else:
                self._reply(json.dumps({"choices": [{"message": {"content": "model reply"}}]}).encode("utf-8"))
    backend = ThreadingHTTPServer(("127.0.0.1", 0), BackendHandler)
    backend_thread = threading.Thread(target=backend.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    backend_thread.start()
    sock = socket.socket(); sock.bind(("127.0.0.1", 0)); face_port = sock.getsockname()[1]; sock.close()
    seen = {}
    try:
        (tmp_path / "personas").mkdir()
        (tmp_path / "personas" / "ada.yaml").write_text('name: "Ada"\nsystem_prompt: "You are Ada."\ngreeting: "Hi."\n', encoding="utf-8")
        backend_port = backend.server_address[1]
        config_file = tmp_path / "config.yaml"
        config_file.write_text(
            f'llm:\n  base_url: "http://127.0.0.1:{backend_port}/v1"\n  model: "fake-model"\n'
            f'persona_path: "personas/ada.yaml"\nmemory:\n  db_path: "data/test.sqlite3"\n'
            f'voice:\n  tts: "openai"\n  tts_base_url: "http://127.0.0.1:{backend_port}/v1"\n  tts_model: "kokoro"\n  tts_voice: "af_heart"\n'
            f'face:\n  enabled: false\n  port: {face_port}\n',
            encoding="utf-8",
        )
        monkeypatch.delenv("CDLITE_API_KEY", raising=False)
        prompts = []
        def fake_input(prompt=""):
            prompts.append(prompt)
            if len(prompts) == 1:
                return "hello"
            conn = http.client.HTTPConnection("127.0.0.1", face_port, timeout=5)
            conn.request("GET", "/"); page = conn.getresponse().read().decode("utf-8"); conn.close()
            token = re.search(r'name="cdlite-token" content="([0-9a-f]+)"', page).group(1)
            conn = http.client.HTTPConnection("127.0.0.1", face_port, timeout=5)
            conn.request("POST", "/say", body=json.dumps({"text": "page hello"}).encode("utf-8"), headers={"Content-Type": "application/json", "X-CDLite-Token": token})
            response = conn.getresponse(); seen["say_status"] = response.status; seen["say_body"] = response.read(); conn.close()
            conn = http.client.HTTPConnection("127.0.0.1", face_port, timeout=5)
            conn.request("GET", "/audio/2.wav"); response = conn.getresponse(); seen["audio_status"] = response.status; seen["audio_body"] = response.read(); conn.close()
            return "/quit"
        monkeypatch.setattr("builtins.input", fake_input)
        assert main_module.main(["--config", str(config_file), "--face"]) == 0
    finally:
        backend.shutdown(); backend.server_close(); backend_thread.join(timeout=2)
    out = capsys.readouterr().out
    assert f"Face page: http://127.0.0.1:{face_port}" in out
    assert "[Ada] model reply" in out
    assert seen["say_status"] == 200 and json.loads(seen["say_body"].decode("utf-8")) == {"ok": True}
    assert seen["audio_status"] == 200 and seen["audio_body"] == b"RIFF-fake-tts"
    assert [call for call in backend_calls if call[1].endswith("/chat/completions")] == [("POST", "/v1/chat/completions")] * 2
    assert [call for call in backend_calls if call[1].endswith("/audio/speech")] == [("POST", "/v1/audio/speech")] * 2


def test_readme_docs_and_example_preset():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert chr(0x2014) not in readme and chr(0x2013) not in readme and chr(0xfffd) not in readme
    for doc in (ROOT / "docs").rglob("*.md"):  # text docs; docs/img holds screenshots
        text = doc.read_text(encoding="utf-8")
        assert chr(0x2014) not in text and chr(0x2013) not in text
    intro_end = readme.index("| | CD Lite (this repo, free) | CyberDaemon (private) |")
    assert intro_end < readme.index("## What you get") < readme.index("## Quickstart")
    for section in ("## The free path", "## Memory with provenance", "## Personas", "## Privacy and security", "## Terminal mode and doctor"):
        assert section in readme, section
    # The quickstart matches what start.bat really runs, and every screenshot exists.
    assert "cd-lite serve --open" in readme and "cd-lite --face`" not in readme.split("## Terminal mode")[0]
    import re as _re
    for image in _re.findall(r"!\[[^\]]*\]\(([^)]+)\)", readme):
        if not image.startswith("https://"):  # badges are remote
            assert (ROOT / image).is_file(), image
    example = (ROOT / "config.example.yaml").read_text(encoding="utf-8")
    for snippet in ('tts: "openai"', 'tts_base_url: "http://127.0.0.1:8880/v1"', 'tts_model: "kokoro"', 'tts_voice: "af_heart"'):
        assert snippet in example and snippet in readme


def test_install_and_start_scripts():
    bat = (ROOT / "install.bat").read_text(encoding="utf-8")
    sh = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "uv venv" in bat and "python -m venv .venv" in bat and "-e .[voice]" in bat
    assert "if not exist config.yaml copy" in bat and "cd-lite.exe doctor" in bat
    assert "uv venv" in sh and "-m venv .venv" in sh and "-e .[voice,keyring]" in sh and 'TARGET="-e .[keyring]"' in sh
    assert "[ ! -f config.yaml ]" in sh and "cd-lite doctor" in sh
    start_bat = (ROOT / "start.bat").read_text(encoding="utf-8")
    assert ".venv\\Scripts\\cd-lite.exe serve --open" in start_bat and "8765" not in start_bat
    start_sh = (ROOT / "start.sh").read_text(encoding="utf-8")
    assert ".venv/bin/cd-lite serve --open" in start_sh and "8765" not in start_sh and "xdg-open" not in start_sh and "open http" not in start_sh
    assert ".venv/" in (ROOT / ".gitignore").read_text(encoding="utf-8")
