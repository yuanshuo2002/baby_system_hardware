from __future__ import annotations

import os
import time
import uuid
from typing import Any

from aiohttp import web

from .auth import hash_password, issue_token, verify_password, verify_token
from .config import ApiServerConfig
from .database import Database
from .responses import fail, ok
from .specs import ROUTE_SPECS, RouteSpec


def register_routes(app: web.Application) -> None:
    app.router.add_get("/", health_handler)
    app.router.add_get("/api/v1/system/health", health_handler)
    for spec in ROUTE_SPECS:
        if spec.path == "/api/v1/system/health":
            continue
        app.router.add_route(spec.method, spec.path, make_handler(spec), name=_route_name(spec))


def _route_name(spec: RouteSpec) -> str:
    safe = spec.path.strip("/").replace("/", "_").replace("{", "").replace("}", "").replace("-", "_")
    return f"{spec.method.lower()}_{safe}"


def make_handler(spec: RouteSpec):
    async def handler(request: web.Request) -> web.Response:
        if spec.path in {"/api/v1/auth/register"}:
            return await auth_register(request)
        if spec.path in {"/api/v1/auth/login"}:
            return await auth_login(request)
        if spec.path in {"/api/v1/auth/wechat-login", "/api/v1/auth/wechat"}:
            return await auth_wechat(request)
        if spec.path in {"/api/v1/auth/info", "/api/v1/user/profile"} and spec.method == "GET":
            return await user_profile(request)
        if spec.path == "/api/v1/auth/info" and spec.method == "PUT":
            return await user_profile_update(request)
        if spec.path == "/api/v1/family/create":
            return await family_create(request)
        if spec.path == "/api/v1/family/join":
            return await family_join(request)
        if spec.path == "/api/v1/family/members":
            return await generic_db_handler(request, spec, response_key="members")
        if spec.path == "/api/v1/family/invite-code":
            return await family_invite_code(request)
        if spec.path == "/api/v1/family/leave":
            return await not_implemented(request, spec, "family_leave_needs_membership_policy")
        if spec.path == "/api/v1/system/storage-status":
            return ok({"local": {"configured": True}, "cloud": {"configured": False}})
        if spec.path == "/api/v1/system/performance":
            return ok({"uptime_sec": time.time() - request.app["started_at"], "pid": os.getpid()})
        if spec.path == "/api/v1/system/seed-version":
            return ok({"seed_version": os.getenv("BABY_API_SEED_VERSION", "dev-20260519")})
        if spec.path == "/api/v1/system/sync":
            return ok({"queued": True, "note": "sync worker is not attached yet"})
        if spec.action == "custom":
            return await not_implemented(request, spec, "route_exists_business_worker_pending")
        return await generic_db_handler(request, spec)

    return handler


async def health_handler(request: web.Request) -> web.Response:
    db: Database = request.app["db"]
    status = db.health()
    return ok(
        {
            "service": "baby-agent-api",
            "database": {
                "configured": status.configured,
                "driver": status.driver,
                "message": status.message,
            },
            "route_count": len(list(request.app.router.routes())),
        }
    )


async def auth_register(request: web.Request) -> web.Response:
    data = await request_json(request)
    db: Database = request.app["db"]
    phone = str(data.get("phone") or "").strip()
    email = str(data.get("email") or "").strip()
    password = str(data.get("password") or "")
    if not password or not (phone or email):
        return fail(40001, "phone/email and password are required")
    if phone and db.configured and db.get_by("users", "phone", phone):
        return fail(40002, "phone already registered", status=409)
    if email and db.configured and db.get_by("users", "email", email):
        return fail(40003, "email already registered", status=409)
    user_id = db.insert(
        "users",
        {
            "phone": phone or None,
            "email": email or None,
            "password_hash": hash_password(password),
            "nickname": data.get("nickname"),
            "avatar_url": data.get("avatar_url"),
            "status": "active",
        },
    )
    return ok({"user_id": user_id})


async def auth_login(request: web.Request) -> web.Response:
    data = await request_json(request)
    db: Database = request.app["db"]
    cfg: ApiServerConfig = request.app["config"]
    phone = str(data.get("phone") or "").strip()
    email = str(data.get("email") or "").strip()
    password = str(data.get("password") or "")
    user = None
    if phone:
        user = db.get_by("users", "phone", phone)
    if not user and email:
        user = db.get_by("users", "email", email)
    if not user or not verify_password(password, user.get("password_hash")):
        return fail(40101, "invalid account or password", status=401)
    return ok({"token": issue_token(user["id"], cfg.jwt_secret), "user": public_user(user)})


async def auth_wechat(request: web.Request) -> web.Response:
    data = await request_json(request)
    db: Database = request.app["db"]
    cfg: ApiServerConfig = request.app["config"]
    code = str(data.get("code") or "").strip()
    openid = str(data.get("openid") or data.get("wechat_openid") or "").strip()
    if not openid:
        if not code:
            return fail(40004, "code or wechat_openid is required")
        openid = "wx_" + uuid.uuid5(uuid.NAMESPACE_URL, code).hex[:24]
    user = db.get_by("users", "wechat_openid", openid) if db.configured else None
    is_new = False
    if not user:
        user_id = db.insert("users", {"wechat_openid": openid, "nickname": data.get("nickname"), "status": "active"})
        user = db.get_by("users", "id", user_id) or {"id": user_id, "wechat_openid": openid}
        is_new = True
    return ok({"token": issue_token(user["id"], cfg.jwt_secret), "is_new_user": is_new, "user": public_user(user)})


async def user_profile(request: web.Request) -> web.Response:
    user = await current_user(request)
    if not user:
        return fail(40102, "authorization required", status=401)
    return ok(public_user(user))


