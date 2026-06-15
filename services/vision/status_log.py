from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from adapters.external_api import ExternalApiClientFactory, QueryEndpoint
from config.device_identity import get_device_sn


LogCallback = Callable[[str], None]
SensorDataProvider = Callable[[], Mapping[str, Any] | None]
BabyIdProvider = Callable[[], int | None]
DEFAULT_STATUS_LOG_PATH = "logs/video_recognition_status.jsonl"
DEFAULT_STATUS_LOG_UPLOAD_URL = "http://223.247.96.246:8123/api/v1/sensor/status/upload"
ALLOWED_STATUS_TYPES = frozenset({"sleeping", "awake", "playing", "crying", "danger"})
STATUS_EXPRESSIONS = {
    "sleeping": "sleeping",
    "awake": "awake",
    "playing": "happy",
    "crying": "crying",
    "danger": "danger",
}
STATUS_KEYWORDS = (
    ("danger", "danger"),
    ("\u5371\u9669", "danger"),
    ("\u5371\u96aa", "danger"),
    ("\u79bb\u5e8a", "danger"),
    ("\u96e2\u5e8a", "danger"),
    ("\u7ffb\u8eab", "danger"),
    ("\u7ad9\u7acb", "danger"),
    ("\u6454", "danger"),
    ("crying", "crying"),
    ("\u54ed\u95f9", "crying"),
    ("\u54ed\u9b27", "crying"),
    ("\u54ed\u58f0", "crying"),
    ("\u54ed\u8072", "crying"),
    ("\u54ed", "crying"),
    ("sleeping", "sleeping"),
    ("asleep", "sleeping"),
    ("sleep", "sleeping"),
    ("\u719f\u7761", "sleeping"),
    ("\u5165\u7761", "sleeping"),
    ("\u95ed\u773c", "sleeping"),
    ("\u9589\u773c", "sleeping"),
    ("\u7761", "sleeping"),
    ("playing", "playing"),
    ("happy", "playing"),
    ("play", "playing"),
    ("\u9ad8\u5174", "playing"),
    ("\u5f00\u5fc3", "playing"),
    ("\u958b\u5fc3", "playing"),
    ("\u73a9\u800d", "playing"),
    ("\u6e38\u620f", "playing"),
    ("\u904a\u6232", "playing"),
    ("\u73a9", "playing"),
    ("awake", "awake"),
    ("\u6e05\u9192", "awake"),
    ("\u5750\u8d77", "awake"),
    ("\u5750\u7740", "awake"),
    ("\u5750\u8457", "awake"),
    ("\u7741\u773c", "awake"),
    ("\u775c\u773c", "awake"),
    ("\u5b89\u9759", "awake"),
    ("\u5b89\u975c", "awake"),
    ("\u9192", "awake"),
)


@dataclass(frozen=True)
class VideoRecognitionStatusLogConfig:
    enabled: bool = True
    path: str = DEFAULT_STATUS_LOG_PATH

    @classmethod
    def from_mapping(cls, vision_cfg: Mapping[str, Any]) -> "VideoRecognitionStatusLogConfig":
        return cls(
            enabled=_env_bool(
                "BABY_VIDEO_STATUS_LOG_ENABLED",
                vision_cfg.get("status_log_enabled", True),
            ),
            path=str(
                os.getenv("BABY_VIDEO_STATUS_LOG_PATH", "").strip()
                or vision_cfg.get("status_log_path")
                or DEFAULT_STATUS_LOG_PATH
            ),
        )


