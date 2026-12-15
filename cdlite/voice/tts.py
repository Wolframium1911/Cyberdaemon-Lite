"""Text-to-speech: print, or an OpenAI-compatible speech endpoint."""
from __future__ import annotations
import json, tempfile, urllib.error, urllib.request
from pathlib import Path
from typing import Any, Callable
from ..providers import OPENAI_TTS_VOICES, fish_latency


def fish_reference_id(voice: str | None) -> str | None:
    value = str(voice or "").strip()
    if not value or value == "af_heart" or value in OPENAI_TTS_VOICES:
        return None
    return value


def build_payload(provider_id: str, *, text: str, model: str = "", voice: str = "") -> dict[str, Any]:
    """Request body for one server TTS call."""
    if provider_id == "fish":
        payload: dict[str, Any] = {"text": text, "format": "mp3", "latency": fish_latency(model)}
        reference = fish_reference_id(voice)
        if reference:
            payload["reference_id"] = reference
        return payload
    # A local server gets WAV: every OpenAI-compatible speech server speaks it
    # (some speak nothing else), and size does not matter over loopback.
    return {"model": model, "voice": voice, "input": text, "response_format": "wav" if provider_id == "kokoro" else "mp3"}

class PrintTTS:
    """TTS that prints ``[Name] text`` instead of speaking."""
    def __init__(self, name: str = "Ada") -> None:
        self.name = name
    def speak(self, text: str) -> str:
        """Print one reply line and return it."""
        line = f"[{self.name}] {text}"; print(line); return line
    def __call__(self, text: str) -> str:
        return self.speak(text)

class SilentTTS:
    """TTS that returns text without printing or speaking."""
    def speak(self, text: str) -> str:
        """Return the text unchanged."""
        return str(text)
    def __call__(self, text: str) -> str:
        return self.speak(text)

class OpenAITTS:
    """TTS backed by ``POST {base_url}/audio/speech``."""
    def __init__(self, base_url: str = "http://127.0.0.1:8080/v1", voice: str = "alloy", api_key: str | None = None, model: str | None = None, transport: Callable[[str, dict[str, str], bytes], bytes] | None = None) -> None:
        self.base_url, self.voice, self.api_key, self.transport = str(base_url).rstrip("/"), voice, api_key or None, transport
        self.model = model or "tts-1"
    def fetch(self, text: str) -> bytes:
        """Fetch wav bytes from the speech endpoint without playing them."""
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body = json.dumps({"model": self.model, "voice": self.voice, "input": str(text), "response_format": "wav"}).encode("utf-8")
        try:
            if self.transport is not None:
                return bytes(self.transport(f"{self.base_url}/audio/speech", headers, body))
            request = urllib.request.Request(f"{self.base_url}/audio/speech", data=body, headers=headers, method="POST")
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            excerpt = ""
            try: excerpt = exc.read().decode("utf-8", errors="replace")[:200]
            except Exception: excerpt = ""
            raise RuntimeError(f"TTS request failed with status {exc.code}: {excerpt}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"TTS request failed: {exc.reason}") from exc
    def speak(self, text: str) -> str:
        """Speak or save one reply. Returns a status or a wav path."""
        audio = self.fetch(text)
        from .audio import play_wav_bytes
        if play_wav_bytes(audio):
            return "played"
        handle = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        try: handle.write(audio)
        finally: handle.close()
        print(str(Path(handle.name))); return str(Path(handle.name))
    def __call__(self, text: str) -> str:
        return self.speak(text)

def make_tts(kind: str | None = "print", name: str = "Ada", voice: str | None = None, base_url: str | None = None, api_key: str | None = None, model: str | None = None, persona_name: str | None = None, **kwargs: Any) -> Any:
    """Create a TTS engine: ``print``, ``openai``, or ``none``."""
    normalized = str(kind or "print").strip().lower()
    if normalized == "print":
        return PrintTTS(name=str(persona_name or kwargs.get("persona") or name or "Ada"))
    if normalized in ("", "none", "off"):
        return SilentTTS()
    if normalized == "openai":
        return OpenAITTS(base_url or "http://127.0.0.1:8080/v1", voice or "alloy", api_key, model)
    raise ValueError(f"unknown TTS kind: {kind}")
