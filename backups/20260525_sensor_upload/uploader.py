# -*- coding: utf-8 -*-
"""Upload local mmWave radar snapshots to the backend add-data API."""

from __future__ import annotations

import datetime as dt
import json
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from adapters.external_api import JsonEndpoint


DEFAULT_RADAR_UPLOAD_URL = "http://223.247.96.246:30006/api/r60abd1/add"
LogCallback = Callable[[str], None]


@dataclass(frozen=True)
class RadarSensorUploadConfig:
    enabled: bool = False
    api_url: str = DEFAULT_RADAR_UPLOAD_URL
    deviceid: str = "R60ABD2"
    interval_sec: float = 5.0
    timeout_sec: float = 5.0
    error_log_interval_sec: float = 30.0
    stop_join_timeout_sec: float = 2.0

    @classmethod
    def from_mapping(cls, radar_cfg: Mapping[str, Any]) -> "RadarSensorUploadConfig":
        return cls(
            enabled=bool(radar_cfg.get("upload_enabled", False)),
            api_url=str(radar_cfg.get("upload_url") or DEFAULT_RADAR_UPLOAD_URL),
            deviceid=str(radar_cfg.get("upload_deviceid") or "R60ABD2"),
            interval_sec=max(0.5, float(radar_cfg.get("upload_interval_sec", 5.0))),
            timeout_sec=max(0.5, float(radar_cfg.get("upload_timeout_sec", 5.0))),
            error_log_interval_sec=max(0.0, float(radar_cfg.get("upload_error_log_interval_sec", 30.0))),
            stop_join_timeout_sec=max(0.1, float(radar_cfg.get("stop_join_timeout_sec", 2.0))),
        )


class RadarSensorPayloadMapper:
    """Maps internal radar snapshots to the backend r60abd1/add contract."""

    def __init__(self, deviceid: str):
        self.deviceid = deviceid

    def to_payload(self, data: Mapping[str, Any]) -> dict[str, Any]:
        position = data.get("position")
        if not isinstance(position, Mapping):
            position = {}

        heart_rate = self._to_int(data.get("heart_rate"))
        return {
            "timestamp": self._format_timestamp(data.get("timestamp")),
            "presence": self._to_int(data.get("presence")),
            "movement": self._to_int(data.get("motion_status", data.get("movement"))),
            "distance": self._to_int(data.get("distance")),
            "motion_param": self._to_int(data.get("movement")),
            "orientation_x": self._to_int(data.get("orientation_x", position.get("x"))),
            "orientation_y": self._to_int(data.get("orientation_y", position.get("y"))),
            "orientation_z": self._to_int(data.get("orientation_z", position.get("z"))),
            "breath_info": self._to_int(data.get("breath_status", data.get("breath_info"))),
            "breath_rate": self._to_int(data.get("breath_rate")),
            "heart_rate": heart_rate,
            "heartbeat": str(data.get("heartbeat", "1" if heart_rate > 0 else "0")),
            "deviceid": self.deviceid,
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
    def _format_timestamp(value: Any) -> str:
        if isinstance(value, (int, float)) and value > 0:
            return dt.datetime.fromtimestamp(float(value)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        if isinstance(value, str) and value.strip():
            return value.strip()
        return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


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
            f"deviceid={payload.get('deviceid')} "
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
