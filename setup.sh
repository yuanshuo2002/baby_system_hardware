#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

UV_BIN="${UV_BIN:-uv}"
if ! command -v "$UV_BIN" >/dev/null 2>&1; then
  if [ -x "$HOME/.local/bin/uv" ]; then
    UV_BIN="$HOME/.local/bin/uv"
  else
    echo "[setup] uv not found. Installing uv for current user with python3 -m pip..."
    python3 -m pip install --user uv
    UV_BIN="$HOME/.local/bin/uv"
  fi
fi

if command -v apt-get >/dev/null 2>&1; then
  echo "[setup] Checking native Linux runtime packages..."
  missing=()
  for pkg in vlc libvlc-dev libasound2-dev portaudio19-dev python3-venv; do
    if ! dpkg -s "$pkg" >/dev/null 2>&1; then
      missing+=("$pkg")
    fi
  done

  if [ "${#missing[@]}" -gt 0 ]; then
    echo "[setup] Missing apt packages: ${missing[*]}"
    if command -v sudo >/dev/null 2>&1 && sudo -n true >/dev/null 2>&1; then
      echo "[setup] Installing missing packages with sudo apt-get..."
      sudo apt-get update
      sudo apt-get install -y "${missing[@]}"
    else
      echo "[setup] Cannot use passwordless sudo in this SSH session."
      echo "[setup] Please install manually when audio/video playback is needed:"
      echo "        sudo apt-get update && sudo apt-get install -y ${missing[*]}"
    fi
  else
    echo "[setup] Native Linux packages are already present."
  fi
else
  echo "[setup] apt-get not found. Install VLC/libVLC, ALSA, PortAudio, and Python venv tools manually."
fi

if [ -d ".venv" ] && [ ! -x ".venv/bin/python" ]; then
  backup=".venv_windows_backup_$(date +%Y%m%d_%H%M%S)"
  echo "[setup] Existing .venv is not a Linux venv. Moving it to $backup"
  mv .venv "$backup"
fi

echo "[setup] Syncing Python dependencies with uv..."
"$UV_BIN" sync

echo "[setup] Running Linux environment diagnostics..."
"$UV_BIN" run python scripts/linux_env_check.py || true

echo "[setup] Done. Run with: $UV_BIN run python main.py"
