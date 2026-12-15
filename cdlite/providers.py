"""The provider catalog: one table for LLM, TTS, and STT choices."""
from __future__ import annotations
import importlib.util, os
from dataclasses import dataclass, field
from pathlib import Path

FISH_MODELS = ["s3-pro-free", "s2.1-pro-free", "s3-pro", "s2.1-pro"]
OPENAI_TTS_VOICES = ("alloy", "ash", "ballad", "coral", "echo", "fable", "onyx", "nova", "sage", "shimmer")


@dataclass(frozen=True)
class Provider:
    id: str
    label: str
    kind: str  # llm | tts | stt
    badge: str  # Local | Free | Paid | Free / Paid
    summary: str
    needs_key: bool
    key_url: str | None
    base_url: str
    models: tuple[str, ...] = ()
    default_model: str = ""
    default_voice: str = ""
    key_provider: str = ""

    def as_dict(self) -> dict:
        return {
            "id": self.id, "label": self.label, "kind": self.kind, "badge": self.badge,
            "summary": self.summary, "needs_key": self.needs_key, "key_url": self.key_url,
            "base_url": self.base_url, "models": list(self.models),
            "default_model": self.default_model or None, "default_voice": self.default_voice or None, "hosting": "local" if self.is_local else "cloud",
        }

    @property
    def canonical_key_provider(self) -> str:
        return self.key_provider or self.id

    @property
    def is_local(self) -> bool:
        return self.badge == "Local"


PROVIDERS: tuple[Provider, ...] = (
    Provider("ollama", "Ollama", "llm", "Local", "Runs chat models on your own computer.", False, None, "http://127.0.0.1:11434/v1"),
    Provider("lmstudio", "LM Studio", "llm", "Local", "Runs chat models on your own computer.", False, None, "http://127.0.0.1:1234/v1"),
    Provider("llamacpp", "llama.cpp", "llm", "Local", "Runs chat models on your own computer.", False, None, "http://127.0.0.1:8080/v1"),
    Provider("openrouter", "OpenRouter", "llm", "Free / Paid", "Cloud chat models from many providers through one key.", True, "https://openrouter.ai/keys", "https://openrouter.ai/api/v1"),
    Provider("openai", "OpenAI", "llm", "Paid", "OpenAI cloud chat models.", True, "https://platform.openai.com/api-keys", "https://api.openai.com/v1"),
    Provider("fish", "Fish Audio", "tts", "Free / Paid", "Fish Audio cloud voices, with free and paid models.", True, "https://fish.audio/", "https://api.fish.audio", models=tuple(FISH_MODELS), default_model="s3-pro-free"),
    Provider("openai_tts", "OpenAI TTS", "tts", "Paid", "OpenAI text-to-speech using your OpenAI key.", True, "https://platform.openai.com/api-keys", "https://api.openai.com/v1", models=("tts-1", "gpt-4o-mini-tts"), default_model="tts-1", default_voice="alloy", key_provider="openai"),
    Provider("kokoro", "Local voice server", "tts", "Local", "Kokoro, or any OpenAI-compatible speech server on your computer.", False, None, "http://127.0.0.1:8880/v1", models=("kokoro",), default_model="kokoro", default_voice="af_heart"),
    Provider("none", "None (text only)", "tts", "Local", "No voice output; replies stay as text.", False, None, ""),
    Provider("whisper_local", "Whisper (local)", "stt", "Local", "Speech-to-text on your own computer with faster-whisper.", False, None, "", models=("large-v3-turbo",), default_model="large-v3-turbo"),
    Provider("openai_stt", "OpenAI STT", "stt", "Paid", "OpenAI speech-to-text using your OpenAI key.", True, "https://platform.openai.com/api-keys", "https://api.openai.com/v1", models=("gpt-4o-mini-transcribe",), default_model="gpt-4o-mini-transcribe", key_provider="openai"),
    Provider("groq_stt", "Groq Whisper (cloud, free tier)", "stt", "Free", "Fast cloud speech-to-text. Free plan: 100 clips a day.", True, "https://console.groq.com/keys", "https://api.groq.com/openai/v1", models=("whisper-large-v3-turbo",), default_model="whisper-large-v3-turbo", key_provider="groq"),
)
BY_ID = {p.id: p for p in PROVIDERS}


def get_provider(provider_id: str) -> Provider | None:
    return BY_ID.get(str(provider_id or "").strip().lower())


def catalog() -> list[dict]:
    return [p.as_dict() for p in PROVIDERS]


def providers_for_kind(kind: str) -> list[Provider]:
    return [p for p in PROVIDERS if p.kind == kind]


def fish_latency(model: str) -> str:
    """Free Fish models never use low latency."""
    return "balanced" if str(model or "").endswith("-free") else "low"


def whisper_status() -> str:
    """Return ``ready``, ``not_downloaded`` or ``not_installed`` without downloading anything."""
    try:
        installed = (
            importlib.util.find_spec("faster_whisper") is not None
            and importlib.util.find_spec("huggingface_hub") is not None
        )
    except Exception:
        installed = False
    if not installed:
        return "not_installed"
    hf_home = os.environ.get("HF_HOME")
    candidates = []
    if hf_home:
        candidates.append(Path(hf_home) / "hub")
    candidates.append(Path.home() / ".cache" / "huggingface" / "hub")
    for hub in candidates:
        try:
            if hub.is_dir() and any("large-v3-turbo" in entry.name.lower() for entry in hub.iterdir()):
                return "ready"
        except OSError:
            continue
    return "not_downloaded"


def friendly_key_source(provider: Provider) -> str:
    url = provider.key_url or ""
    return url.removeprefix("https://").removeprefix("http://").rstrip("/") or provider.label
