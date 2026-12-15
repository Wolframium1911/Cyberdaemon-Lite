"""Local face page server: stdlib http.server on 127.0.0.1, in a thread."""
from __future__ import annotations
import html, json, queue, re, secrets, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

MAX_SAY_BODY = 8192
_AUDIO_RE = re.compile(r"^/audio/(\d+)\.wav$")

def _get(obj: Any, name: str, default=None):
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)

class FaceServer:
    """Serves the face page, SSE events, latest reply audio, and POST /say."""
    def __init__(self, port: int = 8765, persona_name: str = "CD", token: str | None = None, turn_handler: Callable[[str], Any] | None = None, index_path: str | Path | None = None, on_turn: Callable[[str], Any] | None = None) -> None:
        self._port_arg = 8765 if port is None else int(port); self.port = self._port_arg
        self.persona_name = str(persona_name or "CD"); self.token = token or secrets.token_hex(16)
        self.turn_handler = turn_handler or on_turn
        self.index_path = Path(index_path) if index_path is not None else Path(__file__).with_name("index.html")
        self.turn_lock = threading.Lock(); self.lock = self.turn_lock
        self._subscribers: list[queue.Queue[str]] = []; self._sub_lock = threading.Lock()
        self._audio: bytes | None = None; self._audio_id: int | None = None; self._next_audio_id = 1; self._audio_lock = threading.Lock()
        self._http: ThreadingHTTPServer | None = None; self._thread: threading.Thread | None = None
    def __enter__(self) -> "FaceServer":
        return self.start()
    def __exit__(self, *exc: Any) -> None:
        self.stop()
    def start(self) -> "FaceServer":
        if self._http is not None:
            return self
        self._http = ThreadingHTTPServer(("127.0.0.1", self._port_arg), _make_handler(self)); self._http.daemon_threads = True
        self.port = int(self._http.server_address[1])
        self._thread = threading.Thread(target=self._http.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True); self._thread.start()
        print(f"Face page: http://127.0.0.1:{self.port}", flush=True); return self
    def stop(self) -> None:
        if self._http is None:
            return
        http, self._http = self._http, None; http.shutdown(); http.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2); self._thread = None
    close = stop
    def subscribe(self) -> queue.Queue[str]:
        subscriber: queue.Queue[str] = queue.Queue()
        with self._sub_lock:
            self._subscribers.append(subscriber)
        return subscriber
    def unsubscribe(self, subscriber: queue.Queue[str]) -> None:
        with self._sub_lock:
            if subscriber in self._subscribers: self._subscribers.remove(subscriber)
    def broadcast(self, event: dict[str, Any]) -> None:
        payload = json.dumps(event)
        with self._sub_lock:
            subscribers = list(self._subscribers)
        for subscriber in subscribers: subscriber.put(payload)
    def set_audio(self, data: bytes) -> str:
        with self._audio_lock:
            self._audio_id = self._next_audio_id; self._next_audio_id += 1; self._audio = bytes(data)
            return f"/audio/{self._audio_id}.wav"
    def _clear_audio(self) -> None:
        with self._audio_lock: self._audio, self._audio_id = None, None
    def _latest_audio(self, audio_id: int) -> bytes | None:
        with self._audio_lock:
            return self._audio if self._audio_id == audio_id else None
    def run_turn(self, text: str) -> dict[str, Any]:
        """Run one turn under the lock, broadcast thinking then the reply."""
        with self.turn_lock:
            self.broadcast({"status": "thinking"})
            if self.turn_handler is None: raise RuntimeError("no turn handler configured")
            try:
                raw = self.turn_handler(str(text))
            except Exception as exc:
                self.broadcast({"status": "error", "text": str(exc) or type(exc).__name__}); raise
            data: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {"text": str(_get(raw, "text", raw)), "turn_id": _get(raw, "turn_id"), "guard_reason": _get(raw, "guard_reason")}
            audio_bytes = data.pop("audio_bytes", None)
            if audio_bytes is None and isinstance(data.get("audio"), (bytes, bytearray)): audio_bytes = data.pop("audio")
            if audio_bytes:
                audio_path = self.set_audio(bytes(audio_bytes))
            elif isinstance(data.get("audio"), str) and str(data["audio"]).startswith("/audio/"):
                audio_path = str(data["audio"])
            else:
                self._clear_audio(); audio_path = None
            event = {"turn_id": data.get("turn_id"), "text": str(data.get("text") or ""), "audio": audio_path}; self.broadcast(event)
            return {**data, **event}

