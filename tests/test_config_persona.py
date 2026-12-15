from pathlib import Path
import pytest
from cdlite.config import load_config
from cdlite.persona import load_persona

def repo_path(*parts):
    return Path(__file__).resolve().parent.parent.joinpath(*parts)

def test_load_config_defaults(tmp_path, monkeypatch):
    monkeypatch.delenv("CDLITE_API_KEY", raising=False)
    config_file = tmp_path / "config.yaml"
    config_file.write_text('llm:\n  model: "test-model"\n', encoding="utf-8")
    config = load_config(config_file)
    assert config.llm.base_url == "http://127.0.0.1:8080/v1"
    assert config.llm.model == "test-model"
    assert config.llm.temperature == 0.7 and config.llm.timeout_s == 60
    assert config.memory.db_path == "data/cdlite.sqlite3" and config.memory.recall_k == 5
    assert config.voice.stt == "none" and config.voice.stt_model == "small" and config.voice.tts == "print"
    assert config.tools.shell.enabled is False
    assert config.tools.shell.allow == ["echo", "dir", "ls", "python"]
    assert config.egress.denied_hosts == []
    assert config.kernel.criteria_path == "kernel/criteria.toml"
    assert config.api_key is None

def test_load_config_overrides_and_env_key(tmp_path, monkeypatch):
    monkeypatch.setenv("CDLITE_API_KEY", "test-key-value")
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        "llm:\n"
        "  base_url: \"http://127.0.0.1:11434/v1\"\n  model: \"ollama-model\"\n  temperature: 0.2\n  timeout_s: 12\n"
        "persona_path: \"personas/sample.yaml\"\n"
        "memory:\n  db_path: \"data/test.sqlite3\"\n  recall_k: 3\n"
        "voice:\n  stt: \"faster-whisper\"\n  tts: \"openai\"\n  tts_voice: \"alloy\"\n"
        "tools:\n  shell:\n    enabled: true\n    allow: [\"echo\"]\n"
        "egress:\n  denied_hosts: [\"example.com\"]\n"
        "kernel:\n  criteria_path: \"kernel/criteria.toml\"\n",
        encoding="utf-8",
    )
    config = load_config(config_file)
    assert config.llm.base_url == "http://127.0.0.1:11434/v1"
    assert config.llm.temperature == 0.2 and config.memory.recall_k == 3
    assert config.voice.stt == "faster-whisper"
    assert config.tools.shell.enabled is True and config.tools.shell.allow == ["echo"]
    assert config.egress.denied_hosts == ["example.com"]
    assert config.api_key == "test-key-value"
    assert "test-key-value" not in repr(config)

def test_load_config_missing_file_is_friendly(tmp_path):
    with pytest.raises(FileNotFoundError) as excinfo:
        load_config(tmp_path / "missing.yaml")
    assert "config.example.yaml" in str(excinfo.value)

def test_sample_persona_loads():
    # The default persona is CD (Ada was a test persona). {name} is swapped
    # for her name from the Look tab.
    persona = load_persona(repo_path("personas", "sample.yaml"))
    assert persona.name == "CD"
    assert "{name}" in persona.system_prompt
    assert "do not know" in persona.system_prompt
    assert persona.greeting and persona.style


def test_presets_load_and_use_name_placeholder():
    import glob
    files = sorted(glob.glob(str(repo_path("personas", "presets", "*.yaml"))))
    assert len(files) >= 4
    for file in files:
        persona = load_persona(file)
        assert "{name}" in persona.system_prompt, file
        assert persona.style, file

def test_persona_missing_field_names_field(tmp_path):
    bad = tmp_path / "persona.yaml"
    bad.write_text('name: "Ada"\n', encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        load_persona(bad)
    assert "system_prompt" in str(excinfo.value)
    bad.write_text('system_prompt: "hello"\n', encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        load_persona(bad)
    assert "name" in str(excinfo.value)
