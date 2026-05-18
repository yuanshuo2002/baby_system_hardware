# -*- coding: utf-8 -*-
"""讯飞 Listen WebSocket 鉴权 URL 生成（UTF-8 标准库）。

区域节点（如 iat.cn-huabei-*）前常为 Kong：除 URL 查询参数 date 外，
升级请求还须带与签名一致的 Date / X-Date 头（见报错 HMAC Authentication）。"""
from __future__ import annotations

import base64
import hashlib
import hmac
from datetime import datetime
from time import mktime
from urllib.parse import parse_qs, urlencode, urlparse
from wsgiref.handlers import format_date_time


def build_ws_auth_url_and_date(host: str, path: str, api_key: str, api_secret: str) -> tuple[str, str]:
    """
    返回 (完整 wss URL, HTTP RFC1123 形式的 date 字符串)。

    date 必须与参与 HMAC 的字符串完全一致；建连时请同时将此值填入
    「Date」「X-Date」请求头（与 Kong / 网关要求一致）。
    """
    host = host.strip()
    path = path.strip()
    now = datetime.now()
    http_date = format_date_time(mktime(now.timetuple()))
    signature_origin = f"host: {host}\n"
    signature_origin += f"date: {http_date}\n"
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
    full_url = ws_url_base + "?" + urlencode({"authorization": authorization, "date": http_date, "host": host})
    return full_url, http_date


def iflytek_ws_handshake_headers(http_date: str) -> list[str]:
    """与签名中 date 一致，满足 Kong 「Date 或 X-Date」校验。"""
    return [f"Date: {http_date}", f"X-Date: {http_date}"]


def handshake_headers_from_wss_url(url: str) -> list[str]:
    """从已拼好的 wss URL 的查询参数里取出 date，生成 Kong 需要的 Date / X-Date 头。"""
    q = parse_qs(urlparse(url).query)
    dates = q.get("date") or []
    if not dates:
        return []
    return iflytek_ws_handshake_headers(dates[0])


def build_ws_auth_url(host: str, path: str, api_key: str, api_secret: str) -> str:
    url, _ = build_ws_auth_url_and_date(host, path, api_key, api_secret)
    return url
