from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


CONFIG_DIR = Path(__file__).resolve().parent
DEFAULT_DEVICE_IDENTITY_PATH = CONFIG_DIR / "device_identity.txt"
DEFAULT_DEVICE_SN = "BB20240003"


@dataclass(frozen=True)
class DeviceIdentity:
    device_sn: str = DEFAULT_DEVICE_SN

    def as_dict(self) -> dict[str, str]:
        return {
            "device_sn": self.device_sn,
        }


def load_device_identity(path: str | os.PathLike[str] | None = None) -> DeviceIdentity:
    values = _read_key_value_file(Path(path) if path else DEFAULT_DEVICE_IDENTITY_PATH)
    return DeviceIdentity(
        device_sn=_first_text(
            os.getenv("BABY_DEVICE_SN"),
            values.get("device_sn"),
            DEFAULT_DEVICE_SN,
        ),
    )


def get_device_sn(default: str = DEFAULT_DEVICE_SN) -> str:
    return load_device_identity().device_sn or default


def _read_key_value_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}

    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


def _first_text(*values: object) -> str:
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if text:
            return text
    return ""
