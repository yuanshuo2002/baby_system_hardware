#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility CLI for the music voice-control service."""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from services.music.voice_control import *  # noqa: F401,F403
from services.music.voice_control import main


if __name__ == "__main__":
    main()
