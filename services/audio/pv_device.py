from __future__ import annotations

from collections.abc import Callable, Sequence

from pvrecorder import PvRecorder


LogFunc = Callable[[str], None]

DEFAULT_DEVICE_KEYWORDS = ("emeet", "smartcam", "usb camera", "camera", "usb")
DISCOURAGED_KEYWORDS = ("monitor", "built-in", "hdmi")


def choose_pvrecorder_device_index(
    devices: Sequence[str],
    *,
    configured_index: int = -1,
    keywords: Sequence[str] | None = None,
) -> int:
    """Choose a readable microphone by device name instead of volatile index."""

    names = [str(name or "") for name in devices]
    if not names:
        return configured_index

    preferred = tuple(str(item).strip().lower() for item in (keywords or DEFAULT_DEVICE_KEYWORDS) if str(item).strip())

    def is_discouraged(name: str) -> bool:
        lowered = name.lower()
        return any(token in lowered for token in DISCOURAGED_KEYWORDS)

    def score(name: str) -> int:
        lowered = name.lower()
        if is_discouraged(lowered):
            return -100
        value = 1
        for idx, token in enumerate(preferred):
            if token in lowered:
                value += max(1, 20 - idx)
        return value

    if 0 <= configured_index < len(names):
        configured_name = names[configured_index]
        if score(configured_name) > 1:
            return configured_index

    scored = sorted(
        ((score(name), index, name) for index, name in enumerate(names)),
        key=lambda item: (-item[0], item[1]),
    )
    best_score, best_index, _best_name = scored[0]
    if best_score > 1:
        return best_index

    if 0 <= configured_index < len(names) and not is_discouraged(names[configured_index]):
        return configured_index
    for index, name in enumerate(names):
        if not is_discouraged(name):
            return index
    return configured_index


def resolve_pvrecorder_device_index(
    configured_index: int,
    *,
    keywords: Sequence[str] | None = None,
    log: LogFunc | None = None,
) -> int:
    """Resolve the current PvRecorder index for the preferred microphone."""

    try:
        devices = PvRecorder.get_available_devices()
    except Exception as exc:
        if log:
            log(f"[麦克风] 获取 PvRecorder 设备列表失败，沿用配置 index={configured_index}: {exc}")
        return configured_index

    resolved = choose_pvrecorder_device_index(
        devices,
        configured_index=configured_index,
        keywords=keywords,
    )
    if log:
        if 0 <= resolved < len(devices):
            suffix = "" if resolved == configured_index else f"，配置 index={configured_index} 已自动修正"
            log(f"[麦克风] PvRecorder 选择 index={resolved} ({devices[resolved]}){suffix}")
        else:
            log(f"[麦克风] PvRecorder 未发现匹配设备，沿用配置 index={configured_index}")
    return resolved
