from __future__ import annotations

import threading
import time
from importlib import resources

import numpy as np
from pvrecorder import PvRecorder
from silero_vad import load_silero_vad
from silero_vad.utils_vad import OnnxWrapper


class VadModelAdapter:
    def __init__(self, model):
        self.model = model

    def eval(self):
        if hasattr(self.model, "eval"):
            self.model.eval()
        return self

    def __call__(self, audio, sample_rate):
        return self.model(audio, sample_rate)


def load_compatible_vad_model():
    try:
        return VadModelAdapter(load_silero_vad())
    except Exception as jit_error:
        data_dir = resources.files("silero_vad.data")
        onnx_candidates = [
            data_dir.joinpath("silero_vad_op18_ifless.onnx"),
            data_dir.joinpath("silero_vad.onnx"),
            data_dir.joinpath("silero_vad_16k_op15.onnx"),
        ]
        for model_path in onnx_candidates:
            if model_path.exists():
                return VadModelAdapter(OnnxWrapper(str(model_path), force_onnx_cpu=True))
        raise RuntimeError(f"无法加载 Silero VAD 模型，JIT失败: {jit_error}")


class MicMonitor:
    def __init__(
        self,
        device_index: int,
        assistant,
        frame_length=512,
        max_seconds=20,
        read_error_limit=3,
        read_error_log_interval_sec=5.0,
    ):
        self.device_index = device_index
        self.frame_length = frame_length
        self.assistant = assistant
        self.read_error_limit = max(1, int(read_error_limit))
        self.read_error_log_interval_sec = max(0.5, float(read_error_log_interval_sec))

        self.sample_rate = 16000
        self._running = False
        self._thread = None
        self._recorder = None
        self._vad_frame_counter = 0
        self._state_lock = threading.RLock()
        self._last_frame_time = 0.0
        self._frames_written = 0
        self._start_error = ""
        self._consecutive_read_errors = 0
        self._last_read_error_log_time = 0.0

        self._buf_lock = threading.Lock()
        self._buf = np.zeros(int(self.sample_rate * max_seconds), dtype=np.float32)
        self._buf_w = 0
        self._buf_size = self._buf.shape[0]

    def start(self):
        with self._state_lock:
            if self._running:
                return True
            self._start_error = ""
            try:
                self._recorder = PvRecorder(device_index=self.device_index, frame_length=self.frame_length)
                self._recorder.start()
            except Exception as e:
                self._running = False
                self._start_error = str(e)
                self._close_recorder()
                self.assistant.log(f"麦克风启动失败，稍后重试: {e}")
                return False
            self._running = True
            self._last_frame_time = time.time()
            self._consecutive_read_errors = 0
            self._last_read_error_log_time = 0.0
            self._thread = threading.Thread(target=self._run, daemon=True, name="MicMonitor")
            self._thread.start()
            self.assistant.log("麦克风后台采集已启动")
            return True

    def _run(self):
        while True:
            with self._state_lock:
                if not self._running or self._recorder is None:
                    break
                recorder = self._recorder
            try:
                pcm = recorder.read()
                audio = np.asarray(pcm, dtype=np.float32) / 32768.0
                self._write_ring(audio)
                with self._state_lock:
                    self._frames_written += len(audio)
                    self._last_frame_time = time.time()
                    self._consecutive_read_errors = 0
                self._vad_frame_counter += 1
                if self._vad_frame_counter % 2 == 0:
                    try:
                        self.assistant._silero_vad_process(audio)
                    except Exception as e:
                        self.assistant.log(f"MicMonitor 单帧异常: {e}")
            except Exception as e:
                now = time.time()
                should_recover = False
                should_log = False
                with self._state_lock:
                    if not self._running:
                        break
                    self._consecutive_read_errors += 1
                    self._start_error = str(e)
                    should_recover = self._consecutive_read_errors >= self.read_error_limit
                    should_log = (
                        self._consecutive_read_errors == 1
                        or now - self._last_read_error_log_time >= self.read_error_log_interval_sec
                    )
                    if should_log:
                        self._last_read_error_log_time = now
                    if should_recover:
                        self._running = False
                if should_log:
                    self.assistant.log(
                        f"MicMonitor 读取失败({self._consecutive_read_errors}/{self.read_error_limit}): {e}"
                    )
                if should_recover:
                    self.assistant.log("麦克风连续读取失败，已释放当前设备，下一轮将自动重连")
                    self._close_recorder()
                    break
                time.sleep(0.1)

    def stop(self):
        with self._state_lock:
            self._running = False
        self._close_recorder()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=1.0)
        self._thread = None

    def _close_recorder(self):
        recorder = self._recorder
        self._recorder = None
        if recorder is None:
            return
        try:
            recorder.stop()
        except Exception:
            pass
        try:
            recorder.delete()
        except Exception:
            pass

    def is_running(self) -> bool:
        with self._state_lock:
            return self._running and self._recorder is not None

    @property
    def frames_written(self) -> int:
        with self._state_lock:
            return int(self._frames_written)

    def last_frame_age(self) -> float:
        with self._state_lock:
            if not self._last_frame_time:
                return 999.0
            return time.time() - self._last_frame_time

    def _write_ring(self, x: np.ndarray):
        x = np.asarray(x, dtype=np.float32).flatten()
        if x.size == 0:
            return
        with self._buf_lock:
            n = x.size
            if n >= self._buf_size:
                self._buf[:] = x[-self._buf_size:]
                self._buf_w = 0
                return
            end = self._buf_w + n
            if end <= self._buf_size:
                self._buf[self._buf_w:end] = x
            else:
                first = self._buf_size - self._buf_w
                self._buf[self._buf_w:] = x[:first]
                self._buf[:end % self._buf_size] = x[first:]
            self._buf_w = end % self._buf_size

    def read_last_seconds(self, seconds: float) -> np.ndarray:
        n = int(max(1, min(self._buf_size, seconds * self.sample_rate)))
        with self._buf_lock:
            start = (self._buf_w - n) % self._buf_size
            if start < self._buf_w:
                return self._buf[start:self._buf_w].copy()
            return np.concatenate([self._buf[start:], self._buf[:self._buf_w]]).copy()

    def read_since(self, frame_cursor: int, max_seconds: float = 0.5) -> tuple[np.ndarray, int]:
        current = self.frames_written
        available = max(0, current - int(frame_cursor))
        max_samples = int(max(1, max_seconds * self.sample_rate))
        count = min(available, max_samples)
        if count <= 0:
            return np.zeros((0,), dtype=np.float32), current
        return self.read_last_seconds(count / float(self.sample_rate)), current
