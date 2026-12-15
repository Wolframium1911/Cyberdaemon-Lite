"""Speech-to-text via faster-whisper, imported lazily."""
from __future__ import annotations
import importlib.util, logging, os, sys, tempfile, threading
from pathlib import Path
from typing import Any
from ..models import WHISPER_FILES, WHISPER_REPO, WHISPER_REVISION

log = logging.getLogger(__name__)

WHISPER_NOT_INSTALLED_MESSAGE = "Local Whisper is not installed. Run install.bat --voice (or ./install.sh --voice), then restart CD Lite."

try:
    from huggingface_hub import snapshot_download as _OrigSnapshotDownload
except Exception:
    _OrigSnapshotDownload = None  # type: ignore[assignment]
snapshot_download = _OrigSnapshotDownload
WhisperModel = None


class ModelMissingError(RuntimeError):
    """The pinned Whisper snapshot is not present locally."""


def _call_snapshot_download(*args: Any, **kwargs: Any) -> Any:
    kwargs.setdefault("allow_patterns", WHISPER_FILES)
    fn = globals().get("snapshot_download")
    if fn is not None and fn is not _OrigSnapshotDownload:
        return fn(*args, **kwargs)
    import huggingface_hub
    return huggingface_hub.snapshot_download(*args, **kwargs)


def _whisper_dependencies_installed() -> bool:
    try:
        return (
            importlib.util.find_spec("faster_whisper") is not None
            and importlib.util.find_spec("huggingface_hub") is not None
        )
    except Exception:
        return False


def resolve_whisper_path() -> str:
    if not _whisper_dependencies_installed():
        raise ModelMissingError(WHISPER_NOT_INSTALLED_MESSAGE)
    try:
        return str(_call_snapshot_download(WHISPER_REPO, revision=WHISPER_REVISION, local_files_only=True))
    except Exception as exc:
        raise ModelMissingError("whisper model is not downloaded") from exc


_whisper_lock = threading.Lock()
_whisper_cache: dict[str, Any] = {}


_force_cpu = False
_whisper_warming = False
_nvidia_dll_dirs_added = False
_nvidia_dll_handles: list[Any] = []


def _add_nvidia_dll_directories() -> list[str]:
    """On Windows, register the pip ``nvidia-*`` wheel DLL directories once.

    The CUDA libraries shipped by the ``voice-gpu`` extra live under
    ``site-packages\\nvidia\\*\\bin`` and are not on the loader path by
    default, so ctranslate2 fails to find e.g. ``cublas64_12.dll``.
    No-op off Windows or when the ``nvidia`` package is absent.
    """
    global _nvidia_dll_dirs_added
    if sys.platform != "win32":
        return []
    if _nvidia_dll_dirs_added:
        return []
    _nvidia_dll_dirs_added = True
    try:
        spec = importlib.util.find_spec("nvidia")
    except Exception:
        return []
    if spec is None:
        return []
    added: list[str] = []
    for location in list(spec.submodule_search_locations or []):
        for directory in sorted(Path(location).glob("*/bin")):
            if not directory.is_dir():
                continue
            try:
                # Keep the handle alive for the process lifetime; dropping
                # it would unregister the directory again.
                _nvidia_dll_handles.append(os.add_dll_directory(str(directory)))
            except Exception:
                pass
            added.append(str(directory))
    if added:
        parts = [part for part in os.environ.get("PATH", "").split(os.pathsep) if part]
        os.environ["PATH"] = os.pathsep.join([d for d in added if d not in parts] + parts)
    return added


def _device_compute() -> tuple[str, str]:
    import os
    if _force_cpu or os.environ.get("CDLITE_WHISPER_DEVICE", "").lower() == "cpu":
        return "cpu", "int8"
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", "int8_float16"
    except Exception:
        pass
    return "cpu", "int8"


def _get_whisper_model(path: str) -> Any:
    cls = globals().get("WhisperModel")
    if cls is None:
        from faster_whisper import WhisperModel as cls
    device, compute_type = _device_compute()
    key = (path, device, compute_type, id(cls))
    with _whisper_lock:
        if _whisper_cache.get("key") != key:
            _add_nvidia_dll_directories()
            log.info("Loading local Whisper on %s (%s)", device, compute_type)
            _whisper_cache.clear()
            options: dict[str, Any] = {"device": device, "compute_type": compute_type}
            if device == "cpu":
                options["cpu_threads"] = _cpu_threads()
            _whisper_cache.update(key=key, model=cls(path, **options))
        return _whisper_cache["model"]


