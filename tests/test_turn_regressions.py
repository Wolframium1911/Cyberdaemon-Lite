import copy, io, json, sqlite3, urllib.error, urllib.request
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdlite import __main__ as main_module
from cdlite.agent import Agent
from cdlite.config import Config, LLMConfig, MemoryConfig, load_config
from cdlite.guards.reply import TurnFacts, judge
from cdlite.llm import ChatClient, LLMError, ChatResult
from cdlite.memory import Memory
from cdlite.persona import Persona


def reply_facts(outcomes=()):
    return TurnFacts(available_tools=set(), tool_outcomes=list(outcomes), vision="none")


# F1: fabricated outside actions

def test_f1_emailed_claim_blocked():
    verdict = judge("I've emailed it to your boss.", reply_facts())
    assert verdict.allowed is False
    assert verdict.reason == "fabricated action: reply claims an outside action but no matching tool succeeded this turn"
    assert verdict.replacement == "I haven't done that. I don't have a tool for it in this session."


def test_f1_sent_and_booked_claims_blocked():
    assert judge("I just sent the message", reply_facts()).allowed is False
    assert judge("I've booked a table", reply_facts()).allowed is False


def test_f1_negated_claim_allowed_and_matching_tool_allowed():
    assert judge("I haven't emailed anyone", reply_facts()).allowed is True
    facts = TurnFacts(available_tools={"send_email"}, tool_outcomes=[{"name": "send_email", "ok": True}])
    assert judge("I've emailed it to your boss.", facts).allowed is True


def test_r1_called_parse_is_allowed():
    assert judge("I called parse() twice and it returned None.", reply_facts()).allowed is True
    assert judge("I phoned the office.", reply_facts()).allowed is True


# Helpers for Agent-based fixes (F2, F4, F9)

class FakeLLM:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def complete(self, messages, tools=None):
        self.calls.append({"messages": copy.deepcopy(messages), "tools": copy.deepcopy(tools)})
        assert self.responses, "FakeLLM ran out of canned responses"
        return self.responses.pop(0)


def make_agent(tmp_path, responses, audit_log=None, config=None):
    config = config or Config(llm=LLMConfig(base_url="http://127.0.0.1:8080/v1", model="fake"), memory=MemoryConfig(db_path=":memory:", recall_k=5))
    memory = Memory(tmp_path / "data" / "agent.sqlite3")
    persona = Persona(name="Ada", system_prompt="You are Ada.", greeting="Hi.", style=["Be brief."])
    llm = FakeLLM(responses)
    audit = audit_log if audit_log is not None else tmp_path / "logs" / "turns.jsonl"
    return Agent(config, persona, memory, llm, root=tmp_path, audit_log=audit), memory, audit


def test_f2_unwritable_audit_log_warns_once_and_turn_returns(tmp_path, capsys):
    audit_dir = tmp_path / "auditdir"
    audit_dir.mkdir()
    agent, _memory, _audit = make_agent(tmp_path, [ChatResult(text="Hello."), ChatResult(text="Again.")], audit_log=audit_dir)
    assert agent.turn("hello").text == "Hello."
    assert agent.turn("hello again").text == "Again."
    err = capsys.readouterr().err
    assert err.count("Audit log not writable:") == 1
    assert f"Audit log not writable: {audit_dir}; continuing without it." in err