async def user_profile_update(request: web.Request) -> web.Response:
    user = await current_user(request)
    if not user:
        return fail(40102, "authorization required", status=401)
    data = await request_json(request)
    db: Database = request.app["db"]
    updated = db.update_by("users", "id", user["id"], data)
    return ok({"updated": updated})


async def family_create(request: web.Request) -> web.Response:
    data = await request_json(request)
    db: Database = request.app["db"]
    family_code = str(data.get("family_code") or uuid.uuid4().hex[:6].upper())
    family_id = db.insert(
        "families",
        {
            "family_name": data.get("family_name"),
            "family_code": family_code,
            "plan_type": data.get("plan_type", "free"),
            "device_quota": data.get("device_quota", 1),
            "baby_quota": data.get("baby_quota", 1),
            "status": "active",
        },
    )
    user = await current_user(request, allow_missing=True)
    if user:
        try:
            db.insert("family_members", {"family_id": family_id, "user_id": user["id"], "member_role": "admin"})
        except Exception:
            pass
    return ok({"family_id": family_id, "family_code": family_code})


async def family_join(request: web.Request) -> web.Response:
    data = await request_json(request)
    db: Database = request.app["db"]
    family = db.get_by("families", "family_code", data.get("family_code"))
    if not family:
        return fail(40401, "family not found", status=404)
    user = await current_user(request)
    if not user:
        return fail(40102, "authorization required", status=401)
    member_id = db.insert(
        "family_members",
        {"family_id": family["id"], "user_id": user["id"], "member_role": data.get("role", "parent")},
    )
    return ok({"family_id": family["id"], "member_id": member_id, "role": data.get("role", "parent")})


async def family_invite_code(request: web.Request) -> web.Response:
    db: Database = request.app["db"]
    family_id = request.query.get("family_id")
    if not family_id:
        return fail(40005, "family_id is required")
    family = db.get_by("families", "id", family_id)
    if not family:
        return fail(40401, "family not found", status=404)
    code = family.get("family_code") or uuid.uuid4().hex[:6].upper()
    if not family.get("family_code"):
        db.update_by("families", "id", family_id, {"family_code": code})
    return ok({"family_id": family_id, "family_code": code})


async def generic_db_handler(request: web.Request, spec: RouteSpec, response_key: str | None = None) -> web.Response:
    db: Database = request.app["db"]
    body = await request_json(request) if request.method in {"POST", "PUT", "PATCH", "DELETE"} else {}
    if not spec.table:
        return await not_implemented(request, spec, "no_table_mapping")

    if spec.action == "create":
        row_id = db.insert(spec.table, body)
        return ok({"id": row_id, "stored": True})

    if spec.action == "list":
        params = dict(request.query)
        if request.method == "POST":
            params.update({key: value for key, value in body.items() if value not in (None, "")})
        limit = int(params.pop("limit", request.app["config"].page_size))
        offset = int(params.pop("offset", 0))
        rows = db.list_rows(spec.table, params, limit=limit, offset=offset)
        key = response_key or _list_key(spec.table)
        return ok({key: rows, "total": len(rows)})

    if spec.action == "detail":
        value = request.match_info.get(spec.id_param) or request.query.get(spec.id_param) or body.get(spec.id_param)
        if value in (None, "") and spec.id_param != spec.id_column:
            value = request.query.get(spec.id_column) or body.get(spec.id_column)
        if value in (None, ""):
            return fail(40006, f"{spec.id_param} is required")
        row = db.get_by(spec.table, spec.id_column, value)
        return ok(row or {})

    if spec.action == "update":
        value = request.match_info.get(spec.id_param) or body.get(spec.id_param) or request.query.get(spec.id_param)
        if value in (None, "") and spec.id_param != spec.id_column:
            value = body.get(spec.id_column) or request.query.get(spec.id_column)
        if value in (None, ""):
            return fail(40006, f"{spec.id_param} is required")
        updated = db.update_by(spec.table, spec.id_column, value, body)
        return ok({"updated": updated})

    if spec.action == "delete":
        value = request.match_info.get(spec.id_param) or body.get(spec.id_param) or request.query.get(spec.id_param)
        if value in (None, ""):
            return fail(40006, f"{spec.id_param} is required")
        deleted = db.delete_by(spec.table, spec.id_column, value)
        return ok({"deleted": deleted})

    return await not_implemented(request, spec, f"unknown_action:{spec.action}")


async def not_implemented(request: web.Request, spec: RouteSpec, reason: str) -> web.Response:
    return ok(
        {
            "implemented": False,
            "reason": reason,
            "method": spec.method,
            "path": spec.path,
            "name": spec.name,
        },
        message="route registered, business implementation pending",
    )


async def request_json(request: web.Request) -> dict[str, Any]:
    if request.can_read_body:
        try:
            data = await request.json()
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


async def current_user(request: web.Request, *, allow_missing: bool = False) -> dict[str, Any] | None:
    cfg: ApiServerConfig = request.app["config"]
    db: Database = request.app["db"]
    auth = request.headers.get("Authorization", "")
    token = auth.removeprefix("Bearer").strip()
    payload = verify_token(token, cfg.jwt_secret) if token else None
    if not payload:
        if allow_missing or not cfg.require_auth:
            return None
        return None
    return db.get_by("users", "id", payload.get("sub"))


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in user.items() if key != "password_hash"}


def _list_key(table: str) -> str:
    return {
        "babies": "babies",
        "devices": "devices",
        "monitoring_events": "events",
        "sensor_data_raw": "items",
        "passive_event_types": "event_types",
        "baby_routines": "routines",
        "growth_milestones": "milestones",
        "ai_weekly_reports": "reports",
        "conversation_contexts": "history",
        "ambient_light_configs": "configs",
        "screen_animations": "animations",
    }.get(table, "items")
