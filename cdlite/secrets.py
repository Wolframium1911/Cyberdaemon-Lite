"""Secret store: DPAPI on Windows, keyring elsewhere, memory last.

Keys never go in config.yaml, logs, HTTP responses, or the repo folder.
Data folder: ``CDLITE_DATA_DIR`` or ``%APPDATA%\\cd-lite``.
"""
from __future__ import annotations
import ctypes, logging, os, re, sys, threading
from ctypes import wintypes
from pathlib import Path

KEY_ALIASES = {"openai_tts": "openai", "openai_stt": "openai", "groq_stt": "groq"}
_SERVICE = "cd-lite"
_seen: set[str] = set()
_seen_lock = threading.Lock()
_shared_filter: "SecretRedactFilter | None" = None


def _remember(key: str) -> None:
    if key:
        with _seen_lock:
            _seen.add(key)


def redact(text: str) -> str:
    """Replace every key known this session with ``[redacted]``."""
    value = str(text)
    with _seen_lock:
        keys = sorted(_seen, key=len, reverse=True)
    for key in keys:
        value = value.replace(key, "[redacted]")
    return value


class SecretRedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        cleaned = redact(message)
        if cleaned != message:
            record.msg, record.args = cleaned, ()
        return True


class _RedactingLogger(logging.Logger):
    def __init__(self, name, level=logging.NOTSET):
        super().__init__(name, level); self.addFilter(SecretRedactFilter())


def install_logging_filter() -> None:
    """Attach the redaction filter to app loggers, their handlers, and future loggers."""
    global _shared_filter
    if _shared_filter is None:
        _shared_filter = SecretRedactFilter()
    shared = _shared_filter
    targets = [logging.getLogger(), logging.getLogger("cdlite"), logging.getLogger("cdlite.server")]
    targets += [logger for logger in list(logging.Logger.manager.loggerDict.values()) if isinstance(logger, logging.Logger)]
    for logger in targets:
        if shared not in logger.filters:
            logger.addFilter(shared)
        for handler in getattr(logger, "handlers", []) or []:
            if shared not in handler.filters:
                handler.addFilter(shared)
    if not (isinstance(logging.getLoggerClass(), type) and issubclass(logging.getLoggerClass(), _RedactingLogger)):
        try:
            logging.setLoggerClass(_RedactingLogger)
        except Exception:
            pass


def _clean_key(key: object) -> str:
    if not isinstance(key, str):
        raise ValueError("API key must be text.")
    value = key.strip()
    if value.lower() == "bearer":
        raise ValueError("API key is empty. Paste a key and try again.")
    while value[:7].lower() in ("bearer ", "bearer\t"):
        value = value[7:].strip()
    if not value:
        raise ValueError("API key is empty. Paste a key and try again.")
    if any(ch.isspace() for ch in value):
        raise ValueError("API key must not contain spaces or newlines.")
    return value


def _data_dir(explicit=None) -> Path:
    if explicit or os.environ.get("CDLITE_DATA_DIR"):
        return Path(explicit or os.environ["CDLITE_DATA_DIR"]).expanduser()
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "cd-lite"
    xdg = os.environ.get("XDG_DATA_HOME")
    return Path(xdg) / "cd-lite" if xdg else Path.home() / ".local" / "share" / "cd-lite"


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]