def _cpu_threads() -> int:
    """One thread per physical core. faster-whisper's default of 4 left half
    of an 8-core CPU idle: 16.0 s for a 3 s sentence, 11.3 s with 8 threads
    (an 8-core desktop CPU, nothing else running)."""
    return max(4, (os.cpu_count() or 8) // 2)


def loaded_device() -> str | None:
    """Where the loaded model runs ("cuda" or "cpu"), or None before it loads."""
    key = _whisper_cache.get("key")
    return key[1] if isinstance(key, tuple) and len(key) > 1 and "model" in _whisper_cache else None


def _prove_device(path: str, model: Any) -> None:
    """Run one second of silence through a freshly loaded model.

    Loading on the GPU succeeds even when the CUDA math libraries are missing;
    the failure only came on the first transcription, so the user's first
    sentence paid for a GPU attempt, a reload and a CPU run. Here the warm-up
    pays instead, and the GPU memory is given back at once.
    """
    global _force_cpu
    if not hasattr(model, "transcribe"):
        return
    try:
        import io, wave
        silence = io.BytesIO()
        with wave.open(silence, "wb") as clip:
            clip.setnchannels(1)
            clip.setsampwidth(2)
            clip.setframerate(16000)
            clip.writeframes(b"\0\0" * 16000)
        silence.seek(0)
        segments, _info = model.transcribe(silence, beam_size=1, vad_filter=False, language="en")
        list(segments)
    except Exception as exc:
        if _force_cpu or _device_compute()[0] != "cuda" or not _is_cuda_error(exc):
            raise
        _force_cpu = True
        log.warning("Whisper CUDA failed during warm-up (%s); using the CPU", exc)
        _get_whisper_model(path)


def warm_up_local_whisper() -> bool:
    """Start loading the pinned local Whisper model on a background thread.

    Returns True when a thread was started. Resolving the model path uses
    local files only, so warming never downloads anything; when the model
    is missing or Whisper is not installed this just returns False. Load
    errors are logged here and swallowed, so a later transcription simply
    retries the load on its own thread.
    """
    global _whisper_warming
    try:
        path = resolve_whisper_path()
    except Exception:
        return False
    with _whisper_lock:
        if _whisper_warming:
            return False
        cached_key = _whisper_cache.get("key")
        if isinstance(cached_key, tuple) and cached_key[:1] == (path,) and "model" in _whisper_cache:
            return False
        _whisper_warming = True

    def _warm() -> None:
        global _whisper_warming
        try:
            _prove_device(path, _get_whisper_model(path))
            log.info("Local Whisper is warmed up and ready on %s", loaded_device() or "an unknown device")
        except Exception as exc:
            log.warning("Whisper warm-up failed: %s", exc)
        finally:
            with _whisper_lock:
                _whisper_warming = False

    threading.Thread(target=_warm, name="cdlite-whisper-warmup", daemon=True).start()
    return True


def _is_cuda_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return any(word in message for word in ("cuda", "cublas", "cudnn"))


def transcribe_local(audio: bytes, suffix: str = ".webm") -> str:
    """Transcribe raw audio bytes with the pinned local model.

    Only GPU/CUDA failures (for example the CUDA 12 libraries are not
    installed, which is common on Windows) fall back to the CPU for the
    rest of the session. Any other error is re-raised so real problems
    are not hidden behind a slow CPU retry.
    """
    global _force_cpu
    try:
        return _transcribe_once(audio, suffix)
    except ModelMissingError:
        raise
    except Exception as exc:
        if _force_cpu or _device_compute()[0] != "cuda" or not _is_cuda_error(exc):
            raise
        _force_cpu = True
        log.warning("Whisper CUDA failed (%s); falling back to CPU", exc)
        return _transcribe_once(audio, suffix)


def _transcribe_once(audio: bytes, suffix: str) -> str:
    model = _get_whisper_model(resolve_whisper_path())
    temporary: Path | None = None
    try:
        handle = tempfile.NamedTemporaryFile(suffix=suffix or ".webm", delete=False)
        try:
            handle.write(bytes(audio))
        finally:
            handle.close()
        temporary = Path(handle.name)
        segments, _info = model.transcribe(str(temporary), beam_size=1, vad_filter=True)
        return "".join(seg.text for seg in segments).strip()
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

class NoneSTT:
    """No-op STT used when voice input is disabled."""
    def transcribe(self, source: Any) -> str:
        """Return empty text, since no transcription was requested."""
        return ""

class FasterWhisperSTT:
    """faster-whisper transcriber. The model library loads on first use."""
    def __init__(self, model: str = "small") -> None:
        self.stt_model = model
        self._model: Any = None
    def _load(self) -> Any:
        if self._model is None:
            _add_nvidia_dll_directories()
            from faster_whisper import WhisperModel
            self._model = WhisperModel(self.stt_model)
        return self._model
    def transcribe(self, source: Any) -> str:
        """Transcribe wav bytes or a wav path to text."""
        temporary: Path | None = None
        try:
            if isinstance(source, (bytes, bytearray)):
                handle = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
                try: handle.write(bytes(source))
                finally: handle.close()
                temporary, path = Path(handle.name), handle.name
            else:
                path = str(source)
            segments, _info = self._load().transcribe(path)
            return "".join(seg.text for seg in segments).strip()
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

def make_stt(kind: str | None = "none", model: str = "small") -> Any:
    """Create an STT engine. faster-whisper is imported lazily here."""
    normalized = str(kind or "none").strip().lower()
    if normalized in ("", "none", "off"):
        return NoneSTT()
    if normalized in ("faster-whisper", "faster_whisper", "whisper"):
        try:
            import faster_whisper  # noqa: F401
        except ImportError as exc:
            raise RuntimeError("faster-whisper is not installed; install the voice extra with: pip install -e .[voice]") from exc
        return FasterWhisperSTT(model=model)
    raise ValueError(f"unknown STT kind: {kind}")
