from __future__ import annotations


CRITICAL_CATEGORIES = {"危险动作", "哭闹"}


def is_critical_category(category: str) -> bool:
    return category in CRITICAL_CATEGORIES


def scene_signature_distance(left: str, right: str) -> int | None:
    if not left or not right:
        return None
    try:
        return (int(left, 16) ^ int(right, 16)).bit_count()
    except Exception:
        return None
