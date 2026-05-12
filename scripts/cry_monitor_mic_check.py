from __future__ import annotations

import argparse
import sys
import time
import wave
from pathlib import Path

import numpy as np
from pvrecorder import PvRecorder

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.cry_sound_detector import (
    DEFAULT_SAMPLE_RATE,
    CrySoundGateConfig,
    detect_cry_sound,
    evaluate_cry_sound_candidate,
)


def list_devices() -> int:
    devices = PvRecorder.get_available_devices()
    if not devices:
        print("No PvRecorder input devices found.")
        return 1
    for index, name in enumerate(devices):
        print(f"{index}: {name}")
    print("-1: system default input device")
    return 0


def save_wav(path: Path, pcm_i16: np.ndarray) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(DEFAULT_SAMPLE_RATE)
        wav.writeframes(pcm_i16.astype(np.int16, copy=False).tobytes())


def capture_audio(seconds: float, device_index: int, frame_length: int) -> np.ndarray:
    recorder = PvRecorder(device_index=device_index, frame_length=frame_length)
    frames: list[np.ndarray] = []
    deadline = time.time() + max(0.5, float(seconds))
    try:
        recorder.start()
        while time.time() < deadline:
            frames.append(np.asarray(recorder.read(), dtype=np.int16))
    finally:
        try:
            recorder.stop()
        finally:
            recorder.delete()
    if not frames:
        return np.zeros((0,), dtype=np.int16)
    return np.concatenate(frames)


def _score_audio(audio: np.ndarray, args: argparse.Namespace) -> tuple[bool, object, dict[str, bool]]:
    result = detect_cry_sound(audio, DEFAULT_SAMPLE_RATE, source="mic_check")
    gate_config = CrySoundGateConfig(
        threshold=args.threshold,
        weak_threshold=args.weak_threshold,
        min_rms=args.min_rms,
        min_peak=args.min_peak,
        weak_min_rms=args.weak_min_rms,
        weak_min_peak=args.weak_min_peak,
        min_active_ratio=args.min_active,
        min_band_ratio=args.min_band,
    )
    decision = evaluate_cry_sound_candidate(result, gate_config)
    gates = {
        "confidence": result.confidence >= args.threshold,
        "weak_confidence": result.confidence >= args.weak_threshold,
        "rms": result.rms >= args.min_rms,
        "peak": result.peak >= args.min_peak,
        "weak_rms": result.rms >= args.weak_min_rms,
        "weak_peak": result.peak >= args.weak_min_peak,
        "active": result.active_ratio >= args.min_active,
        "band": result.cry_band_ratio >= args.min_band,
    }
    return decision.is_candidate, result, gates


def _print_result(prefix: str, passed: bool, result, gates: dict[str, bool], args: argparse.Namespace) -> None:
    print(
        f"{prefix} "
        f"passed={passed} confidence={result.confidence:.3f} "
        f"rms={result.rms:.4f} peak={result.peak:.4f} "
        f"active={result.active_ratio:.3f} band={result.cry_band_ratio:.3f} "
        f"duration={result.duration_seconds:.2f}s"
    )
    if result.rms < args.weak_min_rms or result.peak < args.weak_min_peak:
        print(
            f"{prefix} diagnosis: input level is too low for this segment; "
            "increase speaker volume or move the speaker closer."
        )
    elif not passed:
        failed = ", ".join(name for name, ok in gates.items() if not ok)
        print(f"{prefix} diagnosis: microphone input is present, but failed gates: {failed}.")
    else:
        print(f"{prefix} diagnosis: baby-cry detection path is ready for this segment.")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Capture the same microphone input used by the app and score baby-cry detection."
    )
    parser.add_argument("--list-devices", action="store_true", help="List available PvRecorder input devices.")
    parser.add_argument("--device-index", type=int, default=-1, help="PvRecorder device index. Default: -1.")
    parser.add_argument("--seconds", type=float, default=6.0, help="Capture duration in seconds.")
    parser.add_argument("--frame-length", type=int, default=512, help="PvRecorder frame length.")
    parser.add_argument("--threshold", type=float, default=0.46, help="Cry confidence threshold.")
    parser.add_argument("--weak-threshold", type=float, default=0.54, help="Cry threshold for quieter but clearer cry-band audio.")
    parser.add_argument("--min-rms", type=float, default=0.0015, help="Minimum RMS gate.")
    parser.add_argument("--min-peak", type=float, default=0.012, help="Minimum peak gate.")
    parser.add_argument("--weak-min-rms", type=float, default=0.0007, help="Lower RMS gate for quieter cry-band audio.")
    parser.add_argument("--weak-min-peak", type=float, default=0.006, help="Lower peak gate for quieter cry-band audio.")
    parser.add_argument("--min-active", type=float, default=0.05, help="Minimum active-frame ratio gate.")
    parser.add_argument("--min-band", type=float, default=0.35, help="Minimum cry-band ratio gate.")
    parser.add_argument("--segment-sec", type=float, default=0.0, help="Print segmented results using this window size.")
    parser.add_argument("--save", type=Path, default=None, help="Optional path to save captured WAV.")
    args = parser.parse_args()

    if args.list_devices:
        return list_devices()

    print(
        "Start playing a real baby-cry audio near the microphone now. "
        f"Capturing {args.seconds:.1f}s from device {args.device_index}..."
    )
    pcm_i16 = capture_audio(args.seconds, args.device_index, args.frame_length)
    audio = pcm_i16.astype(np.float32) / 32768.0 if pcm_i16.size else np.zeros((0,), dtype=np.float32)
    if args.save:
        save_wav(args.save, pcm_i16)
        print(f"Saved capture: {args.save}")

    passed, result, gates = _score_audio(audio, args)
    _print_result("result", passed, result, gates, args)

    segment_passes = 0
    if args.segment_sec and args.segment_sec > 0:
        segment_size = max(1, int(DEFAULT_SAMPLE_RATE * args.segment_sec))
        for idx, start in enumerate(range(0, audio.size, segment_size), start=1):
            segment = audio[start:start + segment_size]
            if segment.size < int(DEFAULT_SAMPLE_RATE * 0.8):
                continue
            seg_passed, seg_result, seg_gates = _score_audio(segment, args)
            if seg_passed:
                segment_passes += 1
            _print_result(f"segment#{idx}", seg_passed, seg_result, seg_gates, args)

    if result.rms < args.weak_min_rms or result.peak < args.weak_min_peak:
        return 2
    if not passed:
        if segment_passes > 0:
            print(f"diagnosis: whole capture failed, but {segment_passes} segment(s) passed.")
            return 0
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
