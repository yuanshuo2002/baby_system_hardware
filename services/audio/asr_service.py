from __future__ import annotations

from typing import Any

import numpy as np


def should_fallback_http_after_ws(
    *,
    fallback_enabled: bool,
    ws_failed: bool,
    fallback_on_empty: bool,
) -> bool:
    """Return whether HTTP ASR should run after the WebSocket attempt."""
    if not fallback_enabled:
        return False
    return bool(ws_failed or fallback_on_empty)


class ASRService:
    """Thin delegation boundary for the existing assistant ASR implementation."""

    def __init__(self, assistant: Any):
        self.assistant = assistant

    def transcribe_audio(self, audio_data: np.ndarray, trace=None) -> str:
        return self.assistant.transcribe_audio(audio_data, trace=trace)
