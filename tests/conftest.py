"""Shared test isolation.

A developer machine with the voice extra installed and the Whisper model in
its Hugging Face cache is not a clean room: every settings save that keeps
local Whisper (the default) would start a real 1.6 GB model load in the
background of the test run, and one such load raced the warm-up test. Tests
see "not downloaded" unless they stub a model themselves.
"""
import pytest

from cdlite import models as models_mod
from cdlite.voice import stt as stt_mod


def _no_local_model(*args, **kwargs):
    raise FileNotFoundError("tests never see the machine's real Whisper model")


@pytest.fixture(autouse=True)
def _isolate_whisper_model(monkeypatch):
    monkeypatch.setattr(stt_mod, "snapshot_download", _no_local_model, raising=False)
    monkeypatch.setattr(models_mod, "snapshot_download", _no_local_model, raising=False)
