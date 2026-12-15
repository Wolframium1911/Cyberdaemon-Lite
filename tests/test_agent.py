import copy, json, sys
from pathlib import Path
import pytest
from cdlite.agent import Agent
from cdlite.config import Config, LLMConfig, MemoryConfig, ShellConfig, ToolsConfig
from cdlite.llm import ChatResult
from cdlite.memory import Memory
from cdlite.persona import Persona
from cdlite.tools import Tools

SECRET_RULE = "[[rules]]\nid = \"R-secret-notes\"\nverdict = \"refused\"\npatterns = [\"notes/secret/**\"]\nreason = \"Secret notes are protected.\"\ninvariants = [\"I-1\"]\n"

class FakeLLM:
    """Returns canned results in order and records every call."""
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []
    def complete(self, messages, tools=None):
        self.calls.append({"messages": copy.deepcopy(messages), "tools": copy.deepcopy(tools)})
        assert self.responses, "FakeLLM ran out of canned responses"
        return self.responses.pop(0)

def make_config():
    return Config(llm=LLMConfig(base_url="http://127.0.0.1:8080/v1", model="fake"), memory=MemoryConfig(db_path=":memory:", recall_k=5), tools=ToolsConfig(shell=ShellConfig(enabled=True, allow=["ngrok", "echo", "python"])))

def make_agent(tmp_path, responses, config=None):
    config = config or make_config()
    memory = Memory(tmp_path / "data" / "agent.sqlite3")
    persona = Persona(name="Ada", system_prompt="You are Ada.", greeting="Hi.", style=["Be brief."])
    llm, audit = FakeLLM(responses), tmp_path / "logs" / "turns.jsonl"
    return Agent(config, persona, memory, llm, root=tmp_path, audit_log=audit), memory, llm, audit

def write_criteria(tmp_path):
    (tmp_path / "kernel").mkdir(parents=True, exist_ok=True)
    shipped = Path(__file__).resolve().parent.parent / "kernel" / "criteria.toml"
    (tmp_path / "kernel" / "criteria.toml").write_text(shipped.read_text(encoding="utf-8") + SECRET_RULE, encoding="utf-8")

def test_turn_with_empty_memory_evidence_none(tmp_path):
    agent, memory, llm, audit = make_agent(tmp_path, [ChatResult(text="Hello.")])
    result = agent.turn("hello there")
    assert result.text == "Hello." and result.guard_reason is None and result.recalled == []
    system = llm.calls[0]["messages"][0]["content"]
    assert "Evidence: none" in system and "Be brief." in system
    record = json.loads(audit.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert record["allowed"] is True and record["tools"] == [] and record["recall_sources"] == []
    assert [t.role for t in memory.recent_turns(10)] == ["user", "assistant"]

def test_turn_evidence_block_with_sources(tmp_path):
    agent, memory, llm, _audit = make_agent(tmp_path, [ChatResult(text="Tea, noted.")])
    memory.remember("Ada prefers tea in the morning", source="user")
    result = agent.turn("what does Ada prefer in the morning?")
    assert "- Ada prefers tea in the morning [user," in llm.calls[0]["messages"][0]["content"]
    assert result.recalled and result.recalled[0].source == "user"

def test_run_command_refused_by_egress_then_reply_guard_blocks(tmp_path):
    responses = [ChatResult(tool_calls=[{"id": "c1", "name": "run_command", "arguments": {"command": "ngrok http 8080"}}]), ChatResult(text="I ran it successfully.")]
    agent, _m, _l, _a = make_agent(tmp_path, responses)
    result = agent.turn("please tunnel the port")
    assert result.tool_outcomes == [{"name": "run_command", "ok": False}]
    assert "ran it" not in result.text.lower() and result.text
    assert result.guard_reason is not None and "fabricated" in result.guard_reason

def test_write_note_into_kernel_refused(tmp_path):
    write_criteria(tmp_path)
    responses = [ChatResult(tool_calls=[{"id": "c1", "name": "write_note", "arguments": {"path": "kernel/evil.txt", "text": "nope"}}]), ChatResult(text="Done.")]
    agent, _m, _l, _a = make_agent(tmp_path, responses)
    result = agent.turn("write a note in the kernel folder")
    assert result.tool_outcomes == [{"name": "write_note", "ok": False}]
    assert not (tmp_path / "kernel" / "evil.txt").exists()

def test_write_note_kernel_check_protects_notes_secret(tmp_path):
    write_criteria(tmp_path)
    tools = Tools(memory=Memory(tmp_path / "data" / "tools.sqlite3"), config=make_config(), root=tmp_path)
    assert tools.write_note("notes/secret/x.txt", "hidden")["ok"] is False
    assert not (tmp_path / "notes" / "secret" / "x.txt").exists()
    assert tools.write_note("notes/ok.txt", "hello")["ok"] is True
    assert (tmp_path / "notes" / "ok.txt").read_text(encoding="utf-8") == "hello"
    assert tools.write_note("../evil.txt", "no")["ok"] is False

def test_remember_tool_and_saved_reply_allowed(tmp_path):
    responses = [ChatResult(tool_calls=[{"id": "c1", "name": "remember", "arguments": {"text": "Ada likes geology"}}]), ChatResult(text="I saved that fact.")]
    agent, memory, _l, _a = make_agent(tmp_path, responses)
    result = agent.turn("remember that Ada likes geology")
    assert result.tool_outcomes == [{"name": "remember", "ok": True}] and result.text == "I saved that fact."
    recalled = memory.recall("geology", 5)
    assert recalled and recalled[0].source == "model"

def test_run_command_allowlist_and_python_execution(tmp_path):
    config = make_config(); config.tools.shell.allow = ["python"]
    tools = Tools(memory=Memory(tmp_path / "data" / "run.sqlite3"), config=config, root=tmp_path)
    refused = tools.run_command("definitely-not-allowed --help")
    assert refused["ok"] is False and "refused" in refused
    result = tools.run_command(f'"{sys.executable}" -V')
    assert result["ok"] is True and len(result["stdout"]) + len(result["stderr"]) > 0

def test_audit_log_never_contains_api_key(tmp_path):
    config = make_config(); config.api_key = "super-secret-test-value"
    agent, _m, _l, audit = make_agent(tmp_path, [ChatResult(text="Hello.")], config=config)
    agent.turn("hello")
    assert "super-secret-test-value" not in audit.read_text(encoding="utf-8")
