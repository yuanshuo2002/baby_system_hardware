from __future__ import annotations

from typing import Any
import re
import unicodedata


def normalize_tts_text(text: Any) -> str:
    """Only remove invisible/control characters before sending text to TTS."""
    text = unicodedata.normalize("NFC", str(text or "")).replace("\u3000", " ")
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", "", text)
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    return text.strip()


def is_valid_tts_audio(audio_bytes: bytes | None) -> bool:
    if not audio_bytes or len(audio_bytes) < 64:
        return False
    if audio_bytes.startswith(b"RIFF") and b"WAVE" in audio_bytes[:16]:
        return len(audio_bytes) > 64
    return True
