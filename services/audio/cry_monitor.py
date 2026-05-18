from __future__ import annotations

from typing import Any, Mapping

from contracts import AudioCryEvent


def build_audio_cry_event(
    *,
    timestamp: float,
    description: str = "麦克风检测到婴儿哭声",
    metadata: Mapping[str, Any] | None = None,
    cry_gate: str | None = None,
) -> dict[str, Any]:
    payload = {
        "description": description,
        "timestamp": timestamp,
        **dict(metadata or {}),
    }
    if cry_gate is not None:
        payload["cry_gate"] = cry_gate
    return AudioCryEvent.from_mapping(payload).to_dict()
