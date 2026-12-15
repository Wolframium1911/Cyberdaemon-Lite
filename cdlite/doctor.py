"""``cd-lite doctor``: ordered local setup checks, one line per check."""
from __future__ import annotations
import importlib, json, os, socket, sys, urllib.error, urllib.request
from pathlib import Path
from typing import Any, Callable
from .config import load_config

def _clean(text: Any, secret: str | None = None) -> str:
    clean = " ".join(str(text).split())
    for value in {secret, os.environ.get("CDLITE_API_KEY")}:
        if value:
            clean = clean.replace(str(value), "[redacted]")
    return clean

def _model_names(data: Any) -> list[str]:
    items = data if isinstance(data, list) else (data.get("data") or data.get("models") or []) if isinstance(data, dict) else []
    names = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            names.append(item)
        elif isinstance(item, dict):
            value = item.get("id") or item.get("name") or item.get("model")
            if value:
                names.append(str(value))
    return names

def _fetch_models(base_url: str, api_key: str | None = None, opener: Callable[..., Any] | None = None) -> list[str]:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    request = urllib.request.Request(f"{str(base_url).rstrip('/')}/models", headers=headers, method="GET")
    open_fn = opener or urllib.request.urlopen
    with open_fn(request, timeout=5) as response:
        raw = response.read()
        data = raw if isinstance(raw, (dict, list)) else json.loads(raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw))
    return _model_names(data)

def _probe_up(url: str, opener: Callable[..., Any] | None = None) -> bool:
    request = urllib.request.Request(url, method="GET")
    open_fn = opener or urllib.request.urlopen
    with open_fn(request, timeout=0.8) as response:
        status = getattr(response, "status", 200)
        return int(status or 200) < 400


def _provider_report(config_path, ok, fix) -> None:
    """One line per provider selected in the ``app:`` settings, if present."""
    try:
        import yaml
        data = yaml.safe_load(Path(str(config_path)).read_text(encoding="utf-8")) if Path(str(config_path)).is_file() else {}
    except Exception:
        return
    if not isinstance(data, dict) or not isinstance(data.get("app"), dict):
        return
    from .providers import friendly_key_source, get_provider, whisper_status
    from .secrets import SecretStore
    from .settings import load_settings
    try:
        settings = load_settings(config_path)
    except Exception as exc:
        fix(f"App settings are not valid: {exc} Fix the app settings in config.yaml, then run cd-lite doctor again.")
        return
    store = SecretStore()
    for provider_id in (settings.llm_provider, settings.tts_provider, settings.stt_provider):
        entry = get_provider(provider_id)
        if entry is None:
            continue
        if entry.id == "none":
            ok(f"{entry.label}: text only mode needs no voice server.")
        elif entry.id == "whisper_local":
            (ok if whisper_status() == "ready" else fix)(f"{entry.label}: local model {entry.default_model} is ready." if whisper_status() == "ready" else f"{entry.label}: local model {entry.default_model} is not downloaded yet. Download it, then run cd-lite doctor again.")
        elif entry.needs_key and not store.persistent:
            fix(f"{entry.label}: keys can only be kept in memory on this system, so they are lost on restart. Install the keyring extra: .venv/bin/python -m pip install -e \".[keyring]\".")
        elif entry.needs_key:
            (ok if store.status(entry.canonical_key_provider)["set"] else fix)(f"{entry.label}: key is saved." if store.status(entry.canonical_key_provider)["set"] else f"{entry.label}: no key is saved. Paste one from {friendly_key_source(entry)}.")
        elif entry.base_url:
            base = entry.base_url.rstrip("/")
            url = base.removesuffix("/v1") + "/api/tags" if entry.id == "ollama" else base + "/models"
            try:
                up = _probe_up(url)
            except Exception:
                up = False
            (ok if up else fix)(f"{entry.label}: local server is up." if up else f"{entry.label}: local server is not reachable at {entry.base_url}. Start it and try again.")
        else:
            ok(f"{entry.label}: ready.")


