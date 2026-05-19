#!/usr/bin/env python3
from __future__ import annotations

import os
from pathlib import Path
import sys

from aiohttp import web


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from api_server.main import create_app
from core.env_loader import load_project_env


def main() -> None:
    load_project_env(PROJECT_ROOT)
    host = os.getenv("BABY_API_HOST", "0.0.0.0")
    port = int(os.getenv("BABY_API_PORT", "8000"))
    web.run_app(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
