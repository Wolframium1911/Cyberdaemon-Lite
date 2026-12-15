import http.client, io, json, socket, urllib.error, urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdlite import __main__ as main_module
from cdlite.doctor import run_doctor
from cdlite.face.server import FaceServer

ROOT = Path(__file__).resolve().parent.parent


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class DoctorResponse:
    def __init__(self, payload):
        self.payload = payload
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        return False
    def read(self):
        return json.dumps(self.payload).encode("utf-8")


def doctor_config(tmp_path, extra="", base_url="http://model.invalid/v1"):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(f'llm:\n  base_url: "{base_url}"\n  model: "m1"\n' + extra, encoding="utf-8")
    return config_file


def ok_opener(request, timeout=None):
    return DoctorResponse({"data": [{"id": "m1"}]})


@pytest.fixture
def face_server():
    calls = []
    def handler(text):
        calls.append(text)
        return {"turn_id": 42, "text": f"reply to {text}", "audio_bytes": None}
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


def test_f1_foreign_host_get_returns_421(face_server):
    server, _calls = face_server
    status, headers, body = http_req(server, "GET", "/", headers={"Host": f"evil.example:{server.port}"})
    assert status == 421
    assert body == b"Misdirected request."
    assert headers["content-type"].startswith("text/plain")


def test_f1_valid_hosts_get_returns_200(face_server):
    server, _calls = face_server
    for host in (f"127.0.0.1:{server.port}", f"localhost:{server.port}"):
        status, _headers, _body = http_req(server, "GET", "/", headers={"Host": host})
        assert status == 200


def test_f1_missing_and_bare_host_return_421(face_server):
    server, _calls = face_server
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        conn.putrequest("GET", "/", skip_host=True, skip_accept_encoding=True)
        conn.endheaders()
        response = conn.getresponse()
        assert response.status == 421
        assert response.read() == b"Misdirected request."
    finally:
        conn.close()
    status, _headers, body = http_req(server, "GET", "/", headers={"Host": "127.0.0.1"})
    assert status == 421 and body == b"Misdirected request."


def test_f1_foreign_host_post_say_valid_token_returns_421(face_server):
    server, calls = face_server
    body = json.dumps({"text": "hello"}).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-CDLite-Token": server.token, "Host": f"evil.example:{server.port}"}
    status, _h, response_body = http_req(server, "POST", "/say", body=body, headers=headers)
    assert status == 421
    assert response_body == b"Misdirected request."
    assert calls == []
    status, _h, _b = http_req(server, "GET", "/nope", headers={"Host": f"evil.example:{server.port}"})
    assert status == 421


def test_f2_enable_sound_focuses_text_input():
    page = (ROOT / "cdlite" / "face" / "index.html").read_text(encoding="utf-8")
    start = page.index("function enableSound()")
    segment = page[start:page.index('document.getElementById("enable-sound")', start)]
    assert 'document.getElementById("text").focus();' in segment


class FakeAgent:
    def __init__(self, face_port):
        self.config = SimpleNamespace(
            llm=SimpleNamespace(base_url="http://127.0.0.1:18080/v1", model="fake", timeout_s=7),
            api_key=None,
            memory=SimpleNamespace(recall_k=5),
            voice=SimpleNamespace(stt="none", tts="print", tts_voice="alloy", tts_base_url="", tts_model="tts-1"),
            face=SimpleNamespace(enabled=False, port=face_port),
        )
        self.llm = SimpleNamespace(base_url="http://127.0.0.1:18080/v1", api_key=None, model="fake", timeout_s=7)
        self.persona = SimpleNamespace(name="Ada", greeting="Hello.")
        self.stt = None
        self.tts = None
    def turn(self, text):
        return SimpleNamespace(text="reply", guard_reason=None, turn_id=7)


def test_f3_open_without_face_errors(monkeypatch, capsys):
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: (_ for _ in ()).throw(AssertionError("must not build agent")))
    assert main_module.main(["--open"]) == 2
    captured = capsys.readouterr()
    assert captured.err == "--open only works with --face.\n"
    assert captured.out == ""


def test_f3_face_open_opens_browser_at_configured_port(monkeypatch, capsys):
    port = free_port()
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: FakeAgent(face_port=port))
    opened = []
    monkeypatch.setattr(main_module.webbrowser, "open", lambda url: opened.append(url) or True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "/quit")
    assert main_module.main(["--face", "--open"]) == 0
    assert opened == [f"http://127.0.0.1:{port}/"]


