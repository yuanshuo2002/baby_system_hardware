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
DEFAULT_VIDEO_CONTENT_TEXT_MAX_LENGTH = 500
LogCallback = Callable[[str], None]


def _normalize_video_content_text(value: Any) -> str:
    if value is None:
        return ""
    text = " ".join(str(value).split())
    if len(text) > DEFAULT_VIDEO_CONTENT_TEXT_MAX_LENGTH:
        return text[:DEFAULT_VIDEO_CONTENT_TEXT_MAX_LENGTH].rstrip()
    return text


class RemoteVideoUploadRequest(BaseModel):
    """Local request DTO for uploading one video file."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid", str_strip_whitespace=True)

    device_sn: str = Field(..., min_length=1)
    file_path: Path
    video_content_text: str = ""

    @field_validator("file_path")
    @classmethod
    def validate_file_path(cls, value: Path) -> Path:
        path = Path(value)
        if not path.exists():
            raise ValueError(f"video file does not exist: {path}")
        if not path.is_file():
            raise ValueError(f"video path is not a file: {path}")
        return path

    @field_validator("video_content_text", mode="before")
    @classmethod
    def normalize_video_content_text(cls, value: Any) -> str:
        return _normalize_video_content_text(value)


class RemoteVideoUpdateRequest(BaseModel):
    """Local request DTO for updating backend video metadata."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    video_id: int = Field(..., ge=1)
    video_url: str = ""
    video_content_text: str = ""

    @field_validator("video_content_text", mode="before")
    @classmethod
    def normalize_video_content_text(cls, value: Any) -> str:
        return _normalize_video_content_text(value)


@dataclass(frozen=True)
class RemoteVideoUploadResult:
    ok: bool
    status_code: int | None
    payload: dict[str, Any] | list[Any] | None = None
    text: str = ""
    video_url: str = ""
    video_id: int | None = None
    content_text_updated: bool = False
    content_text_update_status: int | None = None
    content_text_update_error: str = ""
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
                        video_id = self._extract_video_id(payload)
                        update_status = None
                        update_error = ""
                        content_text_updated = False
                        if self._is_success(response.status, payload) and request_body.video_content_text:
                            if video_id is None and video_url:
                                video_id = await self._lookup_video_id(
                                    session,
                                    request_body.device_sn,
                                    video_url,
                                )
                            if video_id is not None:
                                update_request = RemoteVideoUpdateRequest(
                                    video_id=video_id,
                                    video_url=video_url,
                                    video_content_text=request_body.video_content_text,
                                )
                                update_status, content_text_updated, update_error = await self._update_video_text(
                                    session,
                                    update_request,
                                )
                            else:
                                update_error = "video_id not found after upload"
                        result = RemoteVideoUploadResult(
                            ok=self._is_success(response.status, payload),
                            status_code=response.status,
                            payload=payload,
                            text=text,
                            video_url=video_url,
                            video_id=video_id,
                            content_text_updated=content_text_updated,
                            content_text_update_status=update_status,
                            content_text_update_error=update_error,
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

    async def upload_file_path(
        self,
        file_path: str | os.PathLike[str],
        *,
        video_content_text: str = "",
    ) -> RemoteVideoUploadResult:
        try:
            request_body = RemoteVideoUploadRequest(
                device_sn=self.config.device_sn,
                file_path=Path(file_path),
                video_content_text=video_content_text,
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

    def upload_file_path_sync(
        self,
        file_path: str | os.PathLike[str],
        *,
        video_content_text: str = "",
    ) -> RemoteVideoUploadResult:
        return asyncio.run(self.upload_file_path(file_path, video_content_text=video_content_text))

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

    @classmethod
    def _extract_video_id(cls, payload: dict[str, Any] | list[Any] | None) -> int | None:
        if isinstance(payload, list):
            for item in payload:
                video_id = cls._extract_video_id(item)
                if video_id is not None:
                    return video_id
            return None
        if not isinstance(payload, dict):
            return None
        for key in ("video_id", "id"):
            value = payload.get(key)
            if isinstance(value, int) and value > 0:
                return value
            if isinstance(value, str) and value.isdigit():
                return int(value)
        data = payload.get("data")
        if isinstance(data, (dict, list)):
            return cls._extract_video_id(data)
        return None

    async def _lookup_video_id(
        self,
        session: aiohttp.ClientSession,
        device_sn: str,
        video_url: str,
    ) -> int | None:
        try:
            async with session.get(
                self._video_list_url(),
                params={"device_sn": device_sn, "page_index": 1, "page_size": 10},
            ) as response:
                payload = self._parse_json(await response.text())
        except aiohttp.ClientError as exc:
            self.log(f"video/list lookup failed: {exc}")
            return None
        if not self._is_success(getattr(response, "status", 0), payload):
            return None
        if not isinstance(payload, dict):
            return None
        data = payload.get("data")
        items = data.get("list") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return None
        for item in items:
            if isinstance(item, dict) and item.get("video_url") == video_url:
                return self._extract_video_id(item)
        return None

    async def _update_video_text(
        self,
        session: aiohttp.ClientSession,
        request_body: RemoteVideoUpdateRequest,
    ) -> tuple[int | None, bool, str]:
        payload = {"video_content_text": request_body.video_content_text}
        if request_body.video_url:
            payload["video_url"] = request_body.video_url
        try:
            async with session.put(
                self._video_update_url(request_body.video_id),
                json=payload,
            ) as response:
                text = await response.text()
                response_payload = self._parse_json(text)
                ok = self._is_success(response.status, response_payload)
                if ok:
                    self.log(f"video/update saved: video_id={request_body.video_id} status={response.status}")
                    return response.status, True, ""
                return response.status, False, text
        except aiohttp.ClientError as exc:
            return None, False, str(exc)

    def _video_update_url(self, video_id: int) -> str:
        return f"{self._video_base_url()}/update/{video_id}"

    def _video_list_url(self) -> str:
        return f"{self._video_base_url()}/list"

    def _video_base_url(self) -> str:
        upload_url = self.config.upload_url.rstrip("/")
        if upload_url.endswith("/upload"):
            return upload_url[: -len("/upload")]
        return upload_url.rsplit("/", 1)[0]

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        return int((time.monotonic() - started) * 1000)

    def _log_result(self, result: RemoteVideoUploadResult, file_path: str) -> None:
        if result.ok:
            update_note = ""
            if result.video_id is not None:
                update_note += f" video_id={result.video_id}"
            if result.content_text_updated:
                update_note += " content_text=updated"
            elif result.content_text_update_error:
                update_note += f" content_text_update_error={result.content_text_update_error}"
            self.log(
                "video/upload saved: "
                f"status={result.status_code} elapsed={result.elapsed_ms}ms "
                f"video_url={result.video_url or '-'}"
                f"{update_note}"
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
