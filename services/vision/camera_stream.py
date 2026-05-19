from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable

import cv2

from .camera_device import CameraOpenConfig, CameraOpenResult, open_camera_capture


LogFunc = Callable[[str], None]


@dataclass(frozen=True)
class LatestFrameStats:
    frames_read: int
    read_failures: int
    last_frame_at: float
    started_at: float

    @property
    def fps(self) -> float:
        elapsed = max(0.001, time.time() - self.started_at)
        return self.frames_read / elapsed


class LatestFrameVideoStream:
    """Read camera frames in one thread and expose only the newest frame."""

    def __init__(
        self,
        result: CameraOpenResult,
        *,
        read_sleep_sec: float = 0.005,
        max_consecutive_failures: int = 90,
        log: LogFunc | None = None,
    ) -> None:
        self.result = result
        self._capture = result.capture
        self._read_sleep_sec = max(0.0, float(read_sleep_sec))
        self._max_consecutive_failures = max(1, int(max_consecutive_failures))
        self._log = log
        self._frame = None
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_at = time.time()
        self._last_frame_at = 0.0
        self._frames_read = 0
        self._read_failures = 0
        self._consecutive_failures = 0

    @classmethod
    def open(
        cls,
        config: CameraOpenConfig,
        *,
        log: LogFunc | None = None,
        read_sleep_sec: float = 0.005,
    ) -> "LatestFrameVideoStream":
        return cls(
            open_camera_capture(config, log=log),
            read_sleep_sec=read_sleep_sec,
            log=log,
        )

    def start(self) -> "LatestFrameVideoStream":
        if self._thread and self._thread.is_alive():
            return self
        self._stop_event.clear()
        self._started_at = time.time()
        self._thread = threading.Thread(
            target=self._read_loop,
            daemon=True,
            name="LatestFrameVideoStream",
        )
        self._thread.start()
        return self

    def read(self, *, copy: bool = True, wait_timeout_sec: float = 0.0):
        deadline = time.monotonic() + max(0.0, wait_timeout_sec)
        with self._condition:
            while self._frame is None and not self._stop_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(timeout=remaining)
            if self._frame is None:
                return None
            return self._frame.copy() if copy else self._frame

    def stop(self, *, join_timeout_sec: float = 0.8) -> None:
        self._stop_event.set()
        with self._condition:
            self._condition.notify_all()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=max(0.0, join_timeout_sec))
        try:
            self._capture.release()
        except Exception:
            pass

    def is_opened(self) -> bool:
        try:
            return bool(self._capture and self._capture.isOpened())
        except Exception:
            return False

    def is_running(self) -> bool:
        thread = self._thread
        return bool(thread and thread.is_alive() and not self._stop_event.is_set())

    def stats(self) -> LatestFrameStats:
        with self._lock:
            return LatestFrameStats(
                frames_read=self._frames_read,
                read_failures=self._read_failures,
                last_frame_at=self._last_frame_at,
                started_at=self._started_at,
            )

    def _read_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                ok, frame = self._capture.read()
            except Exception:
                ok, frame = False, None

            if ok and frame is not None:
                with self._condition:
                    self._frame = frame
                    self._frames_read += 1
                    self._consecutive_failures = 0
                    self._last_frame_at = time.time()
                    self._condition.notify_all()
            else:
                self._read_failures += 1
                self._consecutive_failures += 1
                if self._consecutive_failures >= self._max_consecutive_failures:
                    if self._log:
                        self._log("[摄像头] 异步采集连续读帧失败，停止视频流")
                    self._stop_event.set()
                    break
                time.sleep(0.03)
                continue

            if self._read_sleep_sec:
                time.sleep(self._read_sleep_sec)
