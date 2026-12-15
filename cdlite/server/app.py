"""CD Lite 2 web server: FastAPI on 127.0.0.1, Host + token guards, no CORS."""
from __future__ import annotations
import asyncio, dataclasses, json, logging, os, re, secrets, threading, webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
import httpx
from urllib.parse import urlparse
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from ..agent import Agent
from ..config import Config, load_config
from ..guards import reply as reply_guard
from ..llm import ChatClient
from ..memory import Memory
from ..models import WhisperDownloadManager
from ..persona import Persona, load_persona
from ..providers import PROVIDERS, Provider, fish_latency, friendly_key_source, get_provider, whisper_status, OPENAI_TTS_VOICES
from ..secrets import SecretStore
from ..settings import AppSettings, load_settings, save_settings
from ..voice import stt as stt_mod, tts as tts_mod

log = logging.getLogger("cdlite.server")
try:
    _log_dir = Path("logs"); _log_dir.mkdir(exist_ok=True)
    _fh = logging.FileHandler(_log_dir / "cdlite.log", encoding="utf-8")
    _fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    if not any(isinstance(h, logging.FileHandler) for h in log.handlers): log.addHandler(_fh)
    log.setLevel(logging.INFO)
except Exception:
    pass
_WEB_DIR = Path(__file__).resolve().parents[1] / "web"
_INDEX = _WEB_DIR / "index.html"


def _host_ok(host: str | None) -> bool:
    value = str(host or "").strip().lower()
    if not value or value.startswith("["):
        return False
    name, sep, port = value.rpartition(":")
    if sep and not port.isdigit():
        return False
    return (name if sep else value) in ("127.0.0.1", "localhost")


_EXPLICIT_MEMORY = re.compile(
    r"^\s*(?:hey[,\s]+|please[,\s]+|por favor[,\s]+)?(?:remember|recuerda|acu[eé]rdate(?:\s+de)?)(?:\s+(?:that|que))?\s*[:,]?\s+(?P<fact>.{3,})$",
    re.IGNORECASE | re.DOTALL,
)


def explicit_memory(text: str) -> str | None:
    """The fact in "remember that ..." / "recuerda que ...", or None."""
    match = _EXPLICIT_MEMORY.match(str(text or ""))
    if not match:
        return None
    fact = match.group("fact").strip().rstrip(".!")
    marked = re.search(r"(?:remember|recuerda|acu[eé]rdate(?:\s+de)?)\s+(?:that|que)\b|[:]", match.group(0)[: match.start("fact")], re.IGNORECASE)
    # "remember this" points at something else; without "that"/"que"/":" it
    # takes a real sentence (three words) before anything is saved.
    if not marked and len(fact.split()) < 3:
        return None
    if re.match(r"to\s", fact, re.IGNORECASE):  # "remember to call mom" is a reminder, not a fact
        return None
    return fact[:500] if len(fact) >= 3 else None


def _token_ok(candidate: str | None, expected: str) -> bool:
    return secrets.compare_digest(str(candidate or "").encode("utf-8"), str(expected).encode("utf-8"))


def _origin_ok(origin: str | None, host: str | None) -> bool:
    if not origin:
        return True
    try:
        origin_host = urlparse(origin).netloc
    except Exception:
        return False
    if not origin_host or not host:
        return False
    if origin_host == host:
        return True

    def loopback(value: str) -> bool:
        name = value.rpartition(":")[0] if value.startswith("[") else value.split(":")[0]
        return name.strip("[]") in ("127.0.0.1", "localhost", "::1")

    return loopback(origin_host) and loopback(host)


def _model_ids(payload: Any) -> list[str]:
    items = payload if isinstance(payload, list) else (payload.get("data") or payload.get("models") or []) if isinstance(payload, dict) else []
    out = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and (item.get("id") or item.get("name") or item.get("model")):
            out.append(str(item.get("id") or item.get("name") or item.get("model")))
    return out


class _UpstreamFailure(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message); self.status = status


