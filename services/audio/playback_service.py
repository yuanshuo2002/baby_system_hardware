from __future__ import annotations

import threading

import numpy as np


class PlaybackReferenceBuffer:
    def __init__(self, sample_rate=16000, max_seconds=10):
        self.sample_rate = sample_rate
        self._buf_size = int(sample_rate * max_seconds)
        self._buf = np.zeros(self._buf_size, dtype=np.float32)
        self._w = 0
        self._lock = threading.Lock()

    def write(self, x: np.ndarray):
        if x is None or x.size == 0:
            return
        try:
            x = np.asarray(x, dtype=np.float32).flatten()
            if x.size == 0:
                return
            with self._lock:
                n = x.size
                w = self._w
                end = w + n
                if end <= self._buf_size:
                    self._buf[w:end] = x[:end - w]
                else:
                    first = self._buf_size - w
                    self._buf[w:] = x[:first]
                    self._buf[:end % self._buf_size] = x[first:]
                self._w = end % self._buf_size
        except Exception:
            pass

    def read_lagged(self, n_samples: int, lag_samples: int) -> np.ndarray:
        try:
            n_samples = int(max(1, min(n_samples, self._buf_size)))
            lag_samples = int(max(0, min(lag_samples, self._buf_size - 1)))
            with self._lock:
                w = self._w
                end = (w - lag_samples) % self._buf_size
                start = (end - n_samples) % self._buf_size
                if start < end:
                    return self._buf[start:end].copy()
                return np.concatenate([self._buf[start:], self._buf[:end]]).copy()
        except Exception:
            return np.zeros(n_samples, dtype=np.float32)


def resample_linear(x: np.ndarray, src_sr: int, dst_sr: int) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32).flatten()
    if x.size == 0 or src_sr == dst_sr:
        return x
    ratio = dst_sr / float(src_sr)
    n_out = int(round(x.size * ratio))
    if n_out <= 1:
        return np.zeros((0,), dtype=np.float32)
    xp = np.linspace(0.0, 1.0, num=x.size, endpoint=True)
    fp = x
    xq = np.linspace(0.0, 1.0, num=n_out, endpoint=True)
    y = np.interp(xq, xp, fp).astype(np.float32)
    return y


def normalized_cross_correlation(a: np.ndarray, b: np.ndarray) -> float:
    a = np.asarray(a, dtype=np.float32).flatten()
    b = np.asarray(b, dtype=np.float32).flatten()
    n = min(a.size, b.size)
    if n <= 16:
        return 0.0
    a = a[-n:]
    b = b[-n:]
    a = a - float(np.mean(a))
    b = b - float(np.mean(b))
    denom = float(np.linalg.norm(a) * np.linalg.norm(b) + 1e-8)
    if denom <= 1e-8:
        return 0.0
    return float(np.dot(a, b) / denom)
