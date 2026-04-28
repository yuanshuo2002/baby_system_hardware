#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
科大讯飞语音听写 WebAPI 方言识别测试脚本。

用途：
- 用本地 wav 音频测试方言/口音识别结果。
- 输出普通话文本，供音乐语音指令解析链路接入前验证。

运行前设置环境变量：
- IFLYTEK_APP_ID
- IFLYTEK_API_KEY
- IFLYTEK_API_SECRET
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import ssl
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from time import mktime
from typing import Any
from urllib.parse import urlencode
from wsgiref.handlers import format_date_time

import numpy as np
import soundfile as sf
import websocket


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.env_loader import load_project_env

load_project_env(PROJECT_ROOT)

DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"
IAT_HOST = "ws-api.xfyun.cn"
IAT_PATH = "/v2/iat"
IAT_URL = f"wss://{IAT_HOST}{IAT_PATH}"


def load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def build_auth_url(api_key: str, api_secret: str) -> str:
    now = datetime.now()
    date = format_date_time(mktime(now.timetuple()))
    signature_origin = f"host: {IAT_HOST}\n"
    signature_origin += f"date: {date}\n"
    signature_origin += f"GET {IAT_PATH} HTTP/1.1"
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
    return IAT_URL + "?" + urlencode({"authorization": authorization, "date": date, "host": IAT_HOST})


def wav_to_pcm16(audio_path: Path, target_sample_rate: int = 16000) -> bytes:
    data, sample_rate = sf.read(str(audio_path), dtype="float32", always_2d=True)
    mono = data.mean(axis=1)
    if sample_rate != target_sample_rate:
        duration = len(mono) / float(sample_rate)
        old_x = np.linspace(0.0, duration, num=len(mono), endpoint=False)
        new_len = max(1, int(duration * target_sample_rate))
        new_x = np.linspace(0.0, duration, num=new_len, endpoint=False)
        mono = np.interp(new_x, old_x, mono).astype(np.float32)
    mono = np.clip(mono, -1.0, 1.0)
    return (mono * 32767.0).astype(np.int16).tobytes()


def resolve_accent(config: dict[str, Any], speach_type: str, accent: str | None) -> str:
    if accent:
        return accent
    iflytek_cfg = config.get("iflytek", {})
    dialect_map = iflytek_cfg.get("dialect_map", {})
    return dialect_map.get(speach_type, speach_type or "mandarin")


def transcribe_with_iflytek(
    audio_path: Path,
    config: dict[str, Any],
    speach_type: str,
    accent: str | None = None,
    vad_eos: int = 3000,
) -> str:
    iflytek_cfg = config.get("iflytek", {})
    app_id = os.getenv(iflytek_cfg.get("app_id_env", "IFLYTEK_APP_ID"), "")
    api_key = os.getenv(iflytek_cfg.get("api_key_env", "IFLYTEK_API_KEY"), "")
    api_secret = os.getenv(iflytek_cfg.get("api_secret_env", "IFLYTEK_API_SECRET"), "")
    if not (app_id and api_key and api_secret):
        raise RuntimeError("缺少讯飞环境变量：IFLYTEK_APP_ID / IFLYTEK_API_KEY / IFLYTEK_API_SECRET")

    accent_value = resolve_accent(config, speach_type, accent)
    pcm_bytes = wav_to_pcm16(audio_path)
    result_parts: list[str] = []
    errors: list[str] = []
    done = threading.Event()

    common_args = {"app_id": app_id}
    business_args = {
        "domain": "iat",
        "language": "zh_cn",
        "accent": accent_value,
        "vinfo": 1,
        "vad_eos": vad_eos,
    }

    def on_message(ws, message: str):
        data = json.loads(message)
        code = data.get("code", 0)
        if code != 0:
            errors.append(f"{code}: {data.get('message', '')}")
            done.set()
            ws.close()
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
            ws.close()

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
            while True:
                chunk = pcm_bytes[offset:offset + frame_size]
                offset += frame_size
                if not chunk:
                    status = 2

                payload = {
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

        threading.Thread(target=run, daemon=True).start()

    ws = websocket.WebSocketApp(
        build_auth_url(api_key, api_secret),
        on_message=on_message,
        on_error=on_error,
        on_close=on_close,
    )
    ws.on_open = on_open
    ws.run_forever(sslopt={"cert_reqs": ssl.CERT_NONE})
    done.wait(timeout=5)

    if errors:
        raise RuntimeError("讯飞识别失败: " + "; ".join(errors))
    return "".join(result_parts).strip()


def main() -> None:
    parser = argparse.ArgumentParser(description="测试科大讯飞方言语音转普通话文本")
    parser.add_argument("audio", help="待识别 wav 音频路径，建议 16k/16bit/mono")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="配置文件路径")
    parser.add_argument("--speach-type", default="mandarin", help="方言类型：mandarin/sichuan/yunnan/cantonese 等")
    parser.add_argument("--accent", default="", help="直接指定讯飞 accent 参数，优先级高于 config.iflytek.dialect_map")
    parser.add_argument("--vad-eos", type=int, default=3000, help="静音端点检测，单位毫秒")
    args = parser.parse_args()

    config = load_json(Path(args.config))
    text = transcribe_with_iflytek(
        Path(args.audio),
        config,
        speach_type=args.speach_type,
        accent=args.accent or None,
        vad_eos=args.vad_eos,
    )
    print(text)


if __name__ == "__main__":
    main()
