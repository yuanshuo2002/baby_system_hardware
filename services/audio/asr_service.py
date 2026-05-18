from __future__ import annotations

from typing import Any

import numpy as np


class ASRService:
    """Thin delegation boundary for the existing assistant ASR implementation."""

    def __init__(self, assistant: Any):
        self.assistant = assistant

    def transcribe_audio(self, audio_data: np.ndarray, trace=None) -> str:
        return self.assistant.transcribe_audio(audio_data, trace=trace)