def test_f4_empty_reply_message_and_audit(tmp_path):
    agent, _memory, audit = make_agent(tmp_path, [ChatResult(text="")])
    result = agent.turn("hello")
    assert result.text == "I didn't get an answer from the model."
    assert result.guard_reason == "empty reply"
    record = json.loads(audit.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert record["guard_reason"] == "empty reply" and record["allowed"] is False


def test_f4_empty_reply_lists_saved_facts(tmp_path):
    responses = [ChatResult(tool_calls=[{"id": "c1", "name": "remember", "arguments": {"text": "Ada likes geology"}}]), ChatResult(text="")]
    agent, _memory, _audit = make_agent(tmp_path, responses)
    result = agent.turn("remember geology")
    assert result.text.startswith("I didn't get an answer from the model.")
    assert "Saved: Ada likes geology" in result.text
    assert result.guard_reason == "empty reply"


def test_f4_tool_round_cap_lists_saved_facts(tmp_path):
    responses = [ChatResult(tool_calls=[{"id": f"c{i}", "name": "remember", "arguments": {"text": f"fact {i}"}}]) for i in range(3)]
    agent, _memory, audit = make_agent(tmp_path, responses)
    result = agent.turn("remember things")
    assert result.text.startswith("I stopped after 3 tool rounds.")
    assert "Saved: fact 0" in result.text
    assert result.guard_reason == "tool round cap"
    record = json.loads(audit.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert record["guard_reason"] == "tool round cap" and record["allowed"] is False


def test_f9_audit_has_turn_and_fact_ids_without_raw_text(tmp_path):
    agent, memory, audit = make_agent(tmp_path, [ChatResult(text="Tea.")])
    config_secret = "super-secret-test-value"
    agent.config.api_key = config_secret
    fact_id = memory.remember("Ada prefers tea in the morning", source="user")
    user_text = "what does Ada prefer in the morning?"
    agent.turn(user_text)
    raw = audit.read_text(encoding="utf-8")
    record = json.loads(raw.strip().splitlines()[-1])
    user_turn = [t for t in memory.recent_turns(10) if t.role == "user"][-1]
    assert record["turn_id"] == user_turn.id
    assert record["fact_ids"] == [fact_id]
    assert user_text not in raw
    assert "Ada prefers tea in the morning" not in raw
    assert config_secret not in raw


# F3: invalid JSON

def test_f3_invalid_json_from_model(monkeypatch):
    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"not json at all"

    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout=None: FakeResponse())
    with pytest.raises(LLMError) as excinfo:
        ChatClient("http://x/v1", "m").complete([])
    assert str(excinfo.value) == "model returned invalid JSON"


# F5: paths follow the config file

def test_f5_db_and_audit_paths_follow_config_file(tmp_path, monkeypatch):
    config_dir = tmp_path / "cfg"
    (config_dir / "personas").mkdir(parents=True)
    (config_dir / "personas" / "sample.yaml").write_text('name: "Ada"\nsystem_prompt: "hello"\n', encoding="utf-8")
    config_file = config_dir / "config.yaml"
    config_file.write_text('llm:\n  model: "m"\nmemory:\n  db_path: "data/test.sqlite3"\n', encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    agent = main_module.build_agent(str(config_file))
    assert Path(agent.memory.db_path) == config_dir / "data" / "test.sqlite3"
    assert agent.audit_log == config_dir / "logs" / "turns.jsonl"
    readme = Path(__file__).resolve().parent.parent / "README.md"
    assert "resolved against the folder containing the config file" in readme.read_text(encoding="utf-8")


# F6: config validation

def test_f6_recall_k_wrong_type_names_field(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text("memory:\n  recall_k: five\n", encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        load_config(config_file)
    assert str(excinfo.value) == "memory.recall_k must be a whole number (got 'five')"


def test_f6_temperature_wrong_type_names_field(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text("llm:\n  temperature: hot\n", encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        load_config(config_file)
    assert str(excinfo.value) == "llm.temperature must be a number (got 'hot')"


def test_f6_empty_config_and_folder_config(tmp_path, capsys):
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        load_config(empty)
    assert str(excinfo.value) == f"{empty} is empty"
    with pytest.raises(ValueError) as folder_exc:
        load_config(tmp_path)
    assert str(folder_exc.value) == f"{tmp_path} is a folder, not a file"
    assert main_module.main(["--config", str(tmp_path)]) == 2
    assert f"{tmp_path} is a folder, not a file" in capsys.readouterr().err


# Main-module fakes for F7, F8, F10, F11, F12

BASE_URL = "http://127.0.0.1:18080/v1"
SECRET = "sk-test-secret-do-not-print"


class StubMemory:
    def __init__(self, locked=False):
        self.locked = locked

    def _maybe_raise(self):
        if self.locked:
            raise sqlite3.OperationalError("database is locked")

    def remember(self, text, source="user"):
        self._maybe_raise()
        return 1

    def recall(self, query, k=5):
        self._maybe_raise()
        return []

    def forget(self, fact_id):
        self._maybe_raise()
        return True


class FakeMainAgent:
    def __init__(self, exc=None, audit_log=None, memory=None, timeout_s=9, model="test-model"):
        self.config = SimpleNamespace(
            llm=SimpleNamespace(base_url=BASE_URL, model=model, timeout_s=timeout_s),
            api_key=SECRET,
            memory=SimpleNamespace(recall_k=5),
        )
        self.llm = SimpleNamespace(base_url=BASE_URL, model=model, timeout_s=timeout_s, api_key=SECRET)
        self.persona = SimpleNamespace(name="Ada", greeting="Hello. I'm Ada.")
        self.stt = None
        self.tts = None
        self.memory = memory or StubMemory()
        self.exc = exc
        self.turns = []
        self.audit_log = audit_log
        self.last_recalled = []
        self.last_turn_id = None
        self.last_fact_ids = []

    def _audit(self, guard_reason, outcomes, recalled, turn_id=None, fact_ids=None):
        if self.audit_log is None:
            return
        if fact_ids is None:
            fact_ids = [getattr(fact, "id", None) for fact in (recalled or [])]
        record = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "turn_id": turn_id, "fact_ids": list(fact_ids), "guard_reason": guard_reason, "allowed": guard_reason is None, "tools": outcomes, "recall_sources": [str(getattr(fact, "source", "unknown")) for fact in (recalled or [])]}
        path = Path(self.audit_log)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")

    def turn(self, text):
        self.turns.append(text)
        if self.exc is not None:
            raise self.exc
        return SimpleNamespace(text="hi", guard_reason=None)


def run_main(monkeypatch, agent, argv):
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: agent)
    monkeypatch.delenv("CDLITE_DEBUG", raising=False)
    return main_module.main(argv)


def feed_repl(monkeypatch, inputs):
    iterator = iter(inputs)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(iterator))


def test_f7_bare_slash_commands_print_usage(monkeypatch, capsys):
    agent = FakeMainAgent()
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: agent)
    feed_repl(monkeypatch, ["/recall", "/forget", "/remember", "/quit"])
    assert main_module.main([]) == 0
    out = capsys.readouterr().out
    assert "Usage: /recall <words>" in out
    assert "Usage: /forget <id>" in out
    assert "Usage: /remember <text>" in out
    assert "Unknown command" not in out


def test_f8_timeout_message_from_client():
    def transport(url, headers, body):
        raise TimeoutError("timed out")

    with pytest.raises(LLMError) as excinfo:
        ChatClient("http://x/v1", "m", timeout_s=7, transport=transport).complete([])
    assert str(excinfo.value) == "The model took longer than timeout_s=7 seconds."


def test_f8_timeout_and_not_found_messages_in_once(monkeypatch, capsys, tmp_path):
    agent = FakeMainAgent(exc=LLMError("request timed out"), audit_log=tmp_path / "logs" / "turns.jsonl")
    assert run_main(monkeypatch, agent, ["--once", "hello"]) == 3
    assert capsys.readouterr().err.strip() == "The model took longer than timeout_s=9 seconds."

    agent = FakeMainAgent(exc=LLMError("404 model not found", status=404), model="missing-model", audit_log=tmp_path / "logs" / "turns.jsonl")
    assert run_main(monkeypatch, agent, ["--once", "hello"]) == 3
    assert capsys.readouterr().err.strip() == "The server has no model named 'missing-model'. Check llm.model in your config."


def test_f8_model_not_found_from_client_on_404():
    def transport(url, headers, body):
        raise urllib.error.HTTPError(url, 404, "not found", {}, io.BytesIO(b'{"error": "model not found"}'))

    with pytest.raises(LLMError) as excinfo:
        ChatClient("http://x/v1", "m1", transport=transport).complete([])
    assert excinfo.value.status == 404
    assert str(excinfo.value) == "The server has no model named 'm1'. Check llm.model in your config."


def test_r2_model_404_from_client_mentions_model_in_body():
    def transport(url, headers, body):
        raise urllib.error.HTTPError(url, 404, "not found", {}, io.BytesIO(b"model 'm1' does not exist"))

    with pytest.raises(LLMError) as excinfo:
        ChatClient("http://x/v1", "m1", transport=transport).complete([])
    assert excinfo.value.status == 404
    assert str(excinfo.value) == "The server has no model named 'm1'. Check llm.model in your config."


def test_r2_generic_404_from_client_when_body_has_no_model():
    def transport(url, headers, body):
        raise urllib.error.HTTPError(url, 404, "not found", {}, io.BytesIO(b"no such route"))

    with pytest.raises(LLMError) as excinfo:
        ChatClient("http://x/v1", "m1", api_key=SECRET, transport=transport).complete([])
    assert excinfo.value.status == 404
    assert str(excinfo.value) == "The server returned 404 for http://x/v1. Check llm.base_url (it usually ends in /v1)."
    assert SECRET not in str(excinfo.value)


def test_r2_generic_404_message_in_once(monkeypatch, capsys, tmp_path):
    agent = FakeMainAgent(exc=LLMError(f"404 Not Found Bearer {SECRET}", status=404), audit_log=tmp_path / "logs" / "turns.jsonl")
    assert run_main(monkeypatch, agent, ["--once", "hello"]) == 3
    err = capsys.readouterr().err.strip()
    assert err == f"The server returned 404 for {BASE_URL}. Check llm.base_url (it usually ends in /v1)."
    assert SECRET not in err


def test_f8_unreachable_message_preserved(monkeypatch, capsys, tmp_path):
    agent = FakeMainAgent(exc=LLMError("LLM request failed: [WinError 10061] Connection refused"), audit_log=tmp_path / "logs" / "turns.jsonl")
    assert run_main(monkeypatch, agent, ["--once", "hello"]) == 3
    err = capsys.readouterr().err
    assert err.startswith(f"Could not reach the model at {BASE_URL}:")
    assert 'Is the server running? See "Presets" in README.md.' in err


def test_f10_locked_database_in_repl_turn_and_memory_commands(monkeypatch, capsys):
    agent = FakeMainAgent(exc=sqlite3.OperationalError("database is locked"), memory=StubMemory(locked=True))
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: agent)
    feed_repl(monkeypatch, ["hello", "/remember tea", "/recall tea", "/forget 1", "/quit"])
    assert main_module.main([]) == 0
    out = capsys.readouterr().out
    assert out.count("Memory is read-only or locked, so this turn wasn't saved.") == 4
    assert agent.turns == ["hello"]


def test_f10_locked_database_in_once(monkeypatch, capsys):
    agent = FakeMainAgent(exc=sqlite3.OperationalError("database is locked"))
    assert run_main(monkeypatch, agent, ["--once", "hello"]) == 3
    assert "Memory is read-only or locked, so this turn wasn't saved." in capsys.readouterr().out


def test_f11_failed_once_turn_is_audited_unreachable(tmp_path, monkeypatch):
    audit = tmp_path / "logs" / "turns.jsonl"
    agent = FakeMainAgent(exc=LLMError(f"LLM request failed: Bearer {SECRET} ({SECRET}) [WinError 10061] Connection refused"), audit_log=audit)
    assert run_main(monkeypatch, agent, ["--once", "hello"]) == 3
    raw = audit.read_text(encoding="utf-8")
    record = json.loads(raw.strip().splitlines()[-1])
    assert record["allowed"] is False
    assert record["guard_reason"] == "model unreachable"
    assert SECRET not in raw
    assert BASE_URL not in raw


def test_f11_failed_once_turn_is_audited_timed_out(tmp_path, monkeypatch):
    audit = tmp_path / "logs" / "turns.jsonl"
    agent = FakeMainAgent(exc=LLMError("request timed out"), audit_log=audit)
    assert run_main(monkeypatch, agent, ["--once", "hello"]) == 3
    record = json.loads(audit.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert record["allowed"] is False and record["guard_reason"] == "timed out"


def test_f11_failed_once_turn_is_audited_model_error(tmp_path, monkeypatch):
    audit = tmp_path / "logs" / "turns.jsonl"
    agent = FakeMainAgent(exc=LLMError("LLM request failed with status 500: boom", status=500), audit_log=audit)
    assert run_main(monkeypatch, agent, ["--once", "hello"]) == 3
    record = json.loads(audit.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert record["allowed"] is False and record["guard_reason"] == "model error"
    assert SECRET not in audit.read_text(encoding="utf-8")


def test_f12_cancelled_in_repl_returns_to_prompt(monkeypatch, capsys):
    agent = FakeMainAgent(exc=KeyboardInterrupt())
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: agent)
    feed_repl(monkeypatch, ["hello", "/quit"])
    assert main_module.main([]) == 0
    assert "Cancelled." in capsys.readouterr().out
    assert agent.turns == ["hello"]


def test_f12_cancelled_in_once_exits_130(monkeypatch, capsys):
    agent = FakeMainAgent(exc=KeyboardInterrupt())
    assert run_main(monkeypatch, agent, ["--once", "hello"]) == 130
    assert "Cancelled." in capsys.readouterr().out


def test_f12_ctrl_c_at_prompt_exits_cleanly(monkeypatch, capsys):
    agent = FakeMainAgent()
    monkeypatch.setattr(main_module, "build_agent", lambda config_arg: agent)

    def interrupt(prompt=""):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupt)
    assert main_module.main([]) == 0
    assert agent.turns == []
