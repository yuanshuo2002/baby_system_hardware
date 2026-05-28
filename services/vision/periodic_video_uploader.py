from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol

import cv2


LogCallback = Callable[[str], None]


class VideoUploadClient(Protocol):
    def upload_file_path_sync(
        self,
        file_path: str | os.PathLike[str],
        *,
        video_content_text: str = "",
    ) -> Any:
        ...


@dataclass(frozen=True)
class PeriodicVideoUploadConfig:
    enabled: bool = False
    interval_sec: float = 4.0
    fps: int = 3
    max_width: int = 360
    output_dir: str = "cache/video_uploads"
    cooldown_sec: float = 4.0
    trigger_categories: tuple[str, ...] = field(default=("危险动作", "哭闹"))

    @classmethod
    def from_mapping(cls, vision_cfg: Mapping[str, Any]) -> "PeriodicVideoUploadConfig":
        return cls(
            enabled=_env_bool(
                "BABY_EVENT_VIDEO_UPLOAD_ENABLED",
                vision_cfg.get(
                    "event_video_upload_enabled",
                    vision_cfg.get("periodic_video_upload_enabled", False),
                ),
            ),
            interval_sec=max(
                1.0,
                float(
                    os.getenv("BABY_EVENT_VIDEO_UPLOAD_DURATION_SEC", "")
                    or vision_cfg.get(
                        "event_video_upload_duration_sec",
                        vision_cfg.get("periodic_video_upload_interval_sec", 4.0),
                    )
                ),
            ),
            fps=max(
                1,
                int(
                    os.getenv("BABY_EVENT_VIDEO_UPLOAD_FPS", "")
                    or vision_cfg.get(
                        "event_video_upload_fps",
                        vision_cfg.get("periodic_video_upload_fps", vision_cfg.get("record_fps", 3)),
                    )
                ),
            ),
            max_width=max(
                0,
                int(
                    os.getenv("BABY_EVENT_VIDEO_UPLOAD_FRAME_MAX_WIDTH", "")
                    or vision_cfg.get(
                        "event_video_upload_frame_max_width",
                        vision_cfg.get(
                            "periodic_video_upload_frame_max_width",
                            vision_cfg.get("record_frame_max_width", 360),
                        ),
                    )
                ),
            ),
            output_dir=str(
                os.getenv("BABY_EVENT_VIDEO_UPLOAD_DIR", "")
                or vision_cfg.get(
                    "event_video_upload_dir",
                    vision_cfg.get("periodic_video_upload_dir", "cache/video_uploads"),
                )
            ),
            cooldown_sec=max(
                0.0,
                float(
                    os.getenv("BABY_EVENT_VIDEO_UPLOAD_COOLDOWN_SEC", "")
                    or vision_cfg.get(
                        "event_video_upload_cooldown_sec",
                        vision_cfg.get("periodic_video_upload_cooldown_sec", 4.0),
                    )
                ),
            ),
            trigger_categories=_categories_from_value(
                os.getenv("BABY_EVENT_VIDEO_UPLOAD_TRIGGER_CATEGORIES", "")
                or vision_cfg.get("event_video_upload_trigger_categories")
                or ("危险动作", "哭闹")
            ),
        )


