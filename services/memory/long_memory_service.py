from __future__ import annotations

import json
import os
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


FetchJson = Callable[[str, float], Any]


@dataclass(frozen=True, slots=True)
class LongMemoryEvent:
    event_id: str
    timestamp: str
    date: str
    state: str
    emotion: str
    risk_level: str
    sentence: str
    raw_text: str
    source: str
    device_sn: str

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> "LongMemoryEvent":
        return cls(
            event_id=str(data.get("event_id") or "").strip(),
            timestamp=str(data.get("timestamp") or "").strip(),
            date=str(data.get("date") or "").strip(),
            state=str(data.get("state") or "").strip(),
            emotion=str(data.get("emotion") or "").strip(),
            risk_level=str(data.get("risk_level") or "").strip(),
            sentence=str(data.get("sentence") or "").strip(),
            raw_text=str(data.get("raw_text") or "").strip(),
            source=str(data.get("source") or "").strip(),
            device_sn=str(data.get("device_sn") or "").strip(),
        )

    def context_line(self) -> str:
        tags = []
        if self.timestamp:
            tags.append(self.timestamp)
        elif self.date:
            tags.append(self.date)
        if self.event_id:
            tags.append(self.event_id)
        if self.state:
            tags.append(f"状态={self.state}")
        if self.emotion:
            tags.append(f"情绪={self.emotion}")
        if self.risk_level:
            tags.append(f"风险={self.risk_level}")
        prefix = "；".join(tags)
        text = self.sentence or self.raw_text
        if not text:
            return prefix
        return f"{prefix}：{text}" if prefix else text


