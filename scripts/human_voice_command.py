#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Porcupine 唤醒 + iFlytek 方言识别 + VLC 音乐控制脚本。

运行前需要配置环境变量：
- PICOVOICE_ACCESS_KEY: Picovoice AccessKey
- IFLYTEK_APP_ID / IFLYTEK_API_KEY / IFLYTEK_API_SECRET: 科大讯飞凭据

自定义唤醒词需要在 Picovoice Console 生成 .ppn 文件，并写入 config.json:
porcupine.keyword_path。
"""

from __future__ import annotations

import argparse
import io
import json
import mimetypes
import os
import random
import re
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np
import requests
import soundfile as sf
from pvrecorder import PvRecorder


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.env_loader import load_project_env
from core.local_tts import speak_text_locally

load_project_env(PROJECT_ROOT)

DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"
SUPPORTED_AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
SCENE_LABELS = {
    "sleep": "睡眠音乐",
    "learn": "学习音乐",
    "play": "玩耍音乐",
}
LOCAL_FALLBACK_SCENE_ORDER = ("learn", "sleep", "play")
# 语音「上一首/下一首」与 UI 播放器：按此顺序串联各场景 manifest 曲目（与 LOCAL_FALLBACK 无关）
DEFAULT_UNIFIED_PLAYLIST_SCENE_ORDER = ("learn", "play", "sleep")
WAKE_WORD_PREFIXES = ("小宝助手", "小宝", "宝宝助手", "小度小度", "智能保姆")
SAFE_STORY_FALLBACK = (
    "从前有一只小兔子，住在软软的草地旁。晚上，月亮升起来了，小兔子和小星星说晚安，"
    "又把自己的小毯子盖好。风轻轻吹过，小兔子听见树叶沙沙响，觉得很安心。"
    "它闭上眼睛，做了一个甜甜的梦，梦里有温暖的阳光、香香的小花，还有妈妈温柔的拥抱。"
)
UNSAFE_STORY_KEYWORDS = (
    "邪典", "血腥", "恐怖", "鬼", "怪物", "恶魔", "诅咒", "死亡", "自杀", "杀",
    "砍", "刺", "毒品", "虐待", "诱拐", "欺凌", "仇恨", "歧视", "暴力",
    "成人", "色情", "赌博", "犯罪", "复仇", "惩罚宝宝", "不听话就",
)


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def log(message: str) -> None:
    print(f"[human-voice] {message}", flush=True)


def scene_label(scene: str) -> str:
    return SCENE_LABELS.get(scene, scene or "默认音乐")


def normalize_music_command(command: str) -> str:
    text = (command or "").strip().lower()
    text = re.sub(r"[\s，,。.!！?？、：:；;“”\"'（）()【】\[\]]+", "", text)
    for wake_word in WAKE_WORD_PREFIXES:
        if text.startswith(wake_word):
            text = text[len(wake_word):]
            break
    replacements = {
        "播方": "播放",
        "播访": "播放",
        "播房": "播放",
        "第1手": "第1首",
        "第2手": "第2首",
        "第3手": "第3首",
        "第4手": "第4首",
        "第5手": "第5首",
        "上一手": "上一首",
        "下一手": "下一首",
        "暂停一下": "暂停",
        "停一下": "暂停",
        "别播了": "停止播放",
        "不要播了": "停止播放",
        "不要放了": "停止播放",
        "关掉音乐": "停止播放",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text


def is_valid_online_url(url: str) -> bool:
    if not isinstance(url, str):
        return False
    if not url.startswith(("http://", "https://")):
        return False
    return not url.startswith(("http://url/", "https://url/"))


def contains_unsafe_story_content(text: str) -> bool:
    compact = normalize_music_command(text)
    return any(keyword in compact for keyword in UNSAFE_STORY_KEYWORDS)


def _chat_completion_text(config: dict[str, Any], messages: list[dict[str, str]], temperature: float, max_tokens: int) -> str:
    llm_cfg = config.get("llm", {})
    api_url = llm_cfg.get("api_url", "")
    if not api_url:
        return ""
    payload = {
        "model": llm_cfg.get("model", "qwen2.5-instruct"),
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    response = requests.post(api_url, json=payload, timeout=int(llm_cfg.get("timeout", 15)))
    if response.status_code != 200:
        return ""
    data = response.json()
    choices = data.get("choices", [])
    if not choices:
        return ""
    message = choices[0].get("message", {})
    return str(message.get("content", "")).strip()


def _extract_review_json(text: str) -> dict[str, Any]:
    if not text:
        return {}
    match = re.search(r"\{.*\}", text, flags=re.S)
    if not match:
        return {}
    try:
        return json.loads(match.group(0))
    except Exception:
        return {}


def _clean_story_text(text: str) -> str:
    text = re.sub(r"```.*?```", "", text or "", flags=re.S)
    text = re.sub(r"^故事[:：]", "", text.strip())
    return text.strip()


def generate_safe_baby_story(config: dict[str, Any], command: str = "", log_func: Callable[[str], None] | None = None) -> str:
    def _log(message: str) -> None:
        if log_func:
            log_func(message)

    story_prompt = (
        "请为0到3岁婴幼儿生成一个温柔、积极、安全的中文睡前小故事。"
        "要求：180到260字；语言简单；没有恐怖、暴力、惩罚、威胁、邪典、错误价值观；"
        "主题可以是小动物、星星、月亮、花朵、亲情和安心入睡。"
        f"用户需求：{command or '讲个故事'}"
    )
    story = _chat_completion_text(
        config,
        [
            {"role": "system", "content": "你是专业的婴幼儿内容创作者，只写安全、温柔、适龄的故事。"},
            {"role": "user", "content": story_prompt},
        ],
        temperature=0.6,
        max_tokens=360,
    )
    story = _clean_story_text(story)
    if not story:
        _log("AI故事生成失败，使用本地安全兜底故事")
        return SAFE_STORY_FALLBACK

    review_prompt = (
        "请审核下面故事是否适合讲给0到3岁婴幼儿听。"
        "必须过滤：恐怖、暴力、血腥、邪典、威胁恐吓、惩罚式教育、歧视、危险模仿、成人内容、错误价值观。"
        "只返回JSON，不要额外解释。格式："
        "{\"safe\": true, \"reason\": \"\", \"revised_story\": \"如果不安全，请给出180到260字安全改写；如果安全则为空\"}\n\n"
        f"待审核故事：{story}"
    )
    review_text = _chat_completion_text(
        config,
        [
            {"role": "system", "content": "你是严格的婴幼儿内容安全审核员。"},
            {"role": "user", "content": review_prompt},
        ],
        temperature=0.0,
        max_tokens=420,
    )
    review = _extract_review_json(review_text)
    candidate = story
    if review and not bool(review.get("safe")):
        _log(f"AI故事审核未通过: {review.get('reason', '未说明原因')}")
        revised = _clean_story_text(str(review.get("revised_story", "")))
        candidate = revised or SAFE_STORY_FALLBACK

    if contains_unsafe_story_content(candidate):
        _log("本地二次过滤拦截到不适合婴幼儿的故事内容，使用安全兜底故事")
        return SAFE_STORY_FALLBACK

    _log("AI故事已通过安全审核")
    return candidate


def speak_text_with_tts(config: dict[str, Any], text: str, log_func: Callable[[str], None] | None = None) -> bool:
    tts_cfg = config.get("tts", {})
    api_url = tts_cfg.get("api_url", "")
    if not api_url:
        if tts_cfg.get("local_fallback_enabled", False):
            return speak_text_locally(text, log_func)
        if log_func:
            log_func("未配置远程TTS，且本地TTS兜底已关闭，保持原远程音色设置")
        return False
    try:
        import sounddevice as sd

        payload = {
            "input": text,
            "voice": tts_cfg.get("voice", "001"),
            "response_format": tts_cfg.get("response_format", "wav"),
            "sample_rate": int(tts_cfg.get("sample_rate", 24000)),
        }
        response = requests.post(api_url, json=payload, timeout=int(tts_cfg.get("timeout", 8)))
        if response.status_code != 200:
            if log_func:
                log_func(f"远程TTS返回 HTTP {response.status_code}")
            if tts_cfg.get("local_fallback_enabled", False):
                return speak_text_locally(text, log_func)
            return False
        with io.BytesIO(response.content) as audio_file:
            data, fs = sf.read(audio_file, dtype="float32")
        sd.play(data, fs)
        sd.wait()
        return True
    except Exception as e:
        if log_func:
            log_func(f"远程TTS播放失败: {e}")
        if tts_cfg.get("local_fallback_enabled", False):
            return speak_text_locally(text, log_func)
        return False


@dataclass
class WakeConfig:
    access_key: str
    keyword_paths: list[str]
    model_path: str
    builtin_keywords: list[str]
    sensitivity: float
    wake_word: str
    aliases: list[str]


def load_wake_config(app_config: dict[str, Any]) -> WakeConfig:
    porcupine_cfg = app_config.get("porcupine", {})
    wake_words_path = porcupine_cfg.get("wake_words_path", "config/wake_words.json")
    wake_words_file = PROJECT_ROOT / wake_words_path
    wake_words = load_json(wake_words_file) if wake_words_file.exists() else {}
    wake_porcupine = wake_words.get("porcupine", {})

    keyword_paths = wake_porcupine.get("keyword_paths")
    if keyword_paths is None:
        legacy_keyword_path = porcupine_cfg.get("keyword_path", "")
        keyword_paths = [legacy_keyword_path] if legacy_keyword_path else []

    builtin_keywords = wake_porcupine.get("builtin_keywords")
    if builtin_keywords is None:
        legacy_builtin = porcupine_cfg.get("builtin_keyword", "")
        builtin_keywords = [legacy_builtin] if legacy_builtin else []

    aliases = wake_words.get("aliases", [])
    primary = wake_words.get("primary") or porcupine_cfg.get("wake_word") or "小宝助手"
    if primary not in aliases:
        aliases.insert(0, primary)

    return WakeConfig(
        access_key=os.getenv(
            wake_porcupine.get("access_key_env", porcupine_cfg.get("access_key_env", "PICOVOICE_ACCESS_KEY")),
            "",
        ),
        keyword_paths=[path for path in keyword_paths if path],
        model_path=wake_porcupine.get("model_path", porcupine_cfg.get("model_path", "")),
        builtin_keywords=[keyword for keyword in builtin_keywords if keyword],
        sensitivity=float(wake_porcupine.get("sensitivity", porcupine_cfg.get("sensitivity", 0.65))),
        wake_word=primary,
        aliases=aliases,
    )


class PorcupineWakeListener:
    def __init__(self, config: WakeConfig, device_index: int = -1):
        import pvporcupine

        if not config.access_key:
            raise RuntimeError("缺少 PICOVOICE_ACCESS_KEY，请先配置 Picovoice AccessKey。")

        keyword_count = len(config.keyword_paths) or len(config.builtin_keywords)
        create_kwargs: dict[str, Any] = {
            "access_key": config.access_key,
            "sensitivities": [config.sensitivity] * max(1, keyword_count),
        }
        if config.model_path:
            create_kwargs["model_path"] = str((PROJECT_ROOT / config.model_path).resolve())

        if config.keyword_paths:
            missing_paths = [path for path in config.keyword_paths if not (PROJECT_ROOT / path).exists()]
            if missing_paths:
                raise RuntimeError(
                    "Porcupine 唤醒词模型文件不存在: "
                    + ", ".join(missing_paths)
                    + "。请把 .ppn 放入 keywords/，并更新 config/wake_words.json。"
                )
            create_kwargs["keyword_paths"] = [str((PROJECT_ROOT / path).resolve()) for path in config.keyword_paths]
        elif config.builtin_keywords:
            create_kwargs["keywords"] = config.builtin_keywords
        else:
            raise RuntimeError(
                "未配置 Porcupine 唤醒词。自定义中文唤醒词需要在 Picovoice Console 生成 .ppn，"
                "并设置 config/wake_words.json 的 porcupine.keyword_paths。"
            )

        self.porcupine = pvporcupine.create(**create_kwargs)
        self.recorder = PvRecorder(device_index=device_index, frame_length=self.porcupine.frame_length)
        self.wake_word = config.wake_word
        self.aliases = config.aliases

    def start(self) -> None:
        self.recorder.start()
        log(f"等待唤醒词: {self.wake_word}（别名: {'、'.join(self.aliases)}）")

    def listen(self, on_wake: Callable[[], None], stop_event: threading.Event | None = None) -> None:
        self.start()
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    break
                pcm = self.recorder.read()
                keyword_index = self.porcupine.process(pcm)
                if keyword_index >= 0:
                    log(f"检测到唤醒词: {self.wake_word}")
                    self.recorder.stop()
                    try:
                        on_wake()
                    finally:
                        self.recorder.start()
                    log(f"继续等待唤醒词: {self.wake_word}")
        finally:
            self.close()

    def close(self) -> None:
        try:
            self.recorder.stop()
        except Exception:
            pass
        self.recorder.delete()
        self.porcupine.delete()


class CommandRecorder:
    def __init__(
        self,
        device_index: int = -1,
        sample_rate: int = 16000,
        frame_length: int = 512,
        max_seconds: float = 6.0,
        silence_seconds: float = 1.0,
        speech_threshold: float = 0.003,
    ):
        self.device_index = device_index
        self.sample_rate = sample_rate
        self.frame_length = frame_length
        self.max_seconds = max_seconds
        self.silence_seconds = silence_seconds
        self.speech_threshold = speech_threshold

    def record_wav_bytes(self) -> bytes | None:
        recorder = PvRecorder(device_index=self.device_index, frame_length=self.frame_length)
        recorder.start()
        chunks: list[np.ndarray] = []
        start = time.time()
        speech_started = False
        silence_started_at: float | None = None

        try:
            while time.time() - start < self.max_seconds:
                frame = np.asarray(recorder.read(), dtype=np.int16)
                audio = frame.astype(np.float32) / 32768.0
                rms = float(np.sqrt(np.mean(audio ** 2) + 1e-8))

                if rms > self.speech_threshold:
                    speech_started = True
                    silence_started_at = None
                    chunks.append(audio)
                elif speech_started:
                    chunks.append(audio)
                    if silence_started_at is None:
                        silence_started_at = time.time()
                    elif time.time() - silence_started_at >= self.silence_seconds:
                        break
        finally:
            try:
                recorder.stop()
            finally:
                recorder.delete()

        if not chunks:
            return None

        audio_data = np.concatenate(chunks)
        wav_buffer = io.BytesIO()
        sf.write(wav_buffer, audio_data, self.sample_rate, format="WAV")
        return wav_buffer.getvalue()


class IFlytekASRClient:
    def __init__(self, config: dict[str, Any]):
        self.full_config = config
        iflytek_cfg = config.get("iflytek", {})
        asr_cfg = config.get("asr", {})
        self.enabled = bool(iflytek_cfg.get("enabled", True))
        self.app_id = os.getenv(iflytek_cfg.get("app_id_env", "IFLYTEK_APP_ID"), "")
        self.api_key = os.getenv(iflytek_cfg.get("api_key_env", "IFLYTEK_API_KEY"), "")
        self.api_secret = os.getenv(iflytek_cfg.get("api_secret_env", "IFLYTEK_API_SECRET"), "")
        self.speach_type = iflytek_cfg.get("speach_type") or asr_cfg.get("speach_type", "mandarin")
        self.http_fallback_url = asr_cfg.get("api_url", "")
        self.timeout = int(asr_cfg.get("timeout", 8))

    def transcribe(self, wav_bytes: bytes) -> str:
        iflytek_cfg = self.full_config.get("iflytek", {})
        ws_on = bool(iflytek_cfg.get("websocket_asr_enabled", False))
        if ws_on:
            try:
                from core.iflytek_ws_asr import iflytek_ws_credentials_ready, transcribe_wav_bytes_with_config
            except ImportError:
                iflytek_ws_credentials_ready = lambda _c: False  # type: ignore

            if iflytek_ws_credentials_ready(self.full_config):
                try:
                    txt = transcribe_wav_bytes_with_config(wav_bytes, self.full_config, self.speach_type)
                    txt = (txt or "").strip()
                    if txt:
                        return txt
                except Exception as e:
                    log(f"讯飞 WebSocket ASR 失败: {e}")
                if not bool(iflytek_cfg.get("websocket_fallback_http", True)):
                    return ""

        if self.enabled:
            try:
                return self._transcribe_with_iflypy(wav_bytes)
            except Exception as e:
                log(f"iFlytek SDK 识别失败，尝试 HTTP ASR fallback: {e}")

        return self._transcribe_with_http_fallback(wav_bytes)

    def _transcribe_with_iflypy(self, wav_bytes: bytes) -> str:
        sdk_module = None
        for module_name in ("iflypy", "xfyunsdkspeech"):
            try:
                sdk_module = __import__(module_name)
                break
            except ImportError:
                continue
        if sdk_module is None:
            raise RuntimeError("未安装 iflypy/xfyunsdkspeech 科大讯飞 SDK。")

        credentials = {
            "app_id": self.app_id,
            "api_key": self.api_key,
            "api_secret": self.api_secret,
        }
        credentials = {k: v for k, v in credentials.items() if v}

        client_factory = (
            getattr(sdk_module, "IatClient", None)
            or getattr(sdk_module, "SpeechClient", None)
            or getattr(sdk_module, "Client", None)
        )
        if client_factory is None:
            raise RuntimeError("讯飞 SDK 中未找到 IatClient/SpeechClient/Client，请按实际 SDK 适配。")

        client = client_factory(**credentials)
        kwargs = {
            "audio": wav_bytes,
            "speach_type": self.speach_type,
            "speech_type": self.speach_type,
        }

        for method_name in ("recognize", "transcribe", "speech_to_text", "iat"):
            method = getattr(client, method_name, None)
            if method is None:
                continue
            result = method(**kwargs)
            return self._extract_text(result)

        raise RuntimeError("iflypy 客户端没有可用的识别方法。")

    def _transcribe_with_http_fallback(self, wav_bytes: bytes) -> str:
        if not self.http_fallback_url:
            return ""

        resp = requests.post(
            self.http_fallback_url,
            files={"file": ("command.wav", io.BytesIO(wav_bytes), "audio/wav")},
            data={"speach_type": self.speach_type},
            timeout=self.timeout,
        )
        resp.raise_for_status()
        return self._extract_text(resp.json())

    @staticmethod
    def _extract_text(result: Any) -> str:
        if isinstance(result, str):
            return result.strip()
        if isinstance(result, dict):
            for key in ("text", "result", "data", "transcript"):
                value = result.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            return json.dumps(result, ensure_ascii=False)
        if isinstance(result, list) and result:
            return IFlytekASRClient._extract_text(result[0])
        return ""


class CloudMusicClient:
    def __init__(self, config: dict[str, Any]):
        cloud_cfg = config.get("cloud_music", {})
        self.enabled = bool(cloud_cfg.get("enabled", True))
        self.api_url = cloud_cfg.get("api_url", "")
        self.page_url = cloud_cfg.get("page_url", "")
        self.open_url_api_url = cloud_cfg.get("open_url_api_url", "")
        self.download_api_url = cloud_cfg.get("download_api_url", "")
        self.upload_api_url = cloud_cfg.get("upload_api_url", "")
        self.timeout = int(cloud_cfg.get("timeout", 8))
        self.scene_param = cloud_cfg.get("scene_param", "scene")
        self.index_param = cloud_cfg.get("index_param", "index")
        self.expected_url_fields = cloud_cfg.get(
            "expected_url_fields",
            ["url", "music_url", "audio_url", "stream_url"],
        )
        self.expected_page_fields = cloud_cfg.get("expected_page_fields", ["page_url", "open_url", "link"])
        self.expected_list_fields = cloud_cfg.get("expected_list_fields", ["items", "songs", "data"])

    def get_scene_url(self, scene: str, index: int | None = None) -> str | None:
        payload = self.get_scene_item(scene, index=index, endpoint=self.api_url)
        if not payload:
            return None
        return self._extract_url(payload)

    def get_scene_item(self, scene: str, index: int | None = None, endpoint: str | None = None) -> Any:
        endpoint = endpoint or self.api_url
        if not self.enabled or not endpoint:
            return None
        try:
            params: dict[str, Any] = {self.scene_param: scene}
            if index is not None:
                params[self.index_param] = index + 1
            resp = requests.get(
                endpoint,
                params=params,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            return resp.json()
        except Exception as e:
            log(f"云音乐接口请求失败: {e}")
            return None

    def get_open_url(self, scene: str, index: int | None = None) -> str | None:
        payload = self.get_scene_item(scene, index=index, endpoint=self.open_url_api_url or self.api_url)
        url = self._extract_page_url(payload) or self._extract_url(payload)
        if url:
            return url
        if self.page_url:
            return self.page_url.format(scene=scene, index=(index or 0) + 1)
        return None

    def download_scene_music(self, scene: str, target_dir: Path, index: int | None = None) -> Path | None:
        payload = self.get_scene_item(scene, index=index, endpoint=self.download_api_url or self.api_url)
        url = self._extract_url(payload)
        if not url:
            log("云音乐下载接口未返回可下载音频URL")
            return None

        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            resp = requests.get(url, timeout=self.timeout, stream=True)
            resp.raise_for_status()
            filename = self._filename_from_response(resp, url, scene, index)
            target_path = self._unique_target_path(target_dir / filename)
            with target_path.open("wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        f.write(chunk)
            return target_path
        except Exception as e:
            log(f"下载云端音乐失败: {e}")
            return None

    def upload_music(self, file_path: Path, scene: str) -> bool:
        if not self.enabled or not self.upload_api_url:
            log("未配置 cloud_music.upload_api_url，无法上传云端音乐")
            return False
        if not file_path.exists():
            log(f"上传文件不存在: {file_path}")
            return False

        try:
            mime = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
            with file_path.open("rb") as f:
                resp = requests.post(
                    self.upload_api_url,
                    data={self.scene_param: scene},
                    files={"file": (file_path.name, f, mime)},
                    timeout=self.timeout,
                )
            resp.raise_for_status()
            log(f"云端音乐上传成功: {file_path.name}")
            return True
        except Exception as e:
            log(f"上传云端音乐失败: {e}")
            return False

    def _extract_url(self, payload: Any) -> str | None:
        if isinstance(payload, str) and is_valid_online_url(payload):
            return payload
        if isinstance(payload, dict):
            for key in self.expected_url_fields:
                value = payload.get(key)
                if isinstance(value, str) and is_valid_online_url(value):
                    return value
            for key in self.expected_list_fields:
                value = payload.get(key)
                result = self._extract_url(value)
                if result:
                    return result
        if isinstance(payload, list):
            for item in payload:
                result = self._extract_url(item)
                if result:
                    return result
        return None

    def _extract_page_url(self, payload: Any) -> str | None:
        if isinstance(payload, dict):
            for key in self.expected_page_fields:
                value = payload.get(key)
                if isinstance(value, str) and is_valid_online_url(value):
                    return value
            for key in self.expected_list_fields:
                result = self._extract_page_url(payload.get(key))
                if result:
                    return result
        if isinstance(payload, list):
            for item in payload:
                result = self._extract_page_url(item)
                if result:
                    return result
        return None

    @staticmethod
    def _filename_from_response(resp: requests.Response, url: str, scene: str, index: int | None) -> str:
        content_disposition = resp.headers.get("content-disposition", "")
        match = re.search(r'filename="?([^";]+)"?', content_disposition)
        if match:
            return match.group(1)

        name = Path(url.split("?", 1)[0]).name
        if name and "." in name:
            return name
        return f"{scene}_cloud_{(index or 0) + 1}.mp3"

    @staticmethod
    def _unique_target_path(path: Path) -> Path:
        if not path.exists():
            return path
        idx = 1
        while True:
            candidate = path.with_name(f"{path.stem}_{idx}{path.suffix}")
            if not candidate.exists():
                return candidate
            idx += 1


class MusicManifest:
    def __init__(self, manifest_path: Path, local_root: Path, cloud_client: CloudMusicClient | None = None):
        self.manifest_path = manifest_path
        self.local_root = local_root
        self.cloud_client = cloud_client
        self.data = load_json(manifest_path)

    def sources(self, scene: str) -> list[str]:
        scene_data = self.data.get("scenes", {}).get(scene, {})
        local_items = scene_data.get("local", [])
        online_items = scene_data.get("online", [])
        sources: list[str] = []

        for item in local_items:
            candidates = [
                PROJECT_ROOT / item,
                self.local_root / item,
            ]
            for candidate in candidates:
                if candidate.exists():
                    sources.append(str(candidate))
                    break

        scene_dir = self.local_root / scene
        if scene_dir.exists():
            known_sources = {str(Path(source).resolve()) for source in sources if not source.startswith(("http://", "https://"))}
            for path in sorted(scene_dir.iterdir()):
                if path.is_file() and path.suffix.lower() in SUPPORTED_AUDIO_EXTENSIONS:
                    resolved = str(path.resolve())
                    if resolved not in known_sources:
                        sources.append(str(path))
                        known_sources.add(resolved)

        valid_online = [u for u in online_items if is_valid_online_url(u)]
        sources.extend(valid_online)

        if self.cloud_client:
            cloud_url = self.cloud_client.get_scene_url(scene)
            if cloud_url:
                sources.append(cloud_url)

        return sources

    def unified_track_list(
        self,
        scene_order: tuple[str, ...] | None = None,
        *,
        local_files_only: bool = False,
    ) -> list[tuple[str, str]]:
        """按 scene_order 依次拼接各场景的 sources()，得到 [(scene, path_or_url), ...]。"""
        order = scene_order or DEFAULT_UNIFIED_PLAYLIST_SCENE_ORDER
        out: list[tuple[str, str]] = []
        for scene in order:
            for src in self.sources(scene):
                if local_files_only:
                    if src.startswith(("http://", "https://")):
                        continue
                    if not os.path.isfile(src):
                        continue
                out.append((scene, src))
        return out

    def local_sources(self, scene: str) -> list[str]:
        sources: list[str] = []
        known_sources: set[str] = set()

        scene_data = self.data.get("scenes", {}).get(scene, {})
        for item in scene_data.get("local", []):
            candidates = [
                PROJECT_ROOT / item,
                self.local_root / item,
            ]
            for candidate in candidates:
                if candidate.exists() and candidate.suffix.lower() in SUPPORTED_AUDIO_EXTENSIONS:
                    resolved = str(candidate.resolve())
                    if resolved not in known_sources:
                        sources.append(str(candidate))
                        known_sources.add(resolved)
                    break

        scene_dir = self.local_root / scene
        if scene_dir.exists():
            for path in sorted(scene_dir.iterdir()):
                if path.is_file() and path.suffix.lower() in SUPPORTED_AUDIO_EXTENSIONS:
                    resolved = str(path.resolve())
                    if resolved not in known_sources:
                        sources.append(str(path))
                        known_sources.add(resolved)

        return sources

    def choose(self, scene: str) -> str | None:
        sources = self.sources(scene)
        return random.choice(sources) if sources else None

    def add_local(self, scene: str, path: Path) -> bool:
        self.data.setdefault("scenes", {})
        self.data["scenes"].setdefault(scene, {"local": [], "online": []})
        self.data["scenes"][scene].setdefault("local", [])
        rel_path = path.resolve().relative_to(PROJECT_ROOT.resolve()).as_posix()
        local_items = self.data["scenes"][scene]["local"]
        if rel_path not in local_items:
            local_items.append(rel_path)
            self.save()
            return True
        return False

    def save(self) -> None:
        with self.manifest_path.open("w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
            f.write("\n")


class VLCMusicPlayer:
    def __init__(self, normal_volume: int = 70, recognition_volume: int = 20):
        self.vlc = None
        self.instance = None
        self.player = None
        self.backend = "vlc"
        self._paused_explicit = False
        try:
            import vlc  # type: ignore

            self.vlc = vlc
            self.instance = vlc.Instance("--quiet")
            self.player = self.instance.media_player_new()
        except Exception as e:
            log(f"VLC后端不可用，将作为 pygame 兜底，首次播放本地文件时再初始化 mixer（避免抢占情景播放器）: {e}")
            self.backend = "pygame"
            self._pygame = None

        self.current_scene = ""
        self.current_source = ""
        self.normal_volume = int(normal_volume)
        self.recognition_volume = int(recognition_volume)
        self._volume_before_recognition: int | None = None
        # 避免 pygame 兜底分支在构造函数里就初始化 mixer（与 VoiceAgent 情景音冲突）
        if self.backend == "vlc":
            self.set_volume(self.normal_volume)
        log(f"音乐播放器后端: {self.backend_label()}")

    def backend_label(self) -> str:
        if self.backend == "pygame":
            return "pygame.mixer 本地播放兜底"
        return "python-vlc / libVLC"

    def _ensure_pygame_mixer(self):
        if self._pygame is not None:
            return self._pygame
        import pygame

        pygame.mixer.init()
        self._pygame = pygame
        return pygame

    def get_volume(self) -> int:
        if self.backend == "pygame":
            pygame = self._ensure_pygame_mixer()
            return int(pygame.mixer.music.get_volume() * 100)
        volume = self.player.audio_get_volume()
        return self.normal_volume if volume < 0 else int(volume)

    def set_volume(self, volume: int) -> None:
        volume = max(0, min(100, int(volume)))
        if self.backend == "pygame":
            pygame = self._ensure_pygame_mixer()
            pygame.mixer.music.set_volume(volume / 100.0)
            return
        self.player.audio_set_volume(volume)

    def duck_for_recognition(self) -> None:
        self._volume_before_recognition = self.get_volume()
        self.set_volume(self.recognition_volume)
        log(f"进入指令识别，音乐音量降至 {self.recognition_volume}%")

    def restore_after_recognition(self) -> None:
        target = self._volume_before_recognition
        if target is None:
            target = self.normal_volume
        self.set_volume(target)
        self._volume_before_recognition = None
        log(f"识别结束，音乐音量恢复至 {target}%")

    def play(self, source: str, scene: str) -> None:
        self._paused_explicit = False
        if self.backend == "pygame":
            pygame = self._ensure_pygame_mixer()
            if source.startswith(("http://", "https://")):
                log("当前 pygame 兜底模式不支持网络URL播放，请安装 VLC 后端。")
                return
            pygame.mixer.music.load(source)
            self.set_volume(self.normal_volume)
            pygame.mixer.music.play()
            self.current_scene = scene
            self.current_source = source
            log(f"开始播放 {scene_label(scene)}: {source}")
            return

        media = self.instance.media_new(source)
        self.player.set_media(media)
        self.set_volume(self.normal_volume)
        self.player.play()
        self.current_scene = scene
        self.current_source = source
        log(f"开始播放 {scene_label(scene)}: {source}")

    def stop(self) -> None:
        self._paused_explicit = False
        if self.backend == "pygame":
            if self._pygame is not None:
                self._pygame.mixer.music.stop()
            log("已停止音乐")
            return
        self.player.stop()
        log("已停止音乐")

    def pause(self) -> None:
        self._paused_explicit = True
        if self.backend == "pygame":
            if self._pygame is not None:
                self._pygame.mixer.music.pause()
            log("已暂停音乐")
            return
        self.player.set_pause(1)
        log("已暂停音乐")

    def resume(self) -> None:
        self._paused_explicit = False
        if self.backend == "pygame":
            if self._pygame is not None:
                self._pygame.mixer.music.unpause()
            log("继续播放音乐")
            return
        self.player.set_pause(0)
        log("继续播放音乐")

    def toggle_pause(self) -> None:
        if self._paused_explicit:
            self.resume()
        else:
            self.pause()

    def is_explicitly_paused(self) -> bool:
        return bool(self._paused_explicit)


class SmartMusicSystem:
    def __init__(
        self,
        manifest: MusicManifest,
        player: VLCMusicPlayer,
        default_scene: str = "sleep",
        unified_scene_order: tuple[str, ...] | None = None,
    ):
        self.manifest = manifest
        self.player = player
        self.default_scene = default_scene
        self.current_scene = default_scene
        self.current_index = 0
        self._unified_scene_order = unified_scene_order or DEFAULT_UNIFIED_PLAYLIST_SCENE_ORDER
        self._unified_index = 0

    def _sync_unified_index(self, scene: str, source: str) -> None:
        unified = self.manifest.unified_track_list(self._unified_scene_order, local_files_only=False)
        if not unified:
            self._unified_index = 0
            return
        for i, (sc, src) in enumerate(unified):
            if sc == scene and src == source:
                self._unified_index = i
                return
        self._unified_index = 0

    def play_scene(self, scene_name: str, index: int | None = None) -> bool:
        scene = scene_name or self.default_scene
        sources = self.manifest.sources(scene)
        if not sources:
            fallback = self._find_local_fallback(index)
            if not fallback:
                log(
                    f"{scene_label(scene)}没有可播放音乐，且 music/learn、music/sleep、music/play "
                    "均未找到本地音乐。请用音乐管理前端导入后再播放。"
                )
                return False
            scene, sources, index = fallback
            log(f"已切换到本地兜底音乐: {scene_label(scene)}")

        if index is None:
            index = 0
        index = max(0, min(index, len(sources) - 1))
        source = sources[index]
        self.current_scene = scene
        self.current_index = index
        self.player.play(source, scene)
        self._sync_unified_index(scene, source)
        log(f"正在播放{scene_label(scene)}第 {index + 1} 首，共 {len(sources)} 首")
        return True

    def _find_local_fallback(self, requested_index: int | None = None) -> tuple[str, list[str], int] | None:
        for fallback_scene in LOCAL_FALLBACK_SCENE_ORDER:
            sources = self.manifest.local_sources(fallback_scene)
            if not sources:
                continue
            index = requested_index if requested_index is not None else 0
            index = max(0, min(index, len(sources) - 1))
            return fallback_scene, sources, index
        return None

    def next_track(self) -> bool:
        unified = self.manifest.unified_track_list(self._unified_scene_order, local_files_only=False)
        if not unified:
            return self.play_scene(self.current_scene)
        if len(unified) == 1:
            scene, src = unified[0]
            sources = self.manifest.sources(scene)
            idx = sources.index(src) if src in sources else 0
            self.current_scene = scene
            self.current_index = idx
            self.player.play(src, scene)
            self._unified_index = 0
            log(f"下一首 → {scene_label(scene)}（仅 1 条可用曲目）")
            return True
        self._unified_index = (self._unified_index + 1) % len(unified)
        scene, src = unified[self._unified_index]
        sources = self.manifest.sources(scene)
        try:
            idx = sources.index(src)
        except ValueError:
            idx = 0
        self.current_scene = scene
        self.current_index = idx
        self.player.play(src, scene)
        log(f"下一首 → {scene_label(scene)} 总序 {self._unified_index + 1}/{len(unified)}")
        return True

    def previous_track(self) -> bool:
        unified = self.manifest.unified_track_list(self._unified_scene_order, local_files_only=False)
        if not unified:
            return self.play_scene(self.current_scene)
        if len(unified) == 1:
            scene, src = unified[0]
            sources = self.manifest.sources(scene)
            idx = sources.index(src) if src in sources else 0
            self.current_scene = scene
            self.current_index = idx
            self.player.play(src, scene)
            self._unified_index = 0
            log(f"上一首 → {scene_label(scene)}（仅 1 条可用曲目）")
            return True
        self._unified_index = (self._unified_index - 1) % len(unified)
        scene, src = unified[self._unified_index]
        sources = self.manifest.sources(scene)
        try:
            idx = sources.index(src)
        except ValueError:
            idx = 0
        self.current_scene = scene
        self.current_index = idx
        self.player.play(src, scene)
        log(f"上一首 → {scene_label(scene)} 总序 {self._unified_index + 1}/{len(unified)}")
        return True

    def pause(self) -> None:
        self.player.pause()

    def resume(self) -> None:
        self.player.resume()

    def play_cloud_scene(self, scene_name: str, index: int | None = None) -> bool:
        scene = scene_name or self.default_scene
        cloud_client = self.manifest.cloud_client
        if not cloud_client:
            log("未配置云音乐客户端")
            return False
        source = cloud_client.get_scene_url(scene, index=index)
        if not source:
            log(f"云端{scene_label(scene)}没有返回可播放音频URL")
            return False
        self.current_scene = scene
        self.current_index = index or 0
        self.player.play(source, scene)
        self._sync_unified_index(scene, source)
        return True

    def open_cloud_scene(self, scene_name: str, index: int | None = None) -> bool:
        scene = scene_name or self.default_scene
        cloud_client = self.manifest.cloud_client
        if not cloud_client:
            log("未配置云音乐客户端")
            return False
        url = cloud_client.get_open_url(scene, index=index)
        if not url:
            log(f"云端{scene_label(scene)}没有可打开的页面URL")
            return False
        webbrowser.open(url)
        log(f"已打开云端音乐页面: {url}")
        return True

    def download_cloud_scene(self, scene_name: str, index: int | None = None) -> bool:
        scene = scene_name or self.default_scene
        cloud_client = self.manifest.cloud_client
        if not cloud_client:
            log("未配置云音乐客户端")
            return False
        target_dir = self.manifest.local_root / scene
        downloaded = cloud_client.download_scene_music(scene, target_dir, index=index)
        if not downloaded:
            return False
        self.manifest.add_local(scene, downloaded)
        log(f"云端音乐已下载并加入本地清单: {downloaded}")
        return True

    def upload_current_music(self) -> bool:
        cloud_client = self.manifest.cloud_client
        if not cloud_client:
            log("未配置云音乐客户端")
            return False
        current_source = self.player.current_source
        if not current_source or current_source.startswith(("http://", "https://")):
            log("当前没有可上传的本地音乐，请先播放本地歌曲")
            return False
        return cloud_client.upload_music(Path(current_source), self.current_scene)


def infer_scene(command: str, default_scene: str) -> str:
    text = command.lower()
    if any(k in text for k in ("睡眠音乐", "睡眠", "睡觉音乐", "sleep", "睡", "睡觉", "哄睡", "白噪音", "安抚", "催眠", "摇篮曲", "晚安")):
        return "sleep"
    if any(k in text for k in ("玩耍音乐", "玩耍", "游戏音乐", "play", "玩", "播放儿歌", "儿歌", "开心", "活泼", "热闹", "欢乐", "蹦跳")):
        return "play"
    if any(k in text for k in ("学习音乐", "学习", "学习文件夹", "learn", "learn文件夹", "学", "认字", "启蒙", "早教", "知识")):
        return "learn"
    return default_scene


def mentions_scene(command: str) -> bool:
    return any(
        k in command
        for k in (
            "睡眠音乐", "睡眠", "睡觉音乐", "sleep", "睡", "睡觉", "哄睡", "白噪音", "安抚", "催眠", "摇篮曲", "晚安",
            "玩耍音乐", "玩耍", "游戏音乐", "play", "玩", "播放儿歌", "儿歌", "开心", "活泼", "热闹", "欢乐", "蹦跳",
            "学习音乐", "学习", "学习文件夹", "learn", "learn文件夹", "学", "认字", "启蒙", "早教", "知识",
        )
    )


def is_stop_command(command: str) -> bool:
    return any(
        k in command
        for k in (
            "停止",
            "停止播放",
            "别放",
            "别播放",
            "别播",
            "不要放",
            "不要播",
            "关掉",
            "关闭音乐",
            "退出音乐",
            "结束播放",
        )
    )


def is_story_command(command: str) -> bool:
    if "故事" not in command:
        return False
    if any(k in command for k in ("故事音乐", "播放故事音乐", "故事歌", "故事歌曲")):
        return False
    return any(k in command for k in ("讲", "说", "来个", "来一个", "编", "哄睡故事", "睡前故事"))


def parse_ordinal(text: str) -> int | None:
    match = re.search(r"第\s*(\d+)\s*(首|手|个|曲|段|首歌|歌曲)?", text)
    if match:
        return max(0, int(match.group(1)) - 1)

    chinese_digits = {
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
        "十": 10,
    }
    match = re.search(r"第\s*([一二两三四五六七八九十])\s*(首|手|个|曲|段|首歌|歌曲)?", text)
    if match:
        return chinese_digits[match.group(1)] - 1
    return None


def parse_music_command(command: str, default_scene: str) -> dict[str, Any]:
    compact = normalize_music_command(command)
    index = parse_ordinal(compact)
    scene = infer_scene(compact, default_scene)

    if is_story_command(compact):
        return {"action": "tell_story", "raw": command}

    if "云端" in compact or "云音乐" in compact or "在线音乐" in compact:
        if any(k in compact for k in ("打开", "跳转", "网页", "页面")):
            return {"action": "open_cloud", "scene": scene, "index": index}
        if any(k in compact for k in ("下载", "保存到本地", "缓存")):
            return {"action": "download_cloud", "scene": scene, "index": index}
        if any(k in compact for k in ("上传", "传到云端", "同步到云端")):
            return {"action": "upload_cloud", "scene": scene, "index": index}
        if any(k in compact for k in ("选择", "播放", "来一首", "放一首")):
            return {"action": "play_cloud", "scene": scene, "index": index}

    if any(k in compact for k in ("暂停", "先暂停", "先停一下", "停一下", "暂停播放", "等一下", "先别放")):
        return {"action": "pause"}
    if is_stop_command(compact):
        return {"action": "stop"}
    if any(k in compact for k in ("下一首", "下首", "切下一首", "切换下一首", "换下一首", "换一首", "下一曲", "下一个", "切歌")):
        return {"action": "next"}
    if any(k in compact for k in ("上一首", "上首", "切上一首", "切换上一首", "换上一首", "上一曲", "上一个")):
        return {"action": "previous"}
    if any(k in compact for k in ("继续", "继续播放", "恢复播放", "接着放", "接着播放", "重新播放")):
        return {"action": "resume"}
    if any(k in compact for k in ("播放", "播音乐", "放音乐", "放歌", "放一首", "来一首", "来首", "来点", "想听", "我要听", "听歌", "听音乐")):
        return {"action": "play_scene", "scene": scene, "index": index}

    if scene != default_scene or mentions_scene(compact) or index is not None:
        return {"action": "play_scene", "scene": scene, "index": index}

    return {"action": "unknown", "raw": command}


def run_music_voice_continuous_asr_loop(
    *,
    duck_for_recognition: Callable[[], None],
    restore_after_recognition: Callable[[], None],
    on_command: Callable[[dict[str, Any], str], None],
    config_path: Path | None = None,
    device_index: int = -1,
    stop_event: threading.Event | None = None,
) -> None:
    """
    不使用 Porcupine：持续用麦克风录一段话 → ASR → 解析音乐指令。
    适合无 PICOVOICE_ACCESS_KEY 或对比测试。
    """
    cfg_path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    config = load_json(cfg_path)
    voice_cfg = config.get("voice", {})
    music_cfg = config.get("music", {})
    asr_client = IFlytekASRClient(config)
    recorder = CommandRecorder(
        device_index=device_index,
        sample_rate=int(voice_cfg.get("sample_rate", 16000)),
        max_seconds=float(voice_cfg.get("max_recording_duration", 6)),
        silence_seconds=float(voice_cfg.get("vad_silence_duration", 1.5)),
        speech_threshold=float(voice_cfg.get("vad_speech_threshold", 0.003)),
    )
    default_scene = music_cfg.get("default_scene", "sleep")
    gap = float(music_cfg.get("continuous_listen_gap_sec", 0.25))
    gap = max(0.05, min(2.0, gap))

    log("连续听写模式：无需先说唤醒词，说出音乐指令即可（按配置截断静音结束一段）")

    while stop_event is None or not stop_event.is_set():
        duck_for_recognition()
        try:
            wav_bytes = recorder.record_wav_bytes()
            if not wav_bytes:
                time.sleep(gap)
                continue
            command = asr_client.transcribe(wav_bytes)
            log(f"识别结果: {command or '(空)'}")
            if not command or not command.strip():
                continue
            parsed = parse_music_command(command, default_scene)
            on_command(parsed, command)
        except Exception as e:
            log(f"连续听写异常: {e}")
        finally:
            restore_after_recognition()
            time.sleep(gap)


def run_music_voice_listener(
    *,
    duck_for_recognition: Callable[[], None],
    restore_after_recognition: Callable[[], None],
    on_command: Callable[[dict[str, Any], str], None],
    config_path: Path | None = None,
    device_index: int = -1,
    stop_event: threading.Event | None = None,
    use_porcupine_wake: bool = True,
) -> None:
    """
    在主进程内运行音乐语音：`use_porcupine_wake=True` 时为 Porcupine 唤醒后再录指令，
    False 时为连续麦克风听写（仅用 ASR，无需 Picovoice AccessKey）。
    """
    if not use_porcupine_wake:
        run_music_voice_continuous_asr_loop(
            duck_for_recognition=duck_for_recognition,
            restore_after_recognition=restore_after_recognition,
            on_command=on_command,
            config_path=config_path,
            device_index=device_index,
            stop_event=stop_event,
        )
        return

    cfg_path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    config = load_json(cfg_path)
    voice_cfg = config.get("voice", {})
    music_cfg = config.get("music", {})
    asr_client = IFlytekASRClient(config)
    recorder = CommandRecorder(
        device_index=device_index,
        sample_rate=int(voice_cfg.get("sample_rate", 16000)),
        max_seconds=float(voice_cfg.get("max_recording_duration", 6)),
        silence_seconds=float(voice_cfg.get("vad_silence_duration", 1.5)),
        speech_threshold=float(voice_cfg.get("vad_speech_threshold", 0.003)),
    )
    wake_config = load_wake_config(config)
    default_scene = music_cfg.get("default_scene", "sleep")

    def on_wake() -> None:
        duck_for_recognition()
        try:
            log("请说音乐指令或闲聊…")
            wav_bytes = recorder.record_wav_bytes()
            if not wav_bytes:
                log("未检测到有效语音")
                return
            command = asr_client.transcribe(wav_bytes)
            log(f"识别结果: {command or '(空)'}")
            if not command:
                return
            parsed = parse_music_command(command, default_scene)
            on_command(parsed, command)
        finally:
            restore_after_recognition()

    listener = PorcupineWakeListener(wake_config, device_index=device_index)
    listener.listen(on_wake, stop_event=stop_event)


def main() -> None:
    parser = argparse.ArgumentParser(description="Porcupine + iFlytek 人类语音指令脚本")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    parser.add_argument("--scene", default="")
    parser.add_argument("--device-index", type=int, default=-1)
    args = parser.parse_args()

    config_path = Path(args.config)
    config = load_json(config_path)
    voice_cfg = config.get("voice", {})
    porcupine_cfg = config.get("porcupine", {})
    music_cfg = config.get("music", {})

    manifest_path = PROJECT_ROOT / music_cfg.get("manifest_path", "music_manifest.json")
    local_root = PROJECT_ROOT / music_cfg.get("local_root", "music")
    cloud_client = CloudMusicClient(config)
    manifest = MusicManifest(manifest_path, local_root=local_root, cloud_client=cloud_client)
    player = VLCMusicPlayer(
        normal_volume=int(music_cfg.get("normal_volume", 70)),
        recognition_volume=int(music_cfg.get("recognition_volume", 20)),
    )
    _uo = music_cfg.get("unified_playlist_scene_order") or ["learn", "play", "sleep"]
    unified_order = tuple(str(x) for x in _uo)
    music_system = SmartMusicSystem(
        manifest,
        player,
        default_scene=music_cfg.get("default_scene", "sleep"),
        unified_scene_order=unified_order,
    )
    asr_client = IFlytekASRClient(config)
    recorder = CommandRecorder(
        device_index=args.device_index,
        sample_rate=int(voice_cfg.get("sample_rate", 16000)),
        max_seconds=float(voice_cfg.get("max_recording_duration", 6)),
        silence_seconds=float(voice_cfg.get("vad_silence_duration", 1.5)),
        speech_threshold=float(voice_cfg.get("vad_speech_threshold", 0.003)),
    )

    wake_config = load_wake_config(config)

    default_scene = args.scene or music_system.default_scene

    def on_wake() -> None:
        player.duck_for_recognition()
        try:
            log("请说音乐指令或闲聊…")
            wav_bytes = recorder.record_wav_bytes()
            if not wav_bytes:
                log("未检测到有效语音")
                return

            command = asr_client.transcribe(wav_bytes)
            log(f"识别结果: {command or '(空)'}")
            if not command:
                return

            parsed_command = parse_music_command(command, default_scene)
            action = parsed_command.get("action")

            if action == "tell_story":
                log("正在生成婴幼儿安全故事，并进行二次审核...")
                story = generate_safe_baby_story(config, command, log)
                if not speak_text_with_tts(config, story, log):
                    log(f"故事已生成但TTS播放失败: {story}")
                return
            if action == "stop":
                player.stop()
                return
            if action == "pause":
                music_system.pause()
                return
            if action == "resume":
                music_system.resume()
                return
            if action == "next":
                music_system.next_track()
                return
            if action == "previous":
                music_system.previous_track()
                return
            if action == "open_cloud":
                music_system.open_cloud_scene(parsed_command.get("scene", default_scene), parsed_command.get("index"))
                return
            if action == "play_cloud":
                music_system.play_cloud_scene(parsed_command.get("scene", default_scene), parsed_command.get("index"))
                return
            if action == "download_cloud":
                music_system.download_cloud_scene(parsed_command.get("scene", default_scene), parsed_command.get("index"))
                return
            if action == "upload_cloud":
                music_system.upload_current_music()
                return
            if action == "play_scene":
                music_system.play_scene(parsed_command.get("scene", default_scene), parsed_command.get("index"))
                return

            log("暂未理解该音乐指令，可尝试说：播放睡眠第1首、打开云端音乐、下载云端睡眠音乐、下一首、暂停。")
        finally:
            player.restore_after_recognition()

    listener = PorcupineWakeListener(wake_config, device_index=args.device_index)
    listener.listen(on_wake)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("已退出")
        sys.exit(0)
