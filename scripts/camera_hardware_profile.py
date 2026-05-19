#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = PROJECT_ROOT / "config.json"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from services.vision.camera_controls import (  # noqa: E402
    DEFAULT_LIGHT_CONTROL_NAMES,
    get_control_values,
    list_controls,
    set_control_values,
)
from services.vision.camera_device import (  # noqa: E402
    CameraOpenConfig,
    discover_linux_video_sources,
    open_camera_capture,
)


def _load_vision_config() -> dict[str, Any]:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8")).get("vision_api", {}) or {}
    except Exception:
        return {}


def _read_device_tree_model() -> str:
    path = Path("/proc/device-tree/model")
    if not path.exists():
        return ""
    try:
        return path.read_bytes().replace(b"\x00", b"").decode("utf-8", errors="replace").strip()
    except Exception:
        return ""


def _run_text(args: list[str], timeout_sec: float = 5.0) -> dict[str, Any]:
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        return {
            "args": args,
            "returncode": result.returncode,
            "stdout": result.stdout or "",
            "stderr": result.stderr or "",
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "args": args,
            "returncode": 124,
            "stdout": exc.stdout or "",
            "stderr": (exc.stderr or "") + f"\ntimeout after {timeout_sec:.1f}s",
        }
    except Exception as exc:
        return {"args": args, "returncode": 1, "stdout": "", "stderr": str(exc)}


def _parse_bool_from_build(info: str, key: str) -> str:
    match = re.search(rf"^\s*{re.escape(key)}:\s*(.+)$", info, flags=re.MULTILINE)
    return match.group(1).strip() if match else "unknown"


def _opencv_summary() -> dict[str, str]:
    import cv2

    info = cv2.getBuildInformation()
    return {
        "opencv_version": cv2.__version__,
        "gstreamer": _parse_bool_from_build(info, "GStreamer"),
        "v4l2": _parse_bool_from_build(info, "v4l/v4l2"),
        "ffmpeg": _parse_bool_from_build(info, "FFMPEG"),
        "opencl": _parse_bool_from_build(info, "OpenCL"),
        "parallel": _parse_bool_from_build(info, "Parallel framework"),
    }


def _tool_paths() -> dict[str, str | None]:
    tools = (
        "v4l2-ctl",
        "media-ctl",
        "gst-launch-1.0",
        "gst-inspect-1.0",
        "libcamera-hello",
        "rpicam-hello",
        "ffmpeg",
        "vainfo",
    )
    return {tool: shutil.which(tool) for tool in tools}


def _accel_devices() -> dict[str, bool]:
    paths = (
        "/dev/dri/renderD128",
        "/dev/dri/renderD129",
        "/dev/mpp_service",
        "/dev/rga",
        "/dev/video-dec0",
    )
    return {path: Path(path).exists() for path in paths}


def _gst_accel_plugins() -> list[str]:
    if shutil.which("gst-inspect-1.0") is None:
        return []
    result = _run_text(["gst-inspect-1.0"], timeout_sec=8.0)
    output = (result["stdout"] or "") + (result["stderr"] or "")
    return [
        line.strip()
        for line in output.splitlines()
        if re.search(r"(rockchipmpp|mppjpeg|v4l2src|jpegdec|mppvideodec)", line, re.I)
    ][:40]


def _v4l2_stream_test(device: str, width: int, height: int, fps: int, duration: float) -> dict[str, Any]:
    count = max(8, int(max(1, fps) * max(1.0, duration)))
    timeout_sec = max(10.0, duration + 8.0)
    result = _run_text(
        [
            "v4l2-ctl",
            "-d",
            device,
            f"--set-fmt-video=width={width},height={height},pixelformat=MJPG",
            f"--set-parm={fps}",
            "--stream-mmap=3",
            f"--stream-count={count}",
            "--stream-to=/dev/null",
        ],
        timeout_sec=timeout_sec,
    )
    output = ((result["stdout"] or "") + (result["stderr"] or "")).strip()
    samples = [float(value) for value in re.findall(r"([0-9]+(?:\.[0-9]+)?)\s+fps", output)]
    return {
        "requested_fps": fps,
        "returncode": result["returncode"],
        "fps_samples": samples,
        "last_fps": samples[-1] if samples else None,
        "tail": "\n".join(output.splitlines()[-8:]),
    }


def _opencv_capture_profile(
    device: str,
    width: int,
    height: int,
    fps: int,
    duration: float,
    mode: str,
) -> dict[str, Any]:
    config = CameraOpenConfig(
        source=device,
        candidates=(),
        width=width,
        height=height,
        fps=fps,
        fourcc="MJPG",
        backend="v4l2",
        buffer_size=1,
        warmup_frames=2,
        validation_frames=1,
        auto_discover=False,
    )
    started_open = time.perf_counter()
    result = open_camera_capture(config)
    open_ms = (time.perf_counter() - started_open) * 1000.0
    cap = result.capture
    frames = 0
    failures = 0
    shape: tuple[int, ...] | None = None
    started = time.perf_counter()
    try:
        while time.perf_counter() - started < max(0.5, duration):
            if mode == "grab":
                ok = cap.grab()
                frame = None
            else:
                ok, frame = cap.read()
            if ok:
                frames += 1
                if frame is not None:
                    shape = tuple(int(item) for item in frame.shape)
            else:
                failures += 1
                time.sleep(0.02)
    finally:
        cap.release()
    elapsed = time.perf_counter() - started
    return {
        "requested_fps": fps,
        "mode": mode,
        "source": result.source_label,
        "backend": result.backend_name,
        "actual_width": result.width,
        "actual_height": result.height,
        "actual_fps": result.fps,
        "open_ms": round(open_ms, 2),
        "frames": frames,
        "failures": failures,
        "elapsed_sec": round(elapsed, 3),
        "fps_est": round(frames / max(elapsed, 0.001), 2),
        "shape": shape,
    }