class LongMemoryService:
    """Fetch and cache backend long-memory events for LLM context reference."""

    DEFAULT_API_URL = "http://223.247.96.246:8122/memory"

    def __init__(
        self,
        config: Mapping[str, Any] | None = None,
        *,
        project_root: str | Path | None = None,
        app_config: Mapping[str, Any] | None = None,
        log_callback: Callable[[str], None] | None = None,
        fetch_json: FetchJson | None = None,
    ):
        cfg = dict(config or {})
        self.enabled = self._as_bool(cfg.get("enabled", True))
        self.api_url = str(cfg.get("api_url") or self.DEFAULT_API_URL).strip()
        self.timeout = max(0.5, min(20.0, self._as_float(cfg.get("timeout"), 5.0)))
        self.cache_ttl_sec = max(0.0, min(3600.0, self._as_float(cfg.get("cache_ttl_sec"), 60.0)))
        self.max_items = max(0, min(50, self._as_int(cfg.get("max_items"), 8)))
        self.max_context_chars = max(0, min(20000, self._as_int(cfg.get("max_context_chars"), 3000)))
        self.log_callback = log_callback
        self.fetch_json = fetch_json or self._http_get_json

        root = Path(project_root or Path(__file__).resolve().parents[2]).resolve()
        self.device_sn_param = str(cfg.get("device_sn_param") or "device_sn").strip()
        self.device_sn = self._resolve_device_sn(cfg, root)
        cache_root = self._cache_root_from_app_config(app_config or {}, root)
        raw_cache = Path(str(cfg.get("cache_file") or "long_memory/memory_latest.json")).expanduser()
        if raw_cache.is_absolute():
            self.cache_file = raw_cache
        else:
            self.cache_file = cache_root / raw_cache
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_app_config(
        cls,
        app_config: Mapping[str, Any] | None,
        *,
        project_root: str | Path | None = None,
        log_callback: Callable[[str], None] | None = None,
        fetch_json: FetchJson | None = None,
    ) -> "LongMemoryService":
        raw = dict(app_config or {})
        cfg = raw.get("long_memory") if isinstance(raw.get("long_memory"), Mapping) else {}
        return cls(
            cfg,
            project_root=project_root,
            app_config=raw,
            log_callback=log_callback,
            fetch_json=fetch_json,
        )

    def context_text(self, *, force_refresh: bool = False) -> str:
        if not self.enabled or not self.api_url or self.max_items <= 0 or self.max_context_chars <= 0:
            return ""
        payload = self.load_payload(force_refresh=force_refresh)
        events = self._filter_events_for_device(self.extract_events(payload))
        if not events:
            return ""
        selected = self._select_events(events)
        lines = [event.context_line() for event in selected]
        lines = [line for line in lines if line]
        if not lines:
            return ""
        body = "\n".join(f"{idx}. {line}" for idx, line in enumerate(lines, start=1))
        body = self._truncate(body, self.max_context_chars)
        return (
            "【长期记忆参考】\n"
            "以下内容来自后端长记忆数据库，仅作为当前回答的背景参考；不要逐字复述，"
            "也不要把它当作最新实时传感器状态。\n"
            f"{body}"
        )

    def load_payload(self, *, force_refresh: bool = False) -> Any:
        if not force_refresh and self._cache_fresh():
            cached = self._read_cache()
            if cached is not None:
                return cached
        try:
            payload = self.fetch_json(self.request_url(), self.timeout)
            self._write_cache(payload)
            self._log("[长记忆] 已从后端同步记忆库")
            return payload
        except Exception as exc:
            self._log(f"[长记忆] 后端拉取失败，尝试使用本地缓存: {type(exc).__name__}: {exc}")
            cached = self._read_cache()
            return cached if cached is not None else {}

    def request_url(self) -> str:
        if not self.device_sn or not self.device_sn_param:
            return self.api_url
        return self._with_query_param(self.api_url, self.device_sn_param, self.device_sn)

    @staticmethod
    def extract_events(payload: Any) -> list[LongMemoryEvent]:
        raw_events = LongMemoryService._event_items(payload)
        events = [LongMemoryEvent.from_mapping(item) for item in raw_events if isinstance(item, Mapping)]
        return [event for event in events if event.context_line()]

    @staticmethod
    def _event_items(payload: Any) -> list[Any]:
        if isinstance(payload, list):
            return payload
        if not isinstance(payload, Mapping):
            return []
        data = payload.get("data")
        if isinstance(data, Mapping):
            for key in ("l0_events", "events", "items", "memory"):
                value = data.get(key)
                if isinstance(value, list):
                    return value
        for key in ("l0_events", "events", "items", "memory"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
        if "event_id" in payload or "sentence" in payload or "raw_text" in payload:
            return [payload]
        return []

    def _filter_events_for_device(self, events: list[LongMemoryEvent]) -> list[LongMemoryEvent]:
        if not self.device_sn:
            return events
        filtered = [event for event in events if self._event_matches_device(event)]
        dropped = len(events) - len(filtered)
        if dropped > 0:
            self._log(f"[LongMemory] filtered non-local events: device_sn={self.device_sn} kept={len(filtered)} dropped={dropped}")
        return filtered

    def _event_matches_device(self, event: LongMemoryEvent) -> bool:
        target = self.device_sn.strip()
        if not target:
            return True
        event_sn = event.device_sn.strip()
        if event_sn:
            return event_sn == target
        source = event.source.strip()
        if source:
            return source == f"sensor:{target}" or source.endswith(f":{target}") or target in source
        return False

    def _select_events(self, events: list[LongMemoryEvent]) -> list[LongMemoryEvent]:
        ordered = sorted(events, key=lambda item: item.timestamp or item.event_id or item.date)
        return list(reversed(ordered))[: self.max_items]

    def _cache_fresh(self) -> bool:
        if self.cache_ttl_sec <= 0 or not self.cache_file.exists():
            return False
        try:
            return time.time() - self.cache_file.stat().st_mtime <= self.cache_ttl_sec
        except OSError:
            return False

    def _read_cache(self) -> Any | None:
        try:
            with self.cache_file.open("r", encoding="utf-8") as handle:
                return json.load(handle)
        except FileNotFoundError:
            return None
        except Exception as exc:
            self._log(f"[长记忆] 读取本地缓存失败: {type(exc).__name__}: {exc}")
            return None

    def _write_cache(self, payload: Any) -> None:
        try:
            temp_file = self.cache_file.with_suffix(self.cache_file.suffix + ".tmp")
            with temp_file.open("w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            temp_file.replace(self.cache_file)
        except Exception as exc:
            self._log(f"[长记忆] 写入本地缓存失败: {type(exc).__name__}: {exc}")

    def _log(self, message: str) -> None:
        if self.log_callback:
            self.log_callback(message)

    @staticmethod
    def _resolve_device_sn(config: Mapping[str, Any], project_root: Path) -> str:
        configured = str(config.get("device_sn") or "").strip()
        if configured:
            return configured
        env_value = os.getenv("BABY_DEVICE_SN", "").strip()
        if env_value:
            return env_value
        for path in (project_root / "config/device_identity.txt", project_root / "device_identity.txt"):
            value = LongMemoryService._read_device_sn_file(path)
            if value:
                return value
        return ""

    @staticmethod
    def _read_device_sn_file(path: Path) -> str:
        try:
            for raw_line in path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if "=" in line:
                    key, value = line.split("=", 1)
                    if key.strip().lower() in {"device_sn", "sn", "profile"}:
                        return value.strip()
                elif line:
                    return line
        except FileNotFoundError:
            return ""
        except OSError:
            return ""
        return ""

    @staticmethod
    def _with_query_param(url: str, name: str, value: str) -> str:
        parts = urlsplit(url)
        query = [(key, val) for key, val in parse_qsl(parts.query, keep_blank_values=True) if key != name]
        query.append((name, value))
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))

    @staticmethod
    def _cache_root_from_app_config(app_config: Mapping[str, Any], project_root: Path) -> Path:
        system = app_config.get("system") if isinstance(app_config.get("system"), Mapping) else {}
        raw = Path(str(system.get("cache_root_dir") or "cache/runtime")).expanduser()
        cache_root = raw if raw.is_absolute() else project_root / raw
        cache_root.mkdir(parents=True, exist_ok=True)
        return cache_root.resolve()

    @staticmethod
    def _http_get_json(url: str, timeout: float) -> Any:
        request = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
        return json.loads(raw.decode("utf-8"))

    @staticmethod
    def _truncate(text: str, max_chars: int) -> str:
        if len(text) <= max_chars:
            return text
        return text[: max(0, max_chars - 1)].rstrip() + "…"

    @staticmethod
    def _as_bool(value: Any) -> bool:
        if isinstance(value, str):
            return value.strip().lower() not in {"0", "false", "no", "off"}
        return bool(value)

    @staticmethod
    def _as_int(value: Any, default: int) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _as_float(value: Any, default: float) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
