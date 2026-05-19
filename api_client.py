from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import requests


@dataclass(frozen=True)
class ApiClientConfig:
    base_url: str = ""
    token: str = ""
    timeout_sec: float = 5.0
    max_retries: int = 2
    retry_sleep_sec: float = 0.3

    @classmethod
    def from_project_config(cls, config: dict[str, Any] | None) -> "ApiClientConfig":
        cfg = (config or {}).get("backend_api", {}) or {}
        return cls(
            base_url=os.getenv("BABY_BACKEND_API_BASE_URL", str(cfg.get("base_url", "") or "")).strip(),
            token=os.getenv("BABY_BACKEND_API_TOKEN", str(cfg.get("token", "") or "")).strip(),
            timeout_sec=max(0.5, float(os.getenv("BABY_BACKEND_API_TIMEOUT", cfg.get("timeout_sec", 5.0)))),
            max_retries=max(0, int(os.getenv("BABY_BACKEND_API_RETRIES", cfg.get("max_retries", 2)))),
            retry_sleep_sec=max(0.0, float(cfg.get("retry_sleep_sec", 0.3))),
        )


@dataclass(frozen=True)
class ApiClientResponse:
    ok: bool
    status_code: int
    data: dict[str, Any]
    text: str = ""
    error: str = ""


class BabyBackendApiClient:
    """Network-only client for the backend API.

    This layer only knows HTTP, token headers, timeouts, retries and JSON.
    It does not know where images, AI results or database rows come from.
    """

    def __init__(self, config: ApiClientConfig, session: requests.Session | None = None) -> None:
        self.config = config
        self.session = session or requests.Session()

    @property
    def enabled(self) -> bool:
        return bool(self.config.base_url)

    def post_json(self, path: str, payload: dict[str, Any]) -> ApiClientResponse:
        return self.request_json("POST", path, json_payload=payload)

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> ApiClientResponse:
        return self.request_json("GET", path, params=params or {})

    def request_json(
        self,
        method: str,
        path: str,
        *,
        json_payload: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> ApiClientResponse:
        if not self.enabled:
            return ApiClientResponse(False, 0, {}, error="backend_api_base_url_not_configured")

        url = self._url(path)
        headers = {"Accept": "application/json"}
        if self.config.token:
            headers["Authorization"] = f"Bearer {self.config.token}"

        last_error = ""
        attempts = self.config.max_retries + 1
        for attempt in range(attempts):
            try:
                response = self.session.request(
                    method.upper(),
                    url,
                    json=json_payload,
                    params=params,
                    headers=headers,
                    timeout=self.config.timeout_sec,
                )
                if response.status_code >= 500 and attempt + 1 < attempts:
                    time.sleep(self.config.retry_sleep_sec)
                    continue
                return self._format_response(response)
            except requests.RequestException as exc:
                last_error = str(exc)
                if attempt + 1 < attempts:
                    time.sleep(self.config.retry_sleep_sec)
        return ApiClientResponse(False, 0, {}, error=last_error or "request_failed")

    def _url(self, path: str) -> str:
        base = self.config.base_url.rstrip("/") + "/"
        return urljoin(base, path.lstrip("/"))

    def _format_response(self, response: requests.Response) -> ApiClientResponse:
        text = response.text or ""
        try:
            data = response.json()
            if not isinstance(data, dict):
                data = {"value": data}
        except ValueError:
            data = {}
        return ApiClientResponse(
            ok=200 <= response.status_code < 300,
            status_code=response.status_code,
            data=data,
            text=text,
        )


def build_backend_api_client(config: dict[str, Any] | None = None) -> BabyBackendApiClient:
    return BabyBackendApiClient(ApiClientConfig.from_project_config(config))
