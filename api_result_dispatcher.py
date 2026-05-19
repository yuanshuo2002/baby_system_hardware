from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from api_client import BabyBackendApiClient


LogFunc = Callable[[str], None]


@dataclass(frozen=True)
class ApiResultTask:
    path: str
    payload: dict[str, Any]
    kind: str = "ai_result"
    created_at: float = 0.0


class ApiResultDispatcher:
    """Queue-backed bridge from local AI results to backend API.

    The queue is the only coupling point. AI producers enqueue structured
    dictionaries, and this dispatcher owns the background HTTP sending thread.
    """

    def __init__(
        self,
        client: BabyBackendApiClient,
        *,
        endpoint: str = "/api/v1/sensor/detect",
        max_queue_size: int = 64,
        log_callback: LogFunc | None = None,
    ) -> None:
        self.client = client
        self.endpoint = endpoint
        self.log_callback = log_callback
        self._queue: queue.Queue[ApiResultTask] = queue.Queue(maxsize=max(1, int(max_queue_size)))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._disabled_logged = False
        self.sent_count = 0
        self.failed_count = 0
        self.dropped_count = 0

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> bool:
        if not self.client.enabled:
            self._log_once("后台API地址未配置，AI结果队列保持关闭")
            return False
        if self.running:
            return True
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="ApiResultDispatcher")
        self._thread.start()
        self._log("后台API结果发送线程已启动")
        return True

    def stop(self, timeout_sec: float = 2.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=timeout_sec)
        self._thread = None

    def enqueue_ai_result(self, result: dict[str, Any]) -> bool:
        payload = self._normalize_ai_result(result)
        return self.enqueue(self.endpoint, payload, kind="ai_result")

    def enqueue(self, path: str, payload: dict[str, Any], *, kind: str = "generic") -> bool:
        if not self.client.enabled:
            self._log_once("后台API地址未配置，跳过发送")
            return False
        task = ApiResultTask(path=path, payload=payload, kind=kind, created_at=time.time())
        try:
            self._queue.put(task, block=False)
            return True
        except queue.Full:
            self.dropped_count += 1
            self._log(f"后台API队列已满，丢弃{kind}，dropped={self.dropped_count}")
            return False

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                task = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            try:
                response = self.client.post_json(task.path, task.payload)
                if response.ok:
                    self.sent_count += 1
                else:
                    self.failed_count += 1
                    self._log(
                        f"后台API发送失败 kind={task.kind} status={response.status_code} error={response.error}"
                    )
            finally:
                self._queue.task_done()

    def _normalize_ai_result(self, result: dict[str, Any]) -> dict[str, Any]:
        result = result or {}
        return {
            "baby_id": result.get("baby_id"),
            "device_id": result.get("device_id", "CAM001"),
            "event_type": result.get("category") or result.get("state_id") or result.get("event_type"),
            "description": result.get("description", ""),
            "confidence": result.get("confidence"),
            "trigger_source": result.get("trigger_source", ["camera"]),
            "snapshot_url": result.get("image_url", ""),
            "video_url": result.get("video_url", ""),
            "detected_at": result.get("detected_at") or result.get("timestamp") or time.time(),
            "raw_result": result,
        }

    def _log_once(self, message: str) -> None:
        if self._disabled_logged:
            return
        self._disabled_logged = True
        self._log(message)

    def _log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(f"[ApiResultDispatcher] {message}")
        else:
            print(f"[ApiResultDispatcher] {message}")
