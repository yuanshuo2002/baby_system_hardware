# -*- coding: utf-8 -*-
"""State-aware upload policy for local mmWave radar snapshots.

The serial reader may produce high-frequency sensor snapshots. This module keeps
raw sampling local, confirms semantic state with a small sliding window, and
only lets database-bound uploads pass when they carry state value: state changes,
risk signals, or low-rate heartbeats.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Mapping


LogCallback = Callable[[str], None]

STATE_LABELS = {
    "unknown": "未知",
    "absent": "无人",
    "awake": "清醒",
    "sleeping": "睡眠",
    "active": "活动",
    "leave_bed": "离床",
    "no_breath": "无呼吸",
    "abnormal_breath": "呼吸异常",
    "abnormal_heart_rate": "心率异常",
    "high_activity": "异常活动",
}
RISK_STATES = {"leave_bed", "no_breath", "abnormal_breath", "abnormal_heart_rate", "high_activity"}


@dataclass(frozen=True)
class MmWaveStateConfig:
    window_sec: float = 15.0
    sleep_confirm_sec: float = 10.0
    absence_confirm_sec: float = 5.0
    awake_confirm_sec: float = 3.0
    active_confirm_sec: float = 3.0
    risk_confirm_sec: float = 0.0
    min_confidence: float = 0.55
    movement_sleep_max: int = 15
    movement_active_threshold: int = 70
    movement_risk_threshold: int = 90
    heart_rate_low: int = 50
    heart_rate_high: int = 180
    trust_bed_status: bool = False

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any] | None) -> "MmWaveStateConfig":
        data = mapping or {}
        state_cfg = data.get("state", {}) if isinstance(data.get("state"), Mapping) else {}
        merged = {**data, **state_cfg}
        return cls(
            window_sec=_to_float(merged.get("window_sec"), cls.window_sec),
            sleep_confirm_sec=_to_float(merged.get("sleep_confirm_sec"), cls.sleep_confirm_sec),
            absence_confirm_sec=_to_float(merged.get("absence_confirm_sec"), cls.absence_confirm_sec),
            awake_confirm_sec=_to_float(merged.get("awake_confirm_sec"), cls.awake_confirm_sec),
            active_confirm_sec=_to_float(merged.get("active_confirm_sec"), cls.active_confirm_sec),
            risk_confirm_sec=_to_float(merged.get("risk_confirm_sec"), cls.risk_confirm_sec),
            min_confidence=_to_float(merged.get("min_confidence"), cls.min_confidence),
            movement_sleep_max=_to_int(merged.get("movement_sleep_max"), cls.movement_sleep_max),
            movement_active_threshold=_to_int(merged.get("movement_active_threshold"), cls.movement_active_threshold),
            movement_risk_threshold=_to_int(merged.get("movement_risk_threshold"), cls.movement_risk_threshold),
            heart_rate_low=_to_int(merged.get("heart_rate_low"), cls.heart_rate_low),
            heart_rate_high=_to_int(merged.get("heart_rate_high"), cls.heart_rate_high),
            trust_bed_status=_to_bool(merged.get("trust_bed_status"), cls.trust_bed_status),
        )


@dataclass(frozen=True)
class MmWaveStateCandidate:
    state_id: str
    label: str
    confidence: float
    reason: str
    is_risk: bool = False


@dataclass(frozen=True)
class MmWaveStateEvent:
    event_type: str
    previous_state_id: str
    state_id: str
    state_label: str
    started_at: str
    confirmed_at: str
    confidence: float
    reason: str
    source: str = "mmwave"
    summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_type": self.event_type,
            "previous_state_id": self.previous_state_id,
            "state_id": self.state_id,
            "state_label": self.state_label,
            "started_at": self.started_at,
            "confirmed_at": self.confirmed_at,
            "confidence": round(float(self.confidence), 3),
            "reason": self.reason,
            "source": self.source,
            "summary": self.summary,
        }


@dataclass(frozen=True)
class MmWaveStateResult:
    timestamp: float
    snapshot: dict[str, Any]
    candidate: MmWaveStateCandidate
    confirmed_state_id: str
    confirmed_state_label: str
    confidence: float
    changed: bool = False
    event: MmWaveStateEvent | None = None
    window_size: int = 0


@dataclass(frozen=True)
class MmWaveMemoryEventConfig:
    enabled: bool = True

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any] | None) -> "MmWaveMemoryEventConfig":
        data = mapping or {}
        memory_cfg = data.get("memory_event", {}) if isinstance(data.get("memory_event"), Mapping) else {}
        return cls(enabled=_to_bool(memory_cfg.get("enabled", data.get("memory_event_enabled")), cls.enabled))


@dataclass(frozen=True)
class MmWaveUploadPolicyConfig:
    enabled: bool = True
    stable_upload_interval_sec: float = 60.0
    risk_upload_interval_sec: float = 5.0
    unknown_upload_interval_sec: float = 300.0
    log_decisions: bool = True

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any] | None) -> "MmWaveUploadPolicyConfig":
        data = mapping or {}
        upload_cfg = data.get("upload", {}) if isinstance(data.get("upload"), Mapping) else {}
        merged = {**data, **upload_cfg}
        return cls(
            enabled=_to_bool(merged.get("enabled"), cls.enabled),
            stable_upload_interval_sec=_to_float(
                merged.get("stable_upload_interval_sec"), cls.stable_upload_interval_sec
            ),
            risk_upload_interval_sec=_to_float(merged.get("risk_upload_interval_sec"), cls.risk_upload_interval_sec),
            unknown_upload_interval_sec=_to_float(
                merged.get("unknown_upload_interval_sec"), cls.unknown_upload_interval_sec
            ),
            log_decisions=_to_bool(merged.get("log_decisions"), cls.log_decisions),
        )


@dataclass(frozen=True)
class MmWaveUploadDecision:
    should_upload: bool
    reason: str
    upload_data: dict[str, Any] = field(default_factory=dict)
    memory_event: dict[str, Any] | None = None


class MmWaveStateService:
    """Confirms semantic mmWave state with sliding-window debouncing."""

    def __init__(self, config: MmWaveStateConfig | None = None):
        self.config = config or MmWaveStateConfig()
        self._lock = threading.RLock()
        self._window: Deque[tuple[float, MmWaveStateCandidate]] = deque()
        self._confirmed_state_id = "unknown"
        self._confirmed_confidence = 0.0

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any] | None) -> "MmWaveStateService":
        return cls(MmWaveStateConfig.from_mapping(mapping))

    def update(self, data: Mapping[str, Any] | Any) -> MmWaveStateResult:
        snapshot = _to_snapshot(data)
        timestamp = _timestamp_to_float(snapshot.get("timestamp"))
        candidate = self._classify(snapshot)

        with self._lock:
            self._window.append((timestamp, candidate))
            self._prune(timestamp)
            changed = False
            event = None

            if candidate.confidence >= self.config.min_confidence:
                required_sec = self._confirm_seconds(candidate.state_id)
                duration_sec = self._candidate_duration(candidate.state_id, timestamp)
                if duration_sec >= required_sec and candidate.state_id != self._confirmed_state_id:
                    previous = self._confirmed_state_id
                    self._confirmed_state_id = candidate.state_id
                    self._confirmed_confidence = candidate.confidence
                    changed = True
                    event = self._build_event(previous, candidate, timestamp, duration_sec)
                elif candidate.state_id == self._confirmed_state_id:
                    self._confirmed_confidence = max(self._confirmed_confidence, candidate.confidence)

            confirmed_state_id = self._confirmed_state_id
            confidence = self._confirmed_confidence if confirmed_state_id != "unknown" else candidate.confidence
            window_size = len(self._window)

        return MmWaveStateResult(
            timestamp=timestamp,
            snapshot=snapshot,
            candidate=candidate,
            confirmed_state_id=confirmed_state_id,
            confirmed_state_label=STATE_LABELS.get(confirmed_state_id, confirmed_state_id),
            confidence=confidence,
            changed=changed,
            event=event,
            window_size=window_size,
        )

    def _classify(self, data: Mapping[str, Any]) -> MmWaveStateCandidate:
        if _to_bool(data.get("is_historical"), False):
            return _candidate("unknown", 0.2, "historical_sample")
        if data.get("system_initialized") is False:
            return _candidate("unknown", 0.2, "radar_not_ready")

        presence = _to_optional_int(data.get("presence"))
        motion_status = _to_optional_int(data.get("motion_status"))
        movement = _to_optional_int(data.get("movement")) or 0
        breath_status = _to_optional_int(data.get("breath_status"))
        breath_rate = _to_optional_int(data.get("breath_rate")) or 0
        heart_rate = _to_optional_int(data.get("heart_rate")) or 0
        distance = _to_optional_int(data.get("distance")) or 0

        has_live_measurement = (
            presence == 1
            or breath_rate > 0
            or heart_rate > 0
            or distance > 0
        )
        if data.get("radar_in_range") is False and not has_live_measurement:
            return _candidate("unknown", 0.2, "radar_not_ready")

        if presence == 0:
            return _candidate("absent", 0.95, "presence=0")
        if presence != 1:
            return _candidate("unknown", 0.3, "presence_unknown")

        if breath_status == 4:
            return _candidate("no_breath", 0.98, "breath_status=4", True)
        if breath_status in {2, 3}:
            return _candidate("abnormal_breath", 0.9, f"breath_status={breath_status}", True)
        if heart_rate > 0 and (heart_rate < self.config.heart_rate_low or heart_rate > self.config.heart_rate_high):
            return _candidate("abnormal_heart_rate", 0.88, f"heart_rate={heart_rate}", True)
        if motion_status == 2 and movement >= self.config.movement_risk_threshold:
            return _candidate("high_activity", 0.86, f"motion_status=2 movement={movement}", True)

        if self._has_trusted_leave_bed(data):
            return _candidate("leave_bed", 0.82, "trusted_bed_status=0", True)
        if motion_status == 2 or movement >= self.config.movement_active_threshold:
            return _candidate("active", 0.82, f"motion_status={motion_status} movement={movement}")
        if self._has_sleep_evidence(data, motion_status, movement, breath_rate, heart_rate):
            return _candidate("sleeping", 0.74, "stable_presence_low_movement_vitals")
        return _candidate("awake", 0.62, "presence=1")

    def _has_sleep_evidence(
        self,
        data: Mapping[str, Any],
        motion_status: int | None,
        movement: int,
        breath_rate: int,
        heart_rate: int,
    ) -> bool:
        if _to_bool(data.get("sleep_data_seen"), False):
            sleep_status = _to_optional_int(data.get("sleep_status"))
            if sleep_status in {0, 1}:
                return True
        return (
            motion_status in {0, 1, None}
            and movement <= self.config.movement_sleep_max
            and breath_rate > 0
            and heart_rate > 0
        )

    def _has_trusted_leave_bed(self, data: Mapping[str, Any]) -> bool:
        if not self.config.trust_bed_status:
            return False
        return _to_bool(data.get("sleep_data_seen"), False) and _to_optional_int(data.get("bed_status")) == 0

    def _confirm_seconds(self, state_id: str) -> float:
        if state_id in RISK_STATES:
            return max(0.0, self.config.risk_confirm_sec)
        if state_id == "sleeping":
            return max(0.0, self.config.sleep_confirm_sec)
        if state_id == "absent":
            return max(0.0, self.config.absence_confirm_sec)
        if state_id == "active":
            return max(0.0, self.config.active_confirm_sec)
        if state_id == "awake":
            return max(0.0, self.config.awake_confirm_sec)
        return 0.0

    def _candidate_duration(self, state_id: str, now_ts: float) -> float:
        earliest = now_ts
        for sample_ts, candidate in reversed(self._window):
            if candidate.state_id != state_id:
                break
            earliest = sample_ts
        return max(0.0, now_ts - earliest)

    def _prune(self, now_ts: float) -> None:
        cutoff = now_ts - max(1.0, self.config.window_sec)
        while self._window and self._window[0][0] < cutoff:
            self._window.popleft()

    def _build_event(
        self,
        previous_state_id: str,
        candidate: MmWaveStateCandidate,
        confirmed_ts: float,
        duration_sec: float,
    ) -> MmWaveStateEvent:
        started_ts = confirmed_ts - max(0.0, duration_sec)
        label = STATE_LABELS.get(candidate.state_id, candidate.state_id)
        return MmWaveStateEvent(
            event_type="state_changed",
            previous_state_id=previous_state_id,
            state_id=candidate.state_id,
            state_label=label,
            started_at=_format_ts(started_ts),
            confirmed_at=_format_ts(confirmed_ts),
            confidence=candidate.confidence,
            reason=candidate.reason,
            summary=f"毫米波雷达确认状态：{label}",
        )


class MmWaveMemoryEventService:
    """Builds semantic events for later memory ingestion without writing raw streams."""

    def __init__(self, config: MmWaveMemoryEventConfig | None = None, log_callback: LogCallback | None = None):
        self.config = config or MmWaveMemoryEventConfig()
        self.log_callback = log_callback
        self._last_event_signature = ""

    @classmethod
    def from_mapping(
        cls,
        mapping: Mapping[str, Any] | None,
        log_callback: LogCallback | None = None,
    ) -> "MmWaveMemoryEventService":
        return cls(MmWaveMemoryEventConfig.from_mapping(mapping), log_callback=log_callback)

    def build_event(self, result: MmWaveStateResult) -> dict[str, Any] | None:
        if not self.config.enabled or result.event is None:
            return None
        event = result.event.to_dict()
        signature = f"{event.get('event_type')}:{event.get('state_id')}:{event.get('confirmed_at')}"
        if signature != self._last_event_signature:
            self._last_event_signature = signature
            self._log(f"语义事件已生成: {event.get('summary')} confidence={event.get('confidence')}")
        return event

    def _log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(f"[MmWaveMemory] {message}")


class MmWaveUploadPolicyService:
    """Decides which mmWave snapshots are allowed to hit database-bound upload."""

    def __init__(self, config: MmWaveUploadPolicyConfig | None = None, log_callback: LogCallback | None = None):
        self.config = config or MmWaveUploadPolicyConfig()
        self.log_callback = log_callback
        self._lock = threading.RLock()
        self._last_stable_upload_at = 0.0
        self._last_risk_upload_at = 0.0
        self._last_unknown_upload_at = 0.0
        self._last_logged_reason = ""

    @classmethod
    def from_mapping(
        cls,
        mapping: Mapping[str, Any] | None,
        log_callback: LogCallback | None = None,
    ) -> "MmWaveUploadPolicyService":
        return cls(MmWaveUploadPolicyConfig.from_mapping(mapping), log_callback=log_callback)

    def decide(
        self,
        snapshot: Mapping[str, Any],
        state_result: MmWaveStateResult,
        memory_event: Mapping[str, Any] | None = None,
    ) -> MmWaveUploadDecision:
        now_ts = state_result.timestamp
        if not self.config.enabled:
            return MmWaveUploadDecision(True, "policy_disabled", dict(snapshot), dict(memory_event) if memory_event else None)

        with self._lock:
            if memory_event:
                self._last_stable_upload_at = now_ts
                if state_result.candidate.is_risk:
                    self._last_risk_upload_at = now_ts
                data = self._enrich(snapshot, state_result, "state_change", memory_event)
                self._log_decision("state_change", state_result)
                return MmWaveUploadDecision(True, "state_change", data, dict(memory_event))

            if state_result.candidate.is_risk:
                if self._last_risk_upload_at <= 0 or now_ts - self._last_risk_upload_at >= self.config.risk_upload_interval_sec:
                    self._last_risk_upload_at = now_ts
                    data = self._enrich(snapshot, state_result, "risk_signal", None)
                    self._log_decision("risk_signal", state_result)
                    return MmWaveUploadDecision(True, "risk_signal", data, None)
                return MmWaveUploadDecision(False, "risk_cooldown")

            if state_result.confirmed_state_id != "unknown":
                if self._last_stable_upload_at <= 0 or now_ts - self._last_stable_upload_at >= self.config.stable_upload_interval_sec:
                    self._last_stable_upload_at = now_ts
                    data = self._enrich(snapshot, state_result, "stable_heartbeat", None)
                    self._log_decision("stable_heartbeat", state_result)
                    return MmWaveUploadDecision(True, "stable_heartbeat", data, None)
                return MmWaveUploadDecision(False, "stable_throttled")

            if self._last_unknown_upload_at <= 0:
                self._last_unknown_upload_at = now_ts
                return MmWaveUploadDecision(False, "unknown_initial_suppressed")
            if now_ts - self._last_unknown_upload_at >= self.config.unknown_upload_interval_sec:
                self._last_unknown_upload_at = now_ts
                data = self._enrich(snapshot, state_result, "unknown_heartbeat", None)
                self._log_decision("unknown_heartbeat", state_result)
                return MmWaveUploadDecision(True, "unknown_heartbeat", data, None)
            return MmWaveUploadDecision(False, "unknown_throttled")

    def _enrich(
        self,
        snapshot: Mapping[str, Any],
        result: MmWaveStateResult,
        upload_reason: str,
        memory_event: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        state_id = result.candidate.state_id if result.candidate.is_risk else result.confirmed_state_id
        if state_id == "unknown":
            state_id = result.candidate.state_id
        label = STATE_LABELS.get(state_id, state_id)
        data = dict(snapshot)
        data["pose_status"] = state_id
        data["mmwave_state"] = state_id
        data["mmwave_state_label"] = label
        data["mmwave_state_confidence"] = round(float(result.confidence), 3)
        data["mmwave_upload_reason"] = upload_reason
        if memory_event:
            data["mmwave_event"] = dict(memory_event)
        return data

    def _log_decision(self, reason: str, result: MmWaveStateResult) -> None:
        if not self.config.log_decisions:
            return
        signature = f"{reason}:{result.confirmed_state_id}:{result.candidate.state_id}"
        if signature == self._last_logged_reason and reason not in {"state_change", "risk_signal"}:
            return
        self._last_logged_reason = signature
        self._log(
            f"允许上传: reason={reason} state={result.confirmed_state_id} "
            f"candidate={result.candidate.state_id} confidence={result.confidence:.2f}"
        )

    def _log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(f"[MmWaveUploadPolicy] {message}")


def _candidate(state_id: str, confidence: float, reason: str, is_risk: bool | None = None) -> MmWaveStateCandidate:
    return MmWaveStateCandidate(
        state_id=state_id,
        label=STATE_LABELS.get(state_id, state_id),
        confidence=max(0.0, min(1.0, float(confidence))),
        reason=reason,
        is_risk=state_id in RISK_STATES if is_risk is None else bool(is_risk),
    )


def _to_snapshot(data: Mapping[str, Any] | Any) -> dict[str, Any]:
    if hasattr(data, "to_dict"):
        data = data.to_dict()
    if isinstance(data, Mapping):
        return dict(data)
    return {}


def _timestamp_to_float(value: Any) -> float:
    if isinstance(value, (int, float)) and value > 0:
        return float(value)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.timestamp()
        except ValueError:
            pass
    return time.time()


def _format_ts(timestamp: float) -> str:
    return dt.datetime.fromtimestamp(float(timestamp)).strftime("%Y-%m-%d %H:%M:%S")


def _to_optional_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any, default: int) -> int:
    parsed = _to_optional_int(value)
    return default if parsed is None else parsed


def _to_float(value: Any, default: float) -> float:
    if value is None or value == "":
        return float(default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _to_bool(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return bool(default)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on", "enabled", "是", "启用"}:
            return True
        if normalized in {"0", "false", "no", "off", "disabled", "否", "关闭"}:
            return False
    return bool(default)
