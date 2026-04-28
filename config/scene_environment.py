import json
from pathlib import Path
from typing import Any, Callable


CONFIG_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = CONFIG_DIR.parent
DEFAULT_DIALOGUES_CONFIG = CONFIG_DIR / "dialogues_config.json"

DEFAULT_TTS_PARAMS: dict[str, Any] = {
    "volume": 0.6,
    "speed": 1.0,
    "emotion": "gentle",
    "style": "normal",
    "pitch": "normal",
}


def _load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _resolve_state_key(state_key: str, states: dict[str, Any]) -> str:
    """Support both internal state ids and Chinese display names."""
    if state_key in states:
        return state_key

    normalized = (state_key or "").strip()
    for key, value in states.items():
        if value.get("name") == normalized:
            return key
    return normalized


def _resolve_audio_path(file_path: str) -> str:
    if not file_path:
        return ""

    path = Path(file_path)
    if path.is_absolute():
        return str(path)
    return str(PROJECT_ROOT / path)


def get_scene_environment(
    state_key: str,
    config_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return normalized scene environment config for one baby state."""
    root_config_path = Path(config_path) if config_path else DEFAULT_DIALOGUES_CONFIG
    root_config = _load_json(root_config_path)
    states = root_config.get("states", {})
    resolved_key = _resolve_state_key(state_key, states)
    state_config = states.get(resolved_key, {})
    environment = state_config.get("environment", {})

    audio = dict(environment.get("audio", {}))
    audio.setdefault("type", "none")
    audio.setdefault("file_path", "")
    audio.setdefault("loop", False)
    audio.setdefault("volume", 0.0)

    tts_params = dict(DEFAULT_TTS_PARAMS)
    tts_params.update(environment.get("tts_params", {}))

    return {
        "state_key": resolved_key,
        "audio": audio,
        "tts_params": tts_params,
    }


def apply_scene_environment(
    state_key: str,
    music_callback: Callable[[str | None, bool], Any] | None,
    config_path: str | Path | None = None,
    stop_on_none: bool = True,
) -> dict[str, Any]:
    """Apply background audio for a state and return TTS control params.

    music_callback receives (file_path, is_loop). When audio.type is "none",
    the callback receives (None, False) if stop_on_none is enabled, which lets
    callers stop previous background audio without changing their main loop.
    """
    scene = get_scene_environment(state_key, config_path)
    audio = scene["audio"]
    audio_type = audio.get("type", "none")

    if music_callback:
        if audio_type != "none":
            music_callback(_resolve_audio_path(audio.get("file_path", "")), bool(audio.get("loop", False)))
        elif stop_on_none:
            music_callback(None, False)

    return scene["tts_params"]
