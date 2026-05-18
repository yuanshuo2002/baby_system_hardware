from __future__ import annotations

import threading
from collections import defaultdict
from collections.abc import Callable, Mapping
from typing import Any, Protocol, runtime_checkable


EventHandler = Callable[[dict[str, Any]], None]


def event_to_dict(event: Mapping[str, Any] | Any) -> dict[str, Any]:
    if hasattr(event, "to_dict") and callable(event.to_dict):
        return dict(event.to_dict())
    if isinstance(event, Mapping):
        return dict(event)
    raise TypeError(f"Unsupported event payload type: {type(event)!r}")


@runtime_checkable
class EventBus(Protocol):
    def publish(self, channel: str, event: Mapping[str, Any] | Any) -> None:
        ...

    def subscribe(self, channel: str, handler: EventHandler) -> None:
        ...


class RedisEventBus:
    """EventBus adapter around the existing RedisClient."""

    def __init__(self, redis_client: Any):
        self.redis_client = redis_client

    def publish(self, channel: str, event: Mapping[str, Any] | Any) -> None:
        self.redis_client.publish(channel, event_to_dict(event))

    def subscribe(self, channel: str, handler: EventHandler) -> None:
        self.redis_client.subscribe(channel, handler)

    def stop(self) -> None:
        stop = getattr(self.redis_client, "stop", None)
        if callable(stop):
            stop()


class InMemoryEventBus:
    """Synchronous EventBus for unit tests and local service isolation."""

    def __init__(self, *, async_dispatch: bool = False):
        self.async_dispatch = async_dispatch
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)
        self._history: list[tuple[str, dict[str, Any]]] = []
        self._lock = threading.RLock()

    def publish(self, channel: str, event: Mapping[str, Any] | Any) -> None:
        payload = event_to_dict(event)
        with self._lock:
            self._history.append((channel, dict(payload)))
            handlers = list(self._handlers.get(channel, ()))
        for handler in handlers:
            if self.async_dispatch:
                threading.Thread(target=handler, args=(dict(payload),), daemon=True).start()
            else:
                handler(dict(payload))

    def subscribe(self, channel: str, handler: EventHandler) -> None:
        with self._lock:
            self._handlers[channel].append(handler)

    def clear(self) -> None:
        with self._lock:
            self._history.clear()

    def published(self, channel: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._history)
        if channel is not None:
            return [payload for item_channel, payload in items if item_channel == channel]
        return [{"channel": item_channel, **payload} for item_channel, payload in items]
