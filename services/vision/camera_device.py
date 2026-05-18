from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import cv2


CameraSource = int | str
LogFunc = Callable[[str], None]


@dataclass(frozen=True)
class CameraOpenConfig:
    source: CameraSource | None = None
    camera_index: int | None = None
    candidates: tuple[CameraSource, ...] = ()
    width: int = 640
    height: int = 480
    fps: int = 10
    fourcc: str = "MJPG"
    backend: str = "auto"
    buffer_size: int = 1
    warmup_frames: int = 1
    validation_frames: int = 1
    auto_discover: bool = True

    @classmethod
    def from_vision_config(cls, vision_config: dict[str, Any] | None) -> "CameraOpenConfig":
        cfg = vision_config or {}
        source = _coerce_source(cfg.get("camera_device"))
        raw_candidates = cfg.get("camera_candidates", ())
        if isinstance(raw_candidates, (str, int)):
            raw_candidates = (raw_candidates,)

        return cls(
            source=source,
            camera_index=_coerce_int(cfg.get("camera_index"), default=None),
            candidates=tuple(
                item
                for item in (_coerce_source(value) for value in raw_candidates or ())
                if item is not None
            ),
            width=max(320, min(1280, _coerce_int(cfg.get("camera_width", 640), default=640) or 640)),
            height=max(240, min(720, _coerce_int(cfg.get("camera_height", 480), default=480) or 480)),
            fps=max(3, min(30, _coerce_int(cfg.get("preview_fps", 10), default=10) or 10)),
            fourcc=str(cfg.get("camera_fourcc", "MJPG") or "MJPG")[:4].upper(),
            backend=str(cfg.get("camera_backend", "auto") or "auto").lower(),
            buffer_size=max(1, min(4, _coerce_int(cfg.get("camera_buffer_size", 1), default=1) or 1)),
            warmup_frames=max(0, min(5, _coerce_int(cfg.get("camera_warmup_frames", 1), default=1) or 0)),
            validation_frames=max(
                0,
                min(3, _coerce_int(cfg.get("camera_validation_frames", 1), default=1) or 0),
            ),
            auto_discover=bool(cfg.get("camera_auto_discover", True)),
        )


@dataclass(frozen=True)
class CameraOpenResult:
    capture: cv2.VideoCapture
    source: CameraSource
    backend_name: str
    width: int
    height: int
    fps: float
    attempted: tuple[str, ...]

    @property
    def source_label(self) -> str:
        return str(self.source)


def open_camera_capture(config: CameraOpenConfig, log: LogFunc | None = None) -> CameraOpenResult:
    attempted: list[str] = []
    backend = _opencv_backend(config)
    backend_name = _backend_name(backend)

    for source in _candidate_sources(config):
        source = _normalize_source(source)
        skip_reason = _skip_reason(source)
        if skip_reason:
            attempted.append(f"{source}: {skip_reason}")
            continue

        cap = cv2.VideoCapture(source, backend) if backend else cv2.VideoCapture(source)
        if not cap or not cap.isOpened():
            attempted.append(f"{source}: open failed via {backend_name}")
            if cap:
                cap.release()
            continue

        _apply_capture_settings(cap, config)
        if not _validate_capture(cap, config.validation_frames):
            attempted.append(f"{source}: no readable frame")
            cap.release()
            continue

        _warmup_capture(cap, config.warmup_frames)
        actual_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or config.width)
        actual_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or config.height)
        actual_fps = float(cap.get(cv2.CAP_PROP_FPS) or config.fps)
        if log:
            log(
                "[摄像头] 已选择设备 "
                f"{source}，backend={backend_name}，"
                f"{actual_width}x{actual_height}@{actual_fps:.1f}fps"
            )
        return CameraOpenResult(
            capture=cap,
            source=source,
            backend_name=backend_name,
            width=actual_width,
            height=actual_height,
            fps=actual_fps,
            attempted=tuple(attempted),
        )

    details = "; ".join(attempted[-8:]) if attempted else "no candidate devices"
    raise RuntimeError(f"摄像头打开失败: {details}")


def discover_linux_video_sources() -> list[str]:
    if platform.system().lower() != "linux":
        return []

    candidates: list[tuple[int, str]] = []
    output = _run_text_command(["v4l2-ctl", "--list-devices"], timeout_sec=3.0)
    if output:
        for header, devices in parse_v4l2_device_list(output):
            score = _linux_device_group_score(header)
            for device in devices:
                candidates.append((score + _path_score(device), device))

    if not candidates:
        for path in Path("/dev").glob("video[0-9]*"):
            candidates.append((_path_score(str(path)), str(path)))

    ordered: list[str] = []
    seen: set[str] = set()
    for _score, device in sorted(candidates, key=lambda item: (item[0], _video_number(item[1]))):
        if device in seen:
            continue
        seen.add(device)
        if _is_usable_linux_capture_device(device):
            ordered.append(device)
    return ordered


def parse_v4l2_device_list(output: str) -> list[tuple[str, list[str]]]:
    groups: list[tuple[str, list[str]]] = []
    current_header: str | None = None
    current_devices: list[str] = []

    def flush() -> None:
        nonlocal current_header, current_devices
        if current_header is not None:
            groups.append((current_header, current_devices))
        current_header = None
        current_devices = []

    for raw_line in output.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("/dev/video"):
            if current_header is not None:
                current_devices.append(stripped)
            continue
        if not raw_line.startswith((" ", "\t")):
            flush()
            current_header = stripped.rstrip(":")
            current_devices = []
    flush()
    return groups


