from __future__ import annotations

from dataclasses import dataclass

import numpy as np


DEFAULT_SAMPLE_RATE = 16000
SILENCE_RMS_FLOOR = 0.0008
SILENCE_PEAK_FLOOR = 0.005
DEFAULT_CRY_MIN_RMS = 0.0015
DEFAULT_CRY_MIN_PEAK = 0.012
DEFAULT_CRY_WEAK_MIN_RMS = 0.0007
DEFAULT_CRY_WEAK_MIN_PEAK = 0.006
DEFAULT_CRY_MIN_ACTIVE_RATIO = 0.05
DEFAULT_CRY_MIN_BAND_RATIO = 0.35


@dataclass
class CrySoundDetectionResult:
    is_crying: bool
    confidence: float
    source: str
    duration_seconds: float
    rms: float
    peak: float
    active_ratio: float
    modulation_score: float
    cry_band_ratio: float

    def to_event_metadata(self) -> dict:
        return {
            "confidence": round(float(self.confidence), 3),
            "duration_seconds": round(float(self.duration_seconds), 2),
            "audio_source": self.source,
            "rms": round(float(self.rms), 4),
            "peak": round(float(self.peak), 4),
            "active_ratio": round(float(self.active_ratio), 3),
            "modulation_score": round(float(self.modulation_score), 3),
            "cry_band_ratio": round(float(self.cry_band_ratio), 3),
        }


@dataclass(frozen=True)
class CrySoundGateConfig:
    threshold: float = 0.46
    weak_threshold: float = 0.54
    min_rms: float = DEFAULT_CRY_MIN_RMS
    min_peak: float = DEFAULT_CRY_MIN_PEAK
    weak_min_rms: float = DEFAULT_CRY_WEAK_MIN_RMS
    weak_min_peak: float = DEFAULT_CRY_WEAK_MIN_PEAK
    min_active_ratio: float = DEFAULT_CRY_MIN_ACTIVE_RATIO
    min_band_ratio: float = DEFAULT_CRY_MIN_BAND_RATIO


@dataclass(frozen=True)
class CrySoundGateDecision:
    is_candidate: bool
    mode: str
    too_quiet: bool
    failed_gates: tuple[str, ...]


def evaluate_cry_sound_candidate(
    result: CrySoundDetectionResult,
    config: CrySoundGateConfig | None = None,
) -> CrySoundGateDecision:
    cfg = config or CrySoundGateConfig()
    normal_gates = {
        "confidence": result.confidence >= cfg.threshold,
        "duration": result.duration_seconds >= 1.0,
        "rms": result.rms >= cfg.min_rms,
        "peak": result.peak >= cfg.min_peak,
        "active": result.active_ratio >= cfg.min_active_ratio,
        "band": result.cry_band_ratio >= cfg.min_band_ratio,
    }
    weak_gates = {
        "weak_confidence": result.confidence >= cfg.weak_threshold,
        "duration": result.duration_seconds >= 1.0,
        "weak_rms": result.rms >= cfg.weak_min_rms,
        "weak_peak": result.peak >= cfg.weak_min_peak,
        "active": result.active_ratio >= cfg.min_active_ratio,
        "strong_band": result.cry_band_ratio >= max(0.55, cfg.min_band_ratio),
    }
    if all(normal_gates.values()):
        return CrySoundGateDecision(True, "normal", False, ())
    if all(weak_gates.values()):
        return CrySoundGateDecision(True, "weak", False, ())

    too_quiet = result.rms < cfg.weak_min_rms or result.peak < cfg.weak_min_peak
    failed = tuple(name for name, ok in normal_gates.items() if not ok)
    return CrySoundGateDecision(False, "", too_quiet, failed)


def _to_mono_float(audio: np.ndarray) -> np.ndarray:
    x = np.asarray(audio, dtype=np.float32)
    if x.ndim == 2:
        x = np.mean(x, axis=1)
    x = x.flatten()
    x = x[np.isfinite(x)]
    if x.size == 0:
        return np.zeros((0,), dtype=np.float32)
    peak = float(np.max(np.abs(x)))
    if peak > 1.0:
        x = x / peak
    return np.clip(x, -1.0, 1.0).astype(np.float32, copy=False)