def _resolve_device(args: argparse.Namespace) -> str:
    if args.device:
        return args.device
    vision = _load_vision_config()
    if vision.get("camera_device"):
        return str(vision["camera_device"])
    sources = discover_linux_video_sources()
    if sources:
        return sources[0]
    raise SystemExit("No camera device configured or discovered; set --device or vision_api.camera_device.")


def _parse_fps_list(raw: str) -> list[int]:
    result: list[int] = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        value = int(item)
        if value not in result:
            result.append(value)
    return result or [3, 15, 20]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Profile Linux camera hardware without starting GUI or recognition APIs."
    )
    parser.add_argument("--device", help="Camera device, e.g. /dev/video65.")
    parser.add_argument("--width", type=int, default=640)
    parser.add_argument("--height", type=int, default=480)
    parser.add_argument("--fps-list", default="3,15,20")
    parser.add_argument("--duration", type=float, default=4.0)
    parser.add_argument("--skip-v4l2-stream", action="store_true")
    parser.add_argument("--skip-opencv", action="store_true")
    parser.add_argument("--exposure-test", action="store_true")
    parser.add_argument("--manual-exposure", type=int, default=166)
    args = parser.parse_args()

    device = _resolve_device(args)
    fps_list = _parse_fps_list(args.fps_list)
    model = _read_device_tree_model()
    is_raspberry_pi = "raspberry pi" in model.lower()

    report: dict[str, Any] = {
        "device": device,
        "width": args.width,
        "height": args.height,
        "duration_sec": args.duration,
        "board_model": model,
        "is_physical_raspberry_pi": is_raspberry_pi,
        "tools": _tool_paths(),
        "accel_devices": _accel_devices(),
        "opencv": _opencv_summary(),
        "discovered_sources": discover_linux_video_sources(),
        "light_controls": get_control_values(device),
        "light_controls_raw": list_controls(device),
        "gst_accel_plugins": _gst_accel_plugins(),
        "v4l2_stream_tests": [],
        "opencv_read_tests": [],
        "opencv_grab_tests": [],
        "manual_exposure_test": None,
    }

    if not args.skip_v4l2_stream and shutil.which("v4l2-ctl"):
        for fps in fps_list:
            report["v4l2_stream_tests"].append(
                _v4l2_stream_test(device, args.width, args.height, fps, args.duration)
            )

    if not args.skip_opencv:
        for fps in fps_list:
            report["opencv_read_tests"].append(
                _opencv_capture_profile(device, args.width, args.height, fps, args.duration, "read")
            )
            report["opencv_grab_tests"].append(
                _opencv_capture_profile(device, args.width, args.height, fps, args.duration, "grab")
            )

    if args.exposure_test:
        snapshot = get_control_values(device, DEFAULT_LIGHT_CONTROL_NAMES)
        try:
            set_control_values(
                device,
                {"auto_exposure": 1, "exposure_time_absolute": args.manual_exposure},
            )
            report["manual_exposure_test"] = {
                "controls": get_control_values(device, DEFAULT_LIGHT_CONTROL_NAMES),
                "read": _opencv_capture_profile(
                    device,
                    args.width,
                    args.height,
                    max(fps_list),
                    args.duration,
                    "read",
                ),
            }
        finally:
            restore_values = {
                name: value
                for name, value in snapshot.items()
                if name in DEFAULT_LIGHT_CONTROL_NAMES and name != "exposure_time_absolute"
            }
            set_control_values(device, restore_values)

    print("SUMMARY")
    print(f"device={device}")
    print(f"board_model={model or 'unknown'}")
    print(f"is_physical_raspberry_pi={is_raspberry_pi}")
    print(f"opencv_gstreamer={report['opencv']['gstreamer']}")
    print(f"opencv_v4l2={report['opencv']['v4l2']}")
    print(f"opencv_opencl={report['opencv']['opencl']}")
    if report["v4l2_stream_tests"]:
        print("v4l2_stream_last_fps=" + json.dumps(
            {item["requested_fps"]: item["last_fps"] for item in report["v4l2_stream_tests"]},
            ensure_ascii=False,
        ))
    if report["opencv_read_tests"]:
        print("opencv_read_fps=" + json.dumps(
            {item["requested_fps"]: item["fps_est"] for item in report["opencv_read_tests"]},
            ensure_ascii=False,
        ))
    if report["opencv_grab_tests"]:
        print("opencv_grab_fps=" + json.dumps(
            {item["requested_fps"]: item["fps_est"] for item in report["opencv_grab_tests"]},
            ensure_ascii=False,
        ))
    print("JSON")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
