from __future__ import annotations

from importlib import import_module
from typing import Any


_EXPORTS: dict[str, tuple[str, str]] = {
    "CameraOpenConfig": (".camera_device", "CameraOpenConfig"),
    "CameraOpenResult": (".camera_device", "CameraOpenResult"),
    "CachedTextOverlayRenderer": (".text_overlay", "CachedTextOverlayRenderer"),
    "FaceRecognitionSystem": (".face_recognition", "FaceRecognitionSystem"),
    "LatestFrameStats": (".camera_stream", "LatestFrameStats"),
    "LatestFrameVideoStream": (".camera_stream", "LatestFrameVideoStream"),
    "PeriodicVideoUploadConfig": (".periodic_video_uploader", "PeriodicVideoUploadConfig"),
    "PeriodicVideoUploader": (".periodic_video_uploader", "PeriodicVideoUploader"),
    "RecognitionGateConfig": (".recognition_gate", "RecognitionGateConfig"),
    "RecognitionRequestGate": (".recognition_gate", "RecognitionRequestGate"),
    "VideoRecorder": (".camera_capture", "VideoRecorder"),
    "VideoRecognitionStatusLogConfig": (".status_log", "VideoRecognitionStatusLogConfig"),
    "VideoRecognitionStatusLogger": (".status_log", "VideoRecognitionStatusLogger"),
    "VideoRecognitionStatusUploadConfig": (".status_log", "VideoRecognitionStatusUploadConfig"),
    "VideoRecognitionStatusUploadWorker": (".status_log", "VideoRecognitionStatusUploadWorker"),
    "build_camera_action_event": (".video_event_publisher", "build_camera_action_event"),
    "build_long_crying_event": (".video_event_publisher", "build_long_crying_event"),
    "build_unknown_person_alert_command": (".video_event_publisher", "build_unknown_person_alert_command"),
    "discover_linux_video_sources": (".camera_device", "discover_linux_video_sources"),
    "is_critical_category": (".vision_state_adapter", "is_critical_category"),
    "open_camera_capture": (".camera_device", "open_camera_capture"),
    "scene_signature_distance": (".vision_state_adapter", "scene_signature_distance"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    try:
        module_name, attr_name = _EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc
    value = getattr(import_module(module_name, __name__), attr_name)
    globals()[name] = value
    return value
