#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
科大讯飞语音听写 WebAPI（WebSocket）方言测试 — 调用与主程序相同的 core/iflytek_ws_asr 实现。

环境变量：IFLYTEK_APP_ID / IFLYTEK_API_KEY / IFLYTEK_API_SECRET（名称可在 config.json iflytek.*_env 中改）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.env_loader import load_project_env
from core.iflytek_ws_asr import transcribe_wav_bytes_with_config
from core.script_runtime_config import get_config_path, load_project_config

load_project_env(PROJECT_ROOT)

DEFAULT_CONFIG_PATH = get_config_path(PROJECT_ROOT)

def main() -> None:
    parser = argparse.ArgumentParser(description="科大讯飞方言听写 → 文本（与主程序同源 WS 实现）")
    parser.add_argument("audio", help="待识别 wav（建议 16k 单声道）")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="配置文件")
    parser.add_argument("--speach-type", default="", help="方言键，如 mandarin/sichuan/cantonese（空则读 config）")
    parser.add_argument("--accent", default="", help="直接指定讯飞 accent，覆盖 dialect_map")
    parser.add_argument("--vad-eos", type=int, default=0, help="覆盖 config 中 vad_eos_ms，0 表示不覆盖")
    args = parser.parse_args()

    config = load_project_config(PROJECT_ROOT, Path(args.config))
    iflytek_cfg = config.setdefault("iflytek", {})
    if args.vad_eos and args.vad_eos > 0:
        iflytek_cfg["vad_eos_ms"] = args.vad_eos

    cfg_asr = config.get("asr", {})
    speach_type = (
        (args.speach_type or "").strip()
        or iflytek_cfg.get("speach_type")
        or cfg_asr.get("speach_type", "mandarin")
    )

    wav_bytes = Path(args.audio).read_bytes()
    accent_override = args.accent.strip() or None
    text = transcribe_wav_bytes_with_config(
        wav_bytes,
        config,
        speach_type,
        accent_override=accent_override,
        log_fn=lambda m: print(m, flush=True),
    )
    print(text, flush=True)


if __name__ == "__main__":
    main()
