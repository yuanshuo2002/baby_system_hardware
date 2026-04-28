import json
import random
from collections import defaultdict, deque
from pathlib import Path


CONFIG_DIR = Path(__file__).resolve().parent
DEFAULT_DIALOGUES_CONFIG = CONFIG_DIR / "dialogues_config.json"
RECENT_DIALOGUE_LIMIT = 5
_RECENT_DIALOGUES: dict[str, deque[str]] = defaultdict(lambda: deque(maxlen=RECENT_DIALOGUE_LIMIT))


def _load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def get_random_dialogue(state_id: str, fallback: str = "", config_path: str | Path | None = None) -> str:
    """Return one random dialogue for the given baby state.

    The function first reads the state entry from dialogues_config.json, then
    prefers the isolated per-state JSON file when it is configured.
    """
    if not state_id:
        return fallback

    root_config_path = Path(config_path) if config_path else DEFAULT_DIALOGUES_CONFIG
    try:
        root_config = _load_json(root_config_path)
        state_config = root_config.get("states", {}).get(state_id, {})
        dialogue_source = state_config

        file_name = state_config.get("file")
        if file_name:
            state_file = Path(file_name)
            if not state_file.is_absolute():
                project_root = root_config_path.parent.parent
                state_file = project_root / state_file
            state_file_config = _load_json(state_file)
            dialogue_source = state_file_config.get(state_id, state_config)

        dialogues = dialogue_source.get("dialogues", [])
        valid_dialogues = [line.strip() for line in dialogues if isinstance(line, str) and line.strip()]
        if valid_dialogues:
            recent = set(_RECENT_DIALOGUES[state_id])
            candidates = [line for line in valid_dialogues if line not in recent]
            if not candidates:
                candidates = valid_dialogues
            selected = random.choice(candidates)
            _RECENT_DIALOGUES[state_id].append(selected)
            return selected
    except Exception:
        return fallback

    return fallback
