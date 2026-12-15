"""Non-secret app choices in ``config.yaml`` under the ``app:`` section.

Writes are atomic: a temp file in the same folder, then ``os.replace``.
Other config sections are preserved. API keys never live here.
"""
from __future__ import annotations
import os, tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
import yaml
from .providers import get_provider, providers_for_kind

FIELDS = ("llm_provider", "llm_model", "openrouter_free_only", "tts_provider", "tts_voice", "tts_model", "stt_provider", "duplex", "onboarded", "companion_name")


@dataclass
class AppSettings:
    llm_provider: str = "llamacpp"
    llm_model: str = ""
    openrouter_free_only: bool = True
    tts_provider: str = "none"
    tts_voice: str = "af_heart"
    tts_model: str = ""
    stt_provider: str = "whisper_local"
    duplex: str = "full"
    onboarded: bool = False
    companion_name: str = "CD"

    def as_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in FIELDS}


def _check_provider(field_name: str, value: Any, kind: str) -> str:
    provider_id = str(value or "").strip().lower()
    provider = get_provider(provider_id)
    if provider is None:
        valid = ", ".join(p.id for p in providers_for_kind(kind))
        raise ValueError(f"Unknown {field_name} '{provider_id}'. Choose one of: {valid}.")
    if provider.kind != kind:
        raise ValueError(f"'{provider_id}' is a {provider.kind} provider, not a {kind} provider. Choose a {kind} provider for {field_name}.")
    return provider_id


def validate_settings(data: dict[str, Any]) -> dict[str, Any]:
    """Validate a (possibly partial) settings dict; return the cleaned full dict merged over defaults by the caller."""

    cleaned: dict[str, Any] = {}
    for field_name, kind in (("llm_provider", "llm"), ("tts_provider", "tts"), ("stt_provider", "stt")):
        if field_name in data:
            cleaned[field_name] = _check_provider(field_name, data[field_name], kind)
    for name in ("llm_model", "tts_voice", "tts_model"):
        if name in data:
            value = data[name]
            if value is None:
                cleaned[name] = ""
            elif isinstance(value, str):
                cleaned[name] = value.strip()
            else:
                raise ValueError(f"{name} must be text.")
    for name in ("openrouter_free_only", "onboarded"):
        if name in data:
            if not isinstance(data[name], bool):
                raise ValueError(f"{name} must be true or false.")
            cleaned[name] = data[name]
    if "duplex" in data:
        value = str(data["duplex"] or "").strip().lower()
        if value not in ("half", "full"):
            raise ValueError("duplex must be 'half' or 'full'.")
        cleaned["duplex"] = value
    if "companion_name" in data:
        value = data["companion_name"]
        if not isinstance(value, str):
            raise ValueError("companion_name must be text.")
        if "\n" in value or "\r" in value:
            raise ValueError("companion_name must not contain newlines.")
        if any(not (char == " " or char.isprintable()) for char in value):
            raise ValueError("companion_name must be printable text.")
        stripped = value.strip()
        if len(stripped) > 32:
            raise ValueError("companion_name must be at most 32 characters.")
        cleaned["companion_name"] = stripped or "CD"
    return cleaned


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"Config file {path.name} is not valid YAML. Fix it, then try again.") from exc
    if not isinstance(data, dict):
        raise ValueError("Config file must contain a mapping.")
    return data


def load_settings(config_path: str | Path) -> AppSettings:
    data = _read_yaml(Path(config_path))
    app = data.get("app") or {}
    if not isinstance(app, dict):
        raise ValueError("config field 'app' must be a mapping.")
    merged = AppSettings().as_dict()
    merged.update(validate_settings(app))
    return AppSettings(**merged)


def save_settings(config_path: str | Path, updates: dict[str, Any] | AppSettings) -> AppSettings:
    path = Path(config_path)
    data = _read_yaml(path)
    current = AppSettings().as_dict()
    existing_app = data.get("app") or {}
    if not isinstance(existing_app, dict):
        raise ValueError("config field 'app' must be a mapping.")
    current.update(validate_settings(existing_app))
    incoming = updates.as_dict() if isinstance(updates, AppSettings) else dict(updates or {})
    # An AppSettings carries every field; a plain dict may be partial.
    current.update(validate_settings(incoming))
    settings = AppSettings(**current)
    data["app"] = settings.as_dict()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            yaml.safe_dump(data, handle, sort_keys=False, allow_unicode=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return settings
