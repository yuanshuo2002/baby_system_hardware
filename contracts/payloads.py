from __future__ import annotations

from dataclasses import fields
from typing import Any, Mapping, TypeVar


T = TypeVar("T", bound="PayloadModel")


class PayloadModel:
    """Small dataclass helper for current dict-based event payloads."""

    @classmethod
    def _payload_field_names(cls) -> set[str]:
        return {field.name for field in fields(cls) if field.name != "extra"}

    @classmethod
    def from_mapping(cls: type[T], data: Mapping[str, Any] | None = None, **overrides: Any) -> T:
        if hasattr(data, "to_dict"):
            raw = dict(data.to_dict())  # type: ignore[union-attr]
        else:
            raw = dict(data or {})

        field_names = cls._payload_field_names()
        values: dict[str, Any] = {}
        for name in list(raw.keys()):
            if name in field_names:
                values[name] = raw.pop(name)

        extra = raw
        override_extra = overrides.pop("extra", None)
        for name, value in overrides.items():
            if name in field_names:
                values[name] = value
            else:
                extra[name] = value
        if isinstance(override_extra, Mapping):
            extra.update(override_extra)

        return cls(**values, extra=extra)

    def to_dict(self, *, include_none: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        for field in fields(self):
            if field.name == "extra":
                continue
            value = getattr(self, field.name)
            if value is None and not include_none:
                continue
            payload[field.name] = value
        payload.update(getattr(self, "extra", {}) or {})
        return payload
