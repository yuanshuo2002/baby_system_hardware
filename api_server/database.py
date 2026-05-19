from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterable
from urllib.parse import unquote, urlparse


IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


TABLE_COLUMNS: dict[str, set[str]] = {
    "families": {"id", "family_name", "family_code", "plan_type", "plan_expire_at", "device_quota", "baby_quota", "status"},
    "users": {"id", "phone", "email", "password_hash", "nickname", "avatar_url", "wechat_openid", "device_token", "status"},
    "babies": {"id", "family_id", "name", "gender", "birth_date", "current_age_months"},
    "devices": {"id", "device_sn", "baby_id", "work_mode", "online_status"},
    "monitoring_events": {"id", "baby_id", "device_id", "event_type_id", "trigger_source", "detected_at", "parent_handled", "snapshot_url"},
    "sensor_data_raw": {"id", "device_id", "baby_id", "collected_at", "breath_rate", "pose_status", "heart_rate", "body_movement", "sound_db", "sound_type", "cry_confidence", "face_detected", "expression", "body_offset_cm"},
    "passive_event_types": {"id", "parent_id", "event_code", "category", "priority", "response_rule", "enabled"},
    "parent_voice_clips": {"id", "family_id", "voice_role", "audio_url", "tts_model_id", "similarity_score", "duration_sec", "status"},
    "baby_routines": {"id", "baby_id", "time_slot", "activity_type", "is_auto_adjusted", "template_name", "schedule", "reminder_type", "reminder_before_min"},
    "growth_milestones": {"id", "baby_id", "milestone_code", "snapshot_url", "week_report_included", "detected_at", "age_months", "event_id", "gif_url", "gif_size_kb"},
    "ai_weekly_reports": {"id", "baby_id", "report_week", "total_sleep_hours", "summary_text", "daily_text"},
    "conversation_contexts": {"id", "baby_id", "session_id", "role", "content_text", "tags", "importance"},
    "family_members": {"id", "family_id", "user_id", "member_role", "relation", "is_emergency_contact"},
    "ambient_light_configs": {"id", "event_type_id", "alarm_level_id", "color_hex", "brightness", "effect"},
    "screen_animations": {"id", "event_type_id", "animation_name", "resource_url", "duration_sec", "display_mode"},
}


@dataclass(frozen=True)
class DbStatus:
    configured: bool
    driver: str
    message: str


