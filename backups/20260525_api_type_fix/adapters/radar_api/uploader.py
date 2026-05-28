# -*- coding: utf-8 -*-
"""Upload local mmWave radar snapshots to the backend sensor API."""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from adapters.external_api import JsonEndpoint


DEFAULT_RADAR_UPLOAD_URL = "http://223.247.96.246:8123/api/v1/sensor/upload"
DEFAULT_SENSOR_DEVICE_ID = 22
DEFAULT_SENSOR_BABY_ID = 92
LogCallback = Callable[[str], None]


@dataclass(frozen=True)
class RadarSensorUploadConfig:
    enabled: bool = False
    api_url: str = DEFAULT_RADAR_UPLOAD_URL
    device_id: int = DEFAULT_SENSOR_DEVICE_ID
    baby_id: int = DEFAULT_SENSOR_BABY_ID
    interval_sec: float = 5.0
    timeout_sec: float = 5.0
    error_log_interval_sec: float = 30.0
    stop_join_timeout_sec: float = 2.0

    @classmethod
    def from_mapping(cls, radar_cfg: Mapping[str, Any]) -> "RadarSensorUploadConfig":
        return cls(
            enabled=bool(radar_cfg.get("upload_enabled", False)),
            api_url=str(radar_cfg.get("upload_url") or DEFAULT_RADAR_UPLOAD_URL),
            device_id=_to_int(
                radar_cfg.get("upload_device_id", radar_cfg.get("device_id", radar_cfg.get("upload_deviceid"))),
                DEFAULT_SENSOR_DEVICE_ID,
            ),
            baby_id=_to_int(
                radar_cfg.get("upload_baby_id", radar_cfg.get("baby_id")),
                DEFAULT_SENSOR_BABY_ID,
            ),
            interval_sec=max(0.5, float(radar_cfg.get("upload_interval_sec", 5.0))),
            timeout_sec=max(0.5, float(radar_cfg.get("upload_timeout_sec", 5.0))),
            error_log_interval_sec=max(0.0, float(radar_cfg.get("upload_error_log_interval_sec", 30.0))),
            stop_join_timeout_sec=max(0.1, float(radar_cfg.get("stop_join_timeout_sec", 2.0))),
        )


