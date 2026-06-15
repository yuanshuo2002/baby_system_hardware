from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import threading
from typing import Any, Mapping
from urllib.parse import urlsplit, urlunsplit

import requests


IDENTITY_IDS = ("nanny", "mother", "father")


@dataclass(frozen=True, slots=True)
class VoiceCatalogOption:
    voice_id: str
    label: str

    def as_dict(self) -> dict[str, str]:
        return {"voice_id": self.voice_id, "label": self.label}


@dataclass(frozen=True, slots=True)
class VoiceProfileSnapshot:
    mappings: dict[str, str]
    options: tuple[VoiceCatalogOption, ...]
    missing_identity_ids: tuple[str, ...]
    fetched_at: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "mappings": dict(self.mappings),
            "options": [option.as_dict() for option in self.options],
            "missing_identity_ids": list(self.missing_identity_ids),
            "fetched_at": self.fetched_at,
        }


class VoiceProfileService:
    """Sync the remote TTS voice catalog with local role-to-voice mappings."""

    def __init__(
        self,
        *,
        catalog_api_url: str,
        mapping_path: str | Path,
        base_mappings: Mapping[str, str],
        request_timeout_sec: float = 5.0,
    ):
        self.catalog_api_url = str(catalog_api_url or "").strip()
        self.mapping_path = Path(mapping_path).expanduser().resolve()
        self.base_mappings = self._clean_mappings(base_mappings)
        self.request_timeout_sec = max(1.0, min(30.0, float(request_timeout_sec)))
        self._cached_voices: tuple[str, ...] = ()
        self._cached_at = ""
        self._lock = threading.RLock()

    @classmethod
    def from_app_config(
        cls,
        raw_config: Mapping[str, Any],
        *,
        project_root: str | Path,
    ) -> "VoiceProfileService":
        root = Path(project_root).resolve()
        settings = raw_config.get("identity_voice_mapping", {})
        if not isinstance(settings, Mapping):
            settings = {}
        tts = raw_config.get("tts", {})
        if not isinstance(tts, Mapping):
            tts = {}

        catalog_api_url = str(settings.get("catalog_api_url") or "").strip()
        if not catalog_api_url:
            catalog_api_url = cls.catalog_url_from_tts_url(str(tts.get("api_url") or ""))

        mapping_value = str(
            settings.get("mapping_file") or "config/voice_identity_mappings.json"
        ).strip()
        mapping_path = Path(mapping_value).expanduser()
        if not mapping_path.is_absolute():
            mapping_path = root / mapping_path
        mapping_path = mapping_path.resolve()
        try:
            mapping_path.relative_to(root)
        except ValueError as exc:
            raise ValueError("voice identity mapping file must stay inside project_root") from exc

        base_mappings: dict[str, str] = {}
        identities = raw_config.get("identities", {})
        if isinstance(identities, Mapping):
            for item in identities.get("list", ()) or ():
                if not isinstance(item, Mapping):
                    continue
                identity_id = str(item.get("id") or "").strip()
                voice_id = str(item.get("voice_id") or "").strip()
                if identity_id in IDENTITY_IDS and voice_id:
                    base_mappings[identity_id] = voice_id

        return cls(
            catalog_api_url=catalog_api_url,
            mapping_path=mapping_path,
            base_mappings=base_mappings,
            request_timeout_sec=float(settings.get("request_timeout_sec", 5.0)),
        )

    @staticmethod
    def catalog_url_from_tts_url(tts_api_url: str) -> str:
        parts = urlsplit(str(tts_api_url or "").strip())
        if not parts.scheme or not parts.netloc:
            return ""
        return urlunsplit((parts.scheme, parts.netloc, "/v1/audio/get_voices", "", ""))

    @staticmethod
    def voice_label(voice_id: str) -> str:
        value = str(voice_id or "").strip()
        parts = value.split(":")
        if len(parts) >= 4 and parts[0] == "speech":
            name = parts[1] or "自定义音色"
            return f"{name} | {value}"
        return f"系统音色 | {value}"

    def effective_mappings(self) -> dict[str, str]:
        with self._lock:
            result = dict(self.base_mappings)
            result.update(self._read_override_mappings())
            return result

    def fetch_remote_voices(self) -> tuple[str, ...]:
        if not self.catalog_api_url:
            raise RuntimeError("未配置远端音色目录接口")
        try:
            response = requests.get(
                self.catalog_api_url,
                timeout=self.request_timeout_sec,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise RuntimeError(f"获取远端音色列表失败: {exc}") from exc

        voices = payload.get("voices") if isinstance(payload, Mapping) else None
        if not isinstance(voices, list):
            raise RuntimeError("远端音色接口未返回 voices 列表")
        cleaned = tuple(
            dict.fromkeys(
                str(voice).strip()
                for voice in voices
                if str(voice or "").strip()
            )
        )
        if not cleaned:
            raise RuntimeError("远端音色列表为空")
        with self._lock:
            self._cached_voices = cleaned
            self._cached_at = datetime.now(timezone.utc).isoformat()
        return cleaned

    def snapshot(self, *, refresh: bool = True) -> VoiceProfileSnapshot:
        with self._lock:
            voices = self._cached_voices
            fetched_at = self._cached_at
        if refresh or not voices:
            voices = self.fetch_remote_voices()
            with self._lock:
                fetched_at = self._cached_at

        mappings = self.effective_mappings()
        voice_set = set(voices)
        missing = tuple(
            identity_id
            for identity_id in IDENTITY_IDS
            if mappings.get(identity_id) and mappings[identity_id] not in voice_set
        )
        options = tuple(
            VoiceCatalogOption(voice_id=voice_id, label=self.voice_label(voice_id))
            for voice_id in sorted(voices, key=lambda item: (self.voice_label(item), item))
        )
        return VoiceProfileSnapshot(
            mappings=mappings,
            options=options,
            missing_identity_ids=missing,
            fetched_at=fetched_at,
        )

    def save_mappings(self, updates: Mapping[str, str]) -> dict[str, str]:
        clean_updates = self._clean_mappings(updates)
        if not clean_updates:
            return self.effective_mappings()

        with self._lock:
            voices = self._cached_voices
        if not voices:
            voices = self.fetch_remote_voices()
        unavailable = {
            identity_id: voice_id
            for identity_id, voice_id in clean_updates.items()
            if voice_id not in set(voices)
        }
        if unavailable:
            details = ", ".join(f"{key}={value}" for key, value in unavailable.items())
            raise ValueError(f"所选音色已不在远端音色库: {details}")

        with self._lock:
            mappings = self.effective_mappings()
            mappings.update(clean_updates)
            payload = {
                "version": 1,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "mappings": mappings,
            }
            self._atomic_write_json(payload)
        return mappings

    def apply_to_config(self, raw_config: Mapping[str, Any]) -> dict[str, Any]:
        result = deepcopy(dict(raw_config))
        mappings = self.effective_mappings()
        identities = result.get("identities", {})
        if not isinstance(identities, dict):
            return result
        for item in identities.get("list", ()) or ():
            if not isinstance(item, dict):
                continue
            identity_id = str(item.get("id") or "").strip()
            if identity_id in mappings:
                item["voice_id"] = mappings[identity_id]
        return result

    def _read_override_mappings(self) -> dict[str, str]:
        if not self.mapping_path.is_file():
            return {}
        try:
            payload = json.loads(self.mapping_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        mappings = payload.get("mappings", {}) if isinstance(payload, Mapping) else {}
        return self._clean_mappings(mappings if isinstance(mappings, Mapping) else {})

    def _atomic_write_json(self, payload: Mapping[str, Any]) -> None:
        self.mapping_path.parent.mkdir(parents=True, exist_ok=True)
        temp_name = ""
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.mapping_path.parent,
                prefix=f".{self.mapping_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
                temp_name = handle.name
            os.replace(temp_name, self.mapping_path)
        finally:
            if temp_name and Path(temp_name).exists():
                Path(temp_name).unlink(missing_ok=True)

    @staticmethod
    def _clean_mappings(mappings: Mapping[str, str]) -> dict[str, str]:
        result: dict[str, str] = {}
        for identity_id, voice_id in mappings.items():
            key = str(identity_id or "").strip()
            value = str(voice_id or "").strip()
            if key in IDENTITY_IDS and value:
                result[key] = value
        return result
