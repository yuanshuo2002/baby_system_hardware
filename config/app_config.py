from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

try:
    from config.settings import REDIS_DB, REDIS_HOST, REDIS_PORT
except Exception:
    REDIS_HOST = "localhost"
    REDIS_PORT = 6379
    REDIS_DB = 0


def _load_env_file(env_path: Path) -> None:
    if not env_path.is_file():
        return
    text = env_path.read_text(encoding="utf-8")
    if text.startswith("\ufeff"):
        text = text[1:]
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    return data if isinstance(data, dict) else {}


def _section(raw: Mapping[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name, {})
    return dict(value) if isinstance(value, Mapping) else {}


def _resolve_path(project_root: Path, value: str | os.PathLike[str] | None, default: str) -> Path:
    raw = Path(value or default).expanduser()
    return raw if raw.is_absolute() else project_root / raw


@dataclass(frozen=True)
class RedisConfig:
    host: str = REDIS_HOST
    port: int = REDIS_PORT
    db: int = REDIS_DB

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None = None) -> "RedisConfig":
        data = dict(raw or {})
        return cls(
            host=str(data.get("host", REDIS_HOST)),
            port=int(data.get("port", REDIS_PORT)),
            db=int(data.get("db", REDIS_DB)),
        )


@dataclass(frozen=True)
class AudioConfig:
    input_device_index: int = -1
    frame_length: int = 512
    master_volume: float = 1.0
    volume_step: float = 0.12
    voice: dict[str, Any] = field(default_factory=dict)
    asr: dict[str, Any] = field(default_factory=dict)
    tts: dict[str, Any] = field(default_factory=dict)
    cry_detection: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_app_config(cls, raw: Mapping[str, Any]) -> "AudioConfig":
        audio_input = _section(raw, "audio_input")
        audio_output = _section(raw, "audio_output")
        return cls(
            input_device_index=int(audio_input.get("device_index", -1)),
            frame_length=int(audio_input.get("frame_length", 512)),
            master_volume=float(audio_output.get("master_volume", 1.0)),
            volume_step=float(audio_output.get("step", 0.12)),
            voice=_section(raw, "voice"),
            asr=_section(raw, "asr"),
            tts=_section(raw, "tts"),
            cry_detection=_section(raw, "audio_cry_detection"),
        )


@dataclass(frozen=True)
class VisionConfig:
    action_api_url: str = ""
    storage_url: str = ""
    upload_url: str = ""
    list_url: str = ""
    camera_device: str = ""
    camera_candidates: tuple[str, ...] = field(default_factory=tuple)
    camera_width: int = 640
    camera_height: int = 480
    preview_fps: int = 3
    vision_api: dict[str, Any] = field(default_factory=dict)
    radar: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_app_config(cls, raw: Mapping[str, Any]) -> "VisionConfig":
        vision = _section(raw, "vision_api")
        return cls(
            action_api_url=str(vision.get("action_api_url", "")),
            storage_url=str(vision.get("storage_url", "")),
            upload_url=str(vision.get("upload_url", "")),
            list_url=str(vision.get("list_url", "")),
            camera_device=str(vision.get("camera_device", "") or ""),
            camera_candidates=tuple(str(value) for value in vision.get("camera_candidates", ()) or ()),
            camera_width=int(vision.get("camera_width", 640)),
            camera_height=int(vision.get("camera_height", 480)),
            preview_fps=int(vision.get("preview_fps", 3)),
            vision_api=vision,
            radar=_section(raw, "radar"),
        )


@dataclass(frozen=True)
class MusicConfig:
    manifest_path: Path
    local_root: Path
    default_scene: str = "sleep"
    unified_with_voice_assistant: bool = True
    require_wake_word: bool = True
    music: dict[str, Any] = field(default_factory=dict)
    cloud_music: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_app_config(cls, raw: Mapping[str, Any], project_root: Path) -> "MusicConfig":
        music = _section(raw, "music")
        return cls(
            manifest_path=_resolve_path(project_root, music.get("manifest_path"), "music_manifest.json"),
            local_root=_resolve_path(project_root, music.get("local_root"), "music"),
            default_scene=str(music.get("default_scene", "sleep")),
            unified_with_voice_assistant=bool(music.get("unified_with_voice_assistant", True)),
            require_wake_word=bool(music.get("require_wake_word", True)),
            music=music,
            cloud_music=_section(raw, "cloud_music"),
        )


@dataclass(frozen=True)
class ApiKeysConfig:
    iflytek_app_id_env: str = "IFLYTEK_APP_ID"
    iflytek_api_key_env: str = "IFLYTEK_API_KEY"
    iflytek_api_secret_env: str = "IFLYTEK_API_SECRET"
    iflytek_app_id: str = ""
    iflytek_api_key: str = ""
    iflytek_api_secret: str = ""

    @classmethod
    def from_app_config(cls, raw: Mapping[str, Any]) -> "ApiKeysConfig":
        iflytek = _section(raw, "iflytek")
        app_id_env = str(iflytek.get("app_id_env", "IFLYTEK_APP_ID"))
        api_key_env = str(iflytek.get("api_key_env", "IFLYTEK_API_KEY"))
        api_secret_env = str(iflytek.get("api_secret_env", "IFLYTEK_API_SECRET"))
        return cls(
            iflytek_app_id_env=app_id_env,
            iflytek_api_key_env=api_key_env,
            iflytek_api_secret_env=api_secret_env,
            iflytek_app_id=os.getenv(app_id_env, ""),
            iflytek_api_key=os.getenv(api_key_env, ""),
            iflytek_api_secret=os.getenv(api_secret_env, ""),
        )

    def has_iflytek_credentials(self) -> bool:
        return all([self.iflytek_app_id, self.iflytek_api_key, self.iflytek_api_secret])

    def redacted(self) -> dict[str, str]:
        def mask(value: str) -> str:
            if not value:
                return ""
            if len(value) <= 8:
                return value[:2] + "***"
            return value[:4] + "***" + value[-4:]

        return {
            "iflytek_app_id": mask(self.iflytek_app_id),
            "iflytek_api_key": mask(self.iflytek_api_key),
            "iflytek_api_secret": mask(self.iflytek_api_secret),
        }


@dataclass(frozen=True)
class AppConfig:
    project_root: Path
    config_path: Path
    env_path: Path
    raw: dict[str, Any]
    redis: RedisConfig
    audio: AudioConfig
    vision: VisionConfig
    music: MusicConfig
    api_keys: ApiKeysConfig

    @classmethod
    def load(
        cls,
        project_root: str | os.PathLike[str] | None = None,
        config_path: str | os.PathLike[str] | None = None,
        env_path: str | os.PathLike[str] | None = None,
    ) -> "AppConfig":
        root = Path(project_root or Path(__file__).resolve().parents[1]).resolve()
        selected_env = Path(env_path or os.getenv("BABY_ENV_PATH", ".env")).expanduser()
        if not selected_env.is_absolute():
            selected_env = root / selected_env
        _load_env_file(selected_env)

        selected_config = Path(config_path or os.getenv("BABY_CONFIG_PATH", "config.json")).expanduser()
        if not selected_config.is_absolute():
            selected_config = root / selected_config
        raw = _read_json(selected_config)

        return cls(
            project_root=root,
            config_path=selected_config,
            env_path=selected_env,
            raw=raw,
            redis=RedisConfig.from_mapping(_section(raw, "redis")),
            audio=AudioConfig.from_app_config(raw),
            vision=VisionConfig.from_app_config(raw),
            music=MusicConfig.from_app_config(raw, root),
            api_keys=ApiKeysConfig.from_app_config(raw),
        )
