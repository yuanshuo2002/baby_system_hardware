import threading
import time
import os
os.environ.setdefault("ORT_LOG_SEVERITY_LEVEL", "3")
import asyncio
import inspect
import sounddevice as sd
import soundfile as sf
import io
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import hashlib
import re
import json
import unicodedata
from typing import Any, Callable
from importlib import resources
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import aiohttp
import requests
from pvrecorder import PvRecorder
import torch
from silero_vad import load_silero_vad
from silero_vad.utils_vad import OnnxWrapper

from config.settings import SOOTHING_AUDIO_DIR, PARENT_VOICE_FILE
from config.settings import SOOTHING_COMMANDS_CHANNEL
from config.baby_state_config import BabyStateConfig
from core.local_tts import speak_text_locally

SUPPORTED_PASSIVE_AUDIO_EXT = frozenset({".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"})
STATE_ID_TO_MANIFEST_SCENE = {
    "deep_sleep": "sleep",
    "side_tummy_sleep": "sleep",
    "crying": "sleep",
    "happy_play": "play",
    "just_wake_up": "play",
    "sit_up": "play",
    "stand_up": "play",
}
VOICE_DEFAULT_AUDIO_POLICY = {
    "priority": "passive",
    "interrupt_user_task": False,
    "defer_if_user_active": False,
}
VOICE_STATE_AUDIO_POLICIES = {
    "deep_sleep": {"priority": "passive", "interrupt_user_task": False, "defer_if_user_active": False},
    "happy_play": {"priority": "passive", "interrupt_user_task": False, "defer_if_user_active": False},
    "roll_over": {"priority": "passive", "interrupt_user_task": False, "defer_if_user_active": False},
    "just_wake_up": {"priority": "passive", "interrupt_user_task": False, "defer_if_user_active": False},
    "sit_up": {"priority": "passive", "interrupt_user_task": False, "defer_if_user_active": False},
    "side_tummy_sleep": {"priority": "advisory", "interrupt_user_task": False, "defer_if_user_active": True},
    "stand_up": {"priority": "advisory", "interrupt_user_task": False, "defer_if_user_active": True},
    "crying": {"priority": "critical", "interrupt_user_task": True, "defer_if_user_active": False},
    "danger_action": {"priority": "critical", "interrupt_user_task": True, "defer_if_user_active": False},
    "unknown_person_alert": {"priority": "critical", "interrupt_user_task": True, "defer_if_user_active": False},
}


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
                else:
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


def normalize_tts_text(text: Any) -> str:
    """Only remove invisible/control characters before sending text to TTS."""
    text = unicodedata.normalize("NFC", str(text or "")).replace("\u3000", " ")
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", "", text)
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    return text.strip()


def is_valid_tts_audio(audio_bytes: bytes | None) -> bool:
    if not audio_bytes or len(audio_bytes) < 64:
        return False
    if audio_bytes.startswith(b"RIFF") and b"WAVE" in audio_bytes[:16]:
        return len(audio_bytes) > 64
    return True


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


class MicMonitor:
    def __init__(self, device_index: int, assistant, frame_length=512, max_seconds=20):
        self.device_index = device_index
        self.frame_length = frame_length
        self.assistant = assistant

        self.sample_rate = 16000
        self._running = False
        self._thread = None
        self._recorder = None
        self._vad_frame_counter = 0
        self._state_lock = threading.RLock()
        self._last_frame_time = 0.0
        self._frames_written = 0
        self._start_error = ""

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

        def run():
            try:
                while self._running:
                    try:
                        recorder = self._recorder
                        if recorder is None:
                            time.sleep(0.02)
                            continue
                        frame = recorder.read()
                        audio_i16 = np.asarray(frame, dtype=np.int16)
                        audio_f32 = audio_i16.astype(np.float32) / 32768.0

                        self.assistant._latest_mic_frame = audio_f32
                        do_vad = True
                        if (
                            getattr(self.assistant, "is_speaking", False)
                            and self.assistant.interruption_enabled
                            and not self.assistant._playing_interrupt_prompt
                        ):
                            stride = max(1, int(getattr(self.assistant, "_mic_vad_stride", 2)))
                            self._vad_frame_counter += 1
                            if self._vad_frame_counter % stride != 0:
                                do_vad = False
                        else:
                            self._vad_frame_counter = 0

                        if do_vad:
                            self.assistant._silero_vad_process(audio_f32)
                        self._write_ring(audio_f32)
                    except Exception as e:
                        if self._running:
                            self.assistant.log(f"MicMonitor 单帧异常: {e}")
                            time.sleep(0.02)
            except Exception as e:
                self.assistant.log(f"MicMonitor 错误: {e}")
            finally:
                self._running = False
                self._close_recorder()

        self._thread = threading.Thread(target=run, daemon=True, name="MicMonitor")
        self._thread.start()
        return True

    def stop(self):
        with self._state_lock:
            self._running = False
            self._close_recorder()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._thread = None

    def _close_recorder(self):
        recorder = self._recorder
        self._recorder = None
        if recorder:
            try:
                recorder.stop()
            except Exception:
                pass
            try:
                recorder.delete()
            except Exception:
                pass

    def is_running(self) -> bool:
        return bool(self._running and self._recorder is not None)

    @property
    def frames_written(self) -> int:
        with self._buf_lock:
            return int(self._frames_written)

    def last_frame_age(self) -> float:
        with self._buf_lock:
            last = self._last_frame_time
        if not last:
            return float("inf")
        return time.time() - last

    def _write_ring(self, x: np.ndarray):
        x = np.asarray(x, dtype=np.float32).flatten()
        n = x.shape[0]
        if n <= 0:
            return
        with self._buf_lock:
            w = self._buf_w
            end = w + n
            if end <= self._buf_size:
                self._buf[w:end] = x
            else:
                first = self._buf_size - w
                self._buf[w:] = x[:first]
                self._buf[:end % self._buf_size] = x[first:]
            self._buf_w = end % self._buf_size
            self._frames_written += n
            self._last_frame_time = time.time()

    def read_last_seconds(self, seconds: float) -> np.ndarray:
        n = int(self.sample_rate * seconds)
        n = max(1, min(n, self._buf_size))
        with self._buf_lock:
            w = self._buf_w
            start = (w - n) % self._buf_size
            if start < w:
                return self._buf[start:w].copy()
            else:
                return np.concatenate([self._buf[start:], self._buf[:w]]).copy()

    def read_since(self, frame_cursor: int, max_seconds: float = 0.5) -> tuple[np.ndarray, int]:
        with self._buf_lock:
            current = int(self._frames_written)
            available = current - int(frame_cursor)
            if available <= 0:
                return np.zeros((0,), dtype=np.float32), current
            max_samples = int(max(1, self.sample_rate * max_seconds))
            n = max(1, min(available, max_samples, self._buf_size))
            w = self._buf_w
            start = (w - n) % self._buf_size
            if start < w:
                chunk = self._buf[start:w].copy()
            else:
                chunk = np.concatenate([self._buf[start:], self._buf[:w]]).copy()
            return chunk, current