class SecretStore:
    """One key per provider. ``persistent`` is False for memory-only storage."""

    def __init__(self, data_dir=None, *, base_dir=None, backend: str = "auto") -> None:
        self.data_dir = _data_dir(data_dir or base_dir)
        self._memory: dict[str, str] = {}
        self.backend, self.persistent = "memory", False
        wanted = (backend or "auto").lower()
        if wanted in ("auto", "dpapi") and sys.platform.startswith("win"):
            try:
                self._crypt32, self._kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32  # type: ignore[attr-defined]
                self.backend, self.persistent = "dpapi", True
            except Exception:
                pass
        elif wanted in ("auto", "keyring") and not sys.platform.startswith("win"):
            try:
                import keyring
                from keyring.backends import fail
                # A headless system has keyring but no backend to keep keys in.
                if not isinstance(keyring.get_keyring(), fail.Keyring):
                    self.backend, self.persistent = "keyring", True
            except Exception:
                pass
        install_logging_filter()

    @staticmethod
    def canonical_provider(provider: str) -> str:
        raw = str(provider or "").strip().lower()
        if not raw or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", raw):
            raise ValueError("Provider name is not valid.")
        return KEY_ALIASES.get(raw, raw)

    def _path(self, provider: str) -> Path:
        return self.data_dir / "secrets" / f"{provider}.bin"

    def _crypt(self, fn, data: bytes, flags: int) -> bytes:
        buf = ctypes.create_string_buffer(data, len(data))
        src = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_byte)))
        out = _DataBlob()
        if not fn(ctypes.byref(src), None, None, None, None, flags, ctypes.byref(out)):
            raise OSError("DPAPI could not use the stored key.")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            self._kernel32.LocalFree(out.pbData)

    def _set_backend(self, provider: str, key: str) -> None:
        if self.backend == "dpapi":
            path = self._path(provider); path.parent.mkdir(parents=True, exist_ok=True)
            blob = self._crypt(self._crypt32.CryptProtectData, key.encode("utf-8"), 0x1)
            tmp = path.with_suffix(".bin.tmp")
            tmp.write_bytes(blob)
            os.replace(tmp, path)
        elif self.backend == "keyring":
            import keyring; keyring.set_password(_SERVICE, provider, key)
        else:
            self._memory[provider] = key

    def _get_backend(self, provider: str) -> str | None:
        if self.backend == "dpapi":
            path = self._path(provider)
            return self._crypt(self._crypt32.CryptUnprotectData, path.read_bytes(), 0).decode("utf-8") if path.is_file() else None
        if self.backend == "keyring":
            import keyring
            value = keyring.get_password(_SERVICE, provider)
            return str(value) if value else None
        return self._memory.get(provider)

    def _delete_backend(self, provider: str) -> None:
        if self.backend == "dpapi":
            path = self._path(provider)
            if path.exists():
                path.unlink()
        elif self.backend == "keyring":
            import keyring
            try:
                keyring.delete_password(_SERVICE, provider)
            except Exception:
                pass
        else:
            self._memory.pop(provider, None)

    def set(self, provider: str, key: str):
        """Store a cleaned key; returns the ``status`` shape."""
        canonical = self.canonical_provider(provider)
        cleaned = _clean_key(key)
        self._set_backend(canonical, cleaned); _remember(cleaned)
        logging.getLogger("cdlite.secrets").info("Saved key for %s.", canonical)
        # Report the write just made, not a re-read: a read-back failure must
        # never turn a saved key into a 200 with "set": false.
        return {"set": True, "last4": cleaned[-4:]}

    def get(self, provider: str) -> str | None:
        canonical = self.canonical_provider(provider)
        try:
            value = self._get_backend(canonical)
        except Exception as exc:
            # A present but unreadable blob must not look exactly like a
            # deleted key, so leave a warning naming only the provider.
            logging.getLogger("cdlite.secrets").warning(
                "Could not read the saved %s key (%s).", canonical, type(exc).__name__
            )
            value = self._memory.get(canonical)
        if value:
            _remember(value)
        return value

    def delete(self, provider: str) -> None:
        canonical = self.canonical_provider(provider)
        self._delete_backend(canonical); self._memory.pop(canonical, None)

    def status(self, provider: str) -> dict:
        value = self.get(provider)
        return {"set": bool(value), "last4": value[-4:] if value else None}

    def redact(self, text: str) -> str:
        return redact(str(text))

    def note_key(self, key: str | None) -> None:
        _remember(key or "")
