# -*- coding: utf-8 -*-
"""Remote video upload API client.

This adapter owns the contract for POST /api/v1/video/upload:
query validation, multipart body construction, async HTTP transport,
timeout handling, response parsing, and error logging.
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

import aiohttp
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from config.device_identity import get_device_sn


DEFAULT_REMOTE_VIDEO_UPLOAD_URL = "http://223.247.96.246:8123/api/v1/video/upload"
DEFAULT_REMOTE_VIDEO_DEVICE_SN = "BB20240003"
LogCallback = Callable[[str], None]


class RemoteVideoUploadRequest(BaseModel):
    """Local request DTO for uploading one video file."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid", str_strip_whitespace=True)

    device_sn: str = Field(..., min_length=1)
    file_path: Path

    @field_validator("file_path")
    @classmethod
    def validate_file_path(cls, value: Path) -> Path:
        path = Path(value)
        if not path.exists():
            raise ValueError(f"video file does not exist: {path}")
        if not path.is_file():
            raise ValueError(f"video path is not a file: {path}")
        return path


@dataclass(frozen=True)
class RemoteVideoUploadResult:
    ok: bool
    status_code: int | None
    payload: dict[str, Any] | list[Any] | None = None
    text: str = ""
    video_url: str = ""
    error: str = ""
    elapsed_ms: int = 0


@dataclass(frozen=True)
class RemoteVideoClientConfig:
    enabled: bool = False
    upload_url: str = DEFAULT_REMOTE_VIDEO_UPLOAD_URL
    device_sn: str = DEFAULT_REMOTE_VIDEO_DEVICE_SN
    timeout_sec: float = 30.0

    @classmethod
    def from_mapping(cls, vision_cfg: Mapping[str, Any]) -> "RemoteVideoClientConfig":
        return cls(
            enabled=_env_bool("BABY_VIDEO_UPLOAD_ENABLED", vision_cfg.get("video_upload_enabled", False)),
            upload_url=_env_or_value(
                "BABY_VIDEO_UPLOAD_API_URL",
                vision_cfg.get("video_upload_url"),
                DEFAULT_REMOTE_VIDEO_UPLOAD_URL,
            ),
            device_sn=_env_or_value(
                "BABY_VIDEO_DEVICE_SN",
                vision_cfg.get("video_upload_device_sn") or get_device_sn(),
                DEFAULT_REMOTE_VIDEO_DEVICE_SN,
            ),
            timeout_sec=max(
                1.0,
                float(os.getenv("BABY_VIDEO_UPLOAD_TIMEOUT_SEC", "") or vision_cfg.get("video_upload_timeout_sec", 30.0)),
            ),
        )


class RemoteVideoApiClient:
    """Async multipart client for the backend video/upload API."""

    def __init__(
        self,
        config: RemoteVideoClientConfig,
        *,
        log_callback: LogCallback | None = None,
    ):
        self.config = config
        self.log_callback = log_callback

    async def upload_video(self, request_body: RemoteVideoUploadRequest) -> RemoteVideoUploadResult:
        started = time.monotonic()
        timeout = aiohttp.ClientTimeout(total=self.config.timeout_sec)
        file_path = request_body.file_path
        form = aiohttp.FormData()
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"

        try:
            with file_path.open("rb") as file_obj:
                form.add_field(
                    "file",
                    file_obj,
                    filename=file_path.name,
                    content_type=content_type,
                )
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    async with session.post(
                        self.config.upload_url,
                        params={"device_sn": request_body.device_sn},
                        data=form,
                    ) as response:
                        text = await response.text()
                        payload = self._parse_json(text)
                        video_url = self._extract_video_url(payload)
                        result = RemoteVideoUploadResult(
                            ok=self._is_success(response.status, payload),
                            status_code=response.status,
                            payload=payload,
                            text=text,
                            video_url=video_url,
                            elapsed_ms=self._elapsed_ms(started),
                        )
                        self._log_result(result, str(file_path))
                        return result
        except asyncio.TimeoutError:
            result = RemoteVideoUploadResult(
                ok=False,
                status_code=None,
                error=f"timeout after {self.config.timeout_sec:.1f}s",
                elapsed_ms=self._elapsed_ms(started),
            )
            self._log_result(result, str(file_path))
            return result
        except aiohttp.ClientError as exc:
            result = RemoteVideoUploadResult(
                ok=False,
                status_code=None,
                error=str(exc),
                elapsed_ms=self._elapsed_ms(started),
            )
            self._log_result(result, str(file_path))
            return result
        except OSError as exc:
            result = RemoteVideoUploadResult(
                ok=False,
                status_code=None,
                error=str(exc),
                elapsed_ms=self._elapsed_ms(started),
            )
            self._log_result(result, str(file_path))
            return result

    async def upload_file_path(self, file_path: str | os.PathLike[str]) -> RemoteVideoUploadResult:
        try:
            request_body = RemoteVideoUploadRequest(
                device_sn=self.config.device_sn,
                file_path=Path(file_path),
            )
        except ValidationError as exc:
            result = RemoteVideoUploadResult(
                ok=False,
                status_code=None,
                error=f"invalid video/upload request: {exc}",
            )
            self._log_result(result, str(file_path))
            return result
        return await self.upload_video(request_body)

    def upload_file_path_sync(self, file_path: str | os.PathLike[str]) -> RemoteVideoUploadResult:
        return asyncio.run(self.upload_file_path(file_path))

    @staticmethod
    def _parse_json(text: str) -> dict[str, Any] | list[Any] | None:
        if not text:
            return None
        try:
            parsed = json.loads(text)
        except ValueError:
            return None
        return parsed if isinstance(parsed, (dict, list)) else None

    @staticmethod
    def _is_success(status_code: int, payload: dict[str, Any] | list[Any] | None) -> bool:
        ok = 200 <= status_code < 300
        if isinstance(payload, dict):
            if payload.get("success") is False:
                ok = False
            if payload.get("code") not in (None, 0):
                ok = False
        return ok

    @classmethod
    def _extract_video_url(cls, payload: dict[str, Any] | list[Any] | None) -> str:
        if not isinstance(payload, dict):
            return ""
        for key in ("video_url", "url", "file_url", "video_path", "path"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
        data = payload.get("data")
        if isinstance(data, dict):
            nested = cls._extract_video_url(data)
            if nested:
                return nested
        message = payload.get("message")
        if isinstance(message, str) and (message.startswith("http") or "/" in message):
            return message
        return ""

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return int((time.monotonic() - started) * 1000)

    def _log_result(self, result: RemoteVideoUploadResult, file_path: str) -> None:
        if result.ok:
            self.log(
                "video/upload saved: "
                f"status={result.status_code} elapsed={result.elapsed_ms}ms "
                f"video_url={result.video_url or '-'}"
            )
            return
        error = result.error or result.text or str(result.payload)
        self.log(
            "video/upload failed: "
            f"status={result.status_code} elapsed={result.elapsed_ms}ms "
            f"file={file_path} error={error}"
        )

    def log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(f"[RemoteVideoClient] {message}")
        else:
            print(f"[RemoteVideoClient] {message}")


def _env_or_value(env_name: str, configured_value: Any, default_value: str) -> str:
    env_value = os.getenv(env_name, "").strip()
    if env_value:
        return env_value
    if configured_value not in (None, ""):
        return str(configured_value)
    return default_value


def _env_bool(env_name: str, configured_value: Any) -> bool:
    env_value = os.getenv(env_name, "").strip().lower()
    if env_value:
        return env_value in {"1", "true", "yes", "on"}
    return bool(configured_value)
