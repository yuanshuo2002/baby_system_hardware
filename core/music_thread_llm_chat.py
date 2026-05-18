"""在音乐语音独占麦克风时，用同步 HTTP 调用 LLM + 分段 TTS，复用 identities 默认人设。"""

from __future__ import annotations

import io
import json
import re
import unicodedata
from typing import Any, Callable

import requests
import sounddevice as sd
import soundfile as sf

from core.local_tts import speak_text_locally


def _normalize_tts_text(text: Any) -> str:
    text = unicodedata.normalize("NFC", str(text or "")).replace("\u3000", " ")
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", "", text)
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    return text.strip()


def _is_valid_tts_audio(audio_bytes: bytes | None) -> bool:
    if not audio_bytes or len(audio_bytes) < 64:
        return False
    if audio_bytes.startswith(b"RIFF") and b"WAVE" in audio_bytes[:16]:
        return len(audio_bytes) > 64
    return True


def _identity_voice_and_prompt(config: dict[str, Any], identity_id: str | None) -> tuple[str, str]:
    identities_cfg = config.get("identities") or {}
    target = (identity_id or "").strip() or identities_cfg.get("default", "nanny")
    tts_default = (config.get("tts") or {}).get("voice", "001")
    for item in identities_cfg.get("list") or []:
        if item.get("id") == target:
            voice = item.get("voice_id") or tts_default
            prompt = (item.get("system_prompt") or "").strip()
            return str(voice), prompt
    if target != identities_cfg.get("default"):
        return _identity_voice_and_prompt(config, None)
    return str(tts_default), ""


def _split_reply_for_tts(text: str, max_chars: int = 180) -> list[str]:
    text = _normalize_tts_text(text)
    if not text:
        return []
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
    if not out:
        out = [text]
    chunks: list[str] = []
    for s in out:
        if len(s) <= max_chars:
            chunks.append(s)
        else:
            for i in range(0, len(s), max_chars):
                chunks.append(s[i : i + max_chars])
    return [c for c in chunks if c.strip()]


def _tts_play(
    config: dict[str, Any],
    text: str,
    voice_id: str,
    log_func: Callable[[str], None] | None,
) -> bool:
    tts_cfg = config.get("tts") or {}
    api_url = tts_cfg.get("api_url", "")
    payload = {
        "input": _normalize_tts_text(text),
        "voice": voice_id,
        "response_format": tts_cfg.get("response_format", "wav"),
        "sample_rate": int(tts_cfg.get("sample_rate", 24000)),
    }
    if not api_url:
        if tts_cfg.get("local_fallback_enabled", False):
            return speak_text_locally(text, log_func)
        if log_func:
            log_func("未配置远程TTS且未开启本地TTS兜底，无法播报聊天回复")
        return False
    try:
        resp = requests.post(api_url, json=payload, timeout=int(tts_cfg.get("timeout", 8)))
        if resp.status_code != 200:
            if log_func:
                log_func(f"聊天TTS HTTP {resp.status_code}")
            if tts_cfg.get("local_fallback_enabled", False):
                return speak_text_locally(text, log_func)
            return False
        if not _is_valid_tts_audio(resp.content):
            if log_func:
                log_func(f"聊天TTS返回无效音频 voice={voice_id} bytes={len(resp.content)}，已跳过本地兜底")
            return False
        with io.BytesIO(resp.content) as f:
            data, fs = sf.read(f, dtype="float32")
        sd.play(data, fs)
        sd.wait()
        return True
    except Exception as e:
        if log_func:
            log_func(f"聊天TTS 播放异常: {e}")
        if tts_cfg.get("local_fallback_enabled", False):
            return speak_text_locally(text, log_func)
        return False


def llm_chat_non_stream(config: dict[str, Any], system_prompt: str, user_text: str) -> str:
    llm = config.get("llm") or {}
    api_url = llm.get("api_url", "")
    if not api_url:
        return ""
    sys_msg = (
        system_prompt.strip()
        or "你是一名专业、有经验的婴儿看护智能语音助手，回答简短、口语化，适合对家长说出口播内容。回答必须紧扣用户问题，听不清或信息不足时先澄清，不要猜测或编造；涉及宝宝明显危险或医疗风险时，提醒家长立即现场查看并联系专业人员。"
    )
    payload = {
        "model": llm.get("model", "qwen2.5-instruct"),
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user_text},
        ],
        "temperature": float(llm.get("temperature", 0.3)),
        "stream": False,
    }
    try:
        r = requests.post(api_url, json=payload, timeout=120)
        if r.status_code != 200:
            return ""
        data = r.json()
        choices = data.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        content = msg.get("content", "")
        if isinstance(content, str):
            return content.strip()
        return ""
    except Exception:
        return ""


def run_sync_llm_chat_reply(
    config: dict[str, Any],
    user_text: str,
    log_callback: Callable[[str], None] | None = None,
    *,
    min_len: int = 2,
    identity_id: str | None = None,
) -> bool:
    """按 identity_id（或配置文件默认身份）的人设与音色：非流式 LLM + TTS。"""
    text = (user_text or "").strip()
    if len(text) < min_len:
        return False

    voice_id, system_prompt = _identity_voice_and_prompt(config, identity_id)
    reply = llm_chat_non_stream(config, system_prompt, text)
    if not reply:
        if log_callback:
            log_callback("大模型暂无回复或未配置 llm.api_url")
        return False

    if log_callback:
        log_callback(f"[音乐语音→聊天] 模型回复: {reply[:200]}{'…' if len(reply) > 200 else ''}")

    for chunk in _split_reply_for_tts(reply):
        if not _tts_play(config, chunk, voice_id, log_callback):
            return False
    return True
