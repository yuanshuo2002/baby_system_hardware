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
from config.device_identity import get_device_sn


DEFAULT_RADAR_UPLOAD_URL = "http://223.247.96.246:8123/api/v1/sensor/upload"
DEFAULT_SENSOR_DEVICE_ID = 22
LogCallback = Callable[[str], None]
BabyIdProvider = Callable[[], int | None]


@dataclass(frozen=True)
class RadarSensorUploadConfig:
    enabled: bool = False
    api_url: str = DEFAULT_RADAR_UPLOAD_URL
    device_id: int = DEFAULT_SENSOR_DEVICE_ID
    baby_id: int | None = None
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
                0,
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
        device_sn: str | None = None,
        *,
        deviceid: int | str | None = None,
        baby_id_provider: BabyIdProvider | None = None,
    ):
        self.baby_id = self._to_positive_int(baby_id)
        self.baby_id_provider = baby_id_provider
        self.device_sn = self._to_optional_str(device_sn) or get_device_sn()

    def to_payload(self, data: Mapping[str, Any]) -> dict[str, Any]:
        position = data.get("position")
        if not isinstance(position, Mapping):
            position = {}

        heart_rate = self._to_int(data.get("heart_rate"))
        heartbeat = self._to_optional_str(data.get("heartbeat"))
        movement = self._to_int(data.get("movement"))
        distance = self._to_int(data.get("distance"))
        payload = {
            "device_sn": self.device_sn,
            "collected_at": self._format_collected_at(data.get("timestamp")),
            "timestamp": self._format_timestamp(data.get("timestamp")),
            "presence": self._to_int(data.get("presence")),
            "movement": self._to_int(data.get("motion_status", movement)),
            "distance": distance,
            "motion_param": movement,
            "orientation_x": self._to_int(data.get("orientation_x", position.get("x"))),
            "orientation_y": self._to_int(data.get("orientation_y", position.get("y"))),
            "orientation_z": self._to_int(data.get("orientation_z", position.get("z"))),
            "breath_info": self._to_int(data.get("breath_status", data.get("breath_info"))),
            "breath_rate": self._to_int(data.get("breath_rate")),
            "heart_rate": heart_rate,
            "heartbeat": heartbeat or ("1" if heart_rate > 0 else "0"),
            "body_movement": movement,
            "distance_cm": distance,
        }
        baby_id = self.resolve_baby_id()
        if baby_id is not None:
            payload["baby_id"] = baby_id
        return payload

    def resolve_baby_id(self) -> int | None:
        if self.baby_id_provider is not None:
            try:
                return self._to_positive_int(self.baby_id_provider())
            except Exception:
                return None
        return self.baby_id

    @staticmethod
    def _to_int(value: Any, default: int = 0) -> int:
        try:
            if value is None or value == "":
                return default
            return int(value)
        except (TypeError, ValueError):
            return default

    @classmethod
    def _to_positive_int(cls, value: Any) -> int | None:
        parsed = cls._to_int(value, 0)
        return parsed if parsed > 0 else None

    @staticmethod
    def _to_optional_str(value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @staticmethod
    def _format_timestamp(value: Any) -> str:
        if isinstance(value, (int, float)) and value > 0:
            return str(int(value))
        if isinstance(value, str) and value.strip():
            text = value.strip()
            try:
                numeric_value = float(text)
            except (TypeError, ValueError):
                numeric_value = 0.0
            if numeric_value > 0:
                return str(int(numeric_value))
        return str(int(time.time()))

    @staticmethod
    def _format_collected_at(value: Any) -> str:
        timestamp = 0.0
        if isinstance(value, (int, float)):
            timestamp = float(value)
        elif isinstance(value, str) and value.strip():
            try:
                timestamp = float(value.strip())
            except ValueError:
                timestamp = 0.0

        if timestamp <= 0:
            timestamp = time.time()
        collected_at = dt.datetime.fromtimestamp(timestamp, tz=dt.timezone.utc)
        return collected_at.strftime("%Y-%m-%d %H:%M:%S")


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
            f"device_sn={payload.get('device_sn')} "
            f"baby_id={payload.get('baby_id')} "
            f"presence={payload.get('presence')} "
            f"movement={payload.get('movement')} "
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
