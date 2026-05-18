# -*- coding: utf-8 -*-
"""External API service wiring for the baby agent runtime."""

import os
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

import requests

from adapters.radar_api import DEFAULT_RADAR_API_URL, RadarDataClient
from core.vision_api_client import VisionAPIClient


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
    ):
        self.config = config or {}
        self.log_callback = log_callback

        vision_cfg = self.config.get("vision_api", {}) or {}
        radar_cfg = self.config.get("radar", {}) or {}

        self.vision_api_client = VisionAPIClient(
            api_url=self._env_or_config("BABY_VISION_LIST_URL", vision_cfg.get("list_url"), DEFAULT_VISION_LIST_URL),
            log_callback=log_callback,
            ui_update_callback=vision_update_callback,
        )
        self.vision_api_client.set_danger_callback(danger_callback)
        self.vision_api_client.set_check_interval(float(vision_cfg.get("check_interval_sec", 0.5)))

        self.radar_data_client = RadarDataClient(
            api_url=self._env_or_config("BABY_RADAR_API_URL", radar_cfg.get("api_url"), DEFAULT_RADAR_API_URL),
            log_callback=log_callback,
            data_callback=None,
            update_interval_sec=float(radar_cfg.get("update_interval_sec", 5.0)),
            request_timeout_sec=float(radar_cfg.get("request_timeout_sec", 10.0)),
            max_update_interval_sec=float(radar_cfg.get("max_update_interval_sec", 60.0)),
            historical_after_sec=float(radar_cfg.get("historical_after_sec", 3600.0)),
            error_log_interval_sec=float(radar_cfg.get("error_log_interval_sec", 30.0)),
            stop_join_timeout_sec=float(radar_cfg.get("stop_join_timeout_sec", 2.0)),
        )
        self.radar_enabled = bool(radar_cfg.get("enabled", True))

    @staticmethod
    def _env_or_config(env_name: str, configured_value: Any, default_value: str) -> str:
        env_value = os.getenv(env_name, "").strip()
        if env_value:
            return env_value
        if configured_value:
            return str(configured_value)
        return default_value

    def start_monitors(self, announce: bool = False) -> None:
        if not self.vision_api_client.is_running():
            if announce:
                self.log_callback("启动视觉API监控...")
            self.vision_api_client.start()
            if announce:
                self.log_callback("✅ 视觉API监控已启动")

        if self.radar_enabled and not self.radar_data_client.is_running():
            if announce:
                self.log_callback("启动毫米波雷达数据获取...")
            self.radar_data_client.start()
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

    def diagnose_async(self) -> None:
        threading.Thread(
            target=self.diagnose,
            daemon=True,
            name="ServiceDiagnosticsThread",
        ).start()

    def diagnose(self) -> None:
        for check in self._build_health_checks():
            self._run_health_check(check)

    def _build_health_checks(self) -> List[ServiceHealthCheck]:
        tts_cfg = self.config.get("tts", {}) or {}
        llm_cfg = self.config.get("llm", {}) or {}

        return [
            ServiceHealthCheck("视觉列表", "GET", self.vision_api_client.api_url),
            ServiceHealthCheck("雷达数据", "GET", self.radar_data_client.api_url),
            ServiceHealthCheck(
                "TTS",
                "POST",
                self._env_or_config("BABY_TTS_API_URL", tts_cfg.get("api_url"), ""),
                {
                    "input": "服务测试",
                    "voice": "001",
                    "response_format": "wav",
                    "sample_rate": int(tts_cfg.get("sample_rate", 24000)),
                },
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
        ]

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
