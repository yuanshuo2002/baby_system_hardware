#!/usr/bin/env python3
"""Linux runtime diagnostics for the baby agent project.

This script is intentionally non-fatal: it reports missing devices or desktop
services without preventing import tests from running on headless machines.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "config.json"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _status(ok: bool) -> str:
    return "OK" if ok else "WARN"


def _print(name: str, ok: bool, detail: str) -> None:
    print(f"[{_status(ok)}] {name}: {detail}")


def _load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        _print("config", False, f"failed to read config.json: {exc}")
        return {}


def check_platform() -> None:
    _print("platform", platform.system().lower() == "linux", platform.platform())
    _print("python", True, platform.python_version())


def check_display() -> None:
    display = os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    _print("display", bool(display), display or "no DISPLAY/WAYLAND_DISPLAY; GUI must run with desktop or X forwarding")


def check_camera(config: dict) -> None:
    vision = config.get("vision_api", {}) if isinstance(config, dict) else {}
    devices = sorted(Path("/dev").glob("video*"))
    device_names = ", ".join(str(p) for p in devices[:8]) or "none"
    _print("camera devices", bool(devices), device_names)

    try:
        from services.vision.camera_device import CameraOpenConfig, discover_linux_video_sources, open_camera_capture

        sources = discover_linux_video_sources()
        _print("camera candidates", bool(sources), ", ".join(sources[:5]) or "none")
        camera_config = CameraOpenConfig.from_vision_config(vision)
        result = open_camera_capture(camera_config)
        result.capture.release()
        _print(
            "opencv camera",
            True,
            f"source={result.source_label}, backend={result.backend_name}, "
            f"{result.width}x{result.height}@{result.fps:.1f}fps",
        )
    except Exception as exc:
        _print("opencv camera", False, str(exc))


def check_audio() -> None:
    try:
        import sounddevice as sd  # type: ignore

        devices = sd.query_devices()
        _print("sounddevice", bool(devices), f"{len(devices)} audio devices visible")
    except Exception as exc:
        _print("sounddevice", False, str(exc))

    _print("vlc", shutil.which("vlc") is not None, shutil.which("vlc") or "vlc binary not found")


def check_system_groups() -> None:
    try:
        groups = subprocess.check_output(["id", "-nG"], text=True).strip().split()
    except Exception as exc:
        _print("linux groups", False, str(exc))
        return
    needed = {"audio", "video"}
    missing = sorted(needed.difference(groups))
    _print("linux groups", not missing, f"groups={','.join(groups)} missing={','.join(missing) or 'none'}")


if __name__ == "__main__":
    cfg = _load_config()
    check_platform()
    check_display()
    check_system_groups()
    check_camera(cfg)
    check_audio()
