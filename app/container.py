from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from agents.notification_agent import NotificationAgent
from agents.video_agent import VideoAgent
from agents.voice_agent import VoiceAgent
from config.app_config import AppConfig
from config.settings import (
    LANGGRAPH_INPUT_CHANNEL,
    NOTIFICATION_COMMANDS_CHANNEL,
    SOOTHING_COMMANDS_CHANNEL,
    VIDEO_ANOMALY_CHANNEL,
)
from core.external_api_services import ExternalApiServices
from core.langgraph_orchestrator import LangGraphOrchestrator
from core.redis_client import RedisClient


class DeferredCallback:
    """Callback placeholder used while lifecycle wiring finishes."""

    def __init__(self, name: str, log_callback: Callable[[str], None] | None = None):
        self.name = name
        self.log_callback = log_callback
        self._target: Callable[[dict[str, Any]], None] | None = None

    def set_target(self, target: Callable[[dict[str, Any]], None]) -> None:
        self._target = target

    def __call__(self, payload: dict[str, Any]) -> None:
        if self._target is None:
            if self.log_callback:
                self.log_callback(f"[Container] {self.name} callback is not ready, event ignored: {payload}")
            return
        self._target(payload)


@dataclass(frozen=True)
class RedisSubscription:
    channel: str
    handler: Callable[[dict[str, Any]], None]


@dataclass
class BabyAgentContainer:
    ui_app: Any
    project_root: Path
    app_config: AppConfig
    config_path: Path
    config_data: dict[str, Any]
    redis_client: RedisClient
    video_agent: VideoAgent
    voice_agent: VoiceAgent
    notification_agent: NotificationAgent
    orchestrator: LangGraphOrchestrator
    api_services: ExternalApiServices
    danger_callback: DeferredCallback
    _redis_bound: bool = False

    def redis_subscriptions(self) -> tuple[RedisSubscription, ...]:
        return (
            RedisSubscription(VIDEO_ANOMALY_CHANNEL, self.video_agent.handle_anomaly_event),
            RedisSubscription(LANGGRAPH_INPUT_CHANNEL, self.orchestrator.handle_input_event),
            RedisSubscription(SOOTHING_COMMANDS_CHANNEL, self.voice_agent.handle_soothing_command),
            RedisSubscription(
                NOTIFICATION_COMMANDS_CHANNEL,
                self.notification_agent.handle_notification_command,
            ),
        )

    def bind_redis_subscriptions(self) -> None:
        if self._redis_bound:
            return
        for subscription in self.redis_subscriptions():
            self.redis_client.subscribe(subscription.channel, subscription.handler)
        self._redis_bound = True


def build_container(
    ui_app: Any,
    *,
    project_root: str | Path | None = None,
    config_path: str | Path | None = None,
) -> BabyAgentContainer:
    root = Path(project_root or Path(__file__).resolve().parents[1]).resolve()
    app_config = AppConfig.load(project_root=root, config_path=config_path)
    config = app_config.raw
    redis_client = RedisClient(
        host=app_config.redis.host,
        port=app_config.redis.port,
        db=app_config.redis.db,
    )
    ui_app.redis_client = redis_client

    vision_cfg = config.get("vision_api", {}) or {}
    if hasattr(ui_app, "apply_video_config"):
        ui_app.apply_video_config(vision_cfg)

    video_agent = VideoAgent(
        redis_client,
        ui_app.log_msg,
        vision_config=vision_cfg,
    )
    voice_agent = VoiceAgent(
        redis_client,
        ui_app.log_msg,
        tts_provider=None,
        config_path=str(app_config.config_path),
    )
    voice_agent.set_output_identity(getattr(ui_app, "current_identity", "nanny"))

    notification_agent = NotificationAgent(redis_client, ui_app.log_msg)
    orchestrator = LangGraphOrchestrator(redis_client, ui_app.log_msg)
    danger_callback = DeferredCallback("vision danger", ui_app.log_msg)
    api_services = ExternalApiServices(
        config,
        ui_app.log_msg,
        vision_update_callback=ui_app.update_vision_data,
        radar_update_callback=ui_app.update_radar_data,
        danger_callback=danger_callback,
    )
    video_agent.set_status_context_provider(api_services.get_latest_radar_data)

    return BabyAgentContainer(
        ui_app=ui_app,
        project_root=root,
        app_config=app_config,
        config_path=app_config.config_path,
        config_data=config,
        redis_client=redis_client,
        video_agent=video_agent,
        voice_agent=voice_agent,
        notification_agent=notification_agent,
        orchestrator=orchestrator,
        api_services=api_services,
        danger_callback=danger_callback,
    )
