from __future__ import annotations

import os
from pathlib import Path


def load_project_env(project_root: Path | str) -> None:
    """Load simple KEY=VALUE pairs from project .env without overriding existing env vars."""
    configured_env = os.getenv("BABY_ENV_PATH", "")
    env_path = Path(configured_env).expanduser() if configured_env else Path(project_root) / ".env"
    if not env_path.is_absolute():
        env_path = Path(project_root) / env_path
    if not env_path.exists():
        return

    text = env_path.read_text(encoding="utf-8")
    if text.startswith("\ufeff"):
        text = text[1:]
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value