def create_app(config_path: str | Path = "config.yaml", *, secret_store: SecretStore | None = None, token: str | None = None, transport: httpx.AsyncBaseTransport | None = None, port: int | None = None, config: str | Path | None = None) -> FastAPI:
    path = Path(config or config_path)
    store = secret_store or SecretStore()
    session_token = token or secrets.token_urlsafe(32)

    def redact(text: Any) -> str:
        return store.redact(str(text))

    def load_settings_safe():
        try:
            return load_settings(path)
        except Exception:
            return AppSettings()

    def schedule_whisper_warmup() -> bool:
        """Start loading a downloaded local Whisper model in the background."""
        try:
            if load_settings_safe().stt_provider != "whisper_local":
                return False
            if whisper_status() != "ready":
                return False
            return bool(stt_mod.warm_up_local_whisper())
        except Exception as exc:
            log.warning("Whisper warm-up failed: %s", redact(str(exc) or type(exc).__name__))
            return False

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        schedule_whisper_warmup()
        yield

    app = FastAPI(title="CD Lite 2", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.config_path, app.state.secret_store, app.state.token, app.state.transport, app.state.port = path, store, session_token, transport, port
    whisper_models = WhisperDownloadManager()
    app.state.whisper_models = whisper_models

    def err(detail: str, status: int = 400) -> JSONResponse:
        return JSONResponse({"detail": redact(detail)}, status_code=status)

    def key_for(provider: Provider) -> str | None:
        try:
            value = store.get(provider.canonical_key_provider)
        except Exception:
            value = None
        if not value and provider.canonical_key_provider == "openai":
            value = os.environ.get("CDLITE_API_KEY") or None
            if value:
                store.note_key(value)
        return value

    def provider_named(name: str, settings: Any = None) -> Provider | None:
        """A provider with the server address the user set for it, if any."""
        entry = get_provider(name)
        if entry is None or not entry.is_local:
            return entry
        urls = getattr(settings if settings is not None else load_settings_safe(), "local_urls", None) or {}
        url = urls.get(entry.id) if isinstance(urls, dict) else None
        return dataclasses.replace(entry, base_url=url) if url else entry

    def provider_for_key_request(name: str) -> Provider | None:
        """Resolve a provider id for key/test routes; ``groq`` is the Groq key id."""
        entry = provider_named(name)
        if entry is None and str(name or "").strip().lower() == "groq":
            entry = get_provider("groq_stt")
        return entry

    def headers_for(provider: Provider, key: str | None, json_body: bool = False) -> dict[str, str]:
        headers = ({"Authorization": f"Bearer {key}"} if key else {}) | ({"Content-Type": "application/json"} if json_body else {})
        if provider.id == "openrouter":
            headers.update({"HTTP-Referer": "http://localhost", "X-Title": "CD Lite"})
        return headers

    def speech_request(provider: Provider, key: str | None, model: str, voice: str, text: str) -> tuple[str, dict[str, str], dict]:
        """The one upstream speech request shape, shared by /api/tts and its test."""
        if provider.id == "fish":
            headers = {"Authorization": f"Bearer {key}" if key else "", "model": model, "Content-Type": "application/json"}
            headers = {name: value for name, value in headers.items() if value}
            url = provider.base_url.rstrip("/") + "/v1/tts"
        else:
            headers = headers_for(provider, key, json_body=True)
            url = provider.base_url.rstrip("/") + "/audio/speech"
        return url, headers, tts_mod.build_payload(provider.id, text=text, model=model, voice=voice)

    def upstream_message(provider: Provider, status: int | None = None, model: str = "", timeout: bool = False) -> str:
        if timeout:
            return "The model took longer than timeout_s=60 seconds."
        if provider.id == "groq_stt" and status == 429:
            return "Groq's free limit was reached. Try again in a minute, or switch to local Whisper."
        if provider.id == "groq_stt" and status in (401, 403):
            return f"Groq rejected the key. Paste a new one from {friendly_key_source(provider)}."
        if status in (401, 403):
            return f"{provider.label} rejected the key. Paste a new one from {friendly_key_source(provider)}."
        if status == 404 and model:
            return f"{provider.label} has no model named '{model}'. Pull that model or choose another in settings."
        if status is not None:
            return f"{provider.label} returned an error (status {status}). Try again or check the provider settings."
        if provider.is_local and provider.base_url:
            return f"Could not reach {provider.label} at {provider.base_url}. Start it and try again."
        return f"Could not reach {provider.label}. Check your connection and try again."

    def probe_url(provider: Provider) -> str:
        base = provider.base_url.rstrip("/")
        return base.removesuffix("/v1") + "/api/tags" if provider.id == "ollama" else base + "/models"

    async def detect_all() -> dict[str, Any]:
        current = load_settings_safe()
        targets = [provider_named(pid, current) for pid in ("ollama", "lmstudio", "llamacpp", "kokoro")]
        async with httpx.AsyncClient(transport=transport, timeout=0.8) as client:
            async def probe(provider: Provider) -> bool:
                try:
                    return (await client.get(probe_url(provider), headers=headers_for(provider, key_for(provider)), timeout=0.8)).status_code < 400
                except Exception:
                    return False
            values = await asyncio.gather(*(probe(p) for p in targets if p))
        results = {p.id: bool(up) for p, up in zip([p for p in targets if p], values)}
        results["whisper_local"], results["whisper_status"] = whisper_status() == "ready", whisper_status()
        results["whisper_device"] = stt_mod.loaded_device()
        return results

    async def fetch_models(provider: Provider, client: httpx.AsyncClient, settings: Any) -> list[str]:
        if provider.id in ("fish", "openai_tts", "openai_stt", "groq_stt", "whisper_local"):
            return list(provider.models)
        if provider.id == "none":
            return []
        try:
            resp = await client.get(probe_url(provider), headers=headers_for(provider, key_for(provider)), timeout=8)
        except Exception as exc:
            raise _UpstreamFailure(redact(upstream_message(provider))) from exc
        if resp.status_code >= 400:
            raise _UpstreamFailure(redact(upstream_message(provider, resp.status_code)), resp.status_code)
        try:
            models = _model_ids(resp.json())
        except Exception as exc:
            raise _UpstreamFailure(redact(f"{provider.label} sent a reply that is not valid JSON."), resp.status_code) from exc
        if provider.id == "openrouter" and getattr(settings, "openrouter_free_only", True):
            models = [m for m in models if m.endswith(":free")]
        return models

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if not _host_ok(request.headers.get("host")):
            return PlainTextResponse("Misdirected request.", status_code=421)
        if request.method != "GET" and not _token_ok(request.headers.get("x-cdlite-token"), session_token):
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        if request.method not in ("GET", "HEAD") and not _origin_ok(request.headers.get("origin"), request.headers.get("host")):
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        return await call_next(request)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.error("Server error: %s", redact(str(exc) or type(exc).__name__))
        return JSONResponse({"detail": "Something went wrong on the server. Try again."}, status_code=500)

    @app.get("/")
    async def index():
        try:
            page = _INDEX.read_text(encoding="utf-8")
        except OSError:
            page = "<p>CD Lite 2 server is running</p>"
        return HTMLResponse(page.replace("__CDLITE_TOKEN__", session_token))

    @app.get("/api/providers")
    async def providers():
        detected = await detect_all()
        current = load_settings_safe()
        entries = []
        for provider in PROVIDERS:
            entry = provider_named(provider.id, current).as_dict()
            entry["default_base_url"] = provider.base_url
            try:
                entry["key"] = store.status(provider.canonical_key_provider)
            except Exception:
                entry["key"] = {"set": False, "last4": None}
            entry["key"]["persistent"] = bool(getattr(store, "persistent", False))
            if provider.is_local:
                if provider.id == "whisper_local":
                    entry["available"], entry["status"] = bool(detected.get("whisper_local")), detected.get("whisper_status", "not_downloaded")
                elif provider.id == "none":
                    entry["available"] = True
                else:
                    entry["available"] = bool(detected.get(provider.id, False))
            entries.append(entry)
        return {"providers": entries}

    @app.get("/api/local/detect")
    async def local_detect():
        d = await detect_all()
        return {"ollama": bool(d.get("ollama")), "lmstudio": bool(d.get("lmstudio")), "llamacpp": bool(d.get("llamacpp")), "kokoro": bool(d.get("kokoro")), "whisper_local": bool(d.get("whisper_local")), "whisper_status": d.get("whisper_status", "not_downloaded"), "whisper_device": d.get("whisper_device")}

    @app.get("/api/models")
    async def models(provider: str | None = None):
        settings = load_settings_safe()
        entry = provider_named((provider or settings.llm_provider or "").strip().lower(), settings)
        if entry is None:
            return err(f"Unknown provider '{provider}'.", 404)
        async with httpx.AsyncClient(transport=transport, timeout=8) as client:
            try:
                found = await fetch_models(entry, client, settings)
            except _UpstreamFailure as exc:
                return {"provider": entry.id, "models": [], "message": redact(str(exc))}
        return {"provider": entry.id, "models": found}

    @app.put("/api/keys/{provider}")
    async def put_key(provider: str, request: Request):
        entry = provider_for_key_request(provider)
        if entry is None:
            return err(f"Unknown provider '{provider}'.", 404)
        try:
            body = await request.json()
        except Exception:
            return err('Send JSON like {"key": "..."}.')
        try:
            return store.set(entry.canonical_key_provider, str((body or {}).get("key") or ""))
        except ValueError as exc:
            return err(str(exc))

    @app.delete("/api/keys/{provider}")
    async def delete_key(provider: str):
        entry = provider_for_key_request(provider)
        if entry is None:
            return err(f"Unknown provider '{provider}'.", 404)
        try:
            store.delete(entry.canonical_key_provider)
            remaining = store.status(entry.canonical_key_provider)
        except Exception:
            return err(f"Could not remove the saved {entry.label} key. Try again.", 500)
        if remaining.get("set"):
            return err(f"Could not remove the saved {entry.label} key. Try again.", 500)
        return {"set": False, "last4": None}


    def _persona_path() -> Path:
        try:
            cfg = load_config(path)
            pp = Path(cfg.persona_path)
        except Exception:
            pp = Path("personas/sample.yaml")
        return pp if pp.is_absolute() else (Path.cwd() / pp)

    def _preset_dirs() -> list[Path]:
        here = Path(__file__).resolve().parents[2] / "personas" / "presets"
        return [_persona_path().parent / "presets", Path.cwd() / "personas" / "presets", here]

    def _yaml_extras(pp: Path) -> dict:
        import yaml as _yaml
        try:
            data = _yaml.safe_load(pp.read_text(encoding="utf-8")) or {}
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    # Starting points for a persona: pick one, then make it yours.
    @app.get("/api/personas")
    async def list_personas():
        seen: set[str] = set(); presets: list[dict] = []
        for folder in _preset_dirs():
            if not folder.is_dir():
                continue
            for file in sorted(folder.glob("*.yaml")):
                try:
                    persona = load_persona(file)
                except Exception:
                    continue
                extra = _yaml_extras(file)
                pid = str(extra.get("preset") or file.stem)
                if pid in seen:
                    continue
                seen.add(pid)
                presets.append({"id": pid, "title": str(extra.get("title") or persona.name), "tagline": str(extra.get("tagline") or ""),
                                "name": persona.name, "system_prompt": persona.system_prompt, "greeting": persona.greeting, "style": persona.style})
            if presets:
                break
        order = {"cd": 0}
        presets.sort(key=lambda p: (order.get(p["id"], 1), p["title"].lower()))
        return {"presets": presets}

    @app.get("/api/persona")
    async def get_persona():
        pp = _persona_path()
        try:
            persona = load_persona(pp)
            extra = _yaml_extras(pp)
            return {"name": persona.name, "system_prompt": persona.system_prompt, "greeting": persona.greeting, "style": persona.style, "path": str(pp),
                    "preset": str(extra.get("preset") or ""), "title": str(extra.get("title") or "")}
        except Exception as exc:
            return {"name": load_settings_safe().companion_name, "system_prompt": "", "greeting": "", "style": [], "path": str(pp), "error": redact(str(exc))}

    @app.put("/api/persona")
    async def put_persona(request: Request):
        try:
            data = await request.json()
        except Exception:
            return err("Send JSON with name and system_prompt.")
        if not isinstance(data, dict):
            return err("Persona data must be an object.")
        name = str(data.get("name") or "").strip()[:64]
        prompt = str(data.get("system_prompt") or "").strip()
        if not name or not prompt:
            return err("Persona needs a name and a system prompt.")
        style = data.get("style") or []
        if not isinstance(style, list):
            return err("Style must be a list of rules.")
        import yaml as _yaml
        pp = _persona_path(); pp.parent.mkdir(parents=True, exist_ok=True)
        payload = {"name": name, "system_prompt": prompt, "greeting": str(data.get("greeting") or ""), "style": [str(s) for s in style]}
        preset = str(data.get("preset") or "").strip()[:40]
        title = str(data.get("title") or "").strip()[:80]
        if preset:
            payload["preset"] = preset
        if title:
            payload["title"] = title
        pp.write_text(_yaml.safe_dump(payload, sort_keys=False, allow_unicode=True), encoding="utf-8")
        log.info("Persona saved to %s", pp)
        return {"ok": True, "path": str(pp)}

    @app.get("/api/settings")
    async def get_settings():
        try:
            return load_settings(path).as_dict()
        except ValueError as exc:
            return err(str(exc))

    @app.put("/api/settings")
    async def put_settings(request: Request):
        try:
            body = await request.json()
        except Exception:
            return err("Settings must be sent as JSON.")
        if not isinstance(body, dict):
            return err("Settings must be sent as a JSON object.")
        try:
            saved = save_settings(path, body)
        except ValueError as exc:
            return err(str(exc))
        if saved.stt_provider == "whisper_local":
            schedule_whisper_warmup()
        return saved.as_dict()

    async def _post_check(provider: Provider, client: httpx.AsyncClient, url: str, payload: dict, key: str | None, model: str = "", require_content: bool = False, headers: dict[str, str] | None = None) -> dict:
        try:
            resp = await client.post(url, headers=headers if headers is not None else headers_for(provider, key, json_body=True), json=payload, timeout=15)
        except httpx.TimeoutException:
            return {"ok": False, "message": redact(upstream_message(provider, timeout=True))}
        except Exception:
            return {"ok": False, "message": redact(upstream_message(provider))}
        if resp.status_code in (400, 422):
            reason = _excerpt(resp, key)
            try:
                found = resp.json()
                found = found.get("error") or found.get("detail") or found if isinstance(found, dict) else found
                reason = str(found.get("message") if isinstance(found, dict) else found)[:200] or reason
            except Exception:
                pass
            return {"ok": False, "message": redact(f"{provider.label} refused the request: {reason}")}
        if resp.status_code >= 400:
            return {"ok": False, "message": redact(upstream_message(provider, resp.status_code, model))}
        if require_content and not resp.content:
            return {"ok": False, "message": redact(f"{provider.label} sent no audio back. Try again.")}
        return {"ok": True, "message": redact(f"{provider.label} is working.")}

    async def _test_llm(provider: Provider, client: httpx.AsyncClient, settings: Any) -> dict:
        key = key_for(provider)
        if provider.needs_key and not key:
            return {"ok": False, "message": redact(f"No {provider.label} key is saved. Paste one from {friendly_key_source(provider)}")}
        try:
            found = await fetch_models(provider, client, settings)
        except _UpstreamFailure as exc:
            return {"ok": False, "message": redact(str(exc))}
        chosen = settings.llm_model if provider.id == settings.llm_provider and settings.llm_model else (found[0] if found else "")
        if not chosen:
            return {"ok": False, "message": redact(f"{provider.label} has no models listed. Pull a model or choose another in settings.")}
        return await _post_check(provider, client, provider.base_url.rstrip("/") + "/chat/completions", {"model": chosen, "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 1, "temperature": 0}, key, model=chosen)

    async def _test_speech(provider: Provider, client: httpx.AsyncClient, settings: Any) -> dict:
        key = key_for(provider)
        if provider.needs_key and not key:
            return {"ok": False, "message": redact(f"No {provider.label} key is saved. Paste one from {friendly_key_source(provider)}")}
        mine = provider.id == settings.tts_provider
        chosen_model = (settings.tts_model or "").strip() if mine else ""
        chosen_voice = (settings.tts_voice or "").strip() if mine else ""
        if provider.id == "fish":
            model = chosen_model or provider.default_model or "s3-pro-free"
            voice = chosen_voice
        elif provider.id == "openai_tts":
            model = chosen_model or provider.default_model or "tts-1"
            voice = chosen_voice if chosen_voice in OPENAI_TTS_VOICES else "alloy"
        else:
            model = chosen_model or provider.default_model or "kokoro"
            voice = chosen_voice or provider.default_voice or "af_heart"
        url, headers, payload = speech_request(provider, key, model, voice, "Hi")
        return await _post_check(provider, client, url, payload, key, headers=headers, require_content=True)

    async def _test_groq_stt(provider: Provider, client: httpx.AsyncClient) -> dict:
        key = key_for(provider)
        if not key:
            return {"ok": False, "message": redact(f"No Groq key is saved. Paste one from {friendly_key_source(provider)}")}
        try:
            resp = await client.get(provider.base_url.rstrip("/") + "/models", headers=headers_for(provider, key), timeout=15)
        except httpx.TimeoutException:
            return {"ok": False, "message": redact(upstream_message(provider, timeout=True))}
        except Exception:
            return {"ok": False, "message": redact(upstream_message(provider))}
        if resp.status_code >= 400:
            return {"ok": False, "message": redact(upstream_message(provider, resp.status_code))}
        return {"ok": True, "message": redact(f"{provider.label} is working.")}

    @app.post("/api/test/{provider}")
    async def test_provider(provider: str, request: Request):
        entry = provider_for_key_request(provider)
        if entry is None:
            return JSONResponse({"ok": False, "message": redact(f"Unknown provider '{provider}'.")}, status_code=404)
        settings = load_settings_safe()
        # The Test button sends what is on screen, saved or not: a test of the
        # old choice would pass while the one you just picked fails.
        try:
            shown = await request.json() if (await request.body()) else {}
        except Exception:
            shown = {}
        if isinstance(shown, dict):
            if entry.kind == "llm" and isinstance(shown.get("model"), str) and shown["model"].strip():
                settings = dataclasses.replace(settings, llm_provider=entry.id, llm_model=shown["model"].strip())
            elif entry.kind == "tts":
                pick = {k: shown[k].strip() for k in ("model", "voice") if isinstance(shown.get(k), str) and shown[k].strip()}
                if pick:
                    settings = dataclasses.replace(settings, tts_provider=entry.id, tts_model=pick.get("model", ""), tts_voice=pick.get("voice", ""))
        if entry.id == "none":
            return {"ok": True, "message": "Text only mode is ready."}
        if entry.id == "whisper_local":
            status = whisper_status()
            if status == "ready":
                return {"ok": True, "message": "Whisper (local) is ready."}
            if status == "not_installed":
                return {"ok": False, "message": stt_mod.WHISPER_NOT_INSTALLED_MESSAGE}
            return {"ok": False, "message": "The local Whisper model large-v3-turbo is not downloaded yet."}
        if entry.id == "openai_stt":
            return {"ok": bool(key_for(entry)), "message": "OpenAI STT is ready to use the saved OpenAI key." if key_for(entry) else redact(f"No OpenAI key is saved. Paste one from {friendly_key_source(entry)}")}
        async with httpx.AsyncClient(transport=transport, timeout=15) as client:
            if entry.id == "groq_stt":
                result = await _test_groq_stt(entry, client)
            elif entry.kind == "llm":
                result = await _test_llm(entry, client, settings)
            else:
                result = await _test_speech(entry, client, settings)
        log.info("Provider test %s: ok=%s", entry.id, result.get("ok"))
        return result

    def _excerpt(resp: httpx.Response, key: str | None = None) -> str:
        text = redact(resp.text or "")
        if key:
            text = text.replace(key, "[redacted]")
        return " ".join(text.split())[:200]

    def _clean_model_status(data: dict) -> dict:
        out = dict(data)
        if out.get("message"):
            out["message"] = redact(out["message"])
        return out

    @app.post("/api/stt")
    async def stt(request: Request):
        settings = load_settings_safe()
        body = await request.body()
        if len(body) > 25 * 1024 * 1024:
            return err("That audio is too large. Recordings are limited to 25 MB.", 413)
        if not body:
            return err("No audio was sent.")
        if settings.stt_provider == "whisper_local":
            suffix = ".wav" if "wav" in (request.headers.get("content-type") or "") else ".webm"
            try:
                text = await asyncio.to_thread(stt_mod.transcribe_local, body, suffix)
            except stt_mod.ModelMissingError as exc:
                message = str(exc) if "not installed" in str(exc).lower() else "Download the Whisper model in Settings > Voice first."
                return JSONResponse({"error": "model_missing", "message": message}, status_code=409)
            except Exception as exc:
                log.error("STT failed: %s", redact(str(exc) or type(exc).__name__))
                return err("Could not transcribe that audio. Try again.", 502)
            return {"text": text}
        provider = get_provider("groq_stt" if settings.stt_provider == "groq_stt" else "openai_stt")
        assert provider is not None
        is_groq = provider.id == "groq_stt"
        key = key_for(provider)
        if not key:
            if is_groq:
                return err(redact(f"No Groq key is saved. Paste one from {friendly_key_source(provider)}"), 502)
            return err(redact(f"No OpenAI key is saved. Paste one from {friendly_key_source(provider)}"), 502)
        store.note_key(key)
        url = provider.base_url.rstrip("/") + "/audio/transcriptions"
        filename = "speech.wav" if "wav" in (request.headers.get("content-type") or "") else "speech.webm"
        files = {"file": (filename, body, request.headers.get("content-type") or "audio/webm")}
        if is_groq:
            configured_model = str(getattr(settings, "stt_model", "") or "").strip()
            groq_model = configured_model or provider.default_model or "whisper-large-v3-turbo"
            form_data: dict[str, str] = {"model": groq_model, "response_format": "json"}
        else:
            form_data = {"model": "gpt-4o-mini-transcribe"}
        try:
            async with httpx.AsyncClient(transport=transport, timeout=60) as client:
                resp = await client.post(url, headers={"Authorization": f"Bearer {key}"}, files=files, data=form_data)
        except httpx.TimeoutException:
            return err("Speech-to-text timed out. Try again.", 502)
        except Exception as exc:
            log.error("STT upstream failed: %s", redact(str(exc) or type(exc).__name__))
            if is_groq:
                return err("Could not reach Groq speech-to-text. Check your connection and try again.", 502)
            return err("Could not reach OpenAI speech-to-text. Check your connection and try again.", 502)
        if resp.status_code >= 400:
            if is_groq and resp.status_code in (401, 403, 429):
                return err(redact(upstream_message(provider, resp.status_code)), 502)
            return err(redact(f"Speech-to-text returned status {resp.status_code}: {_excerpt(resp, key)}"), 502)
        try:
            payload = resp.json()
        except Exception:
            return err("Speech-to-text sent a reply that is not valid JSON.", 502)
        return {"text": str(payload.get("text") or "") if isinstance(payload, dict) else ""}

    @app.post("/api/tts")
    async def tts(request: Request):
        settings = load_settings_safe()
        try:
            body = await request.json()
        except Exception:
            return err('Send JSON like {"text": "..."}.')
        text = str(body.get("text") or "") if isinstance(body, dict) else ""
        if not text.strip():
            return err("No text to speak.")
        if len(text) > 1000:
            return err("That text is too long. Speech is limited to 1000 characters.", 413)
        provider_id = settings.tts_provider
        # Settings' Test plays a sample of the voice on screen, saved or not.
        preview = body.get("preview") if isinstance(body, dict) else None
        if isinstance(preview, dict) and getattr(get_provider(str(preview.get("provider") or "")), "kind", "") == "tts":
            provider_id = str(preview["provider"]).strip().lower()
            settings = dataclasses.replace(settings, tts_provider=provider_id, tts_model=str(preview.get("model") or "").strip(), tts_voice=str(preview.get("voice") or "").strip())
        if provider_id == "none":
            return Response(status_code=204)
        provider = provider_named(provider_id, settings)
        if provider is None:
            return err(f"Unknown text-to-speech provider '{provider_id}'.", 404)
        key = key_for(provider)
        if provider.needs_key and not key:
            return err(redact(f"No {provider.label} key is saved. Paste one from {friendly_key_source(provider)}"), 502)
        if key:
            store.note_key(key)
        raw_model, raw_voice = (settings.tts_model or "").strip(), (settings.tts_voice or "").strip()
        if provider_id == "fish":
            model = raw_model or provider.default_model or "s3-pro-free"
            voice = raw_voice
        elif provider_id == "openai_tts":
            model = raw_model or provider.default_model or "tts-1"
            voice = raw_voice if raw_voice in OPENAI_TTS_VOICES else "alloy"
        else:  # kokoro: the same OpenAI shape against a local OpenAI-compatible
            model = raw_model or provider.default_model or "kokoro"
            voice = raw_voice or provider.default_voice or "af_heart"
        url, headers, payload = speech_request(provider, key, model, voice, text)
        try:
            async with httpx.AsyncClient(transport=transport, timeout=30) as client:
                resp = await client.post(url, headers=headers, json=payload)
        except httpx.ConnectError:
            if provider_id == "kokoro":
                return err(f"Could not reach the local voice server at {provider.base_url}. Start it, or fix its address in Settings > Voice.", 502)
            return err(redact(f"Could not reach {provider.label}. Check your connection and try again."), 502)
        except httpx.TimeoutException:
            return err(redact(f"{provider.label} timed out. Try again."), 502)
        except Exception as exc:
            log.error("TTS upstream failed: %s", redact(str(exc) or type(exc).__name__))
            return err(redact(f"Could not reach {provider.label}. Check your connection and try again."), 502)
        if resp.status_code >= 400:
            return err(redact(f"{provider.label} returned status {resp.status_code}: {_excerpt(resp, key)}"), 502)
        sent = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        return Response(content=resp.content, media_type=sent if sent.startswith("audio/") else ("audio/wav" if provider.is_local else "audio/mpeg"))

    @app.get("/api/voices")
    async def voices(provider: str = "kokoro"):
        """Voices a local speech server lists (Kokoro and most compatible servers)."""
        entry = provider_named(provider)
        if entry is None or entry.id != "kokoro":
            return {"provider": provider, "voices": [], "message": "Only a local voice server lists its voices."}
        try:
            async with httpx.AsyncClient(transport=transport, timeout=5) as client:
                resp = await client.get(entry.base_url.rstrip("/") + "/audio/voices", timeout=5)
            data = resp.json() if resp.status_code < 400 else None
        except Exception:
            data = None
        if data is None:
            return {"provider": entry.id, "voices": [], "message": "This server does not list its voices. Type a voice name."}
        items = data.get("voices", data.get("data", [])) if isinstance(data, dict) else data
        names = []
        for item in items if isinstance(items, list) else []:
            name = item if isinstance(item, str) else (item.get("name") or item.get("id") or item.get("voice_id")) if isinstance(item, dict) else None
            if isinstance(name, str) and name.strip() and name.strip() not in names:
                names.append(name.strip())
        return {"provider": entry.id, "voices": names[:200]}

    @app.get("/api/models/whisper")
    async def whisper_model():
        return _clean_model_status(await asyncio.to_thread(whisper_models.info))

    @app.post("/api/models/whisper/download")
    async def whisper_download():
        return _clean_model_status(whisper_models.start())

    @app.get("/api/models/whisper/download")
    async def whisper_download_status():
        return _clean_model_status(whisper_models.status())

    def memory_path(cfg: Any) -> Path:
        db = str(cfg.memory.db_path or "data/cdlite.sqlite3")
        return Path(db) if db == ":memory:" or Path(db).is_absolute() else (path.parent / db if path.is_file() else Path(db))

    def fact_dict(fact: Any) -> dict:
        return {"id": getattr(fact, "id", None), "text": str(fact.text), "source": str(fact.source), "ts": str(fact.ts)}

    def open_memory() -> Memory:
        try:
            cfg = load_config(path)
        except Exception:
            cfg = Config()
        return Memory(memory_path(cfg))

    # Memory you can see and edit: every fact carries where it came from.
    @app.get("/api/memory")
    async def list_memory(request: Request):
        # Facts are personal: unlike other GETs, reading them needs the page token.
        if not _token_ok(request.headers.get("x-cdlite-token"), session_token):
            return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
        mem = open_memory()
        try:
            return {"facts": [fact_dict(f) for f in mem.facts()]}
        finally:
            mem.close()

    @app.post("/api/memory")
    async def add_memory(request: Request):
        try:
            data = await request.json()
        except Exception:
            return err("Send JSON with the text to remember.")
        text = str((data or {}).get("text") or "").strip() if isinstance(data, dict) else ""
        if not text:
            return err("Nothing to remember.")
        if len(text) > 500:
            return err("Keep a memory under 500 characters.")
        mem = open_memory()
        try:
            source = "you pinned it in chat" if data.get("from") == "chat" else "you taught her"
            fact_id = mem.remember(text, source=source)
            fact = next((f for f in mem.facts(5) if f.id == fact_id), None)
            return {"fact": fact_dict(fact) if fact else {"id": fact_id, "text": text}}
        finally:
            mem.close()

    @app.delete("/api/memory/{fact_id}")
    async def delete_memory(fact_id: int):
        mem = open_memory()
        try:
            if not mem.forget(int(fact_id)):
                return err("That memory is already gone.", 404)
            return {"ok": True}
        finally:
            mem.close()

    def chat_persona_path(cfg: Any) -> Path:
        pp = Path(cfg.persona_path)
        if not pp.is_absolute():
            pp = path.parent / pp if (path.parent / pp).exists() else pp
        return pp

    def build_chat_agent():
        try:
            cfg = load_config(path)
        except Exception:
            cfg = Config()
        persona_obj = Persona("CD", "You are {name}, a warm, honest companion who lives on this computer. Keep spoken replies short.")
        try:
            persona_obj = load_persona(chat_persona_path(cfg))
        except Exception:
            pass
        mem_path = memory_path(cfg)
        audit_path = (path.parent / "logs" / "turns.jsonl") if path.is_file() else Path("logs/turns.jsonl")
        llm = ChatClient(cfg.llm.base_url, cfg.llm.model, api_key=cfg.api_key, timeout_s=cfg.llm.timeout_s, temperature=cfg.llm.temperature)
        return Agent(cfg, persona_obj, Memory(mem_path), llm, audit_log=audit_path, companion_name=load_settings_safe().companion_name), cfg

    def chat_body(provider: Provider, model: str, messages: list, temperature: float) -> dict:
        body = {"model": model, "messages": messages, "temperature": temperature, "stream": True}
        if provider.is_local:
            # A spoken reply cannot wait on hidden reasoning: on a local
            # llama.cpp-style server it cut the first word from ~3.5 s to
            # ~0.8 s. Servers that do not know the key ignore it; cloud APIs
            # are left alone (OpenAI rejects unknown parameters).
            body["chat_template_kwargs"] = {"enable_thinking": False}
        return body

    def screen_frame(value: Any) -> str | None:
        # One shared-screen frame per turn, as a data URL the page captured.
        if not isinstance(value, str) or len(value) > 8_000_000:
            return None
        return value if value.startswith(("data:image/jpeg;base64,", "data:image/png;base64,", "data:image/webp;base64,")) else None

    def delta_text(payload: dict) -> str:
        choices = payload.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            return ""
        content = (choices[0].get("delta") or {}).get("content", "") if isinstance(choices[0].get("delta") or {}, dict) else ""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "".join(str(part.get("text") or "") if isinstance(part, dict) else str(part or "") for part in content)
        message = choices[0].get("message") or {}
        return message.get("content") if isinstance(message, dict) and isinstance(message.get("content"), str) else ""

    async def stream_turn(websocket: WebSocket, agent: Agent, cfg: Any, text: str, pending: list, inbox: asyncio.Queue, image: str | None = None) -> str:
        settings = load_settings_safe()
        provider = provider_named(settings.llm_provider, settings) or provider_named("llamacpp", settings)
        assert provider is not None
        key = key_for(provider)
        try:
            turn_id = agent.memory.add_turn("user", text)
            # "Remember that ..." is saved before recall, so this very reply
            # already knows it, and the page can show it was kept.
            explicit = explicit_memory(text)
            agent.just_saved_ids = set()
            if explicit:
                fact_id = agent.memory.remember(explicit, source="you said")
                agent.just_saved_ids = {fact_id}
                await websocket.send_json({"type": "remembered", "fact": {"id": fact_id, "text": explicit, "source": "you said"}})
            recalled = list(agent.memory.recall(text, agent._recall_k()) or [])
        except Exception:
            await websocket.send_json({"type": "error", "message": redact("Memory is not available, so this turn was not saved.")})
            return "error"
        fact_ids = [getattr(f, "id", None) for f in recalled]
        agent.last_turn_id, agent.last_fact_ids, agent.last_recalled = turn_id, list(fact_ids), list(recalled)
        agent.companion_name = settings.companion_name
        # A persona saved in Settings applies from the next reply, no reconnect.
        try:
            agent.persona = load_persona(chat_persona_path(cfg))
        except Exception:
            pass
        # Every failure below is about the chosen brain, so the page can offer
        # the one fix that applies (open Settings > Brain) instead of a dead end.
        async def brain_error(message: str) -> str:
            agent._audit("model error", [], recalled, turn_id=turn_id, fact_ids=fact_ids)
            await websocket.send_json({"type": "error", "message": redact(message), "fix": "brain"})
            return "error"
        if provider.needs_key and not key:
            return await brain_error(f"No {provider.label} key is saved yet. Add one in Settings > Brain.")
        messages = agent._build_messages(recalled)
        if image:
            # Screen sharing: the frame rides on this turn's user message only.
            # It is sent to the chosen brain and never stored.
            for message in reversed(messages):
                if message.get("role") == "user":
                    message["content"] = [{"type": "text", "text": str(message.get("content") or text)},
                                          {"type": "image_url", "image_url": {"url": image}}]
                    break
        model = (settings.llm_model or "").strip()
        if not model:
            async with httpx.AsyncClient(transport=transport, timeout=8) as client:
                try:
                    found = await fetch_models(provider, client, settings)
                except _UpstreamFailure as exc:
                    return await brain_error(str(exc))
            if not found:
                return await brain_error(f"{provider.label} has no models listed. Pull a model or choose another in settings.")
            model = found[0]
        queue: asyncio.Queue = asyncio.Queue()

        async def produce() -> None:
            try:
                async with httpx.AsyncClient(transport=transport, timeout=60) as client:
                    async with client.stream("POST", provider.base_url.rstrip("/") + "/chat/completions", headers=headers_for(provider, key, json_body=True), json=chat_body(provider, model, messages, float(getattr(cfg.llm, "temperature", 0.7)))) as resp:
                        if resp.status_code >= 400:
                            await resp.aread()
                            if image and resp.status_code not in (401, 403, 429):
                                await queue.put(("error", f"{provider.label} could not look at your screen with '{model}'. Pick a model that can see images in Settings > Brain, or stop sharing.")); return
                            await queue.put(("error", upstream_message(provider, resp.status_code, model))); return
                        seen_json = False
                        async for line in resp.aiter_lines():
                            value = str(line or "").strip()
                            payload_text = value[5:].strip() if value.startswith("data:") else value if value.startswith("{") and not seen_json else ""
                            if payload_text and payload_text != "[DONE]":
                                try:
                                    chunk = delta_text(json.loads(payload_text))
                                except Exception:
                                    chunk = ""
                                if chunk:
                                    seen_json = True; await queue.put(("delta", chunk))
            except asyncio.CancelledError:
                raise
            except httpx.TimeoutException:
                await queue.put(("error", upstream_message(provider, timeout=True)))
            except Exception:
                await queue.put(("error", upstream_message(provider)))
            finally:
                await queue.put(("done", None))

        task = asyncio.create_task(produce())
        parts: list[str] = []; cancelled = disconnected = False; error_message: str | None = None
        try:
            while True:
                while not inbox.empty():  # one pump owns receive_text; poll it here
                    incoming = inbox.get_nowait()
                    if incoming is None:
                        disconnected = True
                    elif isinstance(incoming, dict) and incoming.get("type") == "cancel":
                        cancelled = True
                    elif isinstance(incoming, dict):
                        pending.append(incoming)
                if cancelled or disconnected:
                    break
                try:
                    kind, value = await asyncio.wait_for(queue.get(), timeout=0.05)
                except asyncio.TimeoutError:  # not the builtin TimeoutError before 3.11
                    continue
                if kind == "delta":
                    parts.append(str(value)); await websocket.send_json({"type": "delta", "text": str(value)})
                elif kind == "error":
                    error_message = str(value); break
                else:
                    break
        finally:
            if not task.done():
                task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        if disconnected:
            return "disconnected"
        if cancelled:
            await websocket.send_json({"type": "cancelled"}); return "cancelled"
        if error_message:
            return await brain_error(error_message)
        final = "".join(parts)
        available = {str((s.get("function") or {}).get("name") or "") for s in agent.tools.tool_schemas() if isinstance(s, dict)} - {""}
        if not final.strip():
            guard_reason, guarded = "empty reply", "I didn't get an answer from the model."
        else:
            verdict = reply_guard.judge(final, reply_guard.TurnFacts(set(available), [], "analyzed" if image else "none"))
            guard_reason = None if verdict.allowed else verdict.reason
            guarded = final if verdict.allowed else (verdict.replacement or "I cannot claim that this turn.")
        if guarded != final:
            await websocket.send_json({"type": "replace", "text": guarded})
        try:
            agent.memory.add_turn("assistant", guarded)
        except Exception:
            pass
        agent._audit(guard_reason, [], recalled, turn_id=turn_id, fact_ids=fact_ids)
        done: dict = {"type": "done", "text": guarded}
        if recalled:  # which memories this reply drew on, with their sources
            done["recalled"] = [fact_dict(f) for f in recalled]
        await websocket.send_json(done)
        return "done"

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        if not _host_ok(websocket.headers.get("host")):
            try:
                await websocket.send_denial_response(PlainTextResponse("Misdirected request.", status_code=421))
            except Exception:
                await websocket.close(code=1008)
            return
        candidate = websocket.headers.get("x-cdlite-token") or websocket.query_params.get("token")
        if not _token_ok(candidate, session_token):
            try:
                await websocket.send_denial_response(JSONResponse({"ok": False, "error": "forbidden"}, status_code=403))
            except Exception:
                await websocket.close(code=1008)
            return
        await websocket.accept()
        log.info("WebSocket connected")
        agent, cfg = build_chat_agent()
        pending: list[dict] = []; inbox: asyncio.Queue = asyncio.Queue()

        async def pump() -> None:
            try:
                while True:
                    raw = await websocket.receive_text()
                    try:
                        parsed = json.loads(raw)
                    except Exception:
                        parsed = {"_invalid": True}
                    await inbox.put(parsed if isinstance(parsed, dict) else {"_invalid": True})
            except Exception:
                await inbox.put(None)

        receiver = asyncio.create_task(pump())
        try:
            while True:
                if pending:
                    message = pending.pop(0)
                else:
                    message = await inbox.get()
                    if message is None:
                        break
                if message.get("_invalid"):
                    await websocket.send_json({"type": "error", "message": "Send a JSON message."}); continue
                if message.get("type") == "cancel":
                    await websocket.send_json({"type": "cancelled"}); continue
                if message.get("type") != "user_text":
                    await websocket.send_json({"type": "error", "message": "Send a user_text message with text."}); continue
                text = str(message.get("text") or "").strip()
                if not text:
                    await websocket.send_json({"type": "error", "message": "Nothing to send."}); continue
                if await stream_turn(websocket, agent, cfg, text, pending, inbox, image=screen_frame(message.get("image"))) == "disconnected":
                    break
        except WebSocketDisconnect:
            pass
        finally:
            receiver.cancel()
            try:
                await receiver
            except (asyncio.CancelledError, Exception):
                pass
            try:
                agent.memory.close()
            except Exception:
                pass

    if _WEB_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_WEB_DIR)), name="static")
    return app


def serve(port: int = 8765, config_path: str | Path = "config.yaml", open_browser: bool = False) -> None:
    import uvicorn
    if open_browser:
        threading.Timer(0.8, webbrowser.open, args=(f"http://127.0.0.1:{int(port)}/",)).start()
    uvicorn.run(create_app(config_path, port=int(port)), host="127.0.0.1", port=int(port))


app = create_app()