def _has_input_device() -> bool:
    sounddevice = importlib.import_module("sounddevice")
    for device in sounddevice.query_devices() or []:
        try:
            channels = device["max_input_channels"]
        except Exception:
            channels = getattr(device, "max_input_channels", 0)
        if channels and int(channels) > 0:
            return True
    return False

def run_doctor(config_path: str | Any = "config.yaml", opener: Callable[..., Any] | None = None, face: bool = False) -> int:
    """Run every check in order. Return 0 only when no line starts with FIX."""
    failures = 0
    secret: str | None = None

    def ok(message: str, aligned: bool = False) -> None:
        print(f"OK   {_clean(message, secret)}")

    def fix(message: str, aligned: bool = False) -> None:
        nonlocal failures
        failures += 1
        print(f"FIX  {_clean(message, secret)}")

    version = sys.version_info
    version_text = f"{version.major}.{version.minor}.{version.micro}"
    if version >= (3, 10):
        ok(f"Python {version_text} (>= 3.10).")
    else:
        fix(f"Python {version_text} is too old: install Python 3.10 or newer from https://www.python.org/downloads/ and run the installer again.")
    try:
        config = load_config(config_path)
    except FileNotFoundError:
        fix("Config not found: copy config.example.yaml to config.yaml, edit it, then run cd-lite doctor again.")
        return 1
    except Exception as exc:
        message = str(exc).removeprefix("Could not start CD Lite: ")
        fix(f"Config is not valid: {message} Fix the config file, then run cd-lite doctor again.")
        return 1
    secret = config.api_key
    ok("Config found and valid.")
    base_url = str(config.llm.base_url)
    try:
        models = _fetch_models(base_url, config.api_key, opener)
    except urllib.error.HTTPError as exc:
        fix(f"Model server is not reachable at {base_url}: {exc} Start the model server or check llm.base_url in config.yaml.")
    except Exception:
        fix(f"Can't reach the model server at {base_url}. Start llama.cpp, Ollama or LM Studio, or set llm.base_url in config.yaml.", aligned=True)
    else:
        if config.llm.model in models:
            ok(f"Model server reachable and model '{config.llm.model}' is listed.")
        else:
            seen = ", ".join(_clean(name, secret) for name in models[:5]) or "none"
            fix(f"Model '{config.llm.model}' is not listed by the server at {base_url} (saw: {seen}): pull that model on the server or set llm.model to a listed name.")
    if str(config.voice.tts or "").strip().lower() == "openai":
        tts_base = str(getattr(config.voice, "tts_base_url", "") or base_url)
        try:
            _fetch_models(tts_base, config.api_key, opener)
        except Exception as exc:
            fix(f"TTS server is not reachable at {tts_base}: {exc} Start the TTS server (see the Kokoro-FastAPI preset in README.md) or check voice.tts_base_url.")
        else:
            ok(f"TTS server reachable at {tts_base}.")
    if str(config.voice.stt or "none").strip().lower() not in ("", "none", "off"):
        missing = []
        for module in ("faster_whisper", "sounddevice"):
            try:
                importlib.import_module(module)
            except Exception:
                missing.append(module)
        if missing:
            fix(f"{' and '.join(missing)} is not importable: install the voice extra with pip install -e .[voice] or run the installer with --voice.")
        else:
            ok("faster-whisper and sounddevice are importable.")
        try:
            has_device = _has_input_device()
        except Exception:
            has_device = False
        if has_device:
            ok("At least one audio input device is available.")
        else:
            fix("No audio input device found: connect a microphone, check the OS sound settings, and install the voice extra if needed.")
    _provider_report(config_path, ok, fix)
    face_cfg = getattr(config, "face", None)
    if face or (face_cfg is not None and getattr(face_cfg, "enabled", False)):
        raw_port = getattr(face_cfg, "port", 8765) if face_cfg is not None else 8765
        port = int(8765 if raw_port is None else raw_port)
        sock = socket.socket()
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            fix(f"Port {port} is already in use. Close what uses it or set face.port in config.yaml.", aligned=True)
        else:
            ok(f"Face page port {port} is free.", aligned=True)
        finally:
            sock.close()
    return 1 if failures else 0

doctor_main = run_doctor
