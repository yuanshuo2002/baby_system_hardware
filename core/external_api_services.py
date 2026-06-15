# -*- coding: utf-8 -*-
"""External API service wiring for the baby agent runtime."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

import requests

from adapters.external_api import ExternalApiClientFactory
from adapters.radar_api import (
    DEFAULT_RADAR_API_URL,
    RadarDataClient,
    RadarSensorPayloadMapper,
    RadarSensorUploadConfig,
    RadarSensorUploadWorker,
)
from adapters.radar_serial import RadarSerialDataClient
from core.vision_api_client import VisionAPIClient
from services.radar import (
    MmWaveMemoryEventService,
    MmWaveStateService,
    MmWaveUploadPolicyService,
)


DEFAULT_VISION_LIST_URL = "http://223.247.96.246:30006/api/faceunderstand/list"


LogCallback = Callable[[str], None]


@dataclass(frozen=True)
class ServiceHealthCheck:
    name: str
    method: str
    url: str
    payload: Optional[Dict[str, Any]] = None


class ExternalApiServices:
    """Owns external API clients and lightweight health diagnostics."""

    def __init__(
        self,
        config: Dict[str, Any],
        log_callback: LogCallback,
        vision_update_callback: Callable[[List[Dict[str, Any]]], None],
        radar_update_callback: Callable[[Dict[str, Any]], None],
        danger_callback: Callable[[Dict[str, Any]], None],
        baby_id_provider: Callable[[], int | None] | None = None,
    ):
        self.config = config or {}
        self.log_callback = log_callback
        self._radar_update_callback = radar_update_callback
        self._baby_id_provider = baby_id_provider

        vision_cfg = self.config.get("vision_api", {}) or {}
        radar_cfg = self.config.get("radar", {}) or {}
        radar_upload_policy_cfg = radar_cfg.get("upload_policy", {}) or {}

        self.mmwave_state_service = MmWaveStateService.from_mapping(radar_upload_policy_cfg)
        self.mmwave_upload_policy = MmWaveUploadPolicyService.from_mapping(
            radar_upload_policy_cfg,
            log_callback=log_callback,
        )
        self.mmwave_memory_event_service = MmWaveMemoryEventService.from_mapping(
            radar_upload_policy_cfg,
            log_callback=log_callback,
        )

        self.api_client_factory = ExternalApiClientFactory(log_callback=log_callback)
        self.vision_api_client = VisionAPIClient(
            api_url=self._env_or_config("BABY_VISION_LIST_URL", vision_cfg.get("list_url"), DEFAULT_VISION_LIST_URL),
            log_callback=log_callback,
            ui_update_callback=vision_update_callback,
        )
        self.vision_api_client.set_danger_callback(danger_callback)
        self.vision_api_client.set_check_interval(float(vision_cfg.get("check_interval_sec", 0.5)))

        self.radar_source = self._radar_source(radar_cfg)
        self.radar_upload_worker = self._build_radar_upload_worker(radar_cfg)
        self.radar_data_client = self._build_radar_client(radar_cfg)
        self.radar_enabled = bool(radar_cfg.get("enabled", True))

    @staticmethod
    def _env_or_config(env_name: str, configured_value: Any, default_value: str) -> str:
        env_value = os.getenv(env_name, "").strip()
        if env_value:
            return env_value
        if configured_value:
            return str(configured_value)
        return default_value

    @staticmethod
    def _radar_source(radar_cfg: Dict[str, Any]) -> str:
        source = os.getenv("BABY_RADAR_SOURCE", "").strip() or str(radar_cfg.get("source", "http") or "http")
        source = source.lower().strip()
        return "serial" if source in {"serial", "uart", "local"} else "http"

    def _build_radar_upload_worker(self, radar_cfg: Dict[str, Any]) -> RadarSensorUploadWorker | None:
        upload_cfg = RadarSensorUploadConfig.from_mapping(radar_cfg)
        if not upload_cfg.enabled:
            return None

        endpoint = self.api_client_factory.json_endpoint(
            name="毫米波雷达数据上传",
            url=self._env_or_config("BABY_RADAR_UPLOAD_URL", upload_cfg.api_url, upload_cfg.api_url),
            method="POST",
            timeout_sec=upload_cfg.timeout_sec,
        )
        return RadarSensorUploadWorker(
            endpoint=endpoint,
            mapper=RadarSensorPayloadMapper(
                device_id=upload_cfg.device_id,
                baby_id=upload_cfg.baby_id,
                baby_id_provider=self._baby_id_provider,
            ),
            interval_sec=upload_cfg.interval_sec,
            error_log_interval_sec=upload_cfg.error_log_interval_sec,
            stop_join_timeout_sec=upload_cfg.stop_join_timeout_sec,
            log_callback=self.log_callback,
        )

    def _build_radar_client(self, radar_cfg: Dict[str, Any]):
        if self.radar_source == "serial":
            port = self._env_or_config("BABY_RADAR_SERIAL_PORT", radar_cfg.get("serial_port"), "/dev/ttyS8")
            baudrate = int(os.getenv("BABY_RADAR_BAUDRATE", "") or radar_cfg.get("baudrate", 115200) or 115200)
            return RadarSerialDataClient(
                port=port,
                baudrate=baudrate,
                log_callback=self.log_callback,
                data_callback=self._handle_radar_data,
            )

        return RadarDataClient(
            api_url=self._env_or_config("BABY_RADAR_API_URL", radar_cfg.get("api_url"), DEFAULT_RADAR_API_URL),
            log_callback=self.log_callback,
            data_callback=None,
            update_interval_sec=float(radar_cfg.get("update_interval_sec", 5.0)),
            request_timeout_sec=float(radar_cfg.get("request_timeout_sec", 10.0)),
            max_update_interval_sec=float(radar_cfg.get("max_update_interval_sec", 60.0)),
            historical_after_sec=float(radar_cfg.get("historical_after_sec", 3600.0)),
            error_log_interval_sec=float(radar_cfg.get("error_log_interval_sec", 30.0)),
            stop_join_timeout_sec=float(radar_cfg.get("stop_join_timeout_sec", 2.0)),
        )

    def _handle_radar_data(self, radar_data: Dict[str, Any]) -> None:
        radar_snapshot = dict(radar_data)
        state_result = None
        memory_event = None

        try:
            state_result = self.mmwave_state_service.update(radar_snapshot)
            memory_event = self.mmwave_memory_event_service.build_event(state_result)
            ui_snapshot = dict(radar_snapshot)
            ui_snapshot.update({
                "mmwave_state": state_result.confirmed_state_id,
                "mmwave_state_label": state_result.confirmed_state_label,
                "mmwave_state_confidence": round(float(state_result.confidence), 3),
                "mmwave_candidate_state": state_result.candidate.state_id,
            })
        except Exception as exc:
            self.log_callback(f"毫米波状态识别失败，回退原始雷达数据: {exc}")
            ui_snapshot = radar_snapshot

        try:
            self._radar_update_callback(ui_snapshot)
        except Exception as exc:
            self.log_callback(f"雷达界面数据回调失败: {exc}")

        if not self.radar_upload_worker:
            return

        if state_result is None:
            self.radar_upload_worker.submit(radar_snapshot)
            return

        try:
            decision = self.mmwave_upload_policy.decide(radar_snapshot, state_result, memory_event)
        except Exception as exc:
            self.log_callback(f"毫米波上传策略失败，回退原始上传: {exc}")
            self.radar_upload_worker.submit(radar_snapshot)
            return

        if decision.should_upload:
            self.radar_upload_worker.submit(decision.upload_data)

    def get_latest_radar_data(self) -> Dict[str, Any] | None:
        try:
            data = self.radar_data_client.get_last_data()
        except Exception as exc:
            self.log_callback(f"读取毫米波最新数据失败: {exc}")
            return None
        if isinstance(data, dict):
            return dict(data)
        return None

    def start_monitors(self, announce: bool = False) -> None:
        if not self.vision_api_client.is_running():
            if announce:
                self.log_callback("启动视觉API监控...")
            self.vision_api_client.start()
            if announce:
                self.log_callback("✅ 视觉API监控已启动")

        if self.radar_enabled and not self.radar_data_client.is_running():
            if announce:
                mode = "串口" if self.radar_source == "serial" else "HTTP"
                self.log_callback(f"启动毫米波雷达{mode}数据获取...")
            self.radar_data_client.start()
            if self.radar_upload_worker and not self.radar_upload_worker.is_running():
                self.radar_upload_worker.start()
            if announce:
                self.log_callback("✅ 毫米波雷达数据获取已启动")
        elif not self.radar_enabled:
            self.log_callback("毫米波雷达数据获取已在配置中关闭")

    def stop_monitors(self) -> None:
        if self.vision_api_client.is_running():
            self.vision_api_client.stop()
            self.log_callback("视觉API监控已停止")

        if self.radar_data_client.is_running():
            self.radar_data_client.stop()
            self.log_callback("毫米波雷达数据获取已停止")

        if self.radar_upload_worker and self.radar_upload_worker.is_running():
            self.radar_upload_worker.stop()

    def diagnose_async(self) -> None:
        threading.Thread(
            target=self.diagnose,
            daemon=True,
            name="ServiceDiagnosticsThread",
        ).start()

    def diagnose(self) -> None:
        if self.radar_source == "serial" and self.radar_enabled:
            port = getattr(self.radar_data_client, "port", "")
            self.log_callback(f"[服务诊断] 雷达数据: 串口模式 {port}")
            if self.radar_upload_worker:
                url = self.radar_upload_worker.endpoint.config.url
                self.log_callback(f"[服务诊断] 雷达上传: 已配置 POST {url}")
            else:
                self.log_callback("[服务诊断] 雷达上传: 未启用")
        for check in self._build_health_checks():
            self._run_health_check(check)

    def _build_health_checks(self) -> List[ServiceHealthCheck]:
        voice_mapping_cfg = self.config.get("identity_voice_mapping", {}) or {}
        llm_cfg = self.config.get("llm", {}) or {}

        checks = [ServiceHealthCheck("视觉列表", "GET", self.vision_api_client.api_url)]
        if self.radar_source == "http":
            checks.append(ServiceHealthCheck("雷达数据", "GET", self.radar_data_client.api_url))

        checks.extend([
            ServiceHealthCheck(
                "TTS 音色目录",
                "GET",
                str(voice_mapping_cfg.get("catalog_api_url", "") or ""),
            ),
            ServiceHealthCheck(
                "LLM",
                "POST",
                str(llm_cfg.get("api_url", "") or ""),
                {
                    "model": llm_cfg.get("model", "qwen2.5-instruct"),
                    "messages": [{"role": "user", "content": "你好"}],
                    "stream": False,
                },
            ),
        ])
        return checks

    def _run_health_check(self, check: ServiceHealthCheck) -> None:
        if not check.url:
            self.log_callback(f"[服务诊断] {check.name}: 未配置URL")
            return

        try:
            if check.method.upper() == "POST":
                resp = requests.post(check.url, json=check.payload, timeout=5)
            else:
                resp = requests.get(check.url, timeout=5)

            if resp.status_code == 200:
                self.log_callback(f"[服务诊断] {check.name}: ✅ HTTP 200")
            else:
                self.log_callback(f"[服务诊断] {check.name}: ❌ HTTP {resp.status_code}")
        except requests.RequestException as e:
            self.log_callback(f"[服务诊断] {check.name}: ❌ 请求失败 {e}")