class Database:
    def __init__(self, database_url: str = "") -> None:
        self.database_url = database_url.strip()
        self._parsed = urlparse(self.database_url) if self.database_url else None
        self._driver = (self._parsed.scheme if self._parsed else "").lower()

    @property
    def configured(self) -> bool:
        return bool(self.database_url)

    @property
    def driver(self) -> str:
        return self._driver or "none"

    def assert_configured(self) -> None:
        if not self.configured:
            raise RuntimeError("database_not_configured: set BABY_API_DATABASE_URL")

    @contextmanager
    def connect(self):
        self.assert_configured()
        if self._driver.startswith("sqlite"):
            path = self._parsed.path if self._parsed else ""
            if path.startswith("/") and re.match(r"^/[A-Za-z]:/", path):
                path = path[1:]
            conn = sqlite3.connect(path or ":memory:")
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()
            return

        if self._driver.startswith("mysql"):
            try:
                import pymysql
                from pymysql.cursors import DictCursor
            except Exception as exc:
                raise RuntimeError("mysql_driver_missing: install PyMySQL") from exc
            parsed = self._parsed
            conn = pymysql.connect(
                host=parsed.hostname or "127.0.0.1",
                port=parsed.port or 3306,
                user=unquote(parsed.username or ""),
                password=unquote(parsed.password or ""),
                database=(parsed.path or "/").lstrip("/"),
                charset="utf8mb4",
                cursorclass=DictCursor,
                autocommit=False,
            )
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()
            return

        raise RuntimeError(f"unsupported_database_driver: {self._driver}")

    def health(self) -> DbStatus:
        if not self.configured:
            return DbStatus(False, "none", "BABY_API_DATABASE_URL is empty")
        try:
            with self.connect() as conn:
                self._execute(conn, "SELECT 1", ())
            return DbStatus(True, self.driver, "ok")
        except Exception as exc:
            return DbStatus(False, self.driver, str(exc))

    def _placeholder(self) -> str:
        return "%s" if self._driver.startswith("mysql") else "?"

    def _execute(self, conn, sql: str, params: Iterable[Any]):
        cur = conn.cursor()
        cur.execute(sql, tuple(params))
        return cur

    def _rows(self, cursor) -> list[dict[str, Any]]:
        rows = cursor.fetchall()
        return [dict(row) for row in rows]

    def _validate_table(self, table: str) -> str:
        if table not in TABLE_COLUMNS:
            raise ValueError(f"unknown_table: {table}")
        return table

    def _valid_values(self, table: str, values: dict[str, Any], *, for_update: bool = False) -> dict[str, Any]:
        columns = TABLE_COLUMNS[self._validate_table(table)]
        result = {
            key: value
            for key, value in (values or {}).items()
            if key in columns and key != "id" and IDENTIFIER_RE.match(key)
        }
        if not result and for_update:
            raise ValueError("no_updatable_fields")
        return result

    def insert(self, table: str, values: dict[str, Any]) -> int:
        data = self._valid_values(table, values)
        if not data:
            raise ValueError("no_insert_fields")
        cols = list(data)
        ph = ",".join([self._placeholder()] * len(cols))
        sql = f"INSERT INTO {table} ({','.join(cols)}) VALUES ({ph})"
        with self.connect() as conn:
            cur = self._execute(conn, sql, [data[col] for col in cols])
            return int(getattr(cur, "lastrowid", 0) or 0)

    def list_rows(self, table: str, filters: dict[str, Any] | None = None, *, limit: int = 20, offset: int = 0) -> list[dict[str, Any]]:
        self._validate_table(table)
        filters = self._where_filters(table, filters or {})
        sql = f"SELECT * FROM {table}"
        params: list[Any] = []
        if filters:
            ph = self._placeholder()
            sql += " WHERE " + " AND ".join(f"{key}={ph}" for key in filters)
            params.extend(filters.values())
        sql += " ORDER BY id DESC LIMIT " + self._placeholder() + " OFFSET " + self._placeholder()
        params.extend([int(limit), int(offset)])
        with self.connect() as conn:
            return self._rows(self._execute(conn, sql, params))

    def get_by(self, table: str, field: str, value: Any) -> dict[str, Any] | None:
        self._validate_table(table)
        if field not in TABLE_COLUMNS[table]:
            raise ValueError(f"unknown_column: {table}.{field}")
        ph = self._placeholder()
        with self.connect() as conn:
            rows = self._rows(self._execute(conn, f"SELECT * FROM {table} WHERE {field}={ph} LIMIT 1", (value,)))
        return rows[0] if rows else None

    def update_by(self, table: str, field: str, value: Any, values: dict[str, Any]) -> int:
        self._validate_table(table)
        if field not in TABLE_COLUMNS[table]:
            raise ValueError(f"unknown_column: {table}.{field}")
        data = self._valid_values(table, values, for_update=True)
        ph = self._placeholder()
        sql = f"UPDATE {table} SET " + ",".join(f"{key}={ph}" for key in data) + f" WHERE {field}={ph}"
        with self.connect() as conn:
            cur = self._execute(conn, sql, [*data.values(), value])
            return int(getattr(cur, "rowcount", 0) or 0)

    def delete_by(self, table: str, field: str, value: Any) -> int:
        self._validate_table(table)
        if field not in TABLE_COLUMNS[table]:
            raise ValueError(f"unknown_column: {table}.{field}")
        ph = self._placeholder()
        with self.connect() as conn:
            cur = self._execute(conn, f"DELETE FROM {table} WHERE {field}={ph}", (value,))
            return int(getattr(cur, "rowcount", 0) or 0)

    def _where_filters(self, table: str, filters: dict[str, Any]) -> dict[str, Any]:
        columns = TABLE_COLUMNS[self._validate_table(table)]
        ignored = {"limit", "offset", "page", "page_size", "start", "end", "start_time", "end_time"}
        return {
            key: value
            for key, value in (filters or {}).items()
            if key in columns and key not in ignored and value not in (None, "")
        }
