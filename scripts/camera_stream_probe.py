#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import cv2


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "config.json"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from services.vision.camera_device import CameraOpenConfig  # noqa: E402
from services.vision.camera_stream import LatestFrameVideoStream  # noqa: E402


class DummyRedis:
    def publish(self, *_args, **_kwargs):
        return None


def _silent_log(_message: str) -> None:
    return None


def _load_vision_config() -> dict[str, Any]:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("vision_api", {}) or {}
    except Exception:
        return {}


def _build_video_agent(vision_config: dict[str, Any]):
    from agents.video_agent import VideoAgent

    agent = VideoAgent(DummyRedis(), _silent_log, vision_config=vision_config)
    agent.face_system.trigger_recognition = lambda _frame: None
    return agent


def main() -> int:
    parser = argparse.ArgumentParser(description="Probe async latest-frame camera stream without GUI.")
    parser.add_argument("--device")
    parser.add_argument("--width", type=int)
    parser.add_argument("--height", type=int)
    parser.add_argument("--fps", type=int)
    parser.add_argument("--display-fps", type=float)
    parser.add_argument("--duration", type=float, default=5.0)
    parser.add_argument("--process-video-agent", action="store_true")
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

    config = CameraOpenConfig.from_vision_config(vision)
    display_fps = float(args.display_fps or config.fps or 10)
    display_interval = 1.0 / max(1.0, display_fps)
    video_agent = _build_video_agent(vision) if args.process_video_agent else None

    stream = LatestFrameVideoStream.open(config, log=print).start()
    consumed = 0
    none_reads = 0
    process_ms: list[float] = []
    started = time.perf_counter()
    next_tick = started
    try:
        while time.perf_counter() - started < max(0.5, args.duration):
            frame = stream.read(wait_timeout_sec=0.25)
            if frame is None:
                none_reads += 1
                continue
            frame = cv2.flip(frame, 1)
            frame_started = time.perf_counter()
            if video_agent is not None:
                video_agent.process_frame(frame)
            else:
                cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            process_ms.append((time.perf_counter() - frame_started) * 1000.0)
            consumed += 1
            next_tick += display_interval
            sleep_for = next_tick - time.perf_counter()
            if sleep_for > 0:
                time.sleep(sleep_for)
            elif sleep_for < -1.0:
                next_tick = time.perf_counter()
    finally:
        if video_agent is not None:
            video_agent.cleanup()
        stats = stream.stats()
        stream.stop()

    elapsed = time.perf_counter() - started
    result = {
        "source": stream.result.source_label,
        "backend": stream.result.backend_name,
        "actual_width": stream.result.width,
        "actual_height": stream.result.height,
        "actual_fps": stream.result.fps,
        "target_display_fps": display_fps,
        "duration_sec": round(elapsed, 3),
        "capture_frames": stats.frames_read,
        "capture_fps": round(stats.frames_read / max(elapsed, 0.001), 2),
        "consumed_frames": consumed,
        "consumed_fps": round(consumed / max(elapsed, 0.001), 2),
        "none_reads": none_reads,
        "read_failures": stats.read_failures,
        "process_video_agent": bool(video_agent),
        "process_ms_avg": round(sum(process_ms) / max(1, len(process_ms)), 3),
        "process_ms_max": round(max(process_ms) if process_ms else 0.0, 3),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if consumed > 0 and stats.frames_read > 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
