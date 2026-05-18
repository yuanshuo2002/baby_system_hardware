# -*- coding: utf-8 -*-
"""Shared runtime configuration helpers for command-line scripts."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def resolve_project_path(project_root: Path, value: str | os.PathLike[str] | None, default: str) -> Path:
    raw = str(value or default).strip() or default
    path = Path(raw).expanduser()
    if path.is_absolute():
        return path
    return project_root / path


def get_config_path(project_root: Path) -> Path:
    return resolve_project_path(project_root, os.getenv("BABY_CONFIG_PATH"), "config.json")


def get_env_path(project_root: Path) -> Path:
    return resolve_project_path(project_root, os.getenv("BABY_ENV_PATH"), ".env")


def load_json_file(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def load_project_config(project_root: Path, config_path: Path | str | None = None) -> dict[str, Any]:
    path = Path(config_path) if config_path else get_config_path(project_root)
    if not path.is_absolute():
        path = project_root / path
    return load_json_file(path)


def script_defaults(config: dict[str, Any], script_name: str) -> dict[str, Any]:
    scripts = config.get("script_defaults") or {}
    section = scripts.get(script_name) or {}
    return section if isinstance(section, dict) else {}


def music_manifest_path(project_root: Path, config: dict[str, Any]) -> Path:
    music_cfg = config.get("music") or {}
    return resolve_project_path(project_root, music_cfg.get("manifest_path"), "music_manifest.json")


def music_local_root(project_root: Path, config: dict[str, Any]) -> Path:
    music_cfg = config.get("music") or {}
    return resolve_project_path(project_root, music_cfg.get("local_root"), "music")


def audio_input_defaults(config: dict[str, Any]) -> dict[str, Any]:
    audio_input = config.get("audio_input") or {}
    return audio_input if isinstance(audio_input, dict) else {}


def configured_device_index(config: dict[str, Any], script_name: str = "") -> int:
    script_cfg = script_defaults(config, script_name) if script_name else {}
    audio_cfg = audio_input_defaults(config)
    value = script_cfg.get("device_index", audio_cfg.get("device_index", -1))
    return int(value)


def configured_frame_length(config: dict[str, Any], script_name: str = "") -> int:
    script_cfg = script_defaults(config, script_name) if script_name else {}
    audio_cfg = audio_input_defaults(config)
    value = script_cfg.get("frame_length", audio_cfg.get("frame_length", 512))
    return int(value)