@dataclass(frozen=True)
class VideoRecognitionStatusUploadConfig:
    enabled: bool = False
    url: str = DEFAULT_STATUS_LOG_UPLOAD_URL
    baby_id: int | None = None
    timeout_sec: float = 5.0
    max_queue_size: int = 100
    error_log_interval_sec: float = 30.0
    stop_join_timeout_sec: float = 1.0

    @classmethod
    def from_mapping(cls, vision_cfg: Mapping[str, Any]) -> "VideoRecognitionStatusUploadConfig":
        return cls(
            enabled=_env_bool(
                "BABY_VIDEO_STATUS_LOG_UPLOAD_ENABLED",
                vision_cfg.get("status_log_upload_enabled", False),
            ),
            url=str(
                os.getenv("BABY_VIDEO_STATUS_LOG_UPLOAD_URL", "").strip()
                or vision_cfg.get("status_log_upload_url")
                or DEFAULT_STATUS_LOG_UPLOAD_URL
            ),
            baby_id=_to_int(
                os.getenv("BABY_VIDEO_STATUS_LOG_BABY_ID", "").strip()
                or vision_cfg.get("status_log_baby_id"),
                0,
            ),
            timeout_sec=max(
                0.5,
                float(
                    os.getenv("BABY_VIDEO_STATUS_LOG_UPLOAD_TIMEOUT_SEC", "").strip()
                    or vision_cfg.get("status_log_upload_timeout_sec", 5.0)
                ),
            ),
            max_queue_size=max(
                1,
                int(
                    os.getenv("BABY_VIDEO_STATUS_LOG_UPLOAD_QUEUE_SIZE", "").strip()
                    or vision_cfg.get("status_log_upload_queue_size", 100)
                ),
            ),
            error_log_interval_sec=max(
                0.0,
                float(
                    os.getenv("BABY_VIDEO_STATUS_LOG_UPLOAD_ERROR_LOG_INTERVAL_SEC", "").strip()
                    or vision_cfg.get("status_log_upload_error_log_interval_sec", 30.0)
                ),
            ),
            stop_join_timeout_sec=max(
                0.1,
                float(
                    os.getenv("BABY_VIDEO_STATUS_LOG_UPLOAD_STOP_JOIN_TIMEOUT_SEC", "").strip()
                    or vision_cfg.get("status_log_upload_stop_join_timeout_sec", 1.0)
                ),
            ),
        )


class VideoRecognitionStatusUploadWorker:
    """Non-blocking uploader for video recognition status records."""

    def __init__(
        self,
        *,
        endpoint: QueryEndpoint,
        config: VideoRecognitionStatusUploadConfig,
        baby_id_provider: BabyIdProvider | None = None,
        log_callback: LogCallback | None = None,
    ) -> None:
        self.endpoint = endpoint
        self.config = config
        self.baby_id_provider = baby_id_provider
        self.log_callback = log_callback
        self._condition = threading.Condition()
        self._queue: deque[dict[str, Any]] = deque(maxlen=config.max_queue_size)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False
        self._last_error_log_time = 0.0

    @classmethod
    def from_mapping(
        cls,
        vision_cfg: Mapping[str, Any],
        *,
        baby_id_provider: BabyIdProvider | None = None,
        log_callback: LogCallback | None = None,
    ) -> "VideoRecognitionStatusUploadWorker":
        config = VideoRecognitionStatusUploadConfig.from_mapping(vision_cfg)
        endpoint = ExternalApiClientFactory(log_callback=log_callback).query_endpoint(
            name="视频识别状态日志上传",
            url=config.url,
            method="POST",
            timeout_sec=config.timeout_sec,
        )
        return cls(
            endpoint=endpoint,
            config=config,
            baby_id_provider=baby_id_provider,
            log_callback=log_callback,
        )

    def start(self) -> bool:
        if not self.config.enabled:
            return False
        with self._condition:
            if self._running:
                return False
            self._running = True
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                daemon=True,
                name="VideoRecognitionStatusUploadThread",
            )
            self._thread.start()
        self._log(f"video status log upload enabled: {self.config.url}")
        return True

    def stop(self) -> None:
        with self._condition:
            self._running = False
            self._stop_event.set()
            self._condition.notify_all()
            thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=self.config.stop_join_timeout_sec)

    def submit(self, record: Mapping[str, Any]) -> bool:
        if not self.config.enabled:
            return False
        payload = self.to_api_payload(record)
        if payload is None:
            return False
        with self._condition:
            self._queue.append(payload)
            self._condition.notify()
        return True

    def flush_once(self) -> bool:
        return self._upload_next()

    def _run(self) -> None:
        while not self._stop_event.is_set():
            uploaded = self._upload_next()
            if uploaded:
                continue
            with self._condition:
                if not self._queue and not self._stop_event.is_set():
                    self._condition.wait(timeout=0.5)
        with self._condition:
            self._running = False

    def _upload_next(self) -> bool:
        with self._condition:
            if not self._queue:
                return False
            payload = self._queue.popleft()

        result = self.endpoint.request(payload)
        if result.ok:
            return True

        message = result.error or result.text or str(result.payload)
        self._log_error_throttled(
            f"video status log upload failed: status={result.status_code} error={message}"
        )
        return False

    def to_api_payload(self, record: Mapping[str, Any]) -> dict[str, Any] | None:
        status_type = _normalize_status_type(
            record.get("status_type"),
            record.get("category"),
            record.get("pose_status"),
            record.get("expression"),
            record.get("description"),
        )
        if status_type is None:
            return None
        payload = {
            "device_sn": get_device_sn(),
            "status_type": status_type,
            "status_level": _status_level(status_type, record.get("status_level")),
            "started_at": _format_status_api_timestamp(
                record.get("started_at") or record.get("detected_at")
            ),
            "breath_rate": _to_optional_int(record.get("breath_rate")),
            "heart_rate": _to_optional_int(record.get("heart_rate")),
            "pose_status": status_type,
            "expression": _status_expression(status_type, record.get("expression")),
        }
        baby_id = self.resolve_baby_id()
        if baby_id is not None:
            payload["baby_id"] = baby_id
        return payload

    def resolve_baby_id(self) -> int | None:
        if self.baby_id_provider is not None:
            try:
                return _to_positive_int(self.baby_id_provider())
            except Exception:
                return None
        return _to_positive_int(self.config.baby_id)

    def _log_error_throttled(self, message: str) -> None:
        now = time.time()
        if now - self._last_error_log_time < self.config.error_log_interval_sec:
            return
        self._last_error_log_time = now
        self._log(message)

    def _log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(f"[VideoStatusLog] {message}")


