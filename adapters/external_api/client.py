# -*- coding: utf-8 -*-
"""Reusable HTTP endpoint helpers for external backend APIs."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

import requests


LogCallback = Callable[[str], None]


@dataclass(frozen=True)
class JsonEndpointConfig:
    """Configuration for one JSON HTTP endpoint."""

    name: str
    url: str
    method: str = "POST"
    headers: Mapping[str, str] | None = None
    timeout_sec: float = 5.0


@dataclass(frozen=True)
class ApiCallResult:
    """Structured result returned by external API calls."""

    ok: bool
    status_code: int | None
    payload: dict[str, Any] | list[Any] | None = None
    text: str = ""
    error: str = ""
    elapsed_ms: int = 0


class JsonEndpoint:
    """A small wrapper around one JSON HTTP endpoint."""

    def __init__(
        self,
        config: JsonEndpointConfig,
        *,
        session: requests.Session | None = None,
        log_callback: LogCallback | None = None,
    ):
        self.config = config
        self._session = session or requests.Session()
        self._log_callback = log_callback

    def request(self, payload: Mapping[str, Any]) -> ApiCallResult:
        start = time.monotonic()
        method = self.config.method.upper()
        headers = {"Content-Type": "application/json"}
        if self.config.headers:
            headers.update(dict(self.config.headers))

        try:
            if method == "POST":
                response = self._session.post(
                    self.config.url,
                    headers=headers,
                    json=dict(payload),
                    timeout=max(0.1, float(self.config.timeout_sec)),
                )
            elif method == "PUT":
                response = self._session.put(
                    self.config.url,
                    headers=headers,
                    json=dict(payload),
                    timeout=max(0.1, float(self.config.timeout_sec)),
                )
            else:
                response = self._session.request(
                    method,
                    self.config.url,
                    headers=headers,
                    json=dict(payload),
                    timeout=max(0.1, float(self.config.timeout_sec)),
                )
        except requests.RequestException as exc:
            return ApiCallResult(
                ok=False,
                status_code=None,
                error=str(exc),
                elapsed_ms=self._elapsed_ms(start),
            )

        text = response.text or ""
        parsed: dict[str, Any] | list[Any] | None
        try:
            parsed = response.json()
        except ValueError:
            parsed = None

        ok = 200 <= response.status_code < 300
        if isinstance(parsed, dict) and parsed.get("success") is False:
            ok = False
        if isinstance(parsed, dict) and "code" in parsed and parsed.get("code") != 0:
            ok = False

        return ApiCallResult(
            ok=ok,
            status_code=response.status_code,
            payload=parsed,
            text=text,
            elapsed_ms=self._elapsed_ms(start),
        )

    @staticmethod
    def _elapsed_ms(start: float) -> int:
        return int((time.monotonic() - start) * 1000)


class QueryEndpoint(JsonEndpoint):
    """A small wrapper for APIs that receive values through query params."""

    def request(self, payload: Mapping[str, Any]) -> ApiCallResult:
        start = time.monotonic()
        method = self.config.method.upper()
        params = {
            key: value
            for key, value in dict(payload).items()
            if value is not None
        }

        try:
            response = self._session.request(
                method,
                self.config.url,
                headers=dict(self.config.headers or {}),
                params=params,
                timeout=max(0.1, float(self.config.timeout_sec)),
            )
        except requests.RequestException as exc:
            return ApiCallResult(
                ok=False,
                status_code=None,
                error=str(exc),
                elapsed_ms=self._elapsed_ms(start),
            )

        text = response.text or ""
        try:
            parsed = response.json()
        except ValueError:
            parsed = None

        ok = 200 <= response.status_code < 300
        if isinstance(parsed, dict) and parsed.get("success") is False:
            ok = False
        if isinstance(parsed, dict) and "code" in parsed and parsed.get("code") != 0:
            ok = False

        return ApiCallResult(
            ok=ok,
            status_code=response.status_code,
            payload=parsed,
            text=text,
            elapsed_ms=self._elapsed_ms(start),
        )


class ExternalApiClientFactory:
    """Factory for backend API endpoints.

    The factory keeps HTTP details in adapters/services instead of scattering
    requests calls across agents, UI, or LangGraph nodes.
    """

    def __init__(
        self,
        *,
        session: requests.Session | None = None,
        log_callback: LogCallback | None = None,
    ):
        self._session = session or requests.Session()
        self._log_callback = log_callback

    def json_endpoint(
        self,
        *,
        name: str,
        url: str,
        method: str = "POST",
        headers: Mapping[str, str] | None = None,
        timeout_sec: float = 5.0,
    ) -> JsonEndpoint:
        return JsonEndpoint(
            JsonEndpointConfig(
                name=name,
                url=url,
                method=method,
                headers=headers,
                timeout_sec=timeout_sec,
            ),
            session=self._session,
            log_callback=self._log_callback,
        )

    def query_endpoint(
        self,
        *,
        name: str,
        url: str,
        method: str = "POST",
        headers: Mapping[str, str] | None = None,
        timeout_sec: float = 5.0,
    ) -> QueryEndpoint:
        return QueryEndpoint(
            JsonEndpointConfig(
                name=name,
                url=url,
                method=method,
                headers=headers,
                timeout_sec=timeout_sec,
            ),
            session=self._session,
            log_callback=self._log_callback,
        )
