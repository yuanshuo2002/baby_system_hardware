from __future__ import annotations

import time
from dataclasses import dataclass
from threading import Lock


@dataclass(frozen=True)
class RecognitionGateConfig:
    min_interval_sec: float = 0.0
    error_backoff_initial_sec: float = 0.0
    error_backoff_max_sec: float = 8.0


class RecognitionRequestGate:
    """Rate gate for external vision API requests.

    This only controls how often frames are sent to the action-recognition API.
    State debouncing remains in VideoAgent so recognition can be near real-time
    without repeatedly dispatching the same baby state.
    """

    def __init__(self, config: RecognitionGateConfig | None = None):
        self.config = config or RecognitionGateConfig()
        self._lock = Lock()
        self._busy = False
        self._last_started_at = 0.0
        self._backoff_until = 0.0
        self._consecutive_failures = 0

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    def try_acquire(self, now: float | None = None) -> bool:
        now = time.time() if now is None else float(now)
        with self._lock:
            if self._busy:
                return False
            if now < self._backoff_until:
                return False
            min_interval = max(0.0, float(self.config.min_interval_sec))
            if min_interval and now - self._last_started_at < min_interval:
                return False
            self._busy = True
            self._last_started_at = now
            return True

    def release(self) -> None:
        with self._lock:
            self._busy = False

    def record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0
            self._backoff_until = 0.0

    def record_failure(self, now: float | None = None) -> float:
        now = time.time() if now is None else float(now)
        with self._lock:
            self._consecutive_failures += 1
            initial = max(0.0, float(self.config.error_backoff_initial_sec))
            max_backoff = max(0.0, float(self.config.error_backoff_max_sec))
            if initial <= 0 or max_backoff <= 0:
                self._backoff_until = 0.0
                return 0.0
            backoff = min(max_backoff, initial * (2 ** (self._consecutive_failures - 1)))
            self._backoff_until = now + backoff
            return backoff
