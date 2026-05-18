#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Video pipeline stress test.

Examples:
  python tests/stress_test.py --mode synthetic --duration 20
  python tests/stress_test.py --mode camera --duration 60 --process-video-agent
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from services.vision.camera_device import CameraOpenConfig, open_camera_capture


class DummyRedis:
    def publish(self, *_args, **_kwargs):
        return None


def _silent_log(_message: str) -> None:
    return None


def _make_frame(width: int, height: int, seq: int) -> np.ndarray:
    x = np.linspace(0, 255, width, dtype=np.int16)
    y = np.linspace(0, 255, height, dtype=np.int16)[:, None]
    frame = np.empty((height, width, 3), dtype=np.uint8)
    frame[:, :, 0] = ((x[None, :] + seq * 3) % 255).astype(np.uint8)
    frame[:, :, 1] = ((y + seq * 5) % 255).astype(np.uint8)
    frame[:, :, 2] = (((x[None, :] // 2) + (y // 2) + seq * 7) % 255).astype(np.uint8)
    return frame


def _load_vision_config() -> dict[str, Any]:
    config_path = PROJECT_ROOT / "config.json"
    if not config_path.exists():
        return {}
    try:
        return json.loads(config_path.read_text(encoding="utf-8")).get("vision_api", {}) or {}
    except Exception:
        return {}


def _open_camera(args: argparse.Namespace):
    vision_config = _load_vision_config()
    if args.camera_device:
        vision_config["camera_device"] = args.camera_device
    elif args.camera_index is not None and "camera_device" not in vision_config:
        vision_config["camera_index"] = args.camera_index
    vision_config["camera_width"] = args.width
    vision_config["camera_height"] = args.height
    vision_config["preview_fps"] = args.fps

    started = time.perf_counter()
    result = open_camera_capture(CameraOpenConfig.from_vision_config(vision_config))
    open_ms = (time.perf_counter() - started) * 1000.0
    return result.capture, open_ms, result.source_label


def _build_video_agent():
    from agents.video_agent import VideoAgent

    vision_config = _load_vision_config()
    agent = VideoAgent(DummyRedis(), _silent_log, vision_config=vision_config)
    agent.face_system.trigger_recognition = lambda _frame: None
    return agent


def _summarize(samples: list[float], *, open_ms: float | None, frames: int, duration: float, slow_threshold_ms: float) -> dict[str, Any]:
    if samples:
        sorted_samples = sorted(samples)
        p95 = sorted_samples[min(len(sorted_samples) - 1, int(len(sorted_samples) * 0.95))]
        p99 = sorted_samples[min(len(sorted_samples) - 1, int(len(sorted_samples) * 0.99))]
        avg = statistics.fmean(samples)
        max_ms = max(samples)
        slow = sum(1 for x in samples if x >= slow_threshold_ms)
    else:
        avg = p95 = p99 = max_ms = 0.0
        slow = 0
    return {
        "frames": frames,
        "duration_sec": round(duration, 3),
        "fps": round(frames / max(duration, 0.001), 2),
        "open_ms": None if open_ms is None else round(open_ms, 2),
        "frame_ms_avg": round(avg, 3),
        "frame_ms_p95": round(p95, 3),
        "frame_ms_p99": round(p99, 3),
        "frame_ms_max": round(max_ms, 3),
        "slow_threshold_ms": slow_threshold_ms,
        "slow_frames": slow,
        "slow_ratio": round(slow / max(frames, 1), 4),
    }


def run(args: argparse.Namespace) -> dict[str, Any]:
    video_agent = _build_video_agent() if args.process_video_agent else None
    samples: list[float] = []
    frames = 0
    open_ms = None
    camera_source = None
    cap = None

    if args.mode == "camera":
        cap, open_ms, camera_source = _open_camera(args)
        if not cap or not cap.isOpened():
            if cap:
                cap.release()
            raise RuntimeError(f"camera open failed: source={args.camera_device or args.camera_index}")
        for _ in range(max(0, args.warmup_frames)):
            cap.read()

    started = time.perf_counter()
    next_tick = started
    try:
        while True:
            now = time.perf_counter()
            if now - started >= args.duration:
                break

            frame_started = time.perf_counter()
            if args.mode == "camera":
                ok, frame = cap.read()
                if not ok or frame is None:
                    time.sleep(0.02)
                    continue
                if args.width and args.height and (frame.shape[1] != args.width or frame.shape[0] != args.height):
                    frame = cv2.resize(frame, (args.width, args.height))
            else:
                frame = _make_frame(args.width, args.height, frames)

            if video_agent is not None:
                video_agent.process_frame(frame)
            else:
                cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

            frame_ms = (time.perf_counter() - frame_started) * 1000.0
            samples.append(frame_ms)
            frames += 1

            if args.realtime:
                next_tick += 1.0 / max(1, args.fps)
                sleep_for = next_tick - time.perf_counter()
                if sleep_for > 0:
                    time.sleep(sleep_for)
                elif sleep_for < -1.0:
                    next_tick = time.perf_counter()
    finally:
        if cap:
            cap.release()
        if video_agent is not None:
            video_agent.cleanup()

    elapsed = time.perf_counter() - started
    result = _summarize(
        samples,
        open_ms=open_ms,
        frames=frames,
        duration=elapsed,
        slow_threshold_ms=args.slow_threshold_ms,
    )
    result.update(
        {
            "mode": args.mode,
            "process_video_agent": bool(args.process_video_agent),
            "width": args.width,
            "height": args.height,
            "target_fps": args.fps,
            "camera_source": camera_source,
            "realtime": bool(args.realtime),
        }
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="Stress test camera/video processing without starting the GUI.")
    parser.add_argument("--mode", choices=("synthetic", "camera"), default="synthetic")
    parser.add_argument("--duration", type=float, default=20.0)
    parser.add_argument("--width", type=int, default=640)
    parser.add_argument("--height", type=int, default=480)
    parser.add_argument("--fps", type=int, default=15)
    parser.add_argument("--camera-device", help="Camera device path or index. Defaults to config.json auto selection.")
    parser.add_argument("--camera-index", type=int)
    parser.add_argument("--warmup-frames", type=int, default=3)
    parser.add_argument("--process-video-agent", action="store_true", help="Run VideoAgent.process_frame on each frame.")
    parser.add_argument("--realtime", action="store_true", help="Sleep to target FPS instead of running flat out.")
    parser.add_argument("--slow-threshold-ms", type=float, default=120.0)
    args = parser.parse_args()

    result = run(args)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["slow_ratio"] >= 0.1 or result["frame_ms_p95"] >= args.slow_threshold_ms:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
