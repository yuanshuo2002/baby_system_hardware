from __future__ import annotations

import time
from typing import Any, Mapping

from contracts import BabyStateEvent, SoothingCommand, VisionDetectionEvent


def build_camera_action_event(
    category: str,
    event_data: Mapping[str, Any],
    *,
    critical_state: bool,
    same_state_retrigger: bool,
) -> dict[str, Any]:
    return VisionDetectionEvent(
        category=category,
        description=event_data.get("description", ""),
        timestamp=event_data.get("detected_at", time.time()),
        source="camera_action_api",
        image_url=event_data.get("image_url", ""),
        scene_signature=event_data.get("scene_signature", ""),
        stable_confirmed=True,
        force_dispatch=critical_state,
        same_state_retrigger=same_state_retrigger,
    ).to_dict()


def build_unknown_person_alert_command(alert_text: str) -> dict[str, Any]:
    return SoothingCommand(
        command="play_text_to_speech",
        state_id="unknown_person_alert",
        text=alert_text,
        tts_params={"priority": "alert"},
    ).to_dict()


def build_long_crying_event(duration_seconds: float) -> dict[str, Any]:
    return BabyStateEvent(
        event="baby_crying_long",
        severity="moderate",
        timestamp=time.time(),
        duration_seconds=duration_seconds,
    ).to_dict()
