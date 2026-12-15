"""Configuration loading. The API key comes only from ``CDLITE_API_KEY``."""
from __future__ import annotations
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import yaml

def invalid_yaml_error(path: str | Path, exc: BaseException, text: str = "") -> ValueError:
    """Clean YAML error naming the file and position, with no parser dump."""
    mark = getattr(exc, "problem_mark", None) or getattr(exc, "context_mark", None)
    line = int(getattr(mark, "line", 0) or 0) + 1
    column = int(getattr(mark, "column", 0) or 0) + 1
    problem = str(getattr(exc, "problem", "") or exc)
    source_line = text.splitlines()[line - 1] if text and line - 1 < len(text.splitlines()) else ""
    tab_tip = " Use spaces, not tabs, for indentation." if "tab" in problem.lower() or "\\t" in problem or "\t" in problem or "\t" in source_line else ""
    return ValueError(f"Could not start CD Lite: {Path(path).name} is not valid YAML (line {line}, column {column}).{tab_tip}")

@dataclass
class LLMConfig:
    """Settings for an OpenAI-compatible chat endpoint."""
    base_url: str = "http://127.0.0.1:8080/v1"
    model: str = "local-model"
    temperature: float = 0.7
    timeout_s: float = 60

@dataclass
class MemoryConfig:
    """SQLite memory settings."""
    db_path: str = "data/cdlite.sqlite3"
    recall_k: int = 5

@dataclass
class VoiceConfig:
    """Optional voice settings. Text mode needs neither engine."""
    stt: str = "none"
    stt_model: str = "small"
    tts: str = "print"
    tts_voice: str = "alloy"
    tts_base_url: str = ""
    tts_model: str = "tts-1"

@dataclass
class FaceConfig:
    """Local face page settings."""
    enabled: bool = False
    port: int = 8765
    vrm_path: str = ""

@dataclass
class ShellConfig:
    """Guarded shell tool settings."""
    enabled: bool = False
    allow: list[str] = field(default_factory=lambda: ["echo", "dir", "ls", "python"])

@dataclass
class ToolsConfig:
    """Tool settings exposed to the model."""
    shell: ShellConfig = field(default_factory=ShellConfig)

@dataclass
class EgressConfig:
    """Hosts the model-run commands may never contact."""
    denied_hosts: list[str] = field(default_factory=list)

@dataclass
class KernelConfig:
    """Path to the kernel criteria file."""
    criteria_path: str = "kernel/criteria.toml"

@dataclass
class Config:
    """Top-level CD Lite configuration."""
    llm: LLMConfig = field(default_factory=LLMConfig)
    persona_path: str = "personas/sample.yaml"
    memory: MemoryConfig = field(default_factory=MemoryConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    tools: ToolsConfig = field(default_factory=ToolsConfig)
    egress: EgressConfig = field(default_factory=EgressConfig)
    kernel: KernelConfig = field(default_factory=KernelConfig)
    api_key: str | None = field(default=None, repr=False)
    face: FaceConfig = field(default_factory=FaceConfig)

def _section(data: dict[str, Any], name: str) -> dict[str, Any]:
    value = data.get(name) or {}
    if not isinstance(value, dict):
        raise ValueError(f"config field '{name}' must be a mapping")
    return value

def _whole_number(value: Any, field_name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a whole number (got {value!r})")
    if isinstance(value, float) and not float(value).is_integer():
        raise ValueError(f"{field_name} must be a whole number (got {value!r})")
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be a whole number (got {value!r})") from None

def _number(value: Any, field_name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a number (got {value!r})")
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be a number (got {value!r})") from None

def _str_list(value: Any, field_name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value]
    raise ValueError(f"config field '{field_name}' must be a list")

def load_config(path: str | Path) -> Config:
    """Load configuration from a YAML file, applying documented defaults."""
    config_path = Path(path)
    if config_path.is_dir():
        raise ValueError(f"{path} is a folder, not a file")
    if not config_path.is_file():
        raise FileNotFoundError(f"config not found: {path} (copy config.example.yaml to config.yaml)")
    text = config_path.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError(f"{path} is empty")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise invalid_yaml_error(config_path, exc, text) from None
    if data is None:
        raise ValueError(f"{path} is empty")
    data = data or {}
    if not isinstance(data, dict):
        raise ValueError("config file must contain a mapping")
    llm, memory, voice = _section(data, "llm"), _section(data, "memory"), _section(data, "voice")
    tools, egress, kernel = _section(data, "tools"), _section(data, "egress"), _section(data, "kernel")
    face = _section(data, "face")
    shell = _section(tools, "shell")
    return Config(
        llm=LLMConfig(str(llm.get("base_url") or "http://127.0.0.1:8080/v1"), str(llm.get("model") or "local-model"), _number(llm.get("temperature", 0.7), "llm.temperature"), _number(llm.get("timeout_s", 60), "llm.timeout_s")),
        persona_path=str(data.get("persona_path") or "personas/sample.yaml"),
        memory=MemoryConfig(str(memory.get("db_path") or "data/cdlite.sqlite3"), _whole_number(memory.get("recall_k", 5), "memory.recall_k")),
        voice=VoiceConfig(str(voice.get("stt") or "none"), str(voice.get("stt_model") or "small"), str(voice.get("tts") or "print"), str(voice.get("tts_voice") or "alloy"), str(voice.get("tts_base_url") or llm.get("base_url") or "http://127.0.0.1:8080/v1"), str(voice.get("tts_model") or "tts-1")),
        tools=ToolsConfig(ShellConfig(bool(shell.get("enabled", False)), _str_list(shell.get("allow", ["echo", "dir", "ls", "python"]), "tools.shell.allow"))),
        egress=EgressConfig(_str_list(egress.get("denied_hosts"), "egress.denied_hosts")),
        kernel=KernelConfig(str(kernel.get("criteria_path") or "kernel/criteria.toml")),
        api_key=os.environ.get("CDLITE_API_KEY") or None,
        face=FaceConfig(bool(face.get("enabled", False)), _whole_number(face.get("port", 8765), "face.port"), str(face.get("vrm_path") or "")),
    )