class PeriodicVideoUploader:
    """Save and upload a short segment only after a critical vision event."""

    def __init__(
        self,
        client: VideoUploadClient | None,
        config: PeriodicVideoUploadConfig,
        *,
        log_callback: LogCallback | None = None,
    ):
        self.client = client
        self.config = config
        self.log_callback = log_callback
        self._lock = threading.Lock()
        self._frames: list[Any] = []
        self._recording_started_at = 0.0
        self._last_frame_at = 0.0
        self._last_trigger_at = 0.0
        self._upload_thread: threading.Thread | None = None
        self._closed = False
        self._recording = False
        self._uploading = False
        self._recording_category = ""
        self._recording_content_text = ""
        self._capture_interval = 1.0 / max(1, self.config.fps)

        if self.config.enabled and self.client:
            self.log(
                "事件视频上传已启用: "
                f"duration={self.config.interval_sec:.1f}s fps={self.config.fps} "
                f"max_width={self.config.max_width or 'origin'}"
                f" trigger={','.join(self.config.trigger_categories)}"
            )
        elif self.config.enabled:
            self.log("事件视频上传已配置，但远程上传客户端未启用")

    def trigger(self, category: str, event_data: Mapping[str, Any] | None = None) -> bool:
        if not self.config.enabled or not self.client:
            return False
        if not category or category not in self.config.trigger_categories:
            return False

        now = time.monotonic()
        with self._lock:
            if self._closed:
                return False
            if self._recording or self._uploading:
                self.log(f"事件视频正在处理中，忽略新的触发: {category}")
                return False
            if self._last_trigger_at and now - self._last_trigger_at < self.config.cooldown_sec:
                remaining = self.config.cooldown_sec - (now - self._last_trigger_at)
                self.log(f"事件视频触发过于频繁，{remaining:.1f}s 后允许再次触发: {category}")
                return False

            self._recording = True
            self._recording_category = category
            self._recording_content_text = _content_text_from_event(category, event_data)
            self._recording_started_at = now
            self._last_frame_at = 0.0
            self._last_trigger_at = now
            self._frames.clear()

        self.log(f"检测到 [{category}]，开始录制 {self.config.interval_sec:.1f}s 事件视频")
        return True

    def add_frame(self, frame: Any) -> None:
        if not self.config.enabled or not self.client or frame is None:
            return

        now = time.monotonic()
        frames_to_upload: list[Any] | None = None
        category = ""
        video_content_text = ""

        with self._lock:
            if self._closed or not self._recording:
                return

            if now - self._last_frame_at >= self._capture_interval:
                self._frames.append(self._prepare_frame(frame))
                self._last_frame_at = now

            if now - self._recording_started_at >= self.config.interval_sec and self._frames:
                frames_to_upload = list(self._frames)
                category = self._recording_category
                video_content_text = self._recording_content_text
                self._frames.clear()
                self._recording = False
                self._recording_started_at = 0.0
                self._last_frame_at = 0.0
                self._recording_category = ""
                self._recording_content_text = ""

        if frames_to_upload:
            self._start_upload(frames_to_upload, category, video_content_text)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._recording = False
            self._recording_content_text = ""
            self._frames.clear()
            thread = self._upload_thread
        if thread and thread.is_alive():
            thread.join(timeout=1.0)

    def wait_until_idle(self, timeout: float = 2.0) -> None:
        with self._lock:
            thread = self._upload_thread
        if thread and thread.is_alive():
            thread.join(timeout=timeout)

    def _start_upload(self, frames: list[Any], category: str, video_content_text: str) -> None:
        with self._lock:
            if self._uploading:
                self.log("上一次事件视频仍在上传，本段已丢弃以避免堆积")
                return
            self._uploading = True

        thread = threading.Thread(
            target=self._upload_segment,
            args=(frames, category, video_content_text),
            daemon=True,
            name="EventVideoUploadThread",
        )
        with self._lock:
            self._upload_thread = thread
        thread.start()

    def _upload_segment(self, frames: list[Any], category: str, video_content_text: str) -> None:
        video_path: Path | None = None
        try:
            video_path = self._write_video(frames, category)
            if not video_path:
                self.log("事件视频保存失败，跳过本次上传")
                return

            result = self.client.upload_file_path_sync(
                video_path,
                video_content_text=video_content_text,
            )
            if getattr(result, "ok", False):
                self.log(
                    "事件视频上传成功: "
                    f"category={category or '-'} "
                    f"text={_log_preview(video_content_text) or '-'} "
                    f"status={getattr(result, 'status_code', '-')}"
                    f" url={getattr(result, 'video_url', '') or '-'}"
                )
            else:
                error = getattr(result, "error", "") or getattr(result, "text", "")
                self.log(
                    "事件视频上传失败: "
                    f"category={category or '-'} "
                    f"text={_log_preview(video_content_text) or '-'} "
                    f"status={getattr(result, 'status_code', '-')}"
                    f" error={error or '-'}"
                )
        except Exception as exc:
            self.log(f"事件视频上传异常: {exc}")
        finally:
            if video_path and video_path.exists():
                try:
                    video_path.unlink()
                except OSError as exc:
                    self.log(f"事件视频临时文件删除失败: {exc}")
            with self._lock:
                self._uploading = False

    def _write_video(self, frames: list[Any], category: str = "") -> Path | None:
        if not frames:
            return None

        output_dir = Path(self.config.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        tag = _safe_filename_part(category) or "event"
        path = output_dir / f"event_video_{tag}_{timestamp}.mp4"

        first_frame = frames[0]
        height, width = first_frame.shape[:2]
        writer = cv2.VideoWriter(
            str(path),
            cv2.VideoWriter_fourcc(*"mp4v"),
            max(1, self.config.fps),
            (width, height),
        )
        if not writer.isOpened():
            path = output_dir / f"event_video_{tag}_{timestamp}.avi"
            writer = cv2.VideoWriter(
                str(path),
                cv2.VideoWriter_fourcc(*"MJPG"),
                max(1, self.config.fps),
                (width, height),
            )
            if not writer.isOpened():
                return None

        try:
            for frame in frames:
                if frame.shape[:2] != (height, width):
                    frame = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
                writer.write(frame)
        finally:
            writer.release()
        return path

    def _prepare_frame(self, frame: Any) -> Any:
        if self.config.max_width and frame.shape[1] > self.config.max_width:
            scale = self.config.max_width / float(frame.shape[1])
            frame = cv2.resize(
                frame,
                (self.config.max_width, max(1, int(frame.shape[0] * scale))),
                interpolation=cv2.INTER_AREA,
            )
        return frame.copy()

    def log(self, message: str) -> None:
        text = f"[EventVideoUpload] {message}"
        if self.log_callback:
            self.log_callback(text)
        else:
            print(text)


def _env_bool(env_name: str, configured_value: Any) -> bool:
    env_value = os.getenv(env_name, "").strip().lower()
    if env_value:
        return env_value in {"1", "true", "yes", "on"}
    return bool(configured_value)


def _categories_from_value(value: Any) -> tuple[str, ...]:
    if value is None:
        return ("危险动作", "哭闹")
    if isinstance(value, str):
        parts = [item.strip() for item in value.replace(";", ",").split(",")]
        return tuple(item for item in parts if item) or ("危险动作", "哭闹")
    try:
        categories = tuple(str(item).strip() for item in value if str(item).strip())
    except TypeError:
        categories = ()
    return categories or ("危险动作", "哭闹")


def _safe_filename_part(value: str) -> str:
    if not value:
        return ""
    safe = []
    for char in str(value):
        if char.isalnum() or char in {"-", "_"}:
            safe.append(char)
        else:
            safe.append("_")
    return "".join(safe).strip("_")


def _content_text_from_event(category: str, event_data: Mapping[str, Any] | None) -> str:
    event_data = event_data or {}
    for key in ("description", "video_content_text", "content_text", "response_text"):
        text = _normalize_text(event_data.get(key))
        if text:
            return text
    return _normalize_text(category)


def _normalize_text(value: Any, max_length: int = 500) -> str:
    if value is None:
        return ""
    text = " ".join(str(value).split())
    if len(text) > max_length:
        return text[:max_length].rstrip()
    return text


def _log_preview(value: str, max_length: int = 40) -> str:
    text = _normalize_text(value, max_length=max_length)
    if len(str(value)) > max_length:
        return text + "..."
    return text
