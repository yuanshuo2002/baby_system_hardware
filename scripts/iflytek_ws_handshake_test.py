# -*- coding: utf-8 -*-
"""
讯飞语音听写 WebSocket：只做「握手层」鉴权探测（不发业务音频帧）。

用途
- 验证按 HMAC-SHA256 拼出来的 wss URL 是否被服务端接受（HTTP 101）。
- 区分：URL/签名/local 环境问题 vs 业务协议/音频流问题。

注意
1) 鉴权串里的 date 很短效，必须用**刚生成**的 URL；复制文档里带旧日期的示例会失败。
2) 文档里若写成 &amp;，实际请求请改为 &。
3) 签名里的 request-line 必须与连接一致：`GET {path} HTTP/1.1`，且 host 与连接域名一致。
   示例里为 `iat.cn-huabei-1.xf-yun.com` + `/v1`；
   本仓库 config 默认常为 `ws-api.xfyun.cn` + `/v2/iat`，两者不可混签。

用法（项目根目录）
  python scripts/iflytek_ws_handshake_test.py
  python scripts/iflytek_ws_handshake_test.py --url "wss://iat.cn-huabei-1.xf-yun.com/v1?authorization=...&date=...&host=..."
"""
from __future__ import annotations

import argparse
import json
import os
import ssl
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.iflytek_ws_auth import (
    build_ws_auth_url_and_date,
    handshake_headers_from_wss_url,
    iflytek_ws_handshake_headers,
)
CONFIG_PATH = ROOT / "config.json"
ENV_PATH = ROOT / ".env"


def _load_project_dotenv_like_main() -> None:
    if not ENV_PATH.is_file():
        return
    text = ENV_PATH.read_text(encoding="utf-8")
    if text.startswith("\ufeff"):
        text = text[1:]
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def _read_creds(iflytek: dict) -> tuple[str, str, str]:
    app_id = os.getenv(iflytek.get("app_id_env", "IFLYTEK_APP_ID"), "")
    api_key = os.getenv(iflytek.get("api_key_env", "IFLYTEK_API_KEY"), "")
    api_secret = os.getenv(iflytek.get("api_secret_env", "IFLYTEK_API_SECRET"), "")
    return app_id, api_key, api_secret


def main() -> int:
    parser = argparse.ArgumentParser(description="讯飞 IAT WebSocket 握手鉴权探测")
    parser.add_argument(
        "--url",
        default="",
        help="完整 wss URL（可选；不设则从 config.json + .env 按当前工程 host/path 动态生成）",
    )
    parser.add_argument(
        "--ssl-verify",
        action="store_true",
        help="校验 TLS 证书（默认与工程内 ASR 一致：不校验，仅便于内网/代理环境）",
    )
    args = parser.parse_args()

    url = (args.url or "").strip()
    if url:
        url = unquote(url.replace("&amp;", "&"))

    http_date: str | None = None
    if not url:
        _load_project_dotenv_like_main()
        if not CONFIG_PATH.is_file():
            print("未找到 config.json，请从项目根运行或使用 --url。")
            return 2
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            config = json.load(f)
        iflytek = config.get("iflytek") or {}
        _app_id, api_key, api_secret = _read_creds(iflytek)
        if not (api_key.strip() and api_secret.strip()):
            print("缺少 IFLYTEK_API_KEY / IFLYTEK_API_SECRET（或 config 中 *_env 指向的变量）。")
            return 1
        host = str(iflytek.get("iat_ws_host", "ws-api.xfyun.cn"))
        path = str(iflytek.get("iat_ws_path", "/v2/iat"))
        url, http_date = build_ws_auth_url_and_date(host, path, api_key, api_secret)
        print(f"使用 config 生成 URL（host={host} path={path}），长度 {len(url)}")

    headers = (
        iflytek_ws_handshake_headers(http_date) if http_date else handshake_headers_from_wss_url(url)
    )

    try:
        from websocket import create_connection
    except ImportError:
        print("需要安装: pip install websocket-client")
        return 2

    sslopt: dict = {}
    if args.ssl_verify:
        sslopt["cert_reqs"] = ssl.CERT_REQUIRED
    else:
        sslopt["cert_reqs"] = ssl.CERT_NONE

    print("正在连接（仅握手，不发音频）…")
    try:
        conn_kw = {"sslopt": sslopt, "timeout": 20}
        if headers:
            conn_kw["header"] = headers
        ws = create_connection(url, **conn_kw)
    except Exception as e:
        name = type(e).__name__
        print(f"握手失败: [{name}] {e}")
        print(
            "常见原因: date 过期、authorization 与 host/path 不匹配、"
            "API Key/Secret 与控制台不一致、或网络/代理拦截 wss。"
        )
        return 1

    print("握手成功: WebSocket 已建立（通常为 HTTP 101 Switching Protocols）")
    try:
        ws.close()
    except Exception:
        pass
    print("说明: 若握手成功但业务仍报错，多为首包 JSON / 音频格式与接口版本（v1 区域机 vs v2）不一致，请对照官方文档与 config 中的 iat_ws_host / iat_ws_path。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
