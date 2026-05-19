from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any


def hash_password(password: str, *, salt: str | None = None) -> str:
    salt = salt or base64.urlsafe_b64encode(os.urandom(16)).decode("ascii")
    digest = hashlib.pbkdf2_hmac("sha256", str(password).encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"pbkdf2_sha256${salt}${base64.urlsafe_b64encode(digest).decode('ascii')}"


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash:
        return False
    try:
        algo, salt, expected = password_hash.split("$", 2)
    except ValueError:
        return False
    if algo != "pbkdf2_sha256":
        return False
    actual = hash_password(password, salt=salt).split("$", 2)[2]
    return hmac.compare_digest(actual, expected)


def _b64_json(data: dict[str, Any]) -> str:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64_json(data: str) -> dict[str, Any]:
    padded = data + "=" * (-len(data) % 4)
    return json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))


def issue_token(user_id: int | str, secret: str, *, ttl_seconds: int = 30 * 24 * 3600) -> str:
    payload = {"sub": str(user_id), "iat": int(time.time()), "exp": int(time.time()) + int(ttl_seconds)}
    body = _b64_json(payload)
    sig = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{base64.urlsafe_b64encode(sig).decode('ascii').rstrip('=')}"


def verify_token(token: str, secret: str) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    expected = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    actual = base64.urlsafe_b64decode((sig + "=" * (-len(sig) % 4)).encode("ascii"))
    if not hmac.compare_digest(actual, expected):
        return None
    payload = _unb64_json(body)
    if int(payload.get("exp", 0)) < int(time.time()):
        return None
    return payload