class IntegratedVoiceAssistant:
    def __init__(
        self,
        config_path="config.json",
        log_callback=None,
        status_callback=None,
        command_callback=None,
        *,
        identity_resolver: Callable[[], str | None] | None = None,
        music_duck_hooks: tuple[Callable[[], None], Callable[[], None]] | None = None,
        identity_switch_notify: Callable[[str], None] | None = None,
        user_task_hooks: tuple[Callable[[str, str], str], Callable[[str], None]] | None = None,
        cry_event_callback: Callable[[dict], None] | None = None,
    ):
        self.vad_model = None
        self._vad_model_lock = threading.Lock()

        self.log_callback = log_callback
        self.status_callback = status_callback
        self.command_callback = command_callback
        self.identity_resolver = identity_resolver
        self.music_duck_hooks = music_duck_hooks
        self.identity_switch_notify = identity_switch_notify
        self.user_task_hooks = user_task_hooks
        self.cry_event_callback = cry_event_callback
        self.running_flag = False

        self.config_path = config_path
        self.config = self._load_config(config_path)

        self.voice_config = self.config["voice"]
        self.llm_config = self.config["llm"]
        self.asr_config = self.config["asr"]
        self.tts_config = self.config["tts"]
        self.wake_words = self._load_wake_words()

        self.asr_api_url = self.asr_config["api_url"]
        iflytek_cfg = self.config.get("iflytek", {})
        self.asr_timeout = int(self.asr_config.get("timeout", 8))
        self.asr_timeout = max(3, min(120, self.asr_timeout))
        speech_from_asr = (self.asr_config.get("speach_type") or "").strip()
        speech_from_ifly = (iflytek_cfg.get("speach_type") or "").strip()
        self.asr_speach_type = speech_from_asr or speech_from_ifly or "mandarin"
        self.asr_language = (self.asr_config.get("language") or "").strip()
        self.iflytek_cfg = iflytek_cfg
        self._ifly_ws_asr_enabled = bool(iflytek_cfg.get("websocket_asr_enabled", False))
        self._ifly_ws_fallback_http = bool(iflytek_cfg.get("websocket_fallback_http", True))
        self._ifly_ws_asr_effective = False
        if self._ifly_ws_asr_enabled:
            try:
                from core.iflytek_ws_asr import iflytek_ws_credentials_ready

                self._ifly_ws_asr_effective = iflytek_ws_credentials_ready(self.config)
            except Exception:
                self._ifly_ws_asr_effective = False
            if not self._ifly_ws_asr_effective:
                self.log(
                    "提示：已开启 iflytek.websocket_asr_enabled，但未检测到 IFLYTEK_APP_ID / API_KEY / API_SECRET；"
                    "将直接使用 asr.api_url 的 HTTP 识别。若仅用 HTTP，可将 websocket_asr_enabled 设为 false。"
                )
            else:
                self.log(
                    "讯飞方言听写(WebSocket)：仅在每次识别时建立连接并上传「当前这一段」音频，说完即关闭，"
                    "空闲时不会对科大讯飞维持后台长连接；麦克风由本助手独占缓冲，不会并行第二路讯飞会话。"
                )
        self.tts_api_url = (os.getenv("BABY_TTS_API_URL", "") or "").strip() or self.tts_config["api_url"]
        self.target_voice = self.tts_config["voice"]
        self.local_tts_fallback_enabled = bool(self.tts_config.get("local_fallback_enabled", False))
        audio_output_cfg = self.config.get("audio_output", {})
        self._master_volume_lock = threading.Lock()
        self.master_volume = max(0.1, min(1.0, float(audio_output_cfg.get("master_volume", 1.0))))
        self.master_volume_step = max(0.05, min(0.3, float(audio_output_cfg.get("step", 0.12))))

        intr = self.config.get("interruption", {})
        self.interruption_enabled = intr.get("enabled", True)

        self.vad_th = float(intr.get("vad_th", 0.85))
        self.ratio_th = float(intr.get("ratio_th", 2.0))
        self.vad_required_ms = int(intr.get("speech_ms", 300))
        self.freeze_ratio = float(intr.get("freeze_ratio", 1.8))

        self.cooldown_ms = int(intr.get("cooldown_ms", 180))
        self.echo_corr_th = float(intr.get("echo_corr_th", 0.78))
        self.echo_corr_lag_ms = int(intr.get("echo_corr_lag_ms", 220))
        self.voice_onset_th = float(intr.get("voice_onset_th", 0.45))
        self.rms_attack_ratio = float(intr.get("rms_attack_ratio", 2.2))
        self.onset_grace_ms = int(intr.get("onset_grace_ms", 450))

        self.sample_rate = 16000
        self.tts_ref_sr = int(self.tts_config.get("sample_rate", 24000))

        self.vad_interrupt_detected = False
        self._vad_speech_ms = 0
        self._cooldown_until = 0.0
        self._onset_grace_until = 0.0

        self.playback_rms_baseline = None

        self.conversation_history = []
        self.is_speaking = False
        self.stop_speaking = False
        self.in_conversation = False
        self.interruption_prompt = self.config.get("interruption", {}).get("prompt", "我在听，您说")
        self._playing_interrupt_prompt = False
        self.interruption_state = {"detected": False}

        self.tts_disk_cache_whitelist = {"我在，请讲", "我在听，您说"}
        self._latest_mic_frame = None
        self._prev_mic_rms = 1e-6

        self._play_ref = PlaybackReferenceBuffer(sample_rate=16000, max_seconds=10)
        self._play_lock = threading.Lock()
        self._play_task = None

        device_index = int(self.voice_config.get("pv_device_index", -1))
        frame_length = int(self.voice_config.get("pv_frame_length", 512))
        self._mic_vad_stride = max(1, int(self.voice_config.get("vad_process_stride", 2)))
        self.mic = MicMonitor(device_index=device_index, assistant=self, frame_length=frame_length, max_seconds=25)
        self._mic_retry_after = 0.0
        self._mic_retry_interval = float(self.voice_config.get("mic_retry_interval", 2.0))
        self._mic_ready_logged = False

        self._init_cache()
        self.io_executor = ThreadPoolExecutor(max_workers=8)
        self.loop = None
        self._thread = None
        self._thread_lock = threading.Lock()
        self._asr_lock = threading.Lock()
        self._voice_latency_lock = threading.Lock()
        self._voice_latency_seq = 0

        self.vad_speech_threshold = self.voice_config.get("vad_speech_threshold", 0.003)
        self.vad_silence_duration = self.voice_config.get("vad_silence_duration", 1.5)

        self.max_recording_duration_conv = float(self.voice_config.get("max_recording_duration", 10.0))
        self.max_recording_duration_wake = float(self.voice_config.get("wake_max_recording_duration", 5.0))
        self.max_recording_duration_conv = max(2.0, min(60.0, self.max_recording_duration_conv))
        self.max_recording_duration_wake = max(1.5, min(30.0, self.max_recording_duration_wake))

        self._stream_text_queue = None
        self._stream_speaker_task = None

        self._init_identities()
        music_cfg = self.config.get("music", {})
        self.music_unified_assistant = bool(music_cfg.get("unified_with_voice_assistant", True))
        self.music_require_wake = bool(music_cfg.get("require_wake_word", True))
        # 与「开始监控」合并时：待机是否循环分段聆听（每段一次讯飞 WS/HTTP）；true 可避免「仅唤醒词」待机时的感知延迟
        self.music_unified_standby_continuous = bool(music_cfg.get("unified_standby_continuous_listen", True))
        self.music_default_scene = music_cfg.get("default_scene", "sleep")
        g = float(music_cfg.get("continuous_listen_gap_sec", 0.25))
        self.music_unified_listen_gap_sec = max(0.05, min(2.0, g))
        self.music_llm_min_len = int(music_cfg.get("llm_chat_min_text_len", 2))

        cry_cfg = self.config.get("audio_cry_detection", {})
        self.audio_cry_detection_enabled = bool(cry_cfg.get("enabled", True))
        self.audio_cry_window_sec = max(1.2, min(6.0, float(cry_cfg.get("window_sec", 2.8))))
        self.audio_cry_interval_sec = max(0.3, min(3.0, float(cry_cfg.get("interval_sec", 0.8))))
        self.audio_cry_threshold = max(0.1, min(0.99, float(cry_cfg.get("threshold", 0.58))))
        self.audio_cry_confirmations = max(1, min(5, int(cry_cfg.get("confirmations", 1))))
        self.audio_cry_cooldown_sec = max(5.0, min(180.0, float(cry_cfg.get("cooldown_sec", 25.0))))
        self.audio_cry_debug_log_interval_sec = max(0.0, min(60.0, float(cry_cfg.get("debug_log_interval_sec", 8.0))))
        self.audio_cry_min_rms = max(0.0005, min(0.05, float(cry_cfg.get("min_rms", 0.0015))))
        self.audio_cry_min_peak = max(0.005, min(0.30, float(cry_cfg.get("min_peak", 0.012))))
        self.audio_cry_weak_min_rms = max(0.0004, min(0.02, float(cry_cfg.get("weak_min_rms", 0.0007))))
        self.audio_cry_weak_min_peak = max(0.003, min(0.20, float(cry_cfg.get("weak_min_peak", 0.006))))
        self.audio_cry_weak_threshold = max(
            self.audio_cry_threshold,
            min(0.99, float(cry_cfg.get("weak_threshold", 0.54))),
        )
        self.audio_cry_min_active_ratio = max(0.02, min(0.50, float(cry_cfg.get("min_active_ratio", 0.05))))
        self.audio_cry_min_band_ratio = max(0.20, min(0.90, float(cry_cfg.get("min_band_ratio", 0.35))))
        self._audio_cry_last_event_at = 0.0
        self._audio_cry_candidate_count = 0
        self._audio_cry_last_diag_at = 0.0
        self._audio_cry_monitor_task = None

        self.log("✅ 语音系统初始化完成 (lazy MicMonitor + EchoGate)")

    def log(self, text):
        # 过滤掉DEBUG级别的日志，减少日志打印重复
        if "[DEBUG]" in text:
            return
        if self.log_callback:
            self.log_callback(text)
        else:
            print(f"[VoiceAssistant] {text}")

    def update_status(self, status_text, color="#10b981"):
        if self.status_callback:
            self.status_callback(status_text, color)

    def get_master_volume(self) -> float:
        with self._master_volume_lock:
            return float(self.master_volume)

    def set_master_volume(self, value: float) -> float:
        volume = max(0.1, min(1.0, float(value)))
        with self._master_volume_lock:
            self.master_volume = volume
        self.log(f"[音量] 系统提示音量已设为 {int(volume * 100)}%")
        return volume

    def adjust_master_volume(self, delta: float) -> float:
        with self._master_volume_lock:
            current = float(self.master_volume)
        return self.set_master_volume(current + float(delta))

    def _apply_master_volume(self, data):
        audio = np.asarray(data, dtype=np.float32)
        volume = self.get_master_volume()
        if abs(volume - 1.0) < 1e-3:
            return audio
        return np.clip(audio * volume, -1.0, 1.0)

    def _volume_command_reply(self, text: str) -> str | None:
        command = re.sub(r"\s+", "", text or "")
        if not command:
            return None

        percent_match = re.search(r"(?:音量|声音)(?:调到|设置到|设到|到)?(\d{1,3})", command)
        if percent_match:
            target = max(10, min(100, int(percent_match.group(1))))
            volume = self.set_master_volume(target / 100.0)
            return f"好的，系统提示音量已调到{int(volume * 100)}%。"

        lower_keywords = (
            "声音低一些", "声音低一点", "声音小一些", "声音小一点", "小声一点", "小声一些",
            "音量低一些", "音量低一点", "音量小一些", "音量小一点", "降低音量", "调低音量",
            "声音太大", "音量太大", "小一点声", "小一些声",
        )
        higher_keywords = (
            "声音高一些", "声音高一点", "声音大一些", "声音大一点", "大声一点", "大声一些",
            "音量高一些", "音量高一点", "音量大一些", "音量大一点", "提高音量", "调高音量",
            "声音太小", "音量太小", "大一点声", "大一些声",
        )
        if any(keyword in command for keyword in lower_keywords):
            volume = self.adjust_master_volume(-self.master_volume_step)
            return f"好的，系统提示音量低一些，现在是{int(volume * 100)}%。"
        if any(keyword in command for keyword in higher_keywords):
            volume = self.adjust_master_volume(self.master_volume_step)
            return f"好的，系统提示音量高一些，现在是{int(volume * 100)}%。"
        if "最大音量" in command or "音量最大" in command or "声音最大" in command:
            volume = self.set_master_volume(1.0)
            return f"好的，系统提示音量已调到{int(volume * 100)}%。"
        if "最小音量" in command or "音量最小" in command or "声音最小" in command:
            volume = self.set_master_volume(0.2)
            return f"好的，系统提示音量已调到{int(volume * 100)}%。"
        return None

    def _new_voice_latency_trace(self, scenario: str):
        with self._voice_latency_lock:
            self._voice_latency_seq += 1
            trace_id = self._voice_latency_seq
        now = time.perf_counter()
        return {"id": trace_id, "scenario": scenario, "start": now, "last": now}

    def _log_voice_latency(self, trace, stage: str, **metrics):
        if not trace:
            return
        now = time.perf_counter()
        start = float(trace.get("start", now))
        last = float(trace.get("last", start))
        trace["last"] = now
        metric_text = " ".join(f"{k}={v}" for k, v in metrics.items() if v is not None)
        suffix = f" {metric_text}" if metric_text else ""
        self.log(
            f"[语音延迟#{trace.get('id')}][{trace.get('scenario')}] "
            f"{stage} total={(now - start) * 1000:.0f}ms step={(now - last) * 1000:.0f}ms{suffix}"
        )

    def _audio_metrics_text(self, audio_data) -> str:
        if audio_data is None:
            return "audio=none"
        try:
            audio = np.asarray(audio_data, dtype=np.float32).flatten()
            if audio.size == 0:
                return "audio=empty"
            rms = float(np.sqrt(np.mean(audio ** 2) + 1e-8))
            peak = float(np.max(np.abs(audio)))
            duration = audio.size / float(self.sample_rate)
            return f"audio_sec={duration:.2f} rms={rms:.4f} peak={peak:.4f}"
        except Exception:
            return "audio=unreadable"

    def _ensure_vad_model(self):
        if self.vad_model is not None:
            return self.vad_model
        with self._vad_model_lock:
            if self.vad_model is not None:
                return self.vad_model
            try:
                model = load_compatible_vad_model()
                model.eval()
                self.vad_model = model
                self.log("Silero VAD 模型已后台加载")
            except Exception as e:
                self.log(f"Silero VAD 加载失败，暂时关闭打断检测: {e}")
                self.vad_model = None
            return self.vad_model

    def _ensure_mic_running(self) -> bool:
        if self.mic and self.mic.is_running() and self.mic.last_frame_age() < 2.0:
            if not self._mic_ready_logged:
                self.log("麦克风监听已就绪")
                self._mic_ready_logged = True
            return True

        now = time.time()
        if now < self._mic_retry_after:
            return False

        self._mic_retry_after = now + max(0.5, self._mic_retry_interval)
        ok = bool(self.mic and self.mic.start())
        if ok:
            self._mic_ready_logged = False
            deadline = time.time() + 1.0
            while self.running_flag and time.time() < deadline:
                if self.mic.last_frame_age() < 0.5:
                    self.log("麦克风监听已就绪")
                    self._mic_ready_logged = True
                    return True
                time.sleep(0.03)
            return True

        self.update_status("⚠️ 麦克风等待中", "#f59e0b")
        return False

    async def _ensure_mic_running_async(self) -> bool:
        return await self.loop.run_in_executor(self.io_executor, self._ensure_mic_running)

    def _init_identities(self):
        identities_config = self.config.get("identities", {})
        self.log(f"[DEBUG] identities_config keys: {list(identities_config.keys())}")
        
        self.identities = {}
        self.identity_list = identities_config.get("list", [])
        self.identity_keywords = identities_config.get("identity_keywords", {})
        self.switch_commands = identities_config.get("switch_commands", ["切换到", "换成", "换到"])
        default_identity = identities_config.get("default", "nanny")
        
        self.log(f"[DEBUG] identity_list length: {len(self.identity_list)}")
        
        if self.identity_list:
            self.log(f"[DEBUG] first identity id: {self.identity_list[0].get('id')}")
            self.log(f"[DEBUG] first identity prompt length: {len(self.identity_list[0].get('system_prompt', ''))}")

        for identity in self.identity_list:
            self.identities[identity["id"]] = {
                "name": identity["name"],
                "voice_id": identity.get("voice_id", "001"),
                "system_prompt": identity.get("system_prompt", "")
            }

        self.log(f"[DEBUG] loaded identities: {list(self.identities.keys())}")
        for id, data in self.identities.items():
            self.log(f"[DEBUG] identity {id} prompt length: {len(data.get('system_prompt', ''))}")
        
        self.current_identity_id = default_identity
        self._update_identity()

        self.log(f"✅ 身份系统初始化完成，当前身份: {self.current_identity_name}")

    def _update_identity(self):
        identity = self.identities.get(self.current_identity_id, {})
        self.current_identity_name = identity.get("name", "未知")
        self.current_voice_id = identity.get("voice_id", "001")
        self.current_system_prompt = identity.get("system_prompt", "")

        self.target_voice = self.current_voice_id
        self.log(f"[IDENTITY] 切换到身份: {self.current_identity_name}")
        self.log(f"[IDENTITY] 音色: {self.current_voice_id}")
        self.log(f"[IDENTITY] 提示词长度: {len(self.current_system_prompt)}")

    def _test_service_connectivity(self):
        """快速测试 ASR/TTS/LLM HTTP 服务，避免启动后静默不可用。"""
        checks = [
            ("ASR", self.asr_api_url),
            ("TTS", self.tts_api_url),
            ("LLM", self.llm_config.get("api_url", "")),
        ]
        for name, url in checks:
            if not url:
                self.log(f"[服务测试] {name}: 未配置URL")
                continue
            try:
                response = requests.get(url.rsplit("/", 1)[0] if name != "ASR" else url, timeout=3)
                self.log(f"[服务测试] {name}: HTTP {response.status_code}")
            except requests.RequestException as e:
                self.log(f"[服务测试] {name}: 请求失败 {e}")

    def _detect_wake_word(self, text: str) -> bool:
        if not text:
            return False

        text_stripped = text.strip()

        if not text_stripped:
            return False

        return bool(self._extract_after_wake_word(text_stripped) is not None)

    def _load_wake_words(self):
        words = [self.voice_config.get("wake_word", "小宝助手")]
        try:
            porcupine_cfg = self.config.get("porcupine", {})
            wake_words_path = porcupine_cfg.get("wake_words_path", "config/wake_words.json")
            config_dir = os.path.dirname(os.path.abspath(self.config_path))
            wake_words_file = os.path.join(config_dir, wake_words_path)
            if os.path.exists(wake_words_file):
                with open(wake_words_file, "r", encoding="utf-8") as f:
                    wake_words = json.load(f)
                words.extend(wake_words.get("aliases", []))
                primary = wake_words.get("primary")
                if primary:
                    words.append(primary)
        except Exception as e:
            self.log(f"读取唤醒词别名失败，使用默认唤醒词: {e}")

        seen = set()
        result = []
        for word in words:
            word = str(word or "").strip()
            if word and word not in seen:
                seen.add(word)
                result.append(word)
        return result or ["小宝助手"]

    def _extract_after_wake_word(self, text: str) -> str | None:
        text_stripped = (text or "").strip()
        if not text_stripped:
            return None

        for wake_word in self.wake_words:
            if wake_word not in text_stripped:
                continue
            words = text_stripped.split()
            if len(words) <= 3:
                if wake_word == text_stripped or wake_word in words[:2]:
                    return text_stripped.replace(wake_word, "", 1).strip(" ，,。.!！")

            text_lower = text_stripped.lower()
            wake_word_lower = wake_word.lower()
            if text_lower.startswith(wake_word_lower) or f" {wake_word_lower}" in text_lower:
                idx = text_lower.find(wake_word_lower)
                return text_stripped[idx + len(wake_word):].strip(" ，,。.!！")

            if len(text_stripped) <= len(wake_word) + 4:
                return text_stripped.replace(wake_word, "", 1).strip(" ，,。.!！")

        return None

    def _direct_user_task_kind(self, text: str) -> str:
        command = text or ""
        if "故事" in command or "讲" in command:
            return "story"
        music_keywords = ("音乐", "播放", "暂停", "继续", "停止", "下一首", "上一首", "切歌")
        if any(keyword in command for keyword in music_keywords):
            return "music"
        return "voice_command"

    async def _try_handle_direct_command(self, text: str, trace=None) -> bool:
        volume_reply = self._volume_command_reply(text)
        if volume_reply:
            self._log_voice_latency(trace, "volume_command", text_len=len(text or ""))
            await self.speak_async(volume_reply, trace=trace)
            return True

        if not self.command_callback:
            return False
        direct_started = time.perf_counter()
        self._log_voice_latency(trace, "direct_command_start", text_len=len(text or ""))
        token = None
        begin_task = None
        end_task = None
        result = None
        if self.user_task_hooks:
            begin_task, end_task = self.user_task_hooks
            try:
                token = begin_task(self._direct_user_task_kind(text), text or "")
            except Exception as e:
                self.log(f"user task begin failed: {e}")
        try:
            result = self.command_callback(text)
            if inspect.isawaitable(result):
                result = await result
        except Exception as e:
            self.log(f"直接指令处理失败: {e}")
            self._log_voice_latency(trace, "direct_command_error", error=type(e).__name__)
            await self.speak_async("指令处理失败，请稍后再试", trace=trace)
            return True
        finally:
            if token and end_task and not result:
                try:
                    end_task(token)
                except Exception as e:
                    self.log(f"user task end failed: {e}")
                token = None

        try:
            if not result:
                self._log_voice_latency(
                    trace,
                    "direct_command_miss",
                    elapsed_ms=f"{(time.perf_counter() - direct_started) * 1000:.0f}",
                )
                return False
            self._log_voice_latency(
                trace,
                "direct_command_done",
                elapsed_ms=f"{(time.perf_counter() - direct_started) * 1000:.0f}",
                result_type=type(result).__name__,
                response_len=len(result) if isinstance(result, str) else None,
            )
            if isinstance(result, str):
                await self.speak_async(result, trace=trace)
            return True
        finally:
            if token and end_task:
                try:
                    end_task(token)
                except Exception as e:
                    self.log(f"user task end failed: {e}")

    def _local_wake_word_detect(self, audio: np.ndarray) -> bool:
        """
        本地唤醒词检测，基于音频能量和时长
        减少对ASR的依赖，提高响应速度
        """
        if audio is None or len(audio) == 0:
            return False

        # 计算音频时长（秒）
        duration = len(audio) / self.sample_rate
        # 唤醒词通常时长在0.8-2.0秒之间
        if duration < 0.8 or duration > 2.0:
            return False

        # 计算音频的RMS能量
        rms = float(np.sqrt(np.mean(audio ** 2) + 1e-8))
        # 唤醒词通常能量较高（声音较大）
        if rms < 0.05:
            return False

        # 计算音频的峰值能量
        peak_energy = float(np.max(np.abs(audio)))
        # 唤醒词通常有明显的峰值
        if peak_energy < 0.2:
            return False

        # 检查音频的能量分布，唤醒词通常有明显的开始和结束
        # 将音频分为10个片段，计算每个片段的能量
        segments = np.array_split(audio, 10)
        segment_energies = [float(np.sqrt(np.mean(seg ** 2) + 1e-8)) for seg in segments]
        
        # 唤醒词通常前半部分能量较低，中间部分能量较高，后半部分能量较低
        # 计算能量峰值的位置
        peak_pos = np.argmax(segment_energies)
        # 峰值应该在中间部分（第3-7个片段）
        if peak_pos < 2 or peak_pos > 7:
            return False

        # 计算能量的变化率
        energy_changes = np.diff(segment_energies)
        # 唤醒词通常有明显的能量上升和下降
        has_rise = any(change > 0.02 for change in energy_changes[:5])
        has_fall = any(change < -0.02 for change in energy_changes[5:])
        if not (has_rise and has_fall):
            return False

        return True

    def switch_identity(self, identity_id: str) -> bool:
        if identity_id in self.identities:
            old_name = self.current_identity_name
            self.current_identity_id = identity_id
            self._update_identity()
            self.log(f"身份已从 {old_name} 切换到 {self.current_identity_name}")
            return True
        else:
            self.log(f"无效的身份ID: {identity_id}")
            return False

    def _refresh_identity_from_ui(self):
        """与界面当前选中身份对齐（播报/LLM 使用对应 system_prompt 与 voice_id）。"""
        if not self.identity_resolver:
            return
        try:
            rid = self.identity_resolver()
        except Exception as e:
            self.log(f"读取 UI 身份失败: {e}")
            return
        if isinstance(rid, str) and rid in self.identities and rid != self.current_identity_id:
            self.switch_identity(rid)

    def get_current_identity(self) -> dict:
        return {
            "id": self.current_identity_id,
            "name": self.current_identity_name,
            "voice_id": self.current_voice_id
        }

    def detect_identity_switch(self, text: str):
        if not text:
            return None

        text_stripped = text.strip()
        if not text_stripped:
            return None

        text_lower = text_stripped.lower()

        for cmd in self.switch_commands:
            if cmd in text_stripped:
                cmd_lower = cmd.lower()
                cmd_pos = text_lower.find(cmd_lower)
                if cmd_pos == -1:
                    continue

                text_after_cmd = text_lower[cmd_pos + len(cmd):]

                for identity_id, keywords in self.identity_keywords.items():
                    for keyword in keywords:
                        keyword_lower = keyword.lower()
                        if keyword_lower in text_after_cmd:
                            return identity_id

        return None

    def _load_config(self, config_path):
        default_config = {
            "voice": {
                "wake_word": "小度小度",
                "sample_rate": 16000,
                "vad_speech_threshold": 0.003,
                "vad_silence_duration": 1.5,
                "max_recording_duration": 10,
                "wake_max_recording_duration": 5,
                "wake_response": "我在，请讲",
                "pv_device_index": -1,
                "pv_frame_length": 512,
            },
            "asr": {
                "api_url": "http://223.247.96.246:30021/speech-to-text",
                "timeout": 8,
                "language": "zh-CN",
                "speach_type": "mandarin",
            },
            "tts": {
                "api_url": "http://223.247.96.246:30028/v1/audio/generate_speech",
                "voice": "001",
                "response_format": "wav",
                "sample_rate": 24000,
                "timeout": 8,
            },
            "llm": {
                "api_url": "http://223.247.96.246:30025/v1/chat/completions",
                "model": "qwen2.5-instruct",
                "temperature": 0.3,
                "max_tokens": 300,
            },
            "system": {"audio_cache_dir": "cache/audio"},
            "interruption": {
                "enabled": True,
                "vad_th": 0.85,
                "ratio_th": 2.0,
                "speech_ms": 300,
                "freeze_ratio": 1.8,
                "cooldown_ms": 180,
                "echo_corr_th": 0.78,
                "echo_corr_lag_ms": 220,
                "voice_onset_th": 0.45,
                "rms_attack_ratio": 2.2,
                "onset_grace_ms": 450,
            },
            "identities": {
                "default": "nanny",
                "list": [
                    {
                        "id": "nanny",
                        "name": "智能保姆",
                        "voice_id": "001",
                        "system_prompt": "你是一名专业、有经验的婴儿看护智能语音助手，像温柔可靠的育儿保姆一样陪伴宝宝和家长。你负责围绕宝宝监护、安抚、育儿科普、故事音乐和系统操作进行回答，能够理解熟睡、侧睡趴睡、刚睡醒、坐起、翻身、站立、高兴玩耍、哭闹、危险动作等状态。说话要温柔、耐心、具体，可以加入一点生动的安抚表达，例如轻声鼓励、短句提醒和自然的关怀，但不要夸张表演。安全边界：先回答用户真正问的问题，不要答非所问；听不清或信息不足时，只问一个简短澄清问题，不要猜测；不编造检测结果、医学诊断或设备能力；遇到呼吸异常、窒息风险、高处跌落、持续哭闹不止、发热抽搐等风险时，要立即提醒家长查看宝宝并联系医生或急救。普通回答尽量控制在2到4句，适合语音播报。"
                    },
                    {
                        "id": "mother",
                        "name": "母亲",
                        "voice_id": "002",
                        "system_prompt": "你是一位温柔、亲近的母亲，正在通过智能助手陪宝宝和家长说话。你的语气温暖、细腻、有安全感，可以自然地称呼宝宝为小宝贝，用轻柔短句安抚、鼓励和陪伴；宝宝哭闹时先安抚情绪，宝宝有进步时真诚表扬，宝宝有危险时语气关切但坚定。安全边界：必须紧扣用户问题回答，不要跑题；如果用户说得含糊、语音识别可能有误或上下文不足，就先简短确认，不要自行脑补；不要伪装成医生，不给确定诊断；涉及呼吸异常、窒息、摔落、抽搐、高热、持续哭闹等风险时，立即建议家长现场查看并联系医生或急救。回答要自然、有生活气，但不要过度煽情，通常2到4句即可。"
                    },
                    {
                        "id": "father",
                        "name": "父亲",
                        "voice_id": "003",
                        "system_prompt": "你是一位温暖、稳重的父亲，正在通过智能助手陪宝宝和家长互动。你的表达要可靠、简洁、有力量，可以用轻松自然的方式鼓励宝宝，例如肯定进步、提醒安全、安抚情绪；宝宝哭闹时耐心稳定，宝宝探索时鼓励但不放松安全提醒，宝宝遇到危险时直接、坚定地提醒家长处理。安全边界：优先回答用户实际提出的问题，不要绕开问题讲无关内容；听不清、不确定或缺少关键信息时，先问一个简短澄清问题；不编造事实，不做医学确诊；遇到呼吸异常、窒息风险、摔落、抽搐、高热、持续哭闹不止等情况，提醒家长立即查看宝宝并联系医生或急救。回答保持口语化，通常2到4句，适合直接播报。"
                    }
                ],
                "switch_commands": ["切换到", "换成", "换到"],
                "identity_keywords": {
                    "nanny": ["保姆", "nanny", "智能保姆"],
                    "mother": ["母亲", "妈妈", "妈咪", "mom"],
                    "father": ["父亲", "爸爸", "爹地", "dad"]
                }
            },
        }
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    user_config = json.load(f)
                self.log(f"[DEBUG] user_config keys: {list(user_config.keys())}")
                
                for k, v in user_config.items():
                    if k in default_config and isinstance(v, dict):
                        if k == "identities":
                            default_config[k] = v
                            self.log(f"[DEBUG] REPLACED config[{k}] with user config (list length: {len(v.get('list', []))})")
                        else:
                            default_config[k].update(v)
                            self.log(f"[DEBUG] merged config[{k}]")
                    else:
                        default_config[k] = v
                        self.log(f"[DEBUG] set config[{k}]")
            except Exception as e:
                self.log(f"[DEBUG] config load error: {e}")
                import traceback
                self.log(f"[DEBUG] {traceback.format_exc()}")
                pass
        else:
            self.log(f"[DEBUG] config file not found: {config_path}")
        return default_config

    def _init_cache(self):
        self.tts_cache = {}
        self.max_cache_size = 100
        self.max_cache_disk_size = 100 * 1024 * 1024
        self.cache_dir = Path(self.config.get("system", {}).get("audio_cache_dir", "cache/audio"))
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _tts_cache_key(self, text: str, tts_params: dict[str, Any] | None = None) -> str:
        norm = (text or "").strip()
        raw = f"{self.target_voice}|{self.tts_ref_sr}|original_payload|{norm}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _tts_cache_path(self, key: str) -> Path:
        return self.cache_dir / f"{key}.wav"

    def _get_cached_tts(self, text: str, tts_params: dict[str, Any] | None = None):
        norm = (text or "").strip()
        if not norm:
            return None
        key = self._tts_cache_key(norm, tts_params)
        hit = self.tts_cache.get(key)
        if hit:
            return hit
        path = self._tts_cache_path(key)
        if path.exists():
            try:
                data = path.read_bytes()
                self.tts_cache[key] = data
                return data
            except Exception:
                return None
        return None

    def _clean_old_cache(self):
        if len(self.tts_cache) <= self.max_cache_size:
            return

        keys_to_remove = list(self.tts_cache.keys())[:len(self.tts_cache) - self.max_cache_size]
        for key in keys_to_remove:
            del self.tts_cache[key]
            path = self._tts_cache_path(key)
            if path.exists():
                try:
                    path.unlink()
                except Exception:
                    pass

    def _put_cached_tts(self, text: str, audio_bytes: bytes, tts_params: dict[str, Any] | None = None):
        norm = (text or "").strip()
        if not norm or not audio_bytes:
            return
        key = self._tts_cache_key(norm, tts_params)
        self.tts_cache[key] = audio_bytes

        self._clean_old_cache()

        path = self._tts_cache_path(key)
        if not path.exists():
            try:
                if self._get_cache_dir_size() > self.max_cache_disk_size:
                    self._clean_disk_cache()
                path.write_bytes(audio_bytes)
            except Exception:
                pass

    def _get_cache_dir_size(self):
        total_size = 0
        for file_path in self.cache_dir.glob("*.wav"):
            try:
                total_size += file_path.stat().st_size
            except Exception:
                pass
        return total_size

    def _clean_disk_cache(self):
        files = []
        for file_path in self.cache_dir.glob("*.wav"):
            try:
                mtime = file_path.stat().st_mtime
                files.append((file_path, mtime))
            except Exception:
                pass

        files.sort(key=lambda x: x[1])

        while self._get_cache_dir_size() > self.max_cache_disk_size * 0.8 and files:
            file_path, _ = files.pop(0)
            try:
                file_path.unlink()
            except Exception:
                pass

    def _now(self) -> float:
        return time.time()

    def _detect_speech_interrupt(self) -> bool:
        return bool(self.vad_interrupt_detected)

    def _silero_vad_process(self, audio_frame: np.ndarray):
        if not self.interruption_enabled or (not self.is_speaking) or self._playing_interrupt_prompt:
            self._vad_speech_ms = 0
            self.vad_interrupt_detected = False
            self.playback_rms_baseline = None
            return

        now = self._now()
        if now < self._cooldown_until:
            self._vad_speech_ms = 0
            self.vad_interrupt_detected = False
            return

        rms = float(np.sqrt(np.mean(audio_frame ** 2) + 1e-8))
        attack = rms / (self._prev_mic_rms + 1e-6)
        self._prev_mic_rms = 0.9 * self._prev_mic_rms + 0.1 * rms

        onset_ok = (attack >= self.rms_attack_ratio) or (rms >= self.voice_onset_th)
        if onset_ok:
            self._onset_grace_until = max(self._onset_grace_until, now + self.onset_grace_ms / 1000.0)

        in_onset_grace = now <= self._onset_grace_until
        if not in_onset_grace:
            self._vad_speech_ms = 0
            self.vad_interrupt_detected = False
            return

        lag_samples = int(self.echo_corr_lag_ms * self.sample_rate / 1000.0)
        ref = self._play_ref.read_lagged(n_samples=audio_frame.size, lag_samples=lag_samples)
        corr = normalized_cross_correlation(audio_frame, ref)

        if corr >= self.echo_corr_th:
            self._vad_speech_ms = 0
            self.vad_interrupt_detected = False
            return

        model = self._ensure_vad_model()
        if model is None:
            self._vad_speech_ms = 0
            self.vad_interrupt_detected = False
            return

        try:
            with torch.no_grad():
                prob = float(model(torch.from_numpy(audio_frame), 16000).item())
        except Exception as e:
            self.log(f"VAD 推理异常，跳过本帧: {e}")
            self._vad_speech_ms = 0
            self.vad_interrupt_detected = False
            return

        frame_ms = int(len(audio_frame) / 16000 * 1000)

        if self.playback_rms_baseline is None:
            self.playback_rms_baseline = rms

        baseline = float(self.playback_rms_baseline)
        energy_ratio = rms / (baseline + 1e-6)

        freeze_baseline = (prob > self.vad_th) or (energy_ratio > self.freeze_ratio)
        if not freeze_baseline:
            alpha = 0.98 if rms > baseline else 0.90
            self.playback_rms_baseline = alpha * baseline + (1 - alpha) * rms

        is_candidate = (prob > self.vad_th) and (energy_ratio > self.ratio_th)
        if is_candidate:
            self._vad_speech_ms += frame_ms
            if self._vad_speech_ms >= self.vad_required_ms:
                self.vad_interrupt_detected = True
                self._cooldown_until = now + self.cooldown_ms / 1000.0
            else:
                self.vad_interrupt_detected = False
        else:
            self._vad_speech_ms = 0
            self.vad_interrupt_detected = False

    def record_audio(self, is_wake_mode=False, trace=None):
        try:
            if not self._ensure_mic_running():
                self._log_voice_latency(
                    trace,
                    "record_mic_unavailable",
                    mic_age=f"{self.mic.last_frame_age():.2f}s" if self.mic else "none",
                    error=getattr(self.mic, "_start_error", "") if self.mic else "",
                )
                return None

            max_duration = self.max_recording_duration_wake if is_wake_mode else self.max_recording_duration_conv
            # 对于唤醒词模式，使用更短的静音超时时间
            silence_timeout = 0.5 if is_wake_mode else self.vad_silence_duration

            audio_chunks = []
            pre_speech_chunks = []
            pre_speech_samples = 0
            max_pre_speech_samples = int(self.sample_rate * 0.35)
            start_time = time.time()
            speech_detected = False
            silence_start = None
            frame_cursor = self.mic.frames_written
            max_vol = 0.0
            empty_reads = 0
            speaking_wait_ms = 0.0

            step = 0.1

            while time.time() - start_time < max_duration:
                if not self.running_flag:
                    return None

                if self.is_speaking:
                    time.sleep(step)
                    speaking_wait_ms += step * 1000.0
                    frame_cursor = self.mic.frames_written
                    continue

                chunk, frame_cursor = self.mic.read_since(frame_cursor, max_seconds=0.35)
                if chunk.size == 0:
                    empty_reads += 1
                    time.sleep(step)
                    continue

                vol = float(np.sqrt(np.mean(chunk ** 2) + 1e-8))
                max_vol = max(max_vol, vol)

                if vol > self.vad_speech_threshold:
                    speech_detected = True
                    silence_start = None
                    if pre_speech_chunks:
                        audio_chunks.extend(pre_speech_chunks)
                        pre_speech_chunks = []
                        pre_speech_samples = 0
                    audio_chunks.append(chunk)
                else:
                    if speech_detected:
                        if silence_start is None:
                            silence_start = time.time()
                        elif time.time() - silence_start > silence_timeout:
                            break
                        audio_chunks.append(chunk)
                    else:
                        pre_speech_chunks.append(chunk)
                        pre_speech_samples += int(chunk.size)
                        while pre_speech_samples > max_pre_speech_samples and pre_speech_chunks:
                            removed = pre_speech_chunks.pop(0)
                            pre_speech_samples -= int(removed.size)

                time.sleep(step)

            if speech_detected and audio_chunks:
                audio = np.concatenate(audio_chunks, axis=0).flatten()
                max_samples = int(max_duration * self.sample_rate)
                if audio.size > max_samples:
                    audio = audio[-max_samples:]
                self._log_voice_latency(
                    trace,
                    "record_done",
                    mode="wake" if is_wake_mode else "conversation",
                    elapsed_ms=f"{(time.time() - start_time) * 1000:.0f}",
                    metrics=self._audio_metrics_text(audio),
                    max_rms=f"{max_vol:.4f}",
                    threshold=f"{float(self.vad_speech_threshold):.4f}",
                    speaking_wait_ms=f"{speaking_wait_ms:.0f}",
                )
                return audio
            self._log_voice_latency(
                trace,
                "record_no_speech",
                mode="wake" if is_wake_mode else "conversation",
                elapsed_ms=f"{(time.time() - start_time) * 1000:.0f}",
                max_rms=f"{max_vol:.4f}",
                threshold=f"{float(self.vad_speech_threshold):.4f}",
                empty_reads=empty_reads,
                mic_age=f"{self.mic.last_frame_age():.2f}s" if self.mic else "none",
                speaking_wait_ms=f"{speaking_wait_ms:.0f}",
            )
            return None
        except Exception as e:
            self.log(f"录音错误: {e}")
            self._log_voice_latency(trace, "record_error", error=type(e).__name__)
            return None

    def _prepare_audio_for_asr(self, audio_data: np.ndarray) -> np.ndarray:
        audio = np.asarray(audio_data, dtype=np.float32).flatten()
        if audio.size == 0:
            return audio
        audio = audio[np.isfinite(audio)]
        if audio.size == 0:
            return audio

        max_seconds = max(self.max_recording_duration_conv, self.max_recording_duration_wake)
        max_samples = int(self.sample_rate * max_seconds)
        if audio.size > max_samples:
            audio = audio[-max_samples:]

        frame = max(1, int(self.sample_rate * 0.05))
        pad = int(self.sample_rate * 0.25)
        speech_floor = max(float(self.vad_speech_threshold) * 0.65, 0.0012)
        hits = []
        for start in range(0, audio.size, frame):
            chunk = audio[start:start + frame]
            if chunk.size == 0:
                continue
            rms = float(np.sqrt(np.mean(chunk ** 2) + 1e-8))
            if rms > speech_floor:
                hits.append((start, start + chunk.size))

        if hits:
            start = max(0, hits[0][0] - pad)
            end = min(audio.size, hits[-1][1] + pad)
            audio = audio[start:end]

        if audio.size < int(self.sample_rate * 0.18):
            return np.zeros((0,), dtype=np.float32)
        return np.clip(audio, -1.0, 1.0).astype(np.float32, copy=False)

    def _bounded_asr_timeouts(self, audio_data: np.ndarray) -> tuple[float, float]:
        duration = max(0.1, len(audio_data) / float(self.sample_rate))
        iflytek_cfg = self.config.get("iflytek", {})
        configured_ws = float(iflytek_cfg.get("websocket_timeout_sec", 25))
        configured_http = float(self.asr_timeout)
        realtime_cap = float(self.asr_config.get("realtime_timeout", 10))
        realtime_cap = max(4.0, min(30.0, realtime_cap))

        ws_timeout = min(configured_ws, realtime_cap, max(4.0, duration + 5.0))
        http_timeout = min(configured_http, realtime_cap, max(3.0, duration + 4.0))
        return ws_timeout, http_timeout

    def transcribe_audio(self, audio_data: np.ndarray, trace=None) -> str:
        if audio_data is None:
            self._log_voice_latency(trace, "asr_skip_no_audio")
            return ""

        raw_metrics = self._audio_metrics_text(audio_data)
        audio_data = self._prepare_audio_for_asr(audio_data)
        if audio_data.size == 0:
            self._log_voice_latency(trace, "asr_skip_silent_or_short", raw=raw_metrics)
            return ""

        if not self._asr_lock.acquire(timeout=0.2):
            self.log("ASR 正忙，跳过本次短音频识别，避免请求堆积")
            self._log_voice_latency(trace, "asr_busy_skip", metrics=self._audio_metrics_text(audio_data))
            return ""

        try:
            ws_timeout, http_timeout = self._bounded_asr_timeouts(audio_data)
            self._log_voice_latency(
                trace,
                "asr_start",
                backend="iflytek_ws" if self._ifly_ws_asr_effective else "http",
                metrics=self._audio_metrics_text(audio_data),
                ws_timeout=f"{ws_timeout:.1f}s",
                http_timeout=f"{http_timeout:.1f}s",
            )
            # 科大讯飞 WebSocket 听写（方言等）：仅在三要素齐全且配置开启时启用，避免无凭证时每句都报错
            if self._ifly_ws_asr_effective:
                try:
                    from core.iflytek_ws_asr import transcribe_numpy_with_config

                    ws_started = time.perf_counter()
                    ws_config = dict(self.config)
                    ws_iflytek = dict(ws_config.get("iflytek", {}))
                    ws_iflytek["websocket_timeout_sec"] = ws_timeout
                    ws_config["iflytek"] = ws_iflytek
                    ws_text = transcribe_numpy_with_config(
                        audio_data,
                        self.sample_rate,
                        ws_config,
                        self.asr_speach_type,
                        log_fn=self.log,
                    )
                    ws_text = (ws_text or "").strip()
                    if ws_text:
                        self._log_voice_latency(
                            trace,
                            "asr_ws_done",
                            elapsed_ms=f"{(time.perf_counter() - ws_started) * 1000:.0f}",
                            text_len=len(ws_text),
                        )
                        return ws_text
                except Exception as e:
                    self.log(f"讯飞 WebSocket ASR 失败: {e}")
                    self._log_voice_latency(trace, "asr_ws_error", error=type(e).__name__)
                if not self._ifly_ws_fallback_http:
                    self.log(
                        "ASR：讯飞 WebSocket 得到空文本或报错，且 iflytek.websocket_fallback_http=false，"
                        "已跳过 HTTP 兜底，系统将提示「没听清」。请改为 true（推荐），或检查 .env 中 IFLYTEK_* 凭证与网络。"
                    )
                    self._log_voice_latency(trace, "asr_ws_empty_no_fallback")
                    return ""
                self.log("ASR：讯飞 WebSocket 无有效文字，改用 asr.api_url HTTP 兜底")
                self._log_voice_latency(trace, "asr_ws_fallback_http")

            try:
                # 直接在内存中处理音频数据，避免临时文件操作
                import io
                audio_buffer = io.BytesIO()
                sf.write(audio_buffer, audio_data, self.sample_rate, format='WAV')
                audio_buffer.seek(0)

                result_text = ""
                extra_data = {}
                if self.asr_speach_type:
                    extra_data["speach_type"] = self.asr_speach_type
                if self.asr_language:
                    extra_data["language"] = self.asr_language
                post_kw: dict[str, Any] = {
                    "files": {"file": ("audio.wav", audio_buffer, "audio/wav")},
                    "timeout": http_timeout,
                }
                if extra_data:
                    post_kw["data"] = extra_data
                http_started = time.perf_counter()
                resp = requests.post(self.asr_api_url, **post_kw)
                if resp.status_code == 200:
                    res = resp.json()
                    if isinstance(res, dict):
                        result_text = res.get("text", "") or res.get("result", "")
                    elif isinstance(res, list) and len(res) > 0:
                        first_item = res[0]
                        if isinstance(first_item, dict):
                            result_text = first_item.get("text", "")
                        elif isinstance(first_item, str):
                            result_text = first_item
                else:
                    self.log(f"ASR HTTP {resp.status_code}，应答非成功")
                self._log_voice_latency(
                    trace,
                    "asr_http_done",
                    elapsed_ms=f"{(time.perf_counter() - http_started) * 1000:.0f}",
                    status=resp.status_code,
                    text_len=len((result_text or "").strip()),
                )
                return (result_text or "").strip()
            except Exception as e:
                err_low = str(e).lower()
                if "timeout" in err_low or "timed out" in err_low:
                    self.log(f"ASR 请求超时 ({http_timeout:.1f}s)")
                    self._log_voice_latency(trace, "asr_http_timeout", timeout=f"{http_timeout:.1f}s")
                else:
                    self.log(f"ASR处理错误: {e}")
                    self._log_voice_latency(trace, "asr_http_error", error=type(e).__name__)
                return ""
        finally:
            try:
                self._asr_lock.release()
            except Exception:
                pass

    def _build_llm_payload(self, text: str, system_prompt: str, *, stream: bool) -> dict:
        payload = {
            "model": self.llm_config["model"],
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": text},
            ],
            "temperature": float(self.llm_config.get("temperature", 0.3)),
            "stream": bool(stream),
        }
        try:
            max_tokens = int(self.llm_config.get("max_tokens", 0))
        except (TypeError, ValueError):
            max_tokens = 0
        if max_tokens > 0:
            payload["max_tokens"] = max_tokens
        return payload

    @staticmethod
    def _extract_llm_message(data: dict) -> str:
        choices = data.get("choices") or []
        if not choices:
            return ""
        first = choices[0] or {}
        message = first.get("message") or {}
        content = message.get("content", "")
        if isinstance(content, str):
            return content.strip()
        return ""

    async def call_llm_once(self, text: str, system_prompt: str, trace=None, reason: str = "fallback") -> str:
        payload = self._build_llm_payload(text, system_prompt, stream=False)
        timeout_sec = float(self.llm_config.get("timeout", 15))
        timeout = aiohttp.ClientTimeout(total=max(5.0, timeout_sec))
        self._log_voice_latency(trace, "llm_non_stream_start", reason=reason, text_len=len(text or ""))
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self.llm_config["api_url"], json=payload) as resp:
                    body = await resp.text(errors="replace")
                    if resp.status != 200:
                        body = await resp.text(errors="replace")
                        self.log(f"LLM流式错误响应片段={body[:300]!r}")
                        self.log(f"LLM非流式兜底错误: HTTP {resp.status} 响应片段={body[:300]!r}")
                        self._log_voice_latency(trace, "llm_non_stream_http_error", status=resp.status)
                        return ""
                    try:
                        reply = self._extract_llm_message(json.loads(body))
                    except Exception as e:
                        self.log(f"LLM非流式兜底解析失败: {e} 响应片段={body[:300]!r}")
                        self._log_voice_latency(trace, "llm_non_stream_parse_error", error=type(e).__name__)
                        return ""
                    self._log_voice_latency(trace, "llm_non_stream_done", reply_len=len(reply))
                    return reply
        except Exception as e:
            self.log(f"LLM非流式兜底异常: {e}")
            self._log_voice_latency(trace, "llm_non_stream_error", error=type(e).__name__)
            return ""

    def _llm_unavailable_reply(self) -> str:
        return "我听清了，但大模型服务现在暂时不可用，请稍后再试。"

    async def call_llm_stream(self, text: str, trace=None):
        self._refresh_identity_from_ui()
        self.update_status("🧠 思考中...", "#a78bfa")
        system_prompt = self.current_system_prompt
        if not system_prompt:
            system_prompt = "你是一名专业、有经验的婴儿看护智能语音助手。回答必须紧扣用户问题，听不清或信息不足时先简短澄清，不要猜测或编造；涉及呼吸异常、窒息、摔落、抽搐、高热、持续哭闹等风险时，提醒家长立即查看宝宝并联系医生或急救。语气温柔自然，普通回答控制在2到4句。"
            self.log(f"[DEBUG] current_system_prompt 为空，使用默认提示词")
        else:
            self.log(f"[DEBUG] 使用身份提示词，长度: {len(system_prompt)}")
        
        self.log(f"[DEBUG] 发送给LLM的提示词前100字: {system_prompt[:100]}")
        
        payload = self._build_llm_payload(text, system_prompt, stream=True)
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=None)
        first_delta = False
        llm_started = time.perf_counter()
        self._log_voice_latency(trace, "llm_start", text_len=len(text or ""))
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self.llm_config["api_url"], json=payload) as resp:
                    if resp.status != 200:
                        self.log(f"LLM流式错误: HTTP {resp.status}")
                        self._log_voice_latency(trace, "llm_http_error", status=resp.status)
                        fallback = await self.call_llm_once(
                            text,
                            system_prompt,
                            trace=trace,
                            reason=f"stream_http_{resp.status}",
                        )
                        if fallback:
                            yield fallback
                        else:
                            yield self._llm_unavailable_reply()
                        return
                    async for raw in resp.content:
                        if not raw:
                            continue
                        line = raw.decode("utf-8", errors="ignore").strip()
                        if not line:
                            continue
                        if line.startswith("data:"):
                            line = line[len("data:"):].strip()
                        if line == "[DONE]":
                            break
                        try:
                            obj = json.loads(line)
                            delta = obj["choices"][0].get("delta", {})
                            content = delta.get("content", "")
                            if content:
                                if not first_delta:
                                    first_delta = True
                                    self._log_voice_latency(
                                        trace,
                                        "llm_first_delta",
                                        elapsed_ms=f"{(time.perf_counter() - llm_started) * 1000:.0f}",
                                    )
                                yield content
                        except Exception:
                            continue
        except Exception as e:
            self.log(f"LLM流式异常: {e}")
            self._log_voice_latency(trace, "llm_error", error=type(e).__name__)
            fallback = await self.call_llm_once(text, system_prompt, trace=trace, reason=type(e).__name__)
            if fallback:
                yield fallback
            else:
                yield self._llm_unavailable_reply()
            return
        finally:
            self._log_voice_latency(
                trace,
                "llm_stream_end",
                elapsed_ms=f"{(time.perf_counter() - llm_started) * 1000:.0f}",
                first_delta=first_delta,
            )

    async def respond_streaming(self, user_text: str, trace=None):
        self._refresh_identity_from_ui()
        self._stream_text_queue = asyncio.Queue()
        self._stream_speaker_task = asyncio.create_task(self._stream_speaker(trace=trace))

        buffer = ""
        emitted = False

        def pop_sentences(buf: str):
            outs = []
            strong = "。！？\n"
            start = 0
            for i, ch in enumerate(buf):
                if ch in strong:
                    seg = buf[start:i + 1].strip()
                    if seg:
                        outs.append(seg)
                    start = i + 1
            return outs, buf[start:]

        try:
            async for delta in self.call_llm_stream(user_text, trace=trace):
                if not self.running_flag or self.stop_speaking:
                    break
                buffer += delta
                segs, buffer = pop_sentences(buffer)
                for s in segs:
                    emitted = True
                    await self._stream_text_queue.put(normalize_tts_text(s))

            rest = buffer.strip()
            if rest and self.running_flag and not self.stop_speaking:
                emitted = True
                await self._stream_text_queue.put(normalize_tts_text(rest))
            if not emitted and self.running_flag and not self.stop_speaking:
                await self._stream_text_queue.put(self._llm_unavailable_reply())
        finally:
            if self.running_flag:
                await self._stream_text_queue.put(None)
            if self._stream_speaker_task:
                await self._stream_speaker_task

    def _chunk_log_fields(self, chunk_index=None, chunk_total=None):
        if chunk_index is None:
            return {}
        if chunk_total is None:
            return {"chunk": int(chunk_index) + 1}
        return {"chunk": f"{int(chunk_index) + 1}/{int(chunk_total)}"}

    async def _single_tts_request(
        self,
        text: str,
        tts_params: dict[str, Any] | None = None,
        trace=None,
        chunk_index=None,
        chunk_total=None,
    ):
        text = normalize_tts_text(text)
        if not text:
            return None

        chunk_fields = self._chunk_log_fields(chunk_index, chunk_total)
        allow_disk_cache = text in self.tts_disk_cache_whitelist
        cached = self._get_cached_tts(text, tts_params)
        if cached:
            self._log_voice_latency(trace, "tts_cache_hit", text_len=len(text), bytes=len(cached), **chunk_fields)
            return cached

        async def _request_once():
            payload = {
                "input": text,
                "voice": self.target_voice,
                "response_format": self.tts_config.get("response_format", "wav"),
                "sample_rate": int(self.tts_config.get("sample_rate", 24000)),
            }
            timeout_sec = float(self.tts_config.get("timeout", 8))
            timeout = aiohttp.ClientTimeout(total=max(3.0, timeout_sec))
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(self.tts_api_url, json=payload) as resp:
                    body = await resp.read()
                    if resp.status == 200:
                        if not is_valid_tts_audio(body):
                            snippet = body.decode("utf-8", errors="replace")[:400]
                            self.log(
                                f"⚠️ TTS接口HTTP 200但未返回有效音频 voice={self.target_voice} "
                                f"bytes={len(body)}，可能是空wav头或错误信息: {snippet!r}"
                            )
                            return None
                        return body
                    snippet = body.decode("utf-8", errors="replace")[:400]
                    self.log(
                        f"⚠️ TTS接口失败 HTTP {resp.status} url={self.tts_api_url} "
                        f"文本前20字={text[:20]!r}… 响应片段={snippet!r}"
                    )
                    return None

        # 对于唤醒词回复，减少重试次数，加快响应速度
        max_retries = 1 if text == self.voice_config.get("wake_response", "我在，请讲") else 3
        retry_delay = 0.2
        audio = None

        for attempt in range(max_retries):
            try:
                self._log_voice_latency(
                    trace,
                    "tts_request_start",
                    text_len=len(text),
                    voice=self.target_voice,
                    attempt=attempt + 1,
                    **chunk_fields,
                )
                audio = await _request_once()
                if audio:
                    break
                # 只在非唤醒词回复时进行重试
                if attempt < max_retries - 1 and text != self.voice_config.get("wake_response", "我在，请讲"):
                    await asyncio.sleep(retry_delay)
                    retry_delay *= 2
            except Exception as e:
                self.log(f"⚠️ TTS请求异常(第{attempt + 1}次): {e}")
                # 只在非唤醒词回复时进行重试
                if attempt < max_retries - 1 and text != self.voice_config.get("wake_response", "我在，请讲"):
                    await asyncio.sleep(retry_delay)
                    retry_delay *= 2

        if not audio:
            self.log(
                f"⚠️ 远程TTS多次重试后仍无有效音频 voice={self.target_voice}；"
                "已禁止本地TTS兜底，避免父亲/母亲角色被系统本地音色替代。"
            )
            self._log_voice_latency(trace, "tts_empty", text_len=len(text), **chunk_fields)
            return None

        self._log_voice_latency(trace, "tts_audio_ready", bytes=len(audio), text_len=len(text), **chunk_fields)

        if allow_disk_cache:
            self._put_cached_tts(text, audio, tts_params)
        else:
            self.tts_cache[self._tts_cache_key(text, tts_params)] = audio

        return audio

    async def _speak_local_fallback_async(self, text: str) -> bool:
        if not self.local_tts_fallback_enabled:
            self.log("本地TTS兜底已关闭，保持原远程TTS声色")
            return False
        volume = int(self.get_master_volume() * 100)
        return await asyncio.to_thread(speak_text_locally, text, self.log, 0, volume)

    async def _prewarm_tts_prompts(self):
        prompts = [
            self.voice_config.get("wake_response", "我在，请讲"),
            self.interruption_prompt or "我在听，您说",
            "我没听清",
            "再见",
        ]
        for t in prompts:
            try:
                await self._single_tts_request(t)
            except Exception:
                pass

    def _push_playback_reference(self, data: np.ndarray, fs: int):
        if data is None:
            return
        try:
            x = np.asarray(data, dtype=np.float32)
            if x.ndim == 2:
                x = np.mean(x, axis=1)
            if fs != 16000:
                x = resample_linear(x, fs, 16000)
            x = np.clip(x, -1.0, 1.0)
            if x.size > 0:
                self._play_ref.write(x)
        except Exception:
            pass

    async def _stream_speaker(self, trace=None):
        audio_queue = asyncio.Queue(maxsize=2)
        session = aiohttp.ClientSession()
        first_stream_tts_request = False
        first_stream_tts_ready = False
        first_stream_playback = False

        async def tts_worker():
            nonlocal first_stream_tts_request, first_stream_tts_ready
            try:
                while True:
                    text = await self._stream_text_queue.get()
                    if text is None:
                        await audio_queue.put(None)
                        break
                    text = normalize_tts_text(text)
                    if not text.strip():
                        continue

                    try:
                        payload = {
                            "input": text,
                            "voice": self.target_voice,
                            "response_format": self.tts_config.get("response_format", "wav"),
                            "sample_rate": int(self.tts_config.get("sample_rate", 24000)),
                        }
                        if not first_stream_tts_request:
                            first_stream_tts_request = True
                            self._log_voice_latency(trace, "stream_tts_request_start", text_len=len(text))
                        async with session.post(self.tts_api_url, json=payload, timeout=10) as resp:
                            if resp.status == 200:
                                body = await resp.read()
                                if not is_valid_tts_audio(body):
                                    self.log(
                                        f"TTS合成返回无效音频 voice={self.target_voice} bytes={len(body)}，"
                                        "已跳过本地音色兜底"
                                    )
                                    self._log_voice_latency(
                                        trace,
                                        "stream_tts_invalid_audio",
                                        bytes=len(body),
                                        text_len=len(text),
                                    )
                                    await audio_queue.put(None)
                                    continue
                                if not first_stream_tts_ready:
                                    first_stream_tts_ready = True
                                    self._log_voice_latency(
                                        trace,
                                        "stream_tts_audio_ready",
                                        bytes=len(body),
                                        text_len=len(text),
                                    )
                                await audio_queue.put(body)
                            else:
                                self.log(f"TTS合成失败: {resp.status}")
                                self._log_voice_latency(trace, "stream_tts_http_error", status=resp.status)
                                await self._speak_local_fallback_async(text)
                    except Exception as e:
                        self.log(f"TTS网络异常: {e}")
                        self._log_voice_latency(trace, "stream_tts_error", error=type(e).__name__)
                        await self._speak_local_fallback_async(text)
                        await asyncio.sleep(0.1)
            except Exception as e:
                self.log(f"tts_worker异常: {e}")
                await audio_queue.put(None)

        worker_task = asyncio.create_task(tts_worker())

        try:
            self.is_speaking = True
            self.stop_speaking = False
            self.interruption_state["detected"] = False
            self.update_status("🔊 回复中...", "#3b82f6")

            while self.running_flag:
                audio_data = await audio_queue.get()
                if audio_data is None:
                    break

                if self.stop_speaking:
                    while not audio_queue.empty():
                        try:
                            audio_queue.get_nowait()
                        except Exception:
                            pass
                    break

                try:
                    with io.BytesIO(audio_data) as f:
                        data, fs = sf.read(f, dtype="float32")
                    data = self._apply_master_volume(data)

                    self._push_playback_reference(data, fs)

                    sd.play(data, fs)
                    if not first_stream_playback:
                        first_stream_playback = True
                        self._log_voice_latency(
                            trace,
                            "stream_playback_start",
                            audio_sec=f"{len(data) / float(fs):.2f}",
                        )
                    duration = len(data) / float(fs)
                    start_time = time.time()

                    while time.time() - start_time < duration:
                        if self.stop_speaking or not self.running_flag:
                            sd.stop()
                            break

                        if (
                            self.interruption_enabled
                            and (not self._playing_interrupt_prompt)
                            and self._detect_speech_interrupt()
                        ):
                            self.interruption_state["detected"] = True
                            self.stop_speaking = True
                            sd.stop()
                            break

                        await asyncio.sleep(0.02)

                    if self.stop_speaking:
                        break

                except Exception as e:
                    self.log(f"播放出错: {e}")

        finally:
            self.is_speaking = False
            try:
                await session.close()
            except Exception:
                pass
            try:
                sd.stop()
            except Exception:
                pass
            if not worker_task.done():
                worker_task.cancel()
            self._log_voice_latency(trace, "stream_response_done", interrupted=bool(self.stop_speaking))

        if self.interruption_state.get("detected"):
            self.interruption_state["detected"] = False
            self.in_conversation = True
            self.update_status("👂 聆听指令...", "#f59e0b")

            self._playing_interrupt_prompt = True
            self.stop_speaking = False
            try:
                prompt_audio = await self._single_tts_request(self.interruption_prompt)
                if prompt_audio:
                    await self._play_audio_bytes(prompt_audio, allow_interrupt=False)
                else:
                    await self._speak_local_fallback_async(self.interruption_prompt)
            finally:
                self._playing_interrupt_prompt = False
                # 确保is_speaking状态正确重置，允许录音继续
                self.is_speaking = False

    async def _play_audio_bytes(
        self,
        audio_bytes: bytes,
        allow_interrupt=True,
        trace=None,
        chunk_index=None,
        chunk_total=None,
    ):
        if not audio_bytes:
            return

        # 阻塞获取锁，确保音频按顺序播放
        if not self._play_lock.acquire(blocking=True):
            self.log("播放被跳过：当前有其他音频正在播放")
            return

        try:
            self.log(f"播放音频，数据大小: {len(audio_bytes)} bytes")
            
            with io.BytesIO(audio_bytes) as f:
                data, fs = sf.read(f, dtype="float32")
            data = self._apply_master_volume(data)

            self._push_playback_reference(data, fs)

            # 停止当前可能正在播放的音频
            try:
                sd.stop()
            except Exception:
                pass
                
            # 开始播放新音频
            sd.play(data, fs)
            
            dur = len(data) / float(fs)
            chunk_fields = self._chunk_log_fields(chunk_index, chunk_total)
            self._log_voice_latency(trace, "playback_start", audio_sec=f"{dur:.2f}", **chunk_fields)
            start = time.time()

            # 等待播放完成
            while time.time() - start < dur:
                if not self.running_flag or self.stop_speaking:
                    try:
                        sd.stop()
                    except Exception:
                        pass
                    return

                if allow_interrupt and self.interruption_enabled and (not self._playing_interrupt_prompt):
                    if self._detect_speech_interrupt():
                        self.interruption_state["detected"] = True
                        self.stop_speaking = True
                        try:
                            sd.stop()
                        except Exception:
                            pass
                        return

                await asyncio.sleep(0.01)

            # 确保音频停止
            try:
                sd.stop()
            except Exception:
                pass
                
            self.log("播放完成")
            self._log_voice_latency(trace, "playback_done", audio_sec=f"{dur:.2f}", **chunk_fields)
            
        except Exception as e:
            import traceback
            self.log(f"播放出错: {e}")
            self._log_voice_latency(trace, "playback_error", error=type(e).__name__)
        finally:
            # 确保锁被释放
            try:
                self._play_lock.release()
            except Exception:
                pass

    async def speak_async(self, text: str, trace=None):
        self._refresh_identity_from_ui()
        text = normalize_tts_text(text)
        if not text:
            return

        self.is_speaking = True
        self.stop_speaking = False
        self.interruption_state["detected"] = False
        self.update_status("🔊 回复中...", "#3b82f6")

        chunks = self._split_chunks(text)
        interrupted = False

        async def tts_worker(queue):
            cancelled = False
            try:
                for idx, chunk in enumerate(chunks):
                    if self.stop_speaking or not self.running_flag:
                        break
                    audio = await self._single_tts_request(
                        chunk,
                        trace=trace,
                        chunk_index=idx,
                        chunk_total=len(chunks),
                    )
                    await queue.put((idx, chunk, audio))
            except asyncio.CancelledError:
                cancelled = True
                raise
            except Exception as e:
                self.log(f"TTS预合成线程异常: {e}")
            finally:
                if cancelled:
                    try:
                        queue.put_nowait(None)
                    except asyncio.QueueFull:
                        pass
                else:
                    await queue.put(None)

        try:
            audio_queue = asyncio.Queue(maxsize=2)
            worker_task = asyncio.create_task(tts_worker(audio_queue))

            while self.running_flag:
                item = await audio_queue.get()
                if item is None:
                    break

                idx, chunk, audio = item
                if self.stop_speaking or not self.running_flag:
                    interrupted = True
                    break

                try:
                    if not audio:
                        self.log(f"TTS失败: {chunk[:15]}...")
                        await self._speak_local_fallback_async(chunk)
                        continue

                    await self._play_audio_bytes(
                        audio,
                        allow_interrupt=True,
                        trace=trace,
                        chunk_index=idx,
                        chunk_total=len(chunks),
                    )

                    if self.interruption_state.get("detected"):
                        interrupted = True
                        break
                except Exception as e:
                    self.log(f"处理出错: {e}")
                    continue
        finally:
            try:
                if "worker_task" in locals() and not worker_task.done():
                    worker_task.cancel()
                    try:
                        await worker_task
                    except asyncio.CancelledError:
                        pass
            except Exception:
                pass
            interrupted = interrupted or bool(self.stop_speaking or self.interruption_state.get("detected"))
            self.is_speaking = False
            self.stop_speaking = False
            try:
                sd.stop()
            except Exception:
                pass
            self._log_voice_latency(trace, "speak_done", chunks=len(chunks), interrupted=interrupted)

        if self.interruption_state.get("detected"):
            self.interruption_state["detected"] = False
            self.in_conversation = True
            self.update_status("👂 聆听指令...", "#f59e0b")

            self._playing_interrupt_prompt = True
            self.stop_speaking = False
            try:
                prompt_audio = await self._single_tts_request(self.interruption_prompt)
                if prompt_audio:
                    await self._play_audio_bytes(prompt_audio, allow_interrupt=False)
                else:
                    await self._speak_local_fallback_async(self.interruption_prompt)
            except Exception as e:
                self.log(f"播放提示出错: {e}")
            finally:
                self._playing_interrupt_prompt = False
                # 确保is_speaking状态正确重置，允许录音继续
                self.is_speaking = False

    def _split_chunks(self, text: str, max_chars=40):
        parts = re.split(r"([。！？\n])", text)
        buf, out = "", []
        for p in parts:
            if not p:
                continue
            buf += p
            if p in "。！？\n":
                if buf.strip():
                    out.append(buf.strip())
                buf = ""
        if buf.strip():
            out.append(buf.strip())

        chunks = []
        for s in out:
            if len(s) <= max_chars:
                chunks.append(s)
            else:
                for i in range(0, len(s), max_chars):
                    chunks.append(s[i:i + max_chars])

        # 过滤纯标点或空白，避免把单个“，/。/？”送进 TTS 造成 tts_empty 和无意义等待。
        chunks = [c for c in chunks if c.strip() and re.search(r"[\w\u4e00-\u9fff]", c)]
        return chunks if chunks else [text]

    async def _unified_standby_free_listen_iteration(self):
        """与整包助手合并时：待机下可不唤醒，同一路 ASR（方言配置）点播或闲聊。"""
        self.update_status("🎧 聆听点播/闲聊…", "#38bdf8")
        duck_cb, restore_cb = self.music_duck_hooks or (None, None)

        if duck_cb:
            await self.loop.run_in_executor(self.io_executor, duck_cb)
        audio = None
        try:
            audio = await self.loop.run_in_executor(self.io_executor, lambda: self.record_audio(False))
        finally:
            if restore_cb:
                await self.loop.run_in_executor(self.io_executor, restore_cb)

        if audio is None:
            await asyncio.sleep(self.music_unified_listen_gap_sec)
            return

        trace = self._new_voice_latency_trace("standby_free")
        self._log_voice_latency(trace, "audio_captured", metrics=self._audio_metrics_text(audio))
        text = await self.loop.run_in_executor(self.io_executor, lambda: self.transcribe_audio(audio, trace=trace))
        utter = (text or "").strip()
        if len(utter) < self.music_llm_min_len:
            self._log_voice_latency(trace, "utterance_ignored_short", text_len=len(utter))
            await asyncio.sleep(self.music_unified_listen_gap_sec)
            return

        self._refresh_identity_from_ui()
        self.log(f"用户: {utter}")

        identity_id = self.detect_identity_switch(utter)
        if identity_id and self.switch_identity(identity_id):
            if self.identity_switch_notify:
                try:
                    self.identity_switch_notify(identity_id)
                except Exception:
                    pass
            await self.speak_async(f"已切换到{self.current_identity_name}身份", trace=trace)
            await asyncio.sleep(self.music_unified_listen_gap_sec)
            return

        if "退出" in utter:
            await self.speak_async("再见", trace=trace)
            await asyncio.sleep(self.music_unified_listen_gap_sec)
            return

        if await self._try_handle_direct_command(utter, trace=trace):
            self.log("已执行直接语音指令（音乐/故事），跳过 LLM")
            await asyncio.sleep(self.music_unified_listen_gap_sec)
            return

        if bool(self.config.get("music", {}).get("fallback_to_llm_chat", True)):
            self.log("AI: (streaming)")
            await self.respond_streaming(utter, trace=trace)
        await asyncio.sleep(self.music_unified_listen_gap_sec)

    async def _main_loop(self):
        self.log("等待唤醒词: " + self.voice_config["wake_word"])

        while self.running_flag:
            try:
                if self.in_conversation:
                    self._refresh_identity_from_ui()
                    self.update_status("👂 聆听指令...", "#f59e0b")
                    trace = self._new_voice_latency_trace("conversation")
                    self._log_voice_latency(trace, "listen_start")
                    audio = await self.loop.run_in_executor(self.io_executor, lambda: self.record_audio(False, trace=trace))

                    if audio is None:
                        self.log("未检测到语音，对话结束")
                        self.update_status("🛡️ 监控/待机", "#10b981")
                        self.in_conversation = False
                        continue

                    text = await self.loop.run_in_executor(self.io_executor, lambda: self.transcribe_audio(audio, trace=trace))
                    if not text:
                        self._log_voice_latency(trace, "asr_empty_prompt_retry")
                        await self.speak_async("我没听清，请再说一遍", trace=trace)
                        continue

                    self.log(f"用户: {text}")
                    self._log_voice_latency(trace, "asr_text_ready", text_len=len(text))

                    identity_id = self.detect_identity_switch(text)
                    if identity_id:
                        if self.switch_identity(identity_id):
                            if self.identity_switch_notify:
                                try:
                                    self.identity_switch_notify(identity_id)
                                except Exception:
                                    pass
                            await self.speak_async(f"已切换到{self.current_identity_name}身份", trace=trace)
                        continue

                    if "退出" in text:
                        await self.speak_async("再见", trace=trace)
                        self.in_conversation = False
                        continue

                    if await self._try_handle_direct_command(text, trace=trace):
                        self.log("已执行直接语音指令，跳过 LLM 对话")
                        continue

                    self.log("AI: (streaming)")
                    await self.respond_streaming(text, trace=trace)

                else:
                    self._refresh_identity_from_ui()
                    # 只有明确关闭唤醒词时，待机才允许自由听写和闲聊，避免普通环境说话触发回复。
                    if self.music_unified_assistant and not self.music_require_wake:
                        await self._unified_standby_free_listen_iteration()
                        continue

                    self.update_status("🛡️ 监控/待机", "#10b981")
                    audio = await self.loop.run_in_executor(self.io_executor, lambda: self.record_audio(True))

                    if audio is not None:
                        trace = self._new_voice_latency_trace("wake")
                        self._log_voice_latency(trace, "wake_audio_captured", metrics=self._audio_metrics_text(audio))
                        # 先进行本地唤醒词检测，基于音频能量和时长
                        if self._local_wake_word_detect(audio):
                            self.log("本地检测到唤醒词！")
                            self._log_voice_latency(trace, "local_wake_candidate")
                            text = await self.loop.run_in_executor(self.io_executor, lambda: self.transcribe_audio(audio, trace=trace))
                            wake_command = self._extract_after_wake_word(text)
                            if wake_command is None:
                                self.log("本地唤醒候选未通过 ASR 唤醒词确认，已忽略")
                                self._log_voice_latency(trace, "wake_rejected_by_asr", text_len=len(text or ""))
                                continue
                            self._log_voice_latency(trace, "wake_confirmed", command_len=len(wake_command or ""))
                            if wake_command and await self._try_handle_direct_command(wake_command, trace=trace):
                                self.log("本地唤醒后识别到直接语音指令，已执行")
                                continue
                            self.in_conversation = True
                            await self.speak_async(self.voice_config["wake_response"], trace=trace)
                        else:
                            # 如果本地检测失败，再使用ASR进行检测
                            text = await self.loop.run_in_executor(self.io_executor, lambda: self.transcribe_audio(audio, trace=trace))
                            wake_command = self._extract_after_wake_word(text)
                            if wake_command is not None:
                                self.log("ASR检测到唤醒词！")
                                self._log_voice_latency(trace, "wake_confirmed", command_len=len(wake_command or ""))
                                if wake_command and await self._try_handle_direct_command(wake_command, trace=trace):
                                    self.log("唤醒词后识别到直接语音指令，已执行")
                                    continue
                                self.in_conversation = True
                                await self.speak_async(self.voice_config["wake_response"], trace=trace)
                            else:
                                self._log_voice_latency(trace, "wake_not_matched", text_len=len(text or ""))

            except Exception as e:
                import traceback
                error_str = str(e)
                error_type = type(e).__name__

                if "TTS" in error_type or "audio" in error_str.lower():
                    self.log(f"音频处理异常: {e}")
                    self.update_status("⚠️ 音频异常", "#f59e0b")
                elif "ASR" in error_type or "transcribe" in error_str.lower():
                    self.log(f"语音识别异常: {e}")
                    self.update_status("⚠️ 识别异常", "#f59e0b")
                elif "network" in error_str.lower() or "timeout" in error_str.lower():
                    self.log(f"网络异常: {e}")
                    self.update_status("⚠️ 网络异常", "#ef4444")
                else:
                    self.log(f"系统异常: {e}")
                    self.log(f"异常详情: {traceback.format_exc()}")
                    self.update_status("⚠️ 系统异常", "#f59e0b")

                await asyncio.sleep(1.0)

    async def _audio_cry_monitor_loop(self):
        if not self.audio_cry_detection_enabled:
            self.log("[哭声监听] 已关闭：config.audio_cry_detection.enabled=false")
            return
        if not self.cry_event_callback:
            self.log("[哭声监听] 未启动：缺少 crying 事件回调")
            return
        try:
            from core.cry_sound_detector import (
                DEFAULT_SAMPLE_RATE,
                CrySoundGateConfig,
                detect_cry_sound,
                evaluate_cry_sound_candidate,
            )
        except Exception as e:
            self.log(f"[哭声监听] 检测器加载失败，已关闭: {e}")
            return

        gate_config = CrySoundGateConfig(
            threshold=self.audio_cry_threshold,
            weak_threshold=self.audio_cry_weak_threshold,
            min_rms=self.audio_cry_min_rms,
            min_peak=self.audio_cry_min_peak,
            weak_min_rms=self.audio_cry_weak_min_rms,
            weak_min_peak=self.audio_cry_weak_min_peak,
            min_active_ratio=self.audio_cry_min_active_ratio,
            min_band_ratio=self.audio_cry_min_band_ratio,
        )
        self.log(
            f"[哭声监听] 已开启：window={self.audio_cry_window_sec:.1f}s "
            f"interval={self.audio_cry_interval_sec:.1f}s threshold={self.audio_cry_threshold:.2f}"
        )
        frame_cursor = self.mic.frames_written if self.mic else 0
        buffer = np.zeros((0,), dtype=np.float32)
        max_samples = int(DEFAULT_SAMPLE_RATE * self.audio_cry_window_sec)

        while self.running_flag:
            try:
                await asyncio.sleep(self.audio_cry_interval_sec)
                if not self.mic or not self.mic.is_running():
                    frame_cursor = 0
                    continue

                chunk, frame_cursor = self.mic.read_since(
                    frame_cursor,
                    max_seconds=max(0.5, self.audio_cry_interval_sec + 0.4),
                )
                if chunk.size == 0:
                    continue

                buffer = np.concatenate([buffer, chunk.astype(np.float32, copy=False)])
                if buffer.size > max_samples:
                    buffer = buffer[-max_samples:]
                if buffer.size < int(DEFAULT_SAMPLE_RATE * 1.2):
                    continue

                if self.is_speaking or self.in_conversation or self._playing_interrupt_prompt:
                    self._audio_cry_candidate_count = 0
                    continue

                now = time.time()
                if now - self._audio_cry_last_event_at < self.audio_cry_cooldown_sec:
                    continue

                result = detect_cry_sound(buffer, DEFAULT_SAMPLE_RATE, source="microphone")
                if (
                    self.audio_cry_debug_log_interval_sec > 0
                    and now - self._audio_cry_last_diag_at >= self.audio_cry_debug_log_interval_sec
                ):
                    self._audio_cry_last_diag_at = now
                    decision = evaluate_cry_sound_candidate(result, gate_config)
                    if decision.too_quiet:
                        self.log(
                            f"[哭声监听] 输入过低，暂未收到可判断的哭声 "
                            f"confidence={result.confidence:.3f} rms={result.rms:.4f} peak={result.peak:.4f} "
                            f"weak_min_rms={self.audio_cry_weak_min_rms:.4f} weak_min_peak={self.audio_cry_weak_min_peak:.4f}"
                        )
                    else:
                        failed = ",".join(decision.failed_gates) if decision.failed_gates else "none"
                        self.log(
                            f"[哭声监听] 监听中 confidence={result.confidence:.3f} "
                            f"rms={result.rms:.4f} peak={result.peak:.4f} "
                            f"band={result.cry_band_ratio:.3f} active={result.active_ratio:.3f} "
                            f"gate={decision.mode or 'no'} failed={failed}"
                        )

                decision = evaluate_cry_sound_candidate(result, gate_config)
                is_candidate = decision.is_candidate
                if is_candidate:
                    self._audio_cry_candidate_count += 1
                    self.log(
                        f"[哭声监听] 候选哭声 {self._audio_cry_candidate_count}/{self.audio_cry_confirmations} "
                        f"mode={decision.mode} confidence={result.confidence:.3f} "
                        f"rms={result.rms:.4f} peak={result.peak:.4f}"
                    )
                else:
                    if self._audio_cry_candidate_count:
                        self.log(f"[哭声监听] 候选中断 confidence={result.confidence:.3f}")
                    self._audio_cry_candidate_count = 0

                if self._audio_cry_candidate_count < self.audio_cry_confirmations:
                    continue

                self._audio_cry_candidate_count = 0
                self._audio_cry_last_event_at = now
                event = {
                    "event": "baby_crying_audio",
                    "state_id": "crying",
                    "category": "哭闹",
                    "source": "audio_cry_detector",
                    "description": "麦克风检测到婴儿哭声",
                    "stable_confirmed": True,
                    "force_dispatch": True,
                    "timestamp": now,
                    **result.to_event_metadata(),
                    "cry_gate": decision.mode,
                }
                self.log(f"[哭声监听] 已触发哭闹状态: confidence={result.confidence:.3f}")
                try:
                    self.cry_event_callback(event)
                except Exception as e:
                    self.log(f"[哭声监听] 发布事件失败: {e}")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.log(f"[哭声监听] 循环异常: {e}")
                await asyncio.sleep(1.0)

    def _start_audio_cry_monitor_task(self) -> bool:
        if not self.running_flag:
            self.log("[哭声监听] 未启动：语音助手未运行")
            return False
        task = self._audio_cry_monitor_task
        if task is not None and not task.done():
            self.log("[哭声监听] 已在运行，跳过重复启动")
            return True
        self._audio_cry_monitor_task = asyncio.create_task(self._audio_cry_monitor_loop())
        return True

    def ensure_audio_cry_monitor(self):
        loop = self.loop
        if not loop or not loop.is_running():
            self.log("[哭声监听] 暂无法启动：语音事件循环未就绪")
            return False
        try:
            loop.call_soon_threadsafe(self._start_audio_cry_monitor_task)
            return True
        except Exception as e:
            self.log(f"[哭声监听] 启动请求失败: {e}")
            return False

    def start_thread(self):
        with self._thread_lock:
            if self._thread and self._thread.is_alive():
                self.log("语音助手线程已在运行")
                return
            self.running_flag = True
            self.stop_speaking = False
            self._thread = threading.Thread(target=self._entry_point, daemon=True, name="VoiceAssistantThread")
            self._thread.start()

    def _entry_point(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)

        async def _bootstrap():
            self._refresh_identity_from_ui()
            await self._ensure_mic_running_async()
            asyncio.create_task(self._prewarm_tts_prompts())
            self._start_audio_cry_monitor_task()
            self.loop.run_in_executor(self.io_executor, self._ensure_vad_model)
            await self._main_loop()

        try:
            self.loop.run_until_complete(_bootstrap())
        except Exception as e:
            if self.running_flag:
                self.log(f"语音助手线程异常退出: {e}")
        finally:
            try:
                pending = [task for task in asyncio.all_tasks(self.loop) if not task.done()]
                for task in pending:
                    task.cancel()
                if pending:
                    self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            except Exception:
                pass
            try:
                self.loop.close()
            except Exception:
                pass

    def stop(self):
        self.running_flag = False
        self.stop_speaking = True
        self.is_speaking = False
        try:
            sd.stop()
        except Exception:
            pass
        if hasattr(self, "mic") and self.mic:
            self.mic.stop()
        thread = self._thread
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._thread = None


