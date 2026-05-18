from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .payloads import PayloadModel


@dataclass
class BabyStateEvent(PayloadModel):
    event: str | None = None
    state_id: str | None = None
    category: str | None = None
    description: str | None = None
    source: str | None = None
    severity: str | None = None
    timestamp: float | None = None
    stable_confirmed: bool | None = None
    force_dispatch: bool | None = None
    same_state_retrigger: bool | None = None
    duration_seconds: float | None = None
    image_url: str | None = None
    video_url: str | None = None
    scene_signature: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class AudioCryEvent(PayloadModel):
    event: str = "baby_crying_audio"
    state_id: str = "crying"
    category: str = "\u54ed\u95f9"
    source: str = "audio_cry_detector"
    description: str | None = None
    timestamp: float | None = None
    stable_confirmed: bool = True
    force_dispatch: bool = True
    confidence: float | None = None
    duration: float | None = None
    rms: float | None = None
    peak: float | None = None
    active_ratio: float | None = None
    cry_band_ratio: float | None = None
    cry_gate: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class VisionDetectionEvent(PayloadModel):
    category: str | None = None
    description: str | None = None
    detected_at: float | None = None
    timestamp: float | None = None
    source: str = "vision_api"
    image_url: str | None = None
    video_url: str | None = None
    scene_signature: str | None = None
    stable_confirmed: bool | None = None
    force_dispatch: bool | None = None
    same_state_retrigger: bool | None = None
    event: str | None = None
    state_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