def is_usable_v4l2_capture_info(info_text: str) -> bool:
    caps = _device_caps(info_text)
    if caps:
        return "Video Capture" in caps and "Video Capture Multiplanar" not in caps
    return "Video Capture" in info_text and "Video Capture Multiplanar" not in info_text


def _candidate_sources(config: CameraOpenConfig) -> list[CameraSource]:
    sources: list[CameraSource] = []

    if config.source not in (None, "auto"):
        sources.append(config.source)
    sources.extend(config.candidates)

    if config.camera_index is not None:
        if platform.system().lower() == "linux":
            sources.append(f"/dev/video{config.camera_index}")
        else:
            sources.append(config.camera_index)

    if config.auto_discover:
        sources.extend(discover_linux_video_sources())

    return _dedupe_sources(sources)


def _apply_capture_settings(cap: cv2.VideoCapture, config: CameraOpenConfig) -> None:
    try:
        if len(config.fourcc) == 4:
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*config.fourcc))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, config.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, config.height)
        cap.set(cv2.CAP_PROP_FPS, config.fps)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, config.buffer_size)
    except Exception:
        pass


def _validate_capture(cap: cv2.VideoCapture, frames: int) -> bool:
    if frames <= 0:
        return True
    for _ in range(frames):
        ok, frame = cap.read()
        if ok and frame is not None:
            return True
    return False


def _warmup_capture(cap: cv2.VideoCapture, frames: int) -> None:
    for _ in range(max(0, frames)):
        try:
            cap.read()
        except Exception:
            return


def _opencv_backend(config: CameraOpenConfig) -> int:
    backend = config.backend.lower()
    system = platform.system().lower()
    if backend in {"none", "any", "default"}:
        return 0
    if backend == "v4l2":
        return cv2.CAP_V4L2
    if backend == "dshow":
        return cv2.CAP_DSHOW
    if system == "windows":
        return cv2.CAP_DSHOW
    if system == "linux":
        return cv2.CAP_V4L2
    return 0


def _backend_name(backend: int) -> str:
    if backend == cv2.CAP_V4L2:
        return "CAP_V4L2"
    if backend == cv2.CAP_DSHOW:
        return "CAP_DSHOW"
    return "default"


def _skip_reason(source: CameraSource) -> str:
    if platform.system().lower() != "linux":
        return ""
    path = _source_to_linux_path(source)
    if not path:
        return ""
    if not Path(path).exists():
        return "device node not found"
    if not _is_usable_linux_capture_device(path):
        return "not a usable V4L2 capture device"
    return ""


def _is_usable_linux_capture_device(path: str) -> bool:
    if shutil.which("v4l2-ctl") is None:
        return Path(path).exists()
    info = _run_text_command(["v4l2-ctl", "-d", path, "--info"], timeout_sec=2.0)
    if not info:
        return False
    return is_usable_v4l2_capture_info(info)


def _run_text_command(args: list[str], timeout_sec: float) -> str:
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except Exception:
        return ""
    return (result.stdout or "") + (result.stderr or "")


def _device_caps(info_text: str) -> set[str]:
    caps: set[str] = set()
    in_device_caps = False
    for line in info_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("Device Caps"):
            in_device_caps = True
            continue
        if in_device_caps and not line.startswith("\t\t"):
            break
        if in_device_caps and stripped:
            caps.add(stripped)
    return caps


def _linux_device_group_score(header: str) -> int:
    lowered = header.lower()
    if "usb" in lowered or "uvc" in lowered:
        return 0
    if "camera" in lowered:
        return 10
    if "rkisp" in lowered:
        return 50
    if "metadata" in lowered:
        return 90
    return 40


def _path_score(path: str) -> int:
    if "video-camera" in path:
        return 5
    return 0


def _video_number(path: str) -> int:
    match = re.search(r"video(?:-camera)?(\d+)$", path)
    if not match:
        match = re.search(r"video(\d+)$", path)
    return int(match.group(1)) if match else 9999


def _dedupe_sources(sources: list[CameraSource]) -> list[CameraSource]:
    seen: set[str] = set()
    result: list[CameraSource] = []
    for source in sources:
        source = _normalize_source(source)
        key = str(source)
        if key in seen:
            continue
        seen.add(key)
        result.append(source)
    return result


def _normalize_source(source: CameraSource) -> CameraSource:
    if isinstance(source, str):
        stripped = source.strip()
        if stripped.isdigit():
            return int(stripped)
        return stripped
    return source


def _coerce_source(value: Any) -> CameraSource | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    if text.lower() == "auto":
        return "auto"
    if text.isdigit():
        return int(text)
    return text


def _coerce_int(value: Any, *, default: int | None) -> int | None:
    try:
        if value is None:
            return default
        return int(value)
    except Exception:
        return default


def _source_to_linux_path(source: CameraSource) -> str:
    if isinstance(source, int):
        return f"/dev/video{source}"
    if source.startswith("/dev/video"):
        return source
    return ""
