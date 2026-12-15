"""YAML persona loading."""
from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import yaml
from .config import invalid_yaml_error

@dataclass
class Persona:
    """A named persona with a system prompt and short style rules."""
    name: str
    system_prompt: str
    greeting: str = ""
    style: list[str] = field(default_factory=list)
    voice: dict[str, Any] | None = None

def load_persona(path: str | Path) -> Persona:
    """Load and validate a persona YAML file. Errors name the missing field."""
    persona_path = Path(path)
    if not persona_path.is_file():
        raise FileNotFoundError(f"persona not found: {path}")
    text = persona_path.read_text(encoding="utf-8")
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise invalid_yaml_error(persona_path, exc, text) from None
    if not isinstance(data, dict):
        raise ValueError("persona file must contain a mapping")
    for field_name in ("name", "system_prompt"):
        if not data.get(field_name):
            raise ValueError(f"persona missing required field: {field_name}")
    style_value = data.get("style") or []
    if isinstance(style_value, str):
        style = [style_value]
    elif isinstance(style_value, list):
        style = [str(item) for item in style_value]
    else:
        raise ValueError("persona field 'style' must be a list")
    voice = data.get("voice")
    if voice is not None and not isinstance(voice, dict):
        raise ValueError("persona field 'voice' must be a mapping")
    return Persona(str(data["name"]), str(data["system_prompt"]), str(data.get("greeting") or ""), style, voice)