class VideoRecognitionStatusLogger:
    """Append-only JSONL writer for video recognition baby-state records."""

    def __init__(
        self,
        config: VideoRecognitionStatusLogConfig | None = None,
        *,
        upload_worker: VideoRecognitionStatusUploadWorker | None = None,
        sensor_data_provider: SensorDataProvider | None = None,
        baby_id_provider: BabyIdProvider | None = None,
        log_callback: LogCallback | None = None,
    ) -> None:
        self.config = config or VideoRecognitionStatusLogConfig()
        self.upload_worker = upload_worker
        self.sensor_data_provider = sensor_data_provider
        self.baby_id_provider = baby_id_provider
        self.log_callback = log_callback
        self.path = Path(self.config.path)
        self._lock = threading.Lock()

    def set_sensor_data_provider(self, provider: SensorDataProvider | None) -> None:
        self.sensor_data_provider = provider

    def append(
        self,
        event_data: Mapping[str, Any],
        *,
        published_to_langgraph: bool,
        same_state_retrigger: bool = False,
    ) -> bool:
        if not self.config.enabled:
            return False

        record = self._build_record(
            event_data,
            sensor_data=self._get_sensor_data(),
            published_to_langgraph=published_to_langgraph,
            same_state_retrigger=same_state_retrigger,
        )
        if record is None:
            return False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str)
            with self._lock:
                with self.path.open("a", encoding="utf-8") as file_obj:
                    file_obj.write(line + "\n")
            if self.upload_worker:
                self.upload_worker.submit(record)
            return True
        except OSError as exc:
            self._log(f"video recognition status log write failed: {exc}")
            return False

    def close(self) -> None:
        if self.upload_worker:
            self.upload_worker.stop()

    def read_latest(self, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, int(limit))
        if not self.path.exists():
            return []
        lines = self._tail_lines(limit)
        records: list[dict[str, Any]] = []
        for line in lines:
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                records.append(parsed)
        return records

    def _build_record(
        self,
        event_data: Mapping[str, Any],
        *,
        sensor_data: Mapping[str, Any] | None,
        published_to_langgraph: bool,
        same_state_retrigger: bool,
    ) -> dict[str, Any] | None:
        sensor_data = sensor_data or {}
        status_type = _normalize_status_type(
            event_data.get("status_type"),
            event_data.get("category"),
            event_data.get("pose_status"),
            event_data.get("expression"),
            event_data.get("description"),
        )
        if status_type is None:
            return None
        baby_id = self._resolve_baby_id()
        return {
            "baby_id": baby_id,
            "device_sn": get_device_sn(),
            "status_type": status_type,
            "status_level": _status_level(status_type, event_data.get("status_level")),
            "started_at": _format_status_api_timestamp(
                event_data.get("started_at")
                or event_data.get("detected_at")
                or event_data.get("timestamp")
            ),
            "breath_rate": _first_optional_int(event_data.get("breath_rate"), sensor_data.get("breath_rate")),
            "heart_rate": _first_optional_int(event_data.get("heart_rate"), sensor_data.get("heart_rate")),
            "pose_status": status_type,
            "expression": _status_expression(status_type, event_data.get("expression")),
        }

    def _resolve_baby_id(self) -> int | None:
        if self.baby_id_provider is not None:
            try:
                return _to_positive_int(self.baby_id_provider())
            except Exception:
                return None
        if self.upload_worker:
            return self.upload_worker.resolve_baby_id()
        return None

    def _tail_lines(self, limit: int) -> Iterable[str]:
        with self.path.open("r", encoding="utf-8") as file_obj:
            return file_obj.readlines()[-limit:]

    def _get_sensor_data(self) -> Mapping[str, Any] | None:
        if not self.sensor_data_provider:
            return None
        try:
            data = self.sensor_data_provider()
        except Exception as exc:
            self._log(f"video recognition sensor context read failed: {exc}")
            return None
        return data if isinstance(data, Mapping) else None

    @classmethod
    def _format_timestamp(cls, value: Any) -> str:
        if isinstance(value, (int, float)) and value > 0:
            return cls._to_utc_iso(datetime.fromtimestamp(float(value), tz=timezone.utc))
        if isinstance(value, str) and value.strip():
            text = value.strip()
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return text
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return cls._to_utc_iso(parsed.astimezone(timezone.utc))
        return cls._utc_now()

    @staticmethod
    def _utc_now() -> str:
        return _utc_now()

    @staticmethod
    def _to_utc_iso(value: datetime) -> str:
        return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def _log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(f"[VideoStatusLog] {message}")


