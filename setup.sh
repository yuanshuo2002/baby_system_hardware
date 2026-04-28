#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

echo "[setup] Installing VLC backend dependencies..."
if command -v apt-get >/dev/null 2>&1; then
  sudo apt-get update
  sudo apt-get install -y \
    vlc \
    libvlc-dev \
    libasound2-dev \
    portaudio19-dev \
    python3-pip \
    python3-venv
else
  echo "[setup] apt-get not found. Please install VLC and libvlc-dev manually for your OS."
fi

echo "[setup] Installing Python dependencies..."
PYTHON_BIN="${PYTHON_BIN:-python3}"

if [ -x "$PROJECT_DIR/.venv/bin/python" ]; then
  PYTHON_BIN="$PROJECT_DIR/.venv/bin/python"
fi

"$PYTHON_BIN" -m pip install --upgrade pip
"$PYTHON_BIN" -m pip install -r requirements.txt
"$PYTHON_BIN" -m pip install python-vlc pvporcupine pvrecorder openai xfyunsdkspeech
"$PYTHON_BIN" -m pip install picovoice-porcupine || echo "[setup] picovoice-porcupine is not available on pip; pvporcupine has been installed instead."
"$PYTHON_BIN" -m pip install iflypy || echo "[setup] iflypy is not available on pip; xfyunsdkspeech has been installed as the iFlytek SDK fallback."

echo "[setup] Done."