def _make_handler(face: FaceServer):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass
        def _send(self, status: int, body: bytes | str | dict[str, Any], content_type: str = "application/json") -> None:
            if isinstance(body, dict): body = json.dumps(body).encode("utf-8")
            elif isinstance(body, str): body = body.encode("utf-8")
            try:
                self.send_response(status)
                for name, value in (("Content-Type", content_type), ("Content-Length", str(len(body))), ("Cache-Control", "no-store")): self.send_header(name, value)
                self.end_headers(); self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
        def _error(self, status: int, message: str) -> None:
            self._send(status, {"ok": False, "error": message})
        def _host_ok(self) -> bool:
            host = str(self.headers.get("Host") or "").strip().lower()
            if not host:
                return False
            if int(face.port) == 80 and host in ("127.0.0.1", "localhost"):
                return True
            return host in (f"127.0.0.1:{int(face.port)}", f"localhost:{int(face.port)}")
        def _check_host(self) -> bool:
            if self._host_ok():
                return True
            self._send(421, "Misdirected request.", "text/plain")
            return False
        def do_GET(self) -> None:
            if not self._check_host():
                return
            path = urlparse(self.path).path; match = _AUDIO_RE.match(path)
            if path == "/": self._serve_index()
            elif path == "/events": self._serve_events()
            elif match: self._serve_audio(int(match.group(1)))
            else: self._error(404, "not found")
        def do_POST(self) -> None:
            if not self._check_host():
                return
            if urlparse(self.path).path != "/say":
                self._error(404, "not found"); return
            if not secrets.compare_digest(str(self.headers.get("X-CDLite-Token") or "").encode("utf-8"), face.token.encode("utf-8")):
                self._error(403, "forbidden"); return
            if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
                self._error(415, "expected application/json"); return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._error(400, "invalid Content-Length"); return
            if length < 0:
                self._error(400, "invalid Content-Length"); return
            if length > MAX_SAY_BODY:
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(8192, remaining))
                    if not chunk: break
                    remaining -= len(chunk)
                self._error(413, "body too large"); return
            body = self.rfile.read(length) if length else b""
            if len(body) > MAX_SAY_BODY:
                self._error(413, "body too large"); return
            try:
                payload = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._error(400, "invalid JSON"); return
            text = payload.get("text") if isinstance(payload, dict) else None
            if not isinstance(text, str) or not text.strip():
                self._error(400, "text is required"); return
            try:
                face.run_turn(text)
            except Exception as exc:
                self._error(500, str(exc) or type(exc).__name__); return
            self._send(200, {"ok": True})
        def _serve_index(self) -> None:
            try:
                page = face.index_path.read_text(encoding="utf-8")
            except OSError:
                self._error(500, "face page not available"); return
            page = page.replace("__CDLITE_TOKEN__", face.token).replace("__PERSONA_NAME__", html.escape(face.persona_name, quote=True))
            self._send(200, page, "text/html; charset=utf-8")
        def _serve_audio(self, audio_id: int) -> None:
            data = face._latest_audio(audio_id)
            if data is None: self._error(404, "not found")
            else: self._send(200, data, "audio/wav")
        def _serve_events(self) -> None:
            subscriber = face.subscribe()
            try:
                self.send_response(200)
                for name, value in (("Content-Type", "text/event-stream"), ("Cache-Control", "no-cache"), ("Connection", "keep-alive")): self.send_header(name, value)
                self.end_headers()
                while True:
                    try:
                        self.wfile.write(f"data: {subscriber.get(timeout=60)}\n\n".encode("utf-8"))
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                face.unsubscribe(subscriber)
    return Handler
