from __future__ import annotations

import datetime as dt
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

import dateutil.parser
import requests


DEFAULT_RADAR_API_URL = "http://223.247.96.246:30006/api/r60abd1/get_by_deviceid/R60ABD1"
LogCallback = Callable[[str], None]
DataCallback = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class RadarClientStatus:
    running: bool
    consecutive_failures: int
    current_interval_sec: float
    has_last_data: bool


class RadarDataClient:
    """Polls the mmWave radar HTTP API and owns the latest radar snapshot."""

    def __init__(
        self,
        api_url: str = DEFAULT_RADAR_API_URL,
        log_callback: LogCallback | None = None,
        data_callback: DataCallback | None = None,
        *,
        update_interval_sec: float = 5.0,
        request_timeout_sec: float = 10.0,
        max_update_interval_sec: float = 60.0,
        historical_after_sec: float = 3600.0,
        error_log_interval_sec: float = 30.0,
        stop_join_timeout_sec: float = 2.0,
        emit_callback_from_worker: bool = False,
        session: requests.Session | None = None,
    ):
        self.api_url = api_url
        self.log_callback = log_callback
        self.data_callback = data_callback
        self.update_interval_sec = max(0.1, float(update_interval_sec))
        self.request_timeout_sec = max(0.1, float(request_timeout_sec))
        self.max_update_interval_sec = max(self.update_interval_sec, float(max_update_interval_sec))
        self.historical_after_sec = max(0.0, float(historical_after_sec))
        self.error_log_interval_sec = max(0.0, float(error_log_interval_sec))
        self.stop_join_timeout_sec = max(0.1, float(stop_join_timeout_sec))
        self.emit_callback_from_worker = bool(emit_callback_from_worker)

        self._session = session or requests.Session()
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False
        self._last_data: dict[str, Any] | None = None
        self._current_interval_sec = self.update_interval_sec
        self._consecutive_failures = 0
        self._last_error_log_time = 0.0

    def log(self, message: str) -> None:
        try:
            if self.log_callback:
                self.log_callback(message)
            else:
                print(f"[RadarDataClient] {message}")
        except Exception as exc:
            print(f"[RadarDataClient] log failed: {exc}")

    def start(self) -> bool:
        with self._lock:
            if self._running:
                self.log("mmWave radar polling is already running")
                return False
            self._running = True
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._fetch_data_loop,
                daemon=True,
                name="RadarDataThread",
            )
            self._thread.start()

        self.log("mmWave radar polling started")
        self.log(f"Radar API: {self.api_url}")
        self.log(f"Radar interval: {self.update_interval_sec:.1f}s")
        return True

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_event.set()
            thread = self._thread

        if thread and thread.is_alive():
            thread.join(timeout=self.stop_join_timeout_sec)
        self.log("mmWave radar polling stopped")

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def worker_alive(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive())

    def status(self) -> RadarClientStatus:
        with self._lock:
            return RadarClientStatus(
                running=self._running,
                consecutive_failures=self._consecutive_failures,
                current_interval_sec=self._current_interval_sec,
                has_last_data=self._last_data is not None,
            )

    def get_last_data(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._last_data) if self._last_data is not None else None

    def fetch_once(self) -> dict[str, Any] | None:
        data = self._fetch_data()
        if data:
            self._set_last_data(data)
        return data

    def set_update_interval(self, interval: int | float) -> None:
        interval_sec = max(0.1, float(interval))
        with self._lock:
            self.update_interval_sec = interval_sec
            self._current_interval_sec = interval_sec
        self.log(f"Radar interval set to {interval_sec:.1f}s")

    def _fetch_data_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                data = self._fetch_data()
                if data:
                    self._set_last_data(data)
                    if self.emit_callback_from_worker and self.data_callback:
                        self.data_callback(dict(data))
            except Exception as exc:
                self.log(f"Radar polling failed: {exc}")

            with self._lock:
                wait_seconds = max(0.1, self._current_interval_sec)
            self._stop_event.wait(wait_seconds)

        with self._lock:
            self._running = False

    def _fetch_data(self) -> dict[str, Any] | None:
        try:
            response = self._session.get(self.api_url, timeout=self.request_timeout_sec)
            if response.status_code >= 500:
                self._record_failure(f"HTTP {response.status_code}: radar service unavailable")
                return None
            response.raise_for_status()
            payload = response.json()
        except requests.RequestException as exc:
            self._record_failure(f"radar request failed: {exc}")
            return None
        except ValueError as exc:
            self._record_failure(f"radar response is not JSON: {exc}")
            return None

        data = self._extract_latest_data(payload)
        if data is None:
            self._record_failure(f"radar API returned no usable data: {payload.get('message')}")
            return None

        self._record_success()
        self.log(
            "radar data received: "
            f"heart_rate={data.get('heart_rate')}, breath_rate={data.get('breath_rate')}"
        )
        return data

    def _extract_latest_data(self, payload: Mapping[str, Any]) -> dict[str, Any] | None:
        if not (payload.get("success") and payload.get("code") == 0):
            return None
        data_list = payload.get("data_list", [])
        if not isinstance(data_list, list) or not data_list:
            return None
        latest = data_list[-1]
        if not isinstance(latest, Mapping):
            return None
        data = dict(latest)
        data["is_historical"] = self._is_historical(data.get("timestamp"))
        return data

    def _is_historical(self, timestamp: Any) -> bool:
        if not timestamp:
            return True
        try:
            data_time = dateutil.parser.parse(str(timestamp))
            if data_time.tzinfo is None:
                data_time = data_time.replace(tzinfo=dt.timezone.utc)
            current_time = dt.datetime.now(dt.timezone.utc)
            return (current_time - data_time.astimezone(dt.timezone.utc)).total_seconds() > self.historical_after_sec
        except Exception as exc:
            self._log_error_throttled(f"radar timestamp parse failed: {exc}")
            return True

    def _set_last_data(self, data: Mapping[str, Any]) -> None:
        with self._lock:
            self._last_data = dict(data)

    def _record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0
            self._current_interval_sec = self.update_interval_sec

    def _record_failure(self, message: str) -> None:
        with self._lock:
            self._consecutive_failures += 1
            multiplier = min(2**self._consecutive_failures, 12)
            self._current_interval_sec = min(self.max_update_interval_sec, self.update_interval_sec * multiplier)
            retry_seconds = self._current_interval_sec
        self._log_error_throttled(f"{message}; retrying in {retry_seconds:.1f}s")

    def _log_error_throttled(self, message: str) -> None:
        now = time.time()
        if now - self._last_error_log_time >= self.error_log_interval_sec:
            self._last_error_log_time = now
            self.log(message)