def _resample_linear(audio: np.ndarray, source_rate: int, target_rate: int = DEFAULT_SAMPLE_RATE) -> np.ndarray:
    x = _to_mono_float(audio)
    if x.size == 0 or int(source_rate) == int(target_rate):
        return x
    duration = x.size / float(source_rate)
    target_size = max(1, int(duration * target_rate))
    old_axis = np.linspace(0.0, duration, num=x.size, endpoint=False)
    new_axis = np.linspace(0.0, duration, num=target_size, endpoint=False)
    return np.interp(new_axis, old_axis, x).astype(np.float32)


def detect_cry_sound(
    audio: np.ndarray,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    source: str = "audio",
) -> CrySoundDetectionResult:
    x = _resample_linear(audio, int(sample_rate), DEFAULT_SAMPLE_RATE)
    duration = x.size / float(DEFAULT_SAMPLE_RATE) if x.size else 0.0
    if x.size == 0:
        return CrySoundDetectionResult(False, 0.0, source, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    rms = float(np.sqrt(np.mean(x * x) + 1e-8))
    peak = float(np.max(np.abs(x)))
    if rms < SILENCE_RMS_FLOOR and peak < SILENCE_PEAK_FLOOR:
        return CrySoundDetectionResult(False, 0.0, source, duration, rms, peak, 0.0, 0.0, 0.0)

    y = x / peak if peak > 0 else x

    frame = int(DEFAULT_SAMPLE_RATE * 0.05)
    hop = int(DEFAULT_SAMPLE_RATE * 0.025)
    frame_rms = []
    cry_band_ratios = []
    for start in range(0, max(1, y.size - frame + 1), hop):
        chunk = y[start:start + frame]
        if chunk.size < frame:
            break
        rr = float(np.sqrt(np.mean(chunk * chunk) + 1e-8))
        frame_rms.append(rr)
        if rr < 0.04:
            continue
        spectrum = np.abs(np.fft.rfft(chunk * np.hanning(chunk.size)))
        freqs = np.fft.rfftfreq(chunk.size, 1.0 / DEFAULT_SAMPLE_RATE)
        total = float(np.sum(spectrum) + 1e-8)
        cry_band = float(np.sum(spectrum[(freqs >= 350.0) & (freqs <= 2200.0)]))
        cry_band_ratios.append(cry_band / total)

    if not frame_rms:
        return CrySoundDetectionResult(False, 0.0, source, duration, rms, peak, 0.0, 0.0, 0.0)

    rms_arr = np.asarray(frame_rms, dtype=np.float32)
    active_threshold = max(0.05, float(np.max(rms_arr)) * 0.2)
    active = rms_arr > active_threshold
    active_ratio = float(np.mean(active))
    if np.any(active):
        active_rms = rms_arr[active]
        modulation_score = float(np.std(active_rms) / (float(np.mean(active_rms)) + 1e-6))
    else:
        modulation_score = 0.0
    modulation_score = max(0.0, min(1.0, modulation_score))

    cry_band_ratio = float(np.mean(cry_band_ratios)) if cry_band_ratios else 0.0
    duration_score = max(0.0, min(1.0, (duration - 0.6) / 1.8))
    rms_score = max(0.0, min(1.0, rms / 0.12))
    active_score = max(0.0, min(1.0, active_ratio / 0.45))
    band_score = max(0.0, min(1.0, (cry_band_ratio - 0.25) / 0.45))

    confidence = (
        0.24 * duration_score
        + 0.22 * rms_score
        + 0.22 * active_score
        + 0.20 * band_score
        + 0.12 * modulation_score
    )
    confidence = max(0.0, min(0.99, float(confidence)))
    candidate = CrySoundDetectionResult(
        is_crying=False,
        confidence=confidence,
        source=source,
        duration_seconds=duration,
        rms=rms,
        peak=peak,
        active_ratio=active_ratio,
        modulation_score=modulation_score,
        cry_band_ratio=cry_band_ratio,
    )
    decision = evaluate_cry_sound_candidate(candidate)
    return CrySoundDetectionResult(
        is_crying=decision.is_candidate,
        confidence=confidence,
        source=source,
        duration_seconds=duration,
        rms=rms,
        peak=peak,
        active_ratio=active_ratio,
        modulation_score=modulation_score,
        cry_band_ratio=cry_band_ratio,
    )
