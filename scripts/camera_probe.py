#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "config.json"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from services.vision.camera_device import CameraOpenConfig, discover_linux_video_sources, open_camera_capture


def _load_vision_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("vision_api", {}) or {}
    except Exception:
        return {}


def main() -> int:
    parser = argparse.ArgumentParser(description="Probe Linux camera startup and read performance.")
    parser.add_argument("--device", help="Camera device path or index, e.g. /dev/video65.")
    parser.add_argument("--width", type=int)
    parser.add_argument("--height", type=int)
    parser.add_argument("--fps", type=int)
    parser.add_argument("--duration", type=float, default=5.0)
    args = parser.parse_args()

    vision = _load_vision_config()
    if args.device:
        vision["camera_device"] = args.device
    if args.width:
        vision["camera_width"] = args.width
    if args.height:
        vision["camera_height"] = args.height
    if args.fps:
        vision["preview_fps"] = args.fps

    sources = discover_linux_video_sources()
    print(f"candidates: {', '.join(sources) or 'none'}")

    config = CameraOpenConfig.from_vision_config(vision)
    result = open_camera_capture(config, log=print)
    cap = result.capture
    frames = 0
    read_failures = 0
    shape = None
    started = time.perf_counter()
    try:
        while time.perf_counter() - started < max(0.5, args.duration):
            ok, frame = cap.read()
            if ok and frame is not None:
                frames += 1
                shape = frame.shape
            else:
                read_failures += 1
                time.sleep(0.02)
    finally:
        cap.release()

    elapsed = time.perf_counter() - started
    print(f"source: {result.source_label}")
    print(f"backend: {result.backend_name}")
    print(f"actual: {result.width}x{result.height}@{result.fps:.1f}fps")
    print(f"frames: {frames}")
    print(f"read_failures: {read_failures}")
    print(f"shape: {shape}")
    print(f"elapsed_sec: {elapsed:.3f}")
    print(f"fps_est: {frames / max(elapsed, 0.001):.2f}")
    return 0 if frames > 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
