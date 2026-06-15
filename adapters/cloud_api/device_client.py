from __future__ import annotations

from typing import Any

from adapters.external_api import ApiCallResult, ExternalApiClientFactory


class HardwareApiClient:
    """Adapter for device registration and hardware heartbeat endpoints."""

    def __init__(
        self,
        *,
        factory: ExternalApiClientFactory,
        register_url: str,
        heartbeat_url: str,
        timeout_sec: float = 5.0,
    ) -> None:
        self._register_endpoint = factory.json_endpoint(
            name="硬件设备注册",
            url=register_url,
            method="POST",
            timeout_sec=timeout_sec,
        )
        self._heartbeat_endpoint = factory.query_endpoint(
            name="硬件设备心跳",
            url=heartbeat_url,
            method="POST",
            timeout_sec=timeout_sec,
        )

    def register_device(
        self,
        *,
        device_sn: str,
        device_name: str,
        device_model: str = "",
    ) -> ApiCallResult:
        payload: dict[str, Any] = {
            "device_sn": device_sn,
            "device_name": device_name,
        }
        if device_model:
            payload["device_model"] = device_model
        return self._register_endpoint.request(payload)

    def heartbeat(
        self,
        *,
        device_sn: str,
        online_status: int = 1,
        work_mode: str | None = None,
        cpu_percent: float | None = None,
        memory_percent: float | None = None,
    ) -> ApiCallResult:
        return self._heartbeat_endpoint.request(
            {
                "device_sn": device_sn,
                "online_status": int(online_status),
                "work_mode": work_mode,
                "cpu_percent": cpu_percent,
                "memory_percent": memory_percent,
            }
        )
