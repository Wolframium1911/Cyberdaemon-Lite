"""Push-to-talk recording and wav playback, both lazily imported."""
from __future__ import annotations
import io, wave
from typing import Callable

def _import_sounddevice():
    try:
        import sounddevice as sd
    except ImportError as exc:
        raise RuntimeError("sounddevice is not installed; install the voice extra with: pip install -e .[voice]") from exc
    return sd

def record_push_to_talk(sample_rate: int = 16000, input_fn: Callable[[str], str] = input) -> bytes:
    """Record until Enter is pressed again. Returns wav bytes."""
    sd, frames = _import_sounddevice(), []
    def callback(indata, frame_count, time_info, status) -> None:
        frames.append(bytes(indata))
    input_fn("Press Enter to start recording...")
    with sd.InputStream(samplerate=sample_rate, channels=1, dtype="int16", callback=callback):
        input_fn("Press Enter to stop recording...")
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(sample_rate); wav.writeframes(b"".join(frames))
    return buffer.getvalue()

def play_wav_bytes(wav_bytes: bytes) -> bool:
    """Play wav bytes when sounddevice is present. Returns False otherwise."""
    try:
        import numpy as np
        sd = _import_sounddevice()
    except Exception:
        return False
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
            sd.play(np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16), samplerate=wav.getframerate()); sd.wait()
        return True
    except Exception:
        return False
