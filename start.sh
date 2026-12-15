#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/cd-lite ]; then
  echo "CD Lite is not installed yet. Run ./install.sh first."
  exit 1
fi
exec .venv/bin/cd-lite serve --open
