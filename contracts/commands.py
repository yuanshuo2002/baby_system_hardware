from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .payloads import PayloadModel


@dataclass
class SoothingCommand(PayloadModel):
    command: str | None = None
    text: str | None = None
    state_id: str | None = None
    state_name: str | None = None
    source: str | None = None
    category: str | None = None
    fallback_tts: str | None = None
    scene_audio: dict[str, Any] | None = None
    tts_params: dict[str, Any] | None = None
    audio_policy: dict[str, Any] | None = None
    timestamp: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class NotificationCommand(PayloadModel):
    type: str = "wechat"
    message: str = "\u5b9d\u5b9d\u72b6\u6001\u53d8\u5316\u63d0\u9192"
    anomaly_type: str = "unknown"
    severity: str = "info"
    timestamp: float | None = None
    extra: dict[str, Any] = field(default_factory=dict)
