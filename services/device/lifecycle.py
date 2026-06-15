from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from adapters.cloud_api import HardwareApiClient
from services.device.binding_state import DeviceBindingState


LogCallback = Callable[[str], None]


@dataclass(frozen=True)
class DeviceLifecycleConfig:
    enabled: bool = True
    register_enabled: bool = True
    heartbeat_enabled: bool = True
    heartbeat_interval_sec: float = 60.0
    device_name: str = "宝宝婴儿床"
    device_model: str = "BB-Pro-V1"
    error_log_interval_sec: float = 30.0
    stop_join_timeout_sec: float = 2.0

    @classmethod
    def from_mapping(cls, config: Mapping[str, Any]) -> "DeviceLifecycleConfig":
        api_cfg = config.get("hardware_api", {}) or {}
        device_cfg = config.get("device", {}) or {}
        return cls(
            enabled=bool(api_cfg.get("enabled", True)),
            register_enabled=bool(api_cfg.get("register_enabled", True)),
            heartbeat_enabled=bool(api_cfg.get("heartbeat_enabled", True)),
            heartbeat_interval_sec=max(
                10.0,
                float(api_cfg.get("heartbeat_interval_sec", 60.0)),
            ),
            device_name=str(
                os.getenv("BABY_DEVICE_NAME", "").strip()
                or device_cfg.get("name")
                or "宝宝婴儿床"
            ),
            device_model=str(
                os.getenv("BABY_DEVICE_MODEL", "").strip()
                or device_cfg.get("model")
                or "BB-Pro-V1"
            ),
            error_log_interval_sec=max(
                0.0,
                float(api_cfg.get("error_log_interval_sec", 30.0)),
            ),
            stop_join_timeout_sec=max(
                0.1,
                float(api_cfg.get("stop_join_timeout_sec", 2.0)),
            ),
        )


class DeviceLifecycleService:
    """Owns registration and heartbeat without blocking business threads."""

    def __init__(
        self,
        *,
        client: HardwareApiClient,
        binding_state: DeviceBindingState,
        device_sn: str,
        config: DeviceLifecycleConfig,
        log_callback: LogCallback | None = None,
    ) -> None:
        self.client = client
        self.binding_state = binding_state
        self.device_sn = device_sn
        self.config = config
        self.log_callback = log_callback
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False
        self._last_error_log_time = 0.0

    def start(self) -> bool:
        if not self.config.enabled:
            return False
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run,
                daemon=True,
                name="DeviceLifecycleThread",
            )
            self._thread.start()
        self._log("设备注册与心跳服务已启动")
        return True

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_event.set()
            thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=self.config.stop_join_timeout_sec)
        self._log("设备注册与心跳服务已停止")

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def heartbeat_once(self) -> bool:
        if not self.config.heartbeat_enabled:
            return False
        result = self.client.heartbeat(device_sn=self.device_sn)
        if not result.ok:
            self._log_error(
                f"设备心跳失败: status={result.status_code} "
                f"error={result.error or result.text or result.payload}"
            )
            return False

        payload = result.payload if isinstance(result.payload, dict) else {}
        data = payload.get("data")
        if not isinstance(data, Mapping):
            self._log_error("设备心跳响应缺少 data 对象")
            return False

        snapshot, changed = self.binding_state.update_from_heartbeat(data)
        if changed:
            self._log(
                "设备绑定状态已更新: "
                f"device_sn={snapshot.device_sn} "
                f"is_bound={snapshot.is_bound} "
                f"baby_id={snapshot.baby_id} "
                f"family_id={snapshot.family_id} "
                f"work_mode={snapshot.work_mode or 'unknown'}"
            )
        return True

    def _run(self) -> None:
        if self.config.register_enabled:
            self._register_once()

        self.heartbeat_once()
        while not self._stop_event.wait(self.config.heartbeat_interval_sec):
            self.heartbeat_once()

        with self._lock:
            self._running = False

    def _register_once(self) -> bool:
        result = self.client.register_device(
            device_sn=self.device_sn,
            device_name=self.config.device_name,
            device_model=self.config.device_model,
        )
        if result.ok:
            self._log(f"设备注册请求完成: device_sn={self.device_sn}")
            return True

        if result.status_code == 409:
            self._log(f"设备已注册，继续心跳: device_sn={self.device_sn}")
            return True

        self._log_error(
            f"设备注册失败但不阻断运行: status={result.status_code} "
            f"error={result.error or result.text or result.payload}"
        )
        return False

    def _log_error(self, message: str) -> None:
        now = time.time()
        if now - self._last_error_log_time < self.config.error_log_interval_sec:
            return
        self._last_error_log_time = now
        self._log(message)

    def _log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(f"[DeviceLifecycle] {message}")