def test_f3_face_without_open_does_not_open_browser(monkeypatch, capsys):
    port = free_port()
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: FakeAgent(face_port=port))
    opened = []
    monkeypatch.setattr(main_module.webbrowser, "open", lambda url: opened.append(url) or True)
    monkeypatch.setattr("builtins.input", lambda prompt="": "/quit")
    assert main_module.main(["--face"]) == 0
    assert opened == []


def test_f3_start_scripts_use_open_flag():
    bat = (ROOT / "start.bat").read_text(encoding="utf-8")
    sh = (ROOT / "start.sh").read_text(encoding="utf-8")
    assert ".venv\\Scripts\\cd-lite.exe serve --open" in bat
    assert ".venv/bin/cd-lite serve --open" in sh
    assert "8765" not in bat and "8765" not in sh
    assert "xdg-open" not in sh and "open http" not in sh
    assert 'start "" http' not in bat


def test_f4_doctor_closed_port_friendly_fix_line(tmp_path, capsys):
    port = free_port()
    base_url = f"http://127.0.0.1:{port}/v1"
    config_file = doctor_config(tmp_path, base_url=base_url)
    assert run_doctor(config_file) == 1
    out = capsys.readouterr().out
    expected = f"FIX  Can't reach the model server at {base_url}. Start llama.cpp, Ollama or LM Studio, or set llm.base_url in config.yaml."
    lines = out.splitlines()
    assert expected in lines
    assert sum(1 for line in lines if "Can't reach the model server" in line) == 1
    assert sum(1 for line in lines if line.startswith("FIX")) == 1
    assert "urlopen error" not in out
    assert "WinError" not in out
    assert "Connection refused" not in out


def test_f4_doctor_bad_status_keeps_existing_wording(tmp_path, capsys):
    base_url = "http://model.invalid/v1"
    def opener(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 503, "down", {}, io.BytesIO(b"x"))
    assert run_doctor(doctor_config(tmp_path, base_url=base_url), opener=opener) == 1
    out = capsys.readouterr().out
    assert f"Model server is not reachable at {base_url}: HTTP Error 503: down Start the model server or check llm.base_url in config.yaml." in out
    assert "Can't reach the model server" not in out


def test_f5_doctor_face_port_free_when_enabled(tmp_path, capsys):
    port = free_port()
    config_file = doctor_config(tmp_path, f'face:\n  enabled: true\n  port: {port}\n')
    assert run_doctor(config_file, opener=ok_opener) == 0
    out = capsys.readouterr().out
    assert f"OK   Face page port {port} is free." in out.splitlines()


def test_f5_doctor_face_port_busy_when_enabled(tmp_path, capsys):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    try:
        config_file = doctor_config(tmp_path, f'face:\n  enabled: true\n  port: {port}\n')
        assert run_doctor(config_file, opener=ok_opener) == 1
    finally:
        sock.close()
    out = capsys.readouterr().out
    assert f"FIX  Port {port} is already in use. Close what uses it or set face.port in config.yaml." in out.splitlines()


def test_f5_doctor_face_flag_checks_port_when_disabled_in_config(tmp_path, capsys):
    port = free_port()
    config_file = doctor_config(tmp_path, f'face:\n  enabled: false\n  port: {port}\n')
    assert run_doctor(config_file, opener=ok_opener) == 0
    assert "Face page port" not in capsys.readouterr().out
    assert run_doctor(config_file, opener=ok_opener, face=True) == 0
    assert f"OK   Face page port {port} is free." in capsys.readouterr().out.splitlines()


def test_f5_doctor_cli_face_flag_busy_port(tmp_path, monkeypatch, capsys):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    try:
        config_file = doctor_config(tmp_path, f'face:\n  enabled: false\n  port: {port}\n')
        monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout=None: DoctorResponse({"data": [{"id": "m1"}]}))
        assert main_module.main(["doctor", "--face", "--config", str(config_file)]) == 1
    finally:
        sock.close()
    out = capsys.readouterr().out
    assert f"FIX  Port {port} is already in use. Close what uses it or set face.port in config.yaml." in out.splitlines()