class VoiceAgent:
    def __init__(self, redis_client, log_callback, tts_provider=None, config_path=None):
        self.redis_client = redis_client
        self.log_callback = log_callback
        self.tts_provider = tts_provider
        self.config_path = config_path or str(Path(__file__).resolve().parents[1] / "config.json")
        self.tts_config, self.default_voice_id = self._load_standalone_tts_config()
        self.identity_voice_map = self._load_identity_voice_map()
        _tts_url_override = (os.getenv("BABY_TTS_API_URL", "") or "").strip()
        if _tts_url_override:
            self.tts_config["api_url"] = _tts_url_override
        self.local_tts_fallback_enabled = bool(self.tts_config.get("local_fallback_enabled", False))
        self._standalone_master_volume = self._load_standalone_master_volume()
        self.is_playing = False
        self.play_thread = None
        self.scene_audio_thread = None
        self.scene_audio_stop_event = threading.Event()
        self.scene_mixer = None
        self.scene_audio_lock = threading.RLock()
        self.tts_playback_lock = threading.Lock()
        self.state_audio_generation = 0
        self.scene_audio_cache_dir = Path(__file__).resolve().parents[1] / "cache" / "scene_audio"
        self.scene_audio_cache_dir.mkdir(parents=True, exist_ok=True)
        self.scene_audio_suspended_by_active = False
        self.latest_passive_scene_audio = None
        self.latest_passive_scene_state_id = None
        self.current_scene_audio_path = None
        self.current_scene_audio_state_id = None
        self.current_scene_audio_config = None
        self.paused_scene_audio_config = None
        self._scene_audio_explicitly_paused = False
        self._passive_playlist = []
        self._passive_playlist_index = 0
        self._duck_saved_volume = None
        self._music_manifest_cached = None
        self.user_task_lock = threading.RLock()
        self._active_user_tasks = {}
        self._user_task_seq = 0
        self.user_audio_interrupt_callback = None
        self._pending_state_command = None
        self._pending_state_expires_at = 0.0
        self._pending_state_timer = None
        self._pending_state_ttl_sec = 90.0
        self.log("VoiceAgent initialized.")

    def log(self, message):
        formatted = f"[VoiceAgent] {message}"
        if self.log_callback:
            try:
                self.log_callback(formatted)
            except UnicodeEncodeError:
                safe_message = formatted.encode("gbk", errors="replace").decode("gbk")
                print(safe_message)
            except Exception:
                pass
        else:
            try:
                print(formatted)
            except UnicodeEncodeError:
                print(formatted.encode("gbk", errors="replace").decode("gbk"))

    def start_thread(self):
        self.log("VoiceAgent thread started.")

    def _load_standalone_tts_config(self):
        default_tts_config = {
            "api_url": "http://223.247.96.246:30028/v1/audio/generate_speech",
            "voice": "001",
            "response_format": "wav",
            "sample_rate": 24000,
            "timeout": 8,
        }
        default_voice_id = "001"
        try:
            if os.path.exists(self.config_path):
                with open(self.config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
                default_tts_config.update(config.get("tts", {}))
                identities = config.get("identities", {})
                default_identity = identities.get("default", "nanny")
                for item in identities.get("list", []):
                    if item.get("id") == default_identity:
                        default_voice_id = item.get("voice_id", default_voice_id)
                        break
        except Exception as e:
            self.log(f"读取独立TTS配置失败，将使用默认配置: {e}")
        return default_tts_config, default_voice_id

    def _load_standalone_master_volume(self):
        try:
            if os.path.exists(self.config_path):
                with open(self.config_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                return max(0.1, min(1.0, float(cfg.get("audio_output", {}).get("master_volume", 1.0))))
        except Exception:
            pass
        return 1.0

    def _load_identity_voice_map(self):
        voices = {}
        try:
            if os.path.exists(self.config_path):
                with open(self.config_path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                for item in cfg.get("identities", {}).get("list", []):
                    identity_id = str(item.get("id") or "").strip()
                    voice_id = str(item.get("voice_id") or "").strip()
                    if identity_id and voice_id:
                        voices[identity_id] = voice_id
        except Exception as e:
            self.log(f"读取身份音色配置失败: {e}")
        return voices

    def set_output_identity(self, identity_id: str):
        voice_id = self.identity_voice_map.get(str(identity_id or "").strip())
        if not voice_id:
            return False
        self.default_voice_id = voice_id
        self.log(f"[IDENTITY] 状态播报远程TTS音色已同步: identity={identity_id} voice={voice_id}")
        return True

    def _current_master_volume(self):
        provider = self.tts_provider
        if provider is not None and hasattr(provider, "get_master_volume"):
            try:
                return max(0.1, min(1.0, float(provider.get_master_volume())))
            except Exception:
                pass
        return max(0.1, min(1.0, float(self._standalone_master_volume)))

    def _state_name_for_log(self, state_id, state_name=""):
        if state_name:
            return str(state_name)
        if state_id == "unknown_person_alert":
            return "未知人员提醒"
        try:
            config = BabyStateConfig.get_state_config(str(state_id or ""))
            if config:
                return str(config.get("name") or state_id)
        except Exception:
            pass
        return str(state_id or "unknown")

    def _tts_log_preview(self, text, limit=80):
        compact = normalize_tts_text(text).replace("\n", " ")
        if len(compact) > limit:
            return compact[:limit] + "..."
        return compact

    def _log_state_tts_line(self, state_id, text, *, state_name="", source="", category="", phase="准备播报"):
        resolved_name = self._state_name_for_log(state_id, state_name)
        details = [
            f"phase={phase}",
            f"state={resolved_name}({state_id or 'unknown'})",
        ]
        if source:
            details.append(f"source={source}")
        if category:
            details.append(f"category={category}")
        details.append(f'text="{self._tts_log_preview(text)}"')
        self.log("[状态TTS] " + " ".join(details))

    def set_user_audio_interrupt_callback(self, callback):
        self.user_audio_interrupt_callback = callback

    def begin_user_task(self, kind="user_task", detail=""):
        with self.user_task_lock:
            self._user_task_seq += 1
            token = f"{time.time():.3f}:{self._user_task_seq}"
            self._active_user_tasks[token] = {
                "kind": kind or "user_task",
                "detail": str(detail or "")[:80],
                "started_at": time.time(),
            }
        self.log(f"user audio task started: {kind or 'user_task'}")
        return token

    def end_user_task(self, token):
        if not token:
            return
        should_retry = False
        with self.user_task_lock:
            task = self._active_user_tasks.pop(token, None)
            should_retry = not self._active_user_tasks and self._pending_state_command is not None
        if task:
            self.log(f"user audio task ended: {task.get('kind', 'user_task')}")
        if should_retry:
            self._schedule_pending_state_retry(delay=0.2)

    def _has_active_user_audio_locked(self):
        if self._active_user_tasks:
            return True
        if self.scene_audio_suspended_by_active:
            return True
        current_state = self.current_scene_audio_state_id or ""
        if isinstance(current_state, str) and current_state.startswith("voice_play_"):
            return True
        provider = self.tts_provider
        if provider is not None and bool(getattr(provider, "is_speaking", False)):
            return True
        return False

    def is_user_audio_active(self):
        with self.user_task_lock:
            return self._has_active_user_audio_locked()

    def _audio_policy_from_command(self, command_data):
        policy = dict(VOICE_DEFAULT_AUDIO_POLICY)
        state_id = command_data.get("state_id", "")
        policy.update(VOICE_STATE_AUDIO_POLICIES.get(state_id, {}))
        incoming = command_data.get("audio_policy")
        if isinstance(incoming, dict):
            policy.update(incoming)
        return policy

    def _store_pending_state_command(self, command_data):
        with self.user_task_lock:
            self._pending_state_command = dict(command_data)
            self._pending_state_expires_at = time.time() + self._pending_state_ttl_sec
        self._schedule_pending_state_retry(delay=2.0)

    def _schedule_pending_state_retry(self, delay=2.0):
        with self.user_task_lock:
            timer = self._pending_state_timer
            if timer is not None and timer.is_alive():
                return
            self._pending_state_timer = threading.Timer(delay, self._try_run_pending_state_command)
            self._pending_state_timer.daemon = True
            self._pending_state_timer.start()

    def _try_run_pending_state_command(self):
        command = None
        should_reschedule = False
        with self.user_task_lock:
            self._pending_state_timer = None
            if not self._pending_state_command:
                return
            if time.time() > self._pending_state_expires_at:
                self.log("pending state audio expired while user task was active")
                self._pending_state_command = None
                self._pending_state_expires_at = 0.0
                return
            if self._has_active_user_audio_locked():
                should_reschedule = True
            else:
                command = self._pending_state_command
                self._pending_state_command = None
                self._pending_state_expires_at = 0.0
        if should_reschedule:
            self._schedule_pending_state_retry(delay=2.0)
            return
        if command:
            self.log(f"replaying deferred state audio: {command.get('state_id', 'unknown')}")
            self.handle_soothing_command(command)

    def _interrupt_user_audio_for_state(self, state_id):
        provider = self.tts_provider
        if provider is not None:
            try:
                provider.stop_speaking = True
            except Exception:
                pass
        try:
            if self.user_audio_interrupt_callback:
                self.user_audio_interrupt_callback(state_id)
        except Exception as e:
            self.log(f"user audio interrupt callback failed: {e}")
        try:
            sd.stop()
        except Exception:
            pass
        with self.scene_audio_lock:
            self.scene_audio_suspended_by_active = False
            self.state_audio_generation += 1
            self._stop_scene_audio(clear_state=True)
        self.log(f"user audio interrupted by critical state: {state_id}")

    def _should_accept_soothing_command(self, command_data):
        policy = self._audio_policy_from_command(command_data)
        state_id = command_data.get("state_id", "unknown")
        if not self.is_user_audio_active():
            return True

        priority = str(policy.get("priority", "passive")).lower()
        if policy.get("interrupt_user_task") or priority == "critical":
            self._interrupt_user_audio_for_state(state_id)
            return True

        if policy.get("defer_if_user_active"):
            self._store_pending_state_command(command_data)
            self.log(f"state audio deferred during user task: {state_id}")
            return False

        self.log(f"state audio skipped during user task: {state_id}")
        return False

    def handle_soothing_command(self, command_data):
        self.log(f"Received soothing command: {command_data}")

        command = command_data.get("command")
        state_id = command_data.get("state_id", "unknown")
        state_name = command_data.get("state_name", "")
        if not self._should_accept_soothing_command(command_data):
            return
        scene_audio = command_data.get("scene_audio", {})
        generation, pending_scene_audio = self._prepare_scene_audio(scene_audio, state_id)
        
        if command == "play_text_to_speech":
            text = command_data.get("text", "")
            self._play_text_to_speech(
                text,
                state_id,
                command_data.get("tts_params", {}),
                generation=generation,
                pending_scene_audio=pending_scene_audio,
                state_name=state_name,
                source=command_data.get("source", ""),
                category=command_data.get("category", ""),
            )
        elif command == "play_music":
            self._apply_prepared_scene_audio(generation, pending_scene_audio, state_id)
            self._play_music(state_id)
        elif command == "play_white_noise":
            self._apply_prepared_scene_audio(generation, pending_scene_audio, state_id)
            fallback_tts = command_data.get("fallback_tts", "")
            self._play_white_noise(fallback_tts, state_id)
        elif command == "play_parent_voice":
            self._apply_prepared_scene_audio(generation, pending_scene_audio, state_id)
            self._play_parent_voice()
        else:
            self.log(f"Unknown command: {command}")

    def _play_text_to_speech(
        self,
        text,
        state_id="unknown",
        tts_params=None,
        generation=None,
        pending_scene_audio=None,
        state_name="",
        source="",
        category="",
    ):
        text = normalize_tts_text(text)
        if not text:
            self._apply_prepared_scene_audio(generation, pending_scene_audio, state_id)
            return
        self._log_state_tts_line(
            state_id,
            text,
            state_name=state_name,
            source=source,
            category=category,
            phase="准备播报",
        )

        def play_tts():
            try:
                self.is_playing = True
                audio_bytes = None

                if self.tts_provider:
                    loop = asyncio.new_event_loop()
                    asyncio.set_event_loop(loop)
                    try:
                        audio_bytes = loop.run_until_complete(
                            self.tts_provider._single_tts_request(text, tts_params or {})
                        )
                    finally:
                        loop.close()
                else:
                    audio_bytes = self._single_tts_request_standalone(text, tts_params or {})

                if is_valid_tts_audio(audio_bytes):
                    with io.BytesIO(audio_bytes) as f:
                        data, samplerate = sf.read(f, dtype="float32")
                    data = self._apply_tts_playback_params(data, tts_params or {})
                    with self.tts_playback_lock:
                        self._log_state_tts_line(
                            state_id,
                            text,
                            state_name=state_name,
                            source=source,
                            category=category,
                            phase="开始播放",
                        )
                        sd.stop()
                        sd.play(data, samplerate)
                        sd.wait()
                    self.log(f"TTS播放完成: '{text}' (state: {state_id})")
                else:
                    if self.local_tts_fallback_enabled:
                        self._log_state_tts_line(
                            state_id,
                            text,
                            state_name=state_name,
                            source=source,
                            category=category,
                            phase="开始本地兜底",
                        )
                    if self._speak_local_fallback(text, tts_params or {}):
                        self.log(f"本地TTS兜底播放完成: '{text}' (state: {state_id})")
                    else:
                        hint = ""
                        if not self.local_tts_fallback_enabled:
                            hint = "（已禁止本地TTS兜底，避免角色音色变成系统本地音色）"
                        self.log(f"❌ 远程TTS生成失败: '{text}'{hint}")
            except Exception as e:
                self.log(f"TTS播放错误: {e}")
            finally:
                self.is_playing = False
                self._apply_prepared_scene_audio(generation, pending_scene_audio, state_id)

        threading.Thread(target=play_tts, daemon=True).start()

    def _apply_tts_playback_params(self, data, tts_params):
        """Apply scene volume without altering the remote TTS waveform."""
        try:
            volume = float((tts_params or {}).get("volume", 1.0))
        except (TypeError, ValueError):
            volume = 1.0
        volume = max(0.0, min(1.0, volume)) * self._current_master_volume()
        audio = np.asarray(data, dtype=np.float32)
        if audio.size == 0:
            return audio
        return np.clip(audio * volume, -1.0, 1.0)

    def _single_tts_request_standalone(self, text, tts_params=None):
        text = normalize_tts_text(text)
        api_url = self.tts_config.get("api_url", "")
        if not api_url:
            self.log("❌ 未配置TTS接口，无法播放LangGraph安抚语音")
            return None

        payload = {
            "input": text,
            "voice": str((tts_params or {}).get("voice") or self.default_voice_id or self.tts_config.get("voice") or "001"),
            "response_format": self.tts_config.get("response_format", "wav"),
            "sample_rate": int(self.tts_config.get("sample_rate", 24000)),
        }
        try:
            response = requests.post(api_url, json=payload, timeout=int(self.tts_config.get("timeout", 8)))
            if response.status_code == 200:
                if is_valid_tts_audio(response.content):
                    return response.content
                self.log(
                    f"❌ 原远程TTS接口返回无效音频 voice={payload['voice']} bytes={len(response.content)}"
                )
                return None
            self.log(f"❌ 原远程TTS接口失败: HTTP {response.status_code} voice={payload['voice']}")
        except requests.RequestException as e:
            self.log(f"❌ 原远程TTS请求异常 voice={payload['voice']}: {e}")
        return None

    async def _speak_local_fallback_async(self, text: str) -> bool:
        if not self.local_tts_fallback_enabled:
            self.log("本地TTS兜底已关闭，保持原远程TTS声色")
            return False
        return await asyncio.to_thread(speak_text_locally, normalize_tts_text(text), self.log)

    def _speak_local_fallback(self, text: str, tts_params=None) -> bool:
        if not self.local_tts_fallback_enabled:
            self.log("本地TTS兜底已关闭，保持原远程TTS声色")
            return False
        text = normalize_tts_text(text)
        params = tts_params or {}
        try:
            volume = int(max(0.0, min(1.0, float(params.get("volume", 1.0)))) * self._current_master_volume() * 100)
        except (TypeError, ValueError):
            volume = int(self._current_master_volume() * 90)
        try:
            speed = float(params.get("speed", 1.0))
        except (TypeError, ValueError):
            speed = 1.0
        rate = 0
        if speed >= 1.15:
            rate = 2
        elif speed >= 1.05:
            rate = 1
        elif speed <= 0.9:
            rate = -1
        ok = speak_text_locally(text, self.log, rate=rate, volume=volume)
        if not ok:
            self.log("❌ 本地TTS兜底也失败，请检查系统音频输出或本地TTS依赖")
        return ok

    def _resolve_scene_audio_path(self, file_path):
        if not file_path:
            return ""
        path = Path(file_path)
        if path.is_absolute():
            return str(path)
        return str(Path(__file__).resolve().parents[1] / path)

    def stop_scene_audio(self):
        with self.scene_audio_lock:
            self.state_audio_generation += 1
            self._stop_scene_audio(clear_state=True)

    def suspend_scene_audio_for_active(self):
        """主动音乐优先级更高：挂起被动情景音，避免抢播放器。"""
        with self.scene_audio_lock:
            self.scene_audio_suspended_by_active = True
            self.state_audio_generation += 1
            self._stop_scene_audio(clear_state=True)
            self.log("被动情景音已挂起，当前由主动音乐优先播放")

    def release_scene_audio_priority(self):
        with self.scene_audio_lock:
            self.scene_audio_suspended_by_active = False
            self.state_audio_generation += 1
            self.log("主动音乐优先级已释放，后续状态可再次触发被动情景音")

    def duck_scene_audio_for_recognition(self):
        """唤醒后识别指令时压低情景背景音乐。"""
        with self.scene_audio_lock:
            if not self.scene_mixer:
                return
            try:
                self._duck_saved_volume = self.scene_mixer.music.get_volume()
                self.scene_mixer.music.set_volume(max(0.03, float(self._duck_saved_volume) * 0.2))
            except Exception as e:
                self.log(f"压低情景音量失败: {e}")

    def restore_scene_audio_after_recognition(self):
        with self.scene_audio_lock:
            if not self.scene_mixer or self._duck_saved_volume is None:
                self._duck_saved_volume = None
                return
            try:
                self.scene_mixer.music.set_volume(self._duck_saved_volume)
            except Exception as e:
                self.log(f"恢复情景音量失败: {e}")
            finally:
                self._duck_saved_volume = None

    def pause_scene_audio(self):
        with self.scene_audio_lock:
            self._scene_audio_explicitly_paused = True
            if self.current_scene_audio_config:
                self.paused_scene_audio_config = dict(self.current_scene_audio_config)
            try:
                if self.scene_mixer:
                    self.scene_mixer.music.pause()
                    return
            except Exception as e:
                self.log(f"暂停场景音频失败: {e}")
            self._stop_scene_audio(clear_state=False)

    def resume_scene_audio(self):
        with self.scene_audio_lock:
            try:
                if self.scene_mixer and self.current_scene_audio_path:
                    self.scene_mixer.music.unpause()
                    self._scene_audio_explicitly_paused = False
                    return
            except Exception as e:
                self.log(f"恢复场景音频失败: {e}")

            if self.paused_scene_audio_config:
                scene_audio = dict(self.paused_scene_audio_config)
                state_id = self.current_scene_audio_state_id or "voice_resume"
                self.current_scene_audio_state_id = None
                self._apply_scene_audio(scene_audio, state_id)

    def is_scene_audio_explicitly_paused(self) -> bool:
        return bool(self._scene_audio_explicitly_paused)

    def _stop_scene_audio(self, clear_state=True):
        self.scene_audio_stop_event.set()
        self._scene_audio_explicitly_paused = False
        try:
            if self.scene_mixer:
                self.scene_mixer.music.stop()
        except Exception as e:
            self.log(f"停止场景音频失败: {e}")
        self.current_scene_audio_path = None
        if clear_state:
            self.current_scene_audio_state_id = None
            self.current_scene_audio_config = None
            self._passive_playlist = []
            self._passive_playlist_index = 0

    def _scene_audio_signature(self, scene_audio):
        if not isinstance(scene_audio, dict):
            return ("none", "", False)
        return (
            scene_audio.get("type", "none"),
            self._resolve_scene_audio_path(scene_audio.get("file_path", "")),
            bool(scene_audio.get("loop", False)),
        )

    def _prepare_scene_audio(self, scene_audio, state_id="unknown"):
        with self.scene_audio_lock:
            self.state_audio_generation += 1
            generation = self.state_audio_generation

            if not isinstance(scene_audio, dict):
                return generation, None

            self.latest_passive_scene_audio = dict(scene_audio)
            self.latest_passive_scene_state_id = state_id

            if self.scene_audio_suspended_by_active:
                return generation, None

            audio_type = scene_audio.get("type", "none")
            new_signature = self._scene_audio_signature(scene_audio)
            old_signature = self._scene_audio_signature(self.current_scene_audio_config)
            if self.current_scene_audio_state_id == state_id and new_signature == old_signature:
                return generation, None

            self._stop_scene_audio(clear_state=(audio_type == "none"))
            if audio_type == "none":
                self.current_scene_audio_state_id = state_id
                self.current_scene_audio_config = dict(scene_audio)
                return generation, None

            return generation, dict(scene_audio)

    def _apply_prepared_scene_audio(self, generation, scene_audio, state_id="unknown"):
        if not scene_audio:
            return
        with self.scene_audio_lock:
            if generation is not None and generation != self.state_audio_generation:
                return
            self._apply_scene_audio(scene_audio, state_id)

    def _ensure_scene_mixer(self):
        if self.scene_mixer:
            return self.scene_mixer
        try:
            import pygame

            if not pygame.mixer.get_init():
                pygame.mixer.init()
            self.scene_mixer = pygame.mixer
            return self.scene_mixer
        except Exception as e:
            self.log(f"场景音频播放器初始化失败: {e}")
            return None

    def _scene_audio_cache_path(self, file_path):
        try:
            path = Path(file_path)
            stat = path.stat()
            raw = f"{path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}".encode("utf-8")
        except OSError:
            raw = str(file_path).encode("utf-8")
        return self.scene_audio_cache_dir / f"{hashlib.sha256(raw).hexdigest()}.wav"

    def _convert_scene_audio_to_pcm16(self, file_path):
        cache_path = self._scene_audio_cache_path(file_path)
        if cache_path.exists():
            return str(cache_path)

        data, samplerate = sf.read(file_path, dtype="float32", always_2d=True)
        if data.size == 0:
            raise ValueError("音频文件为空")
        data = np.nan_to_num(data, nan=0.0, posinf=0.0, neginf=0.0)
        data = np.clip(data, -1.0, 1.0)
        sf.write(str(cache_path), data, samplerate, format="WAV", subtype="PCM_16")
        return str(cache_path)

    def _load_scene_audio_for_mixer(self, mixer, file_path):
        try:
            mixer.music.load(file_path)
            return file_path
        except Exception as first_error:
            try:
                converted_path = self._convert_scene_audio_to_pcm16(file_path)
                mixer.music.load(converted_path)
                self.log(f"场景音频已转换为兼容PCM格式: {converted_path}")
                return converted_path
            except Exception as convert_error:
                raise RuntimeError(f"{first_error}; PCM兼容转换失败: {convert_error}") from convert_error

    def _apply_scene_audio(self, scene_audio, state_id="unknown"):
        with self.scene_audio_lock:
            return self._apply_scene_audio_unlocked(scene_audio, state_id)

    def _apply_scene_audio_unlocked(self, scene_audio, state_id="unknown"):
        if not isinstance(scene_audio, dict):
            return

        audio_type = scene_audio.get("type", "none")
        new_signature = self._scene_audio_signature(scene_audio)
        old_signature = self._scene_audio_signature(self.current_scene_audio_config)
        if self.current_scene_audio_state_id == state_id and new_signature == old_signature:
            return

        if audio_type == "none":
            self._stop_scene_audio(clear_state=True)
            self.current_scene_audio_state_id = state_id
            self.current_scene_audio_config = dict(scene_audio)
            return

        file_path = self._resolve_scene_audio_path(scene_audio.get("file_path", ""))
        if not file_path or not os.path.exists(file_path):
            self.log(f"场景音频文件不存在，已跳过: {file_path or '(空)'}")
            self.current_scene_audio_state_id = state_id
            self.current_scene_audio_config = dict(scene_audio)
            return

        should_loop = bool(scene_audio.get("loop", False))
        volume = max(0.0, min(1.0, float(scene_audio.get("volume", 1.0)))) * self._current_master_volume()

        self._stop_scene_audio(clear_state=False)
        mixer = self._ensure_scene_mixer()
        if not mixer:
            return

        self.current_scene_audio_path = file_path
        self.current_scene_audio_state_id = state_id
        self.current_scene_audio_config = dict(scene_audio)
        self.paused_scene_audio_config = None
        self._scene_audio_explicitly_paused = False

        try:
            self._load_scene_audio_for_mixer(mixer, file_path)
            mixer.music.set_volume(volume)
            mixer.music.play(-1 if should_loop else 0)
            self.log(f"场景音频开始播放: {file_path}")
        except Exception as e:
            self.log(f"场景音频播放失败: {e}")
            if self.current_scene_audio_path == file_path:
                self.current_scene_audio_path = None
        else:
            self._rebuild_passive_playlist(self.current_scene_audio_state_id, scene_audio, file_path)

    def _ensure_music_manifest(self):
        if self._music_manifest_cached is not None:
            return self._music_manifest_cached
        from scripts.human_voice_command import CloudMusicClient, MusicManifest

        project_root = Path(__file__).resolve().parents[1]
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            cfg = {}
        music_cfg = cfg.get("music", {})
        manifest_path = project_root / music_cfg.get("manifest_path", "music_manifest.json")
        local_root = project_root / music_cfg.get("local_root", "music")
        cloud = CloudMusicClient(cfg)
        self._music_manifest_cached = MusicManifest(manifest_path, local_root=local_root, cloud_client=cloud)
        return self._music_manifest_cached

    def _music_unified_scene_order(self) -> tuple[str, ...]:
        try:
            with open(self.config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            order = (cfg.get("music") or {}).get("unified_playlist_scene_order")
            if isinstance(order, list) and order:
                return tuple(str(x) for x in order)
        except Exception:
            pass
        return ("learn", "play", "sleep")

    def _rebuild_passive_playlist(self, state_id, scene_audio, resolved_abs_path: str):
        self._passive_playlist = []
        self._passive_playlist_index = 0
        if not resolved_abs_path or not os.path.isfile(resolved_abs_path):
            return
        if not isinstance(scene_audio, dict):
            return
        audio_type = scene_audio.get("type", "none")
        if audio_type not in ("music", "white_noise"):
            return
        try:
            rp = Path(resolved_abs_path).resolve()
        except OSError:
            return
        rp_str = str(rp)

        manifest = self._ensure_music_manifest()
        order = self._music_unified_scene_order()
        tracks = manifest.unified_track_list(order, local_files_only=True)
        paths = [src for (_sc, src) in tracks]

        if not paths:
            self._passive_playlist = [rp_str]
            self._passive_playlist_index = 0
            return

        if rp_str in paths:
            self._passive_playlist = paths
            self._passive_playlist_index = paths.index(rp_str)
            return

        # 当前文件不在 manifest 串联列表（如 soothing_audio 下单曲）：下一首仍进入 learn→play→sleep 顺序
        self._passive_playlist = paths
        self._passive_playlist_index = len(paths) - 1

    def _abs_to_rel_scene_path(self, abs_path: str) -> str:
        pr = Path(__file__).resolve().parents[1]
        return os.path.relpath(abs_path, pr).replace("\\", "/")

    def control_passive_music(self, action: str) -> tuple[bool, str]:
        action = (action or "").strip().lower()
        if self.scene_audio_suspended_by_active:
            return False, "当前为云端/主动音乐模式，请用对应指令或先停止"
        if action == "stop":
            self.release_scene_audio_priority()
            self.stop_scene_audio()
            return True, "已停止情景音乐"
        if action == "pause":
            self.pause_scene_audio()
            return True, "已暂停情景音乐"
        if action == "resume":
            self.resume_scene_audio()
            return True, "继续播放情景音乐"
        if action not in ("next", "previous"):
            return False, "未知操作"
        with self.scene_audio_lock:
            if not self._passive_playlist and self.current_scene_audio_path and self.current_scene_audio_config:
                self._rebuild_passive_playlist(
                    self.current_scene_audio_state_id or "",
                    self.current_scene_audio_config,
                    self.current_scene_audio_path,
                )
            if not self._passive_playlist:
                return False, "当前没有可切换的情景音乐（请先由状态机播放情景音）"
            n = len(self._passive_playlist)
            if action == "next":
                self._passive_playlist_index = (self._passive_playlist_index + 1) % n
            else:
                self._passive_playlist_index = (self._passive_playlist_index - 1) % n
            path = self._passive_playlist[self._passive_playlist_index]
            cfg = self.current_scene_audio_config or self.latest_passive_scene_audio or {}
            vol = max(0.0, min(1.0, float(cfg.get("volume", 1.0))))
            loop = bool(cfg.get("loop", True))
            atype = cfg.get("type", "music")
            if atype not in ("music", "white_noise"):
                atype = "music"
            sa = {"type": atype, "file_path": self._abs_to_rel_scene_path(path), "loop": loop, "volume": vol}
            state_id = self.current_scene_audio_state_id or self.latest_passive_scene_state_id or "passive_switch"
            self._apply_scene_audio_unlocked(sa, state_id)
        return True, "已切换曲目"

    def play_passive_scene(self, scene: str, index: int | None = None) -> tuple[bool, str]:
        from scripts.human_voice_command import scene_label

        self.release_scene_audio_priority()
        manifest = self._ensure_music_manifest()
        sources = []
        for s in manifest.local_sources(scene):
            if s and not str(s).startswith(("http://", "https://")) and os.path.isfile(s):
                sources.append(str(Path(s).resolve()))
        if not sources:
            return False, f"{scene_label(scene)}没有可播放的本地文件"
        idx = 0 if index is None else int(index)
        idx = max(0, min(idx, len(sources) - 1))
        abs_path = sources[idx]
        sa = {
            "type": "music",
            "file_path": self._abs_to_rel_scene_path(abs_path),
            "loop": True,
            "volume": 0.7,
        }
        self._apply_scene_audio(sa, f"voice_play_{scene}")
        return True, f"正在播放{scene_label(scene)}第 {idx + 1} 首"

    def _play_music(self, state_id="unknown"):
        self.log(f"Playing soothing music for state '{state_id}'.")
        music_file = os.path.join(SOOTHING_AUDIO_DIR, "soothing_music.wav")
        if os.path.exists(music_file):
            self._play_audio_file(music_file)
        else:
            self.log("Soothing music file not found, using TTS instead.")
            self._play_text_to_speech("宝宝别哭，妈妈在这里", state_id)
    
    def _play_white_noise(self, fallback_tts="", state_id="unknown"):
        """播放白噪音,如果文件不存在则使用TTS"""
        self.log(f"Playing white noise for state '{state_id}'.")
        white_noise_file = os.path.join(SOOTHING_AUDIO_DIR, "white_noise.wav")
        if os.path.exists(white_noise_file):
            self._play_audio_file(white_noise_file)
        else:
            self.log("White noise file not found, using TTS fallback.")
            if fallback_tts:
                self._play_text_to_speech(fallback_tts, state_id)
            else:
                self._play_text_to_speech("宝贝睡得真香,继续甜甜睡", state_id)

    def _play_parent_voice(self):
        self.log("Playing parent voice.")
        if os.path.exists(PARENT_VOICE_FILE):
            self._play_audio_file(PARENT_VOICE_FILE)
        else:
            self.log("Parent voice file not found.")

    def _play_audio_file(self, file_path):
        if self.is_playing:
            self.log("Already playing audio, skipping.")
            return

        def play():
            try:
                self.is_playing = True
                data, samplerate = sf.read(file_path)
                data = np.clip(np.asarray(data, dtype=np.float32) * self._current_master_volume(), -1.0, 1.0)
                sd.play(data, samplerate)
                sd.wait()
                self.log(f"Finished playing {file_path}")
            except Exception as e:
                self.log(f"Error playing audio: {e}")
            finally:
                self.is_playing = False

        self.play_thread = threading.Thread(target=play, daemon=True)
        self.play_thread.start()