def _env_bool(env_name: str, configured_value: Any) -> bool:
    env_value = os.getenv(env_name, "").strip().lower()
    if env_value:
        return env_value in {"1", "true", "yes", "on"}
    return bool(configured_value)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _format_status_api_timestamp(value: Any) -> str:
    if isinstance(value, (int, float)) and value > 0:
        return _to_status_api_iso(datetime.fromtimestamp(float(value), tz=timezone.utc))
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text[:19]
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed.isoformat(timespec="seconds")
    return _to_status_api_iso(datetime.now(timezone.utc))


def _to_status_api_iso(value: datetime) -> str:
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.isoformat(timespec="seconds")


def _normalize_status_type(*values: Any) -> str | None:
    for value in values:
        text = _to_optional_str(value)
        if not text:
            continue
        normalized = text.strip().lower()
        if normalized in ALLOWED_STATUS_TYPES:
            return normalized
        for keyword, status_type in STATUS_KEYWORDS:
            if keyword in normalized:
                return status_type
    return None


def _status_expression(status_type: str, configured_value: Any) -> str:
    text = _to_optional_str(configured_value)
    if text:
        normalized = text.lower()
        if normalized in {"happy", "awake", "sleeping", "crying", "danger", "playing"}:
            return normalized
    return STATUS_EXPRESSIONS.get(status_type, status_type)


def _to_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_positive_int(value: Any) -> int | None:
    parsed = _to_int(value, 0)
    return parsed if parsed > 0 else None


def _to_optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _first_optional_int(*values: Any) -> int | None:
    for value in values:
        parsed = _to_optional_int(value)
        if parsed is not None:
            return parsed
    return None


def _to_optional_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _first_optional_float(*values: Any) -> float | None:
    for value in values:
        parsed = _to_optional_float(value)
        if parsed is not None:
            return parsed
    return None


def _to_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _status_level(status_type: str, configured_value: Any) -> int:
    explicit = _to_optional_int(configured_value)
    if explicit is not None:
        return explicit
    if status_type in {"crying", "danger"}:
        return 2
    return 1
