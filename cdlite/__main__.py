"""Command-line entry point: ``cd-lite [--config config.yaml] [--voice] [--once TEXT]``."""
from __future__ import annotations
import argparse, os, re, sqlite3, sys, traceback, webbrowser
from pathlib import Path
from .agent import Agent
from .config import load_config
from .llm import ChatClient, LLMError
from .memory import Memory
from .persona import load_persona
from .settings import load_settings

def _resolve(path_text: str, config_path: Path) -> Path:
    path = Path(path_text)
    if path.is_absolute():
        return path
    candidate = config_path.parent / path
    if candidate.exists():
        return candidate
    return path if path.exists() else candidate

def _config_relative(path_text: str, config_path: Path) -> Path:
    if str(path_text) == ":memory:":
        return Path(path_text)
    path = Path(path_text)
    if path.is_absolute():
        return path
    return config_path.parent / path

def _get(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)

def _format_secs(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(int(number)) if number.is_integer() else ("%g" % number)

def _is_timeout_error(exc: BaseException) -> bool:
    if _get(exc, "kind") == "timeout" or _get(exc, "status") == 408:
        return True
    reason = str(exc).strip()
    lower = reason.lower()
    return reason.startswith("The model took longer than timeout_s=") or "timed out" in lower or "timeout" in lower or "time out" in lower

def _is_not_found_error(exc: BaseException) -> bool:
    reason = str(exc).strip()
    lower = reason.lower()
    if reason.startswith("The server returned 404 for "):
        return False
    if reason.startswith("The server has no model named"):
        return True
    if "model" not in lower:
        return False
    return _get(exc, "kind") in ("not_found", "model_not_found") or _get(exc, "status") == 404 or "404" in reason or "model not found" in lower or "no model" in lower

def _is_404_error(exc: BaseException) -> bool:
    if _get(exc, "status") == 404 or _get(exc, "kind") in ("not_found", "model_not_found", "http_404"):
        return True
    reason = str(exc).strip()
    return reason.startswith("The server returned 404 for ") or reason.startswith("The server has no model named") or "404" in reason

def _model_name(agent, exc: BaseException) -> str:
    config, llm_client = _get(agent, "config"), _get(agent, "llm")
    for source in (_get(config, "llm"), llm_client):
        name = _get(source, "model")
        if name:
            return str(name)
    reason = str(exc)
    for pattern in (r"The server has no model named '([^']+)'", r"model named '([^']+)'", r'model named "([^"]+)"', r"model '([^']+)'", r'model "([^"]+)"', r'"model"\s*:\s*"([^"]+)"', r"model\s+([A-Za-z0-9][\w.\-/]*)\s+(?:not found|does not exist)"):
        match = re.search(pattern, reason)
        if match:
            return match.group(1)
    return "unknown"

def _timeout_secs(agent, exc: BaseException) -> str:
    match = re.search(r"timeout_s=([0-9]+(?:\.[0-9]+)?)", str(exc))
    if match:
        return match.group(1)
    config, llm_client = _get(agent, "config"), _get(agent, "llm")
    value = _get(_get(config, "llm"), "timeout_s")
    if value is None:
        value = _get(llm_client, "timeout_s")
    if value is None:
        value = 60
    return _format_secs(value)

def _failure_guard_reason(exc: BaseException) -> str:
    if _is_timeout_error(exc):
        return "timed out"
    if _is_not_found_error(exc):
        return "model error"
    if _get(exc, "status") is not None:
        return "model error"
    reason = str(exc).strip()
    lower = reason.lower()
    unreachable_markers = ("connection refused", "winerror 10061", "could not connect", "failed to establish a new connection", "name or service not known", "temporary failure in name resolution", "network is unreachable", "connection reset", "eof occurred", "nodename nor servname", "getaddrinfo failed")
    if lower.startswith("llm request failed") or any(marker in lower for marker in unreachable_markers):
        return "model unreachable"
    return "model error"

def _server_error_line(exc: BaseException, reason: str) -> str | None:
    status = _get(exc, "status")
    match = re.search(r"status\s+(\d{3})\b", reason)
    if status is None and not match:
        return None
    code = int(status) if status is not None else int(match.group(1))  # type: ignore[union-attr]
    if code < 400 or code == 404:
        return None
    match = re.match(rf"The model server returned an error \(status {code}\):\s?(.*)$", reason, re.S)
    if not match:
        match = re.search(rf"status\s+{code}\s*:\s?(.*)$", reason, re.S)
    excerpt = match.group(1).strip()[:200] if match else ""
    return f"The model server returned an error (status {code}): {excerpt}" if excerpt else f"The model server returned an error (status {code}):"

def _is_connection_error(exc: BaseException, reason: str) -> bool:
    if _get(exc, "kind") == "connection":
        return True
    lower = reason.lower()
    if lower.startswith("llm request failed:"):
        return True
    markers = ("connection refused", "winerror 10061", "could not connect", "failed to establish a new connection", "name or service not known", "temporary failure in name resolution", "network is unreachable", "network unreachable", "connection reset", "eof occurred", "nodename nor servname", "getaddrinfo failed", "name is not known", "getaddrinfo", "dns")
    return any(marker in lower for marker in markers)

def _write_failure_audit(agent, exc: BaseException) -> None:
    try:
        guard_reason = _failure_guard_reason(exc)
        agent._audit(guard_reason, [], agent.last_recalled, turn_id=agent.last_turn_id, fact_ids=agent.last_fact_ids)
    except Exception:
        pass

def _print_llm_error(agent, exc: LLMError) -> None:
    config, llm_client = _get(agent, "config"), _get(agent, "llm")
    base_url = _get(_get(config, "llm"), "base_url") or _get(llm_client, "base_url") or "unknown"
    reason = str(exc).strip() or type(exc).__name__
    for secret in {os.environ.get("CDLITE_API_KEY"), _get(config, "api_key"), _get(llm_client, "api_key")}:
        if secret:
            reason = reason.replace(str(secret), "[redacted]")
            base_url = str(base_url).replace(str(secret), "[redacted]")
    reason = re.sub(r"Bearer\s+\S+", "Bearer [redacted]", reason)
    if _is_timeout_error(exc):
        line = reason if reason.startswith("The model took longer than timeout_s=") else f"The model took longer than timeout_s={_timeout_secs(agent, exc)} seconds."
    elif _is_not_found_error(exc):
        line = reason if reason.startswith("The server has no model named") else f"The server has no model named '{_model_name(agent, exc)}'. Check llm.model in your config."
    elif _is_404_error(exc):
        line = reason if reason.startswith("The server returned 404 for ") else f"The server returned 404 for {str(base_url).rstrip('/')}. Check llm.base_url (it usually ends in /v1)."
    elif _server_error_line(exc, reason) is not None:
        line = _server_error_line(exc, reason) or reason
    elif _get(exc, "kind") == "invalid_json" or "invalid json" in reason.lower():
        line = "The model server sent a reply that isn't valid JSON."
    elif _get(exc, "kind") == "not_object" or "not a json object" in reason.lower():
        line = "The model server sent an unexpected reply (not a JSON object)."
    elif _is_connection_error(exc, reason):
        suffix = ' Is the server running? See "Presets" in README.md.'
        line = f"Could not reach the model at {base_url}: {reason}{suffix if reason.endswith('.') else '.' + suffix}"
    else:
        line = reason
    print(line, file=sys.stderr)
    if os.environ.get("CDLITE_DEBUG") == "1":
        traceback.print_exc()

def build_agent(config_arg: str) -> Agent:
    """Build an Agent from a config file path."""
    config_path = Path(config_arg)
    config = load_config(config_path)
    persona = load_persona(_resolve(config.persona_path, config_path))
    llm = ChatClient(config.llm.base_url, config.llm.model, api_key=config.api_key, timeout_s=config.llm.timeout_s, temperature=config.llm.temperature)
    try:
        companion_name = load_settings(config_path).companion_name
    except Exception:
        companion_name = "CD"
    return Agent(config, persona, Memory(_config_relative(config.memory.db_path, config_path)), llm, audit_log=_config_relative("logs/turns.jsonl", config_path), companion_name=companion_name)

def _configure_voice(agent: Agent) -> None:
    from .voice.audio import record_push_to_talk
    from .voice.stt import make_stt
    from .voice.tts import make_tts
    config = agent.config
    agent.stt = make_stt(config.voice.stt, config.voice.stt_model)
    agent.tts = make_tts(config.voice.tts, name=getattr(agent.persona, "name", "CD"), voice=config.voice.tts_voice, base_url=getattr(config.voice, "tts_base_url", "") or config.llm.base_url, api_key=config.api_key, model=getattr(config.voice, "tts_model", None))
    agent._record_push_to_talk = record_push_to_talk  # type: ignore[attr-defined]

def _face_settings(agent, force: bool = False) -> tuple[bool, int]:
    face = _get(_get(agent, "config"), "face")
    enabled = bool(force or _get(face, "enabled", False))
    raw_port = _get(face, "port", 8765)
    try:
        port = 8765 if raw_port is None else int(raw_port)
    except (TypeError, ValueError):
        port = 8765
    return enabled, port

def _tts_audio_bytes(agent, text: str):
    tts = _get(agent, "tts")
    fetch = _get(tts, "fetch", None)
    if callable(fetch):
        return fetch(text)
    config = _get(agent, "config")
    voice = _get(config, "voice")
    kind = str(_get(voice, "tts", "") or "").strip().lower()
    if kind != "openai" and type(tts).__name__ != "OpenAITTS":
        return None
    from .voice.tts import OpenAITTS
    base_url = _get(voice, "tts_base_url", None) or _get(_get(config, "llm"), "base_url", None)
    return OpenAITTS(base_url or "http://127.0.0.1:8080/v1", str(_get(voice, "tts_voice", "alloy") or "alloy"), _get(config, "api_key"), _get(voice, "tts_model", None) or "tts-1").fetch(text)

def _face_turn_handler(agent):
    def handler(text: str):
        try:
            result = agent.turn(text)
        except LLMError as exc:
            _write_failure_audit(agent, exc); raise
        try:
            audio = _tts_audio_bytes(agent, str(_get(result, "text", "") or ""))
        except Exception as exc:
            print(f"Voice output failed: {exc}", file=sys.stderr); audio = None
        return {"turn_id": _get(agent, "last_turn_id", _get(result, "turn_id")), "text": str(_get(result, "text", "") or ""), "audio_bytes": audio, "guard_reason": _get(result, "guard_reason")}
    return handler

def _start_face(agent, force: bool = False):
    enabled, port = _face_settings(agent, force)
    if not enabled:
        return None
    from .face.server import FaceServer
    server = FaceServer(port=port, persona_name=str(_get(_get(agent, "persona"), "name", "CD") or "CD"), turn_handler=_face_turn_handler(agent))
    server.start()
    return server

def _repl(agent: Agent, voice: bool, face_server=None) -> int:
    persona = agent.persona
    greeting = (getattr(persona, "greeting", "") or "Hello. I'm {name}.").replace("{name}", str(getattr(persona, "name", "CD") or "CD"))
    persona_name = str(getattr(persona, "name", "") or "")
    companion_name = str(getattr(agent, "companion_name", "") or "").strip() or persona_name
    if persona_name and companion_name and companion_name != persona_name:
        greeting = greeting.replace(persona_name, companion_name)
    print(greeting)
    while True:
        try:
            line = input("You (Enter to record, /quit to exit): " if voice else "You: ")
            if voice and not line.strip():
                recorder = getattr(agent, "_record_push_to_talk", None)
                if recorder is None or agent.stt is None:
                    continue
                try:
                    line = agent.stt.transcribe(recorder())
                except Exception as exc:
                    print(f"Voice input failed: {exc}"); continue
                if not line.strip():
                    continue
                print(f"You: {line}")
        except (EOFError, KeyboardInterrupt):
            print(); break
        text = line.strip()
        if not text:
            continue
        if text == "/quit":
            break
        if text == "/remember":
            print("Usage: /remember <text>"); continue
        if text == "/recall":
            print("Usage: /recall <words>"); continue
        if text == "/forget":
            print("Usage: /forget <id>"); continue
        if text.startswith("/remember "):
            fact = text[10:].strip()
            if fact:
                try:
                    print(f"Remembered (id={agent.memory.remember(fact, source='user')}).")
                except sqlite3.Error:
                    print("Memory is read-only or locked, so this turn wasn't saved.")
            continue
        if text.startswith("/recall "):
            try:
                results = agent.memory.recall(text[8:].strip(), agent.config.memory.recall_k)
            except sqlite3.Error:
                print("Memory is read-only or locked, so this turn wasn't saved."); continue
            if not results:
                print("No matching facts.")
            for fact in results:
                fid = getattr(fact, "id", None)
                print(f"- {fact.text} [{fact.source}, {str(fact.ts)[:10]}]" + (f" (id={fid})" if fid is not None else ""))
            continue
        if text.startswith("/forget "):
            try:
                print("Forgotten." if agent.memory.forget(int(text[8:].strip())) else "No fact with that id.")
            except ValueError:
                print("Usage: /forget <id>")
            except sqlite3.Error:
                print("Memory is read-only or locked, so this turn wasn't saved.")
            continue
        if text.startswith("/"):
            print("Unknown command. Available: /remember, /recall, /forget, /quit"); continue
        guard_reason = None
        try:
            if face_server is not None:
                face_result = face_server.run_turn(text)
                guard_reason = face_result.get("guard_reason")
                print(f"[{getattr(persona, 'name', 'CD')}] {face_result.get('text', '')}")
            else:
                result = agent.turn(text)
                guard_reason = result.guard_reason
                if voice and agent.tts is not None:
                    agent.tts.speak(result.text)
                else:
                    print(f"[{getattr(persona, 'name', 'CD')}] {result.text}")
        except KeyboardInterrupt:
            print("Cancelled."); continue
        except sqlite3.Error:
            print("Memory is read-only or locked, so this turn wasn't saved."); continue
        except LLMError as exc:
            if face_server is None:
                _write_failure_audit(agent, exc)
            _print_llm_error(agent, exc); continue
        if guard_reason:
            print(f"(reply guard: {guard_reason})", file=sys.stderr)
    return 0

def main(argv: list[str] | None = None) -> int:
    """Run the CD Lite command-line interface."""
    parser = argparse.ArgumentParser(prog="cd-lite", description="CD Lite local-first companion")
    parser.add_argument("--config", default="config.yaml", help="config file (default: config.yaml)")
    parser.add_argument("--voice", action="store_true", help="enable optional voice input/output")
    parser.add_argument("--face", action="store_true", help="start the local face page beside the REPL")
    parser.add_argument("--open", action="store_true", help="open the face page in the default browser (requires --face)")
    parser.add_argument("--once", default=None, metavar="TEXT", help="run one turn and exits")
    subparsers = parser.add_subparsers(dest="command")
    doctor_parser = subparsers.add_parser("doctor", help="check the local setup")
    doctor_parser.add_argument("--config", dest="doctor_config", default=None, help="config file (default: config.yaml)")
    doctor_parser.add_argument("--face", dest="doctor_face", action="store_true", help="also check the face page port")
    serve_parser = subparsers.add_parser("serve", help="start the local web server")
    serve_parser.add_argument("--port", type=int, default=8765, help="port to listen on (default: 8765)")
    serve_parser.add_argument("--open", action="store_true", help="open the web page in the default browser")
    serve_parser.add_argument("--config", dest="serve_config", default=None, help="config file (default: config.yaml)")
    args = parser.parse_args(argv)
    if getattr(args, "command", None) == "serve":
        if not (0 < int(getattr(args, "port", 8765)) < 65536):
            print("--port must be between 1 and 65535.", file=sys.stderr); return 2
        from .server.app import serve
        try:
            serve(port=int(args.port), config_path=getattr(args, "serve_config", None) or args.config, open_browser=bool(getattr(args, "open", False)))
        except KeyboardInterrupt:
            return 0
        return 0
    if getattr(args, "open", False) and not getattr(args, "face", False):
        print("--open only works with --face.", file=sys.stderr); return 2
    if getattr(args, "command", None) == "doctor":
        from .doctor import run_doctor
        return run_doctor(getattr(args, "doctor_config", None) or args.config, face=bool(getattr(args, "doctor_face", False) or getattr(args, "face", False)))
    if args.once is not None and not args.once.strip():
        print("Nothing to send.", file=sys.stderr); return 2
    try:
        agent = build_agent(args.config)
    except FileNotFoundError as exc:
        print(f"Could not start CD Lite: {exc}")
        print("Copy config.example.yaml to config.yaml, edit it, then run cd-lite again.")
        return 2
    except Exception as exc:
        message = str(exc)
        print(message if message.startswith("Could not start CD Lite:") else f"Could not start CD Lite: {message}", file=sys.stderr); return 2
    if args.voice:
        try:
            _configure_voice(agent)
        except Exception as exc:
            print(f"Voice is not available: {exc}", file=sys.stderr); return 2
    try:
        face_server = _start_face(agent, force=bool(getattr(args, "face", False)))
    except Exception as exc:
        print(f"Could not start CD Lite: {exc}", file=sys.stderr); return 2
    if getattr(args, "open", False) and face_server is not None:
        webbrowser.open(f"http://127.0.0.1:{face_server.port}/")
    try:
        if args.once is not None:
            try:
                print(face_server.run_turn(args.once).get("text", "") if face_server is not None else agent.turn(args.once).text); return 0
            except KeyboardInterrupt:
                print("Cancelled."); return 130
            except sqlite3.Error:
                print("Memory is read-only or locked, so this turn wasn't saved."); return 3
            except LLMError as exc:
                if face_server is None:
                    _write_failure_audit(agent, exc)
                _print_llm_error(agent, exc); return 3
        return _repl(agent, voice=bool(args.voice), face_server=face_server)
    finally:
        if face_server is not None:
            face_server.stop()

if __name__ == "__main__":
    sys.exit(main())
