#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
PY=""
if command -v python3 >/dev/null 2>&1; then
  PY=python3
elif command -v python >/dev/null 2>&1; then
  PY=python
fi
if [ -z "$PY" ] || ! "$PY" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "Python 3.10 or newer was not found on PATH."
  echo "Install it from https://www.python.org/downloads/ then run ./install.sh again."
  exit 1
fi
# keyring keeps API keys in the system keychain (Keychain, Secret Service).
TARGET="-e .[keyring]"
if [ "${1:-}" = "--voice" ]; then
  TARGET="-e .[voice,keyring]"
elif [ "${1:-}" = "--voice-gpu" ]; then
  # The CUDA 12 libraries, so Whisper runs on an NVIDIA GPU.
  TARGET="-e .[voice-gpu,keyring]"
fi
if command -v uv >/dev/null 2>&1; then
  echo "CD Lite uses its own .venv folder in this directory."
uv venv --allow-existing
  uv pip install --python .venv/bin/python $TARGET
else
  "$PY" -m venv .venv
  .venv/bin/python -m pip install $TARGET
fi
if [ ! -f config.yaml ]; then
  cp config.example.yaml config.yaml
fi
.venv/bin/cd-lite doctor
