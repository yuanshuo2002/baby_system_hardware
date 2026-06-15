from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class DeviceBindingSnapshot:
    device_sn: str
    is_bound: bool = False
    baby_id: int | None = None
    family_id: int | None = None
    work_mode: str = ""
    online_status: int = 0
    last_bind_at: str = ""


class DeviceBindingState:
    """Thread-safe runtime snapshot returned by the hardware heartbeat."""

    def __init__(self, device_sn: str) -> None:
        self._lock = threading.Lock()
        self._snapshot = DeviceBindingSnapshot(device_sn=device_sn)

    def snapshot(self) -> DeviceBindingSnapshot:
        with self._lock:
            return self._snapshot

    def get_baby_id(self) -> int | None:
        return self.snapshot().baby_id

    def update_from_heartbeat(
        self,
        data: Mapping[str, Any],
    ) -> tuple[DeviceBindingSnapshot, bool]:
        current = self.snapshot()
        updated = DeviceBindingSnapshot(
            device_sn=_text(data.get("device_sn")) or current.device_sn,
            is_bound=bool(data.get("is_bound", current.is_bound)),
            baby_id=_optional_positive_int(data.get("baby_id")),
            family_id=_optional_positive_int(data.get("family_id")),
            work_mode=_text(data.get("work_mode")),
            online_status=_int(data.get("online_status"), current.online_status),
            last_bind_at=_text(data.get("last_bind_at")),
        )
        with self._lock:
            changed = updated != self._snapshot
            self._snapshot = updated
        return updated, changed


def _optional_positive_int(value: Any) -> int | None:
    parsed = _int(value, 0)
    return parsed if parsed > 0 else None


def _int(value: Any, default: int = 0) -> int:
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()
