# -*- coding: utf-8 -*-
"""
科大讯飞语音听写（WebSocket v2），支持方言 accent / 可选扩展 business。

- 凭证从环境变量读取（名称由 config.json 的 iflytek.*_env 指定）。
- 可与现有 HTTP ASR（asr.api_url）并行：`iflytek.websocket_asr_enabled` + `websocket_fallback_http`。
- 若开放「方言大模型」走不同 domain / 路径，在 config 中配置 `iat_domain`、`iat_ws_host`、`iat_ws_path`、`business_extra`。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import os
import ssl
import threading
import time
from datetime import datetime
from time import mktime
from typing import Any, Callable
from urllib.parse import urlencode
from wsgiref.handlers import format_date_time

import numpy as np
import soundfile as sf
import websocket


def build_ws_auth_url(host: str, path: str, api_key: str, api_secret: str) -> str:

    now = datetime.now()
    date = format_date_time(mktime(now.timetuple()))
    signature_origin = f"host: {host}\n"
    signature_origin += f"date: {date}\n"
    signature_origin += f"GET {path} HTTP/1.1"
    signature_sha = hmac.new(
        api_secret.encode("utf-8"),
        signature_origin.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).digest()
    signature = base64.b64encode(signature_sha).decode("utf-8")
    authorization_origin = (
        f'api_key="{api_key}", algorithm="hmac-sha256", '
        f'headers="host date request-line", signature="{signature}"'
    )
    authorization = base64.b64encode(authorization_origin.encode("utf-8")).decode("utf-8")
    ws_url_base = f"wss://{host}{path}"
    return ws_url_base + "?" + urlencode({"authorization": authorization, "date": date, "host": host})


def _float_mono_to_pcm16(mono_f32: np.ndarray, sample_rate: int, target_sample_rate: int = 16000) -> bytes:
    mono_f32 = np.asarray(mono_f32, dtype=np.float32).flatten()
    if sample_rate != target_sample_rate:
        duration = len(mono_f32) / float(sample_rate)
        old_x = np.linspace(0.0, duration, num=len(mono_f32), endpoint=False)
        new_len = max(1, int(duration * target_sample_rate))
        new_x = np.linspace(0.0, duration, num=new_len, endpoint=False)
        mono_f32 = np.interp(new_x, old_x, mono_f32).astype(np.float32)

    mono_f32 = np.clip(mono_f32, -1.0, 1.0)
    return (mono_f32 * 32767.0).astype(np.int16).tobytes()


def wav_bytes_to_pcm16(wav_bytes: bytes, target_sample_rate: int = 16000) -> tuple[bytes, int]:
    with io.BytesIO(wav_bytes) as buf:
        data, sr = sf.read(buf, dtype="float32", always_2d=True)
        mono = data.mean(axis=1)
        pcm = _float_mono_to_pcm16(mono, int(sr), target_sample_rate)
        return pcm, target_sample_rate


def numpy_audio_to_pcm16(audio: np.ndarray, sample_rate: int, target_sample_rate: int = 16000) -> bytes:
    x = np.asarray(audio, dtype=np.float32).flatten()
    return _float_mono_to_pcm16(x, int(sample_rate), target_sample_rate)


def resolve_accent(iflytek_cfg: dict[str, Any], speach_type: str, accent_override: str | None) -> str:
    if accent_override and accent_override.strip():
        return accent_override.strip()
    dialect_map = iflytek_cfg.get("dialect_map") or {}
    return str(dialect_map.get(speach_type, speach_type or "mandarin"))


def _read_iflytek_credentials(iflytek_cfg: dict[str, Any]) -> tuple[str, str, str]:
    app_id = os.getenv(iflytek_cfg.get("app_id_env", "IFLYTEK_APP_ID"), "")
    api_key = os.getenv(iflytek_cfg.get("api_key_env", "IFLYTEK_API_KEY"), "")
    api_secret = os.getenv(iflytek_cfg.get("api_secret_env", "IFLYTEK_API_SECRET"), "")
    return app_id, api_key, api_secret


def transcribe_pcm16_via_websocket(
    pcm_bytes: bytes,
    *,
    app_id: str,
    api_key: str,
    api_secret: str,
    host: str,
    path: str,
    accent: str,
    domain: str = "iat",
    language: str = "zh_cn",
    vad_eos: int = 3000,
    timeout_sec: float = 25.0,
    business_extra: dict[str, Any] | None = None,
    log_fn: Callable[[str], None] | None = None,
) -> str:
    if not (app_id and api_key and api_secret):
        raise RuntimeError("缺少讯飞凭证：请设置 IFLYTEK_APP_ID / IFLYTEK_API_KEY / IFLYTEK_API_SECRET")

    result_parts: list[str] = []
    errors: list[str] = []
    done = threading.Event()

    business_args: dict[str, Any] = {
        "domain": domain,
        "language": language,
        "accent": accent,
        "vinfo": 1,
        "vad_eos": int(vad_eos),
    }
    if business_extra:
        business_args.update(business_extra)

    common_args = {"app_id": app_id}

    def on_message(ws, message: str):
        data = json.loads(message)
        code = data.get("code", 0)
        if code != 0:
            errors.append(f"{code}: {data.get('message', '')}")
            done.set()
            try:
                ws.close()
            except Exception:
                pass
            return

        result = data.get("data", {}).get("result", {})
        words = result.get("ws", [])
        for word in words:
            for candidate in word.get("cw", []):
                text = candidate.get("w", "")
                if text:
                    result_parts.append(text)

        if data.get("data", {}).get("status") == 2:
            done.set()
            try:
                ws.close()
            except Exception:
                pass

    def on_error(ws, error):
        errors.append(str(error))
        done.set()

    def on_close(ws, close_status_code, close_msg):
        done.set()

    def on_open(ws):
        def run():
            frame_size = 8000
            interval = 0.04
            offset = 0
            status = 0
            try:
                while True:
                    chunk = pcm_bytes[offset : offset + frame_size]
                    offset += frame_size
                    if not chunk:
                        status = 2

                    payload: dict[str, Any] = {
                        "data": {
                            "status": status,
                            "format": "audio/L16;rate=16000",
                            "audio": base64.b64encode(chunk).decode("utf-8"),
                            "encoding": "raw",
                        }
                    }
                    if status == 0:
                        payload["common"] = common_args
                        payload["business"] = business_args

                    ws.send(json.dumps(payload))
                    if status == 2:
                        break
                    status = 1
                    time.sleep(interval)
            except Exception as e:
                errors.append(str(e))
                done.set()

        threading.Thread(target=run, daemon=True).start()

    ws_url = build_ws_auth_url(host, path, api_key, api_secret)
    if log_fn:
        log_fn(f"[讯飞WS-ASR] 连接 host={host} path={path} domain={domain} accent={accent}")

    ws_app = websocket.WebSocketApp(
        ws_url,
        on_message=on_message,
        on_error=on_error,
        on_close=on_close,
    )
    ws_app.on_open = on_open

    threading.Thread(target=ws_app.run_forever, kwargs={"sslopt": {"cert_reqs": ssl.CERT_NONE}}, daemon=True).start()
    ok = done.wait(timeout=timeout_sec)

    try:
        ws_app.close()
    except Exception:
        pass

    if not ok:
        raise RuntimeError(f"讯飞 WebSocket ASR 等待结果超时 ({timeout_sec}s)")
    if errors:
        raise RuntimeError("讯飞 WebSocket ASR: " + "; ".join(errors))
    return "".join(result_parts).strip()


def transcribe_with_config_pcm(
    pcm_bytes: bytes,
    config: dict[str, Any],
    *,
    speach_type: str,
    accent_override: str | None = None,
    log_fn: Callable[[str], None] | None = None,
) -> str:
    iflytek_cfg = config.get("iflytek", {})
    app_id, api_key, api_secret = _read_iflytek_credentials(iflytek_cfg)
    accent = resolve_accent(iflytek_cfg, speach_type, accent_override)

    host = (iflytek_cfg.get("iat_ws_host") or "ws-api.xfyun.cn").strip()
    path = (iflytek_cfg.get("iat_ws_path") or "/v2/iat").strip()
    domain = (iflytek_cfg.get("iat_domain") or "iat").strip()
    language = (iflytek_cfg.get("iat_language") or "zh_cn").strip()

    vad_eos = int(iflytek_cfg.get("vad_eos_ms", 3000))
    timeout_sec = float(iflytek_cfg.get("websocket_timeout_sec", 25))
    biz_extra_raw = iflytek_cfg.get("business_extra")
    business_extra = dict(biz_extra_raw) if isinstance(biz_extra_raw, dict) else None

    return transcribe_pcm16_via_websocket(
        pcm_bytes,
        app_id=app_id,
        api_key=api_key,
        api_secret=api_secret,
        host=host,
        path=path,
        accent=accent,
        domain=domain,
        language=language,
        vad_eos=vad_eos,
        timeout_sec=timeout_sec,
        business_extra=business_extra,
        log_fn=log_fn,
    )


def transcribe_wav_bytes_with_config(
    wav_bytes: bytes,
    config: dict[str, Any],
    speach_type: str,
    log_fn: Callable[[str], None] | None = None,
    accent_override: str | None = None,
) -> str:
    pcm_bytes, _ = wav_bytes_to_pcm16(wav_bytes)
    return transcribe_with_config_pcm(
        pcm_bytes, config, speach_type=speach_type, accent_override=accent_override, log_fn=log_fn
    )


def transcribe_numpy_with_config(
    audio: np.ndarray,
    sample_rate: int,
    config: dict[str, Any],
    speach_type: str,
    log_fn: Callable[[str], None] | None = None,
    accent_override: str | None = None,
) -> str:
    pcm_bytes = numpy_audio_to_pcm16(audio, sample_rate)
    return transcribe_with_config_pcm(
        pcm_bytes, config, speach_type=speach_type, accent_override=accent_override, log_fn=log_fn
    )