class RadarSensorPayloadMapper:
    """Maps internal radar snapshots to the backend sensor/upload contract."""

    def __init__(
        self,
        device_id: int | str | None = None,
        baby_id: int | str | None = None,
        *,
        deviceid: int | str | None = None,
    ):
        legacy_device = device_id if device_id is not None else deviceid
        self.device_id = self._to_int(legacy_device, DEFAULT_SENSOR_DEVICE_ID)
        self.baby_id = self._to_int(baby_id, DEFAULT_SENSOR_BABY_ID)

    def to_payload(self, data: Mapping[str, Any]) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "baby_id": self.baby_id,
            "collected_at": self._format_collected_at(data.get("timestamp")),
            "breath_rate": self._to_text_number(data.get("breath_rate")),
            "heart_rate": self._to_text_number(data.get("heart_rate")),
            "body_movement": self._to_optional_int(data.get("movement")),
            "distance_cm": self._to_int(data.get("distance"), 0),
            "sound_db": self._to_optional_float(data.get("sound_db")),
            "sound_type": self._to_optional_str(data.get("sound_type")),
            "pose_status": self._pose_status(data),
            "face_detected": self._to_optional_bool(data.get("face_detected")),
            "expression": self._to_optional_str(data.get("expression")),
            "body_offset_cm": self._to_optional_float(data.get("body_offset_cm")),
            "roll_angle": self._to_optional_float(data.get("roll_angle")),
            "height_cm": self._to_optional_float(data.get("height_cm")),
            "room_temp": self._to_optional_float(data.get("room_temp")),
            "humidity": self._to_optional_float(data.get("humidity")),
            "noise_db": self._to_optional_float(data.get("noise_db")),
        }

    @staticmethod
    def _to_int(value: Any, default: int = 0) -> int:
        try:
            if value is None or value == "":
                return default
            return int(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _to_optional_int(value: Any) -> int | None:
        if value is None or value == "":
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _to_optional_float(value: Any) -> float | None:
        if value is None or value == "":
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _to_optional_bool(value: Any) -> bool | None:
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in {"1", "true", "yes", "on"}:
                return True
            if normalized in {"0", "false", "no", "off"}:
                return False
        return None

    @staticmethod
    def _to_optional_str(value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @classmethod
    def _to_text_number(cls, value: Any, default: str = "0") -> str:
        if value is None or value == "":
            return default
        parsed = cls._to_optional_float(value)
        if parsed is None:
            return str(value).strip() or default
        if parsed.is_integer():
            return str(int(parsed))
        return str(parsed)

    @classmethod
    def _pose_status(cls, data: Mapping[str, Any]) -> str:
        direct = cls._to_optional_str(data.get("pose_status"))
        if direct:
            return direct

        presence = cls._to_int(data.get("presence"))
        motion_status = cls._to_int(data.get("motion_status"))
        if presence <= 0:
            return "no_presence"
        if motion_status == 2:
            return "active"
        if motion_status == 1:
            return "stationary"
        return "presence"

    @classmethod
    def _format_collected_at(cls, value: Any) -> str:
        if isinstance(value, (int, float)) and value > 0:
            return cls._to_utc_iso(dt.datetime.fromtimestamp(float(value), tz=dt.timezone.utc))
        if isinstance(value, str) and value.strip():
            text = value.strip()
            try:
                parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                parsed = None
            if parsed is not None:
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=dt.timezone.utc)
                return cls._to_utc_iso(parsed.astimezone(dt.timezone.utc))
        return cls._to_utc_iso(dt.datetime.now(dt.timezone.utc))

    @staticmethod
    def _to_utc_iso(value: dt.datetime) -> str:
        return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class RadarSensorUploadWorker:
    """Non-blocking uploader for radar snapshots.

    Serial callbacks only submit the newest snapshot. The worker owns HTTP
    timing, retries-by-next-tick, and duplicate suppression.
    """

    def __init__(
        self,
        *,
        endpoint: JsonEndpoint,
        mapper: RadarSensorPayloadMapper,
        interval_sec: float = 5.0,
        error_log_interval_sec: float = 30.0,
        stop_join_timeout_sec: float = 2.0,
        log_callback: LogCallback | None = None,
    ):
        self.endpoint = endpoint
        self.mapper = mapper
        self.interval_sec = max(0.5, float(interval_sec))
        self.error_log_interval_sec = max(0.0, float(error_log_interval_sec))
        self.stop_join_timeout_sec = max(0.1, float(stop_join_timeout_sec))
        self.log_callback = log_callback

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False
        self._latest_data: dict[str, Any] | None = None
        self._last_uploaded_signature = ""
        self._last_error_log_time = 0.0
        self._last_success_log_time = 0.0

    def start(self) -> bool:
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                daemon=True,
                name="RadarSensorUploadThread",
            )
            self._thread.start()
        self.log(f"毫米波雷达上传已启用: {self.endpoint.config.url}")
        return True

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_event.set()
            thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=self.stop_join_timeout_sec)
        self.log("毫米波雷达上传已停止")

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def submit(self, data: Mapping[str, Any] | Any) -> None:
        if hasattr(data, "to_dict"):
            data = data.to_dict()
        if not isinstance(data, Mapping):
            return
        with self._lock:
            self._latest_data = dict(data)

    def _run(self) -> None:
        while not self._stop_event.wait(self.interval_sec):
            self._upload_latest()
        with self._lock:
            self._running = False

    def _upload_latest(self) -> bool:
        with self._lock:
            data = dict(self._latest_data) if self._latest_data else None
        if not data:
            return False

        payload = self.mapper.to_payload(data)
        signature = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        if signature == self._last_uploaded_signature:
            return False

        result = self.endpoint.request(payload)
        if result.ok:
            self._last_uploaded_signature = signature
            self._log_success_throttled(payload, result.elapsed_ms)
            return True

        message = result.error or result.text or str(result.payload)
        self._log_error_throttled(
            f"毫米波雷达上传失败: status={result.status_code} error={message}"
        )
        return False

    def _log_success_throttled(self, payload: Mapping[str, Any], elapsed_ms: int) -> None:
        now = time.time()
        if now - self._last_success_log_time < 30.0:
            return
        self._last_success_log_time = now
        self.log(
            "毫米波雷达数据已上传: "
            f"device_id={payload.get('device_id')} "
            f"baby_id={payload.get('baby_id')} "
            f"heart_rate={payload.get('heart_rate')} "
            f"breath_rate={payload.get('breath_rate')} "
            f"elapsed={elapsed_ms}ms"
        )

    def _log_error_throttled(self, message: str) -> None:
        now = time.time()
        if now - self._last_error_log_time < self.error_log_interval_sec:
            return
        self._last_error_log_time = now
        self.log(message)

    def log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(f"[RadarUpload] {message}")
        else:
            print(f"[RadarUpload] {message}")


def _to_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default
