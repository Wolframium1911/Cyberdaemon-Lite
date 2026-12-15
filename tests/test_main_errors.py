from types import SimpleNamespace

from cdlite import __main__ as main_module
from cdlite.llm import LLMError

BASE_URL = "http://127.0.0.1:18080/v1"
SECRET = "sk-test-secret-do-not-print"
REASON = "LLM request failed: [WinError 10061] Connection refused"


class FakeAgent:
    """Agent stand-in whose every turn raises LLMError (no sockets)."""

    def __init__(self, message=REASON, api_key=None):
        self.config = SimpleNamespace(
            llm=SimpleNamespace(base_url=BASE_URL),
            api_key=api_key,
            memory=SimpleNamespace(recall_k=5),
        )
        self.llm = SimpleNamespace(base_url=BASE_URL, api_key=api_key)
        self.persona = SimpleNamespace(name="Ada", greeting="Hello. I'm Ada.")
        self.stt = None
        self.tts = None
        self.message = message
        self.turns = []

    def turn(self, text):
        self.turns.append(text)
        raise LLMError(self.message)


def run_once(monkeypatch, agent):
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: agent)
    monkeypatch.delenv("CDLITE_DEBUG", raising=False)
    return main_module.main(["--once", "hello"])


def test_once_exits_3_with_message_on_stderr(monkeypatch, capsys):
    agent = FakeAgent()
    code = run_once(monkeypatch, agent)
    captured = capsys.readouterr()
    assert code == 3
    assert captured.out == ""
    assert captured.err.strip().startswith(f"Could not reach the model at {BASE_URL}:")
    assert 'Is the server running? See "Presets" in README.md.' in captured.err
    assert "Traceback" not in captured.err
    assert agent.turns == ["hello"]


def test_once_message_contains_base_url(monkeypatch, capsys):
    code = run_once(monkeypatch, FakeAgent())
    captured = capsys.readouterr()
    assert code == 3
    assert BASE_URL in captured.err
    assert "[WinError 10061]" in captured.err


def test_once_message_never_contains_api_key(monkeypatch, capsys):
    monkeypatch.setenv("CDLITE_API_KEY", SECRET)
    agent = FakeAgent(message=f"LLM request failed: Bearer {SECRET} ({SECRET}) refused", api_key=SECRET)
    code = run_once(monkeypatch, agent)
    captured = capsys.readouterr()
    assert code == 3
    assert SECRET not in captured.err
    assert SECRET not in captured.out


def test_repl_prints_message_and_keeps_running(monkeypatch, capsys):
    agent = FakeAgent()
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: agent)
    monkeypatch.delenv("CDLITE_DEBUG", raising=False)
    inputs = iter(["hello", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    code = main_module.main([])
    captured = capsys.readouterr()
    assert code == 0
    assert agent.turns == ["hello"]
    assert f"Could not reach the model at {BASE_URL}:" in captured.err
    assert "Traceback" not in captured.err


def test_voice_prints_message_and_keeps_running(monkeypatch, capsys):
    agent = FakeAgent()
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: agent)
    monkeypatch.setattr(main_module, "_configure_voice", lambda agent: None)
    monkeypatch.delenv("CDLITE_DEBUG", raising=False)
    inputs = iter(["hello", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    code = main_module.main(["--voice"])
    captured = capsys.readouterr()
    assert code == 0
    assert agent.turns == ["hello"]
    assert f"Could not reach the model at {BASE_URL}:" in captured.err


def test_debug_env_allows_traceback(monkeypatch, capsys):
    agent = FakeAgent()
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: agent)
    monkeypatch.setenv("CDLITE_DEBUG", "1")
    code = main_module.main(["--once", "hello"])
    captured = capsys.readouterr()
    assert code == 3
    assert f"Could not reach the model at {BASE_URL}:" in captured.err
    assert "Traceback" in captured.err
    assert "LLMError" in captured.err
