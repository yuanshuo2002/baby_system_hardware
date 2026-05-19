from __future__ import annotations

import json
from typing import Any

from aiohttp import web


def json_response(payload: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(
        payload,
        status=status,
        dumps=lambda obj: json.dumps(obj, ensure_ascii=False, separators=(",", ":")),
    )


def ok(data: Any = None, message: str = "ok", status: int = 200) -> web.Response:
    return json_response({"code": 0, "message": message, "data": data if data is not None else {}}, status=status)


def fail(code: int, message: str, *, status: int = 400, data: Any = None) -> web.Response:
    return json_response({"code": code, "message": message, "data": data if data is not None else {}}, status=status)
