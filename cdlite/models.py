"""Local Whisper model presence and background download (no network until download)."""
from __future__ import annotations
import os, threading
from pathlib import Path
from typing import Any

WHISPER_REPO = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
WHISPER_REVISION = "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"
# Only the files faster-whisper needs. A cache made by faster-whisper itself has just these,
# and newer huggingface_hub calls a snapshot without README.md "incomplete" unless we say so.
WHISPER_FILES = ["config.json", "model.bin", "preprocessor_config.json", "tokenizer.json", "vocabulary.*"]
try:
    from huggingface_hub import HfApi as _OrigHfApi, snapshot_download as _OrigSnapshotDownload
except Exception:  # huggingface_hub is part of the voice extra
    _OrigHfApi = _OrigSnapshotDownload = None  # type: ignore[assignment]
snapshot_download = _OrigSnapshotDownload
HfApi = _OrigHfApi


def _call_snapshot_download(*args: Any, **kwargs: Any) -> Any:
    kwargs.setdefault("allow_patterns", WHISPER_FILES)
    fn = globals().get("snapshot_download")
    if fn is not None and fn is not _OrigSnapshotDownload:
        return fn(*args, **kwargs)
    import huggingface_hub
    return huggingface_hub.snapshot_download(*args, **kwargs)


def model_info(repo_id: str, revision: str | None = None, files_metadata: bool = False) -> Any:
    cls = globals().get("HfApi")
    if cls is None or cls is _OrigHfApi:
        import huggingface_hub
        cls = huggingface_hub.HfApi
    return cls().model_info(repo_id, revision=revision, files_metadata=files_metadata)


def _mb(value: float) -> float:
    return round(float(value) / (1024 * 1024), 2)


def _folder_bytes(path: str | Path) -> int:
    total = 0
    try:
        root = Path(path)
        if root.is_file():
            return root.stat().st_size
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                try:
                    total += (Path(dirpath) / name).stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return total


def _info_total_bytes(info: Any) -> int:
    siblings = info if isinstance(info, list) else None
    if siblings is None:
        siblings = (info.get("siblings") or info.get("files") or []) if isinstance(info, dict) else (getattr(info, "siblings", None) or getattr(info, "files", None) or [])
    total = 0
    for item in siblings or []:
        size = item.get("size") if isinstance(item, dict) else getattr(item, "size", None)
        try:
            total += int(size or 0)
        except (TypeError, ValueError):
            pass
    return total


def _total_bytes() -> int:
    calls = (
        lambda: model_info(WHISPER_REPO, revision=WHISPER_REVISION, files_metadata=True),
        lambda: model_info(WHISPER_REPO, revision=WHISPER_REVISION),
        lambda: model_info(WHISPER_REPO),
    )
    last_error: Exception | None = None
    for call in calls:
        try:
            return _info_total_bytes(call())
        except TypeError as exc:
            last_error = exc
        except Exception as exc:
            last_error = exc
            break
    raise last_error or RuntimeError("model info unavailable")


def _cache_bytes() -> int:
    repo_folder = "models--" + WHISPER_REPO.replace("/", "--")
    candidates: list[Path] = []
    if os.environ.get("HF_HUB_CACHE"):
        candidates.append(Path(os.environ["HF_HUB_CACHE"]) / repo_folder / "blobs")
    if os.environ.get("HF_HOME"):
        candidates.append(Path(os.environ["HF_HOME"]) / "hub" / repo_folder / "blobs")
    candidates.append(Path.home() / ".cache" / "huggingface" / "hub" / repo_folder / "blobs")
    seen: set[str] = set()
    total = 0
    for candidate in candidates:
        key = str(candidate)
        if key not in seen and candidate.is_dir():
            seen.add(key)
            total += _folder_bytes(candidate)
    return total


class WhisperDownloadManager:
    """One background snapshot download; status is a small state machine."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = {"state": "idle", "done_mb": 0.0, "total_mb": 0.0, "message": ""}
        self._thread: threading.Thread | None = None

    def status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def info(self) -> dict[str, Any]:
        present, path = False, None
        try:
            path = _call_snapshot_download(WHISPER_REPO, revision=WHISPER_REVISION, local_files_only=True)
            present = True
        except Exception:
            present = False
        size = _folder_bytes(path) if present and path else 0
        if size <= 0:
            try:
                size = _total_bytes()
            except Exception:
                size = 0
        return {"present": present, "size_mb": _mb(size), "repo": WHISPER_REPO, "revision": WHISPER_REVISION}

    def start(self) -> dict[str, Any]:
        with self._lock:
            if self._state["state"] in ("running", "done"):
                return dict(self._state)
            self._state = {"state": "running", "done_mb": 0.0, "total_mb": 0.0, "message": ""}
            started = dict(self._state)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return started

    def _set(self, **updates: Any) -> None:
        with self._lock:
            self._state.update(updates)

    def _run(self) -> None:
        holder: dict[str, Any] = {}

        def worker() -> None:
            try:
                holder["path"] = _call_snapshot_download(WHISPER_REPO, revision=WHISPER_REVISION)
            except Exception as exc:
                holder["error"] = exc

        try:
            total = _total_bytes()
        except Exception:
            total = 0
        if total:
            self._set(total_mb=_mb(total))
        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        while thread.is_alive():
            thread.join(timeout=0.25)
            done = _cache_bytes()
            if done:
                self._set(done_mb=_mb(min(done, total) if total else done))
        if "error" in holder:
            message = str(holder["error"]).strip()[:200] or "unknown error"
            self._set(state="error", message=f"Download failed: {message}")
            return
        done_mb = _mb(total) if total else self.status()["done_mb"]
        self._set(state="done", done_mb=done_mb, message="")


default_manager = WhisperDownloadManager()


def whisper_info() -> dict[str, Any]:
    return default_manager.info()


def start_whisper_download() -> dict[str, Any]:
    return default_manager.start()


def whisper_download_status() -> dict[str, Any]:
    return default_manager.status()


def reset_whisper_download() -> None:
    with default_manager._lock:
        default_manager._state = {"state": "idle", "done_mb": 0.0, "total_mb": 0.0, "message": ""}
