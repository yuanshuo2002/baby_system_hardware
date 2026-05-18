import time
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from config.baby_state_config import BabyStateConfig
from config.dialogue_loader import get_random_dialogue
from config.scene_environment import get_scene_environment
from config.settings import NOTIFICATION_COMMANDS_CHANNEL, SOOTHING_COMMANDS_CHANNEL
from contracts import BabyStateEvent, NotificationCommand, SoothingCommand


class BabyCareGraphState(TypedDict, total=False):
    raw_event: dict[str, Any]
    state_id: str
    state_name: str
    source: str
    severity: str
    timestamp: float
    should_audio: bool
    should_notify: bool
    audio_command: dict[str, Any]
    notification_command: dict[str, Any]
    blocked_reason: str


CATEGORY_TO_STATE_ID = {
    "熟睡": "deep_sleep",
    "侧睡趴睡": "side_tummy_sleep",
    "刚睡醒": "just_wake_up",
    "坐起": "sit_up",
    "翻身": "roll_over",
    "站立": "stand_up",
    "高兴玩耍": "happy_play",
    "哭闹": "crying",
    "危险动作": "danger_action",
}

VISION_EVENT_SOURCES = {"vision_api", "camera_action_api"}
DEFAULT_DEBOUNCE_SECONDS = 15.0
STATE_DEBOUNCE_SECONDS = {
    "deep_sleep": 60.0,
    "just_wake_up": 30.0,
    "sit_up": 20.0,
    "roll_over": 20.0,
    "stand_up": 15.0,
    "happy_play": 30.0,
    "side_tummy_sleep": 15.0,
    "crying": 15.0,
    "danger_action": 10.0,
}
DEFAULT_TRANSITION_CONFIRMATIONS = 2
TRANSITION_CONFIRMATION_WINDOW_SECONDS = 12.0
TRANSITION_CONFIRMATION_MIN_GAP_SECONDS = 1.0
STATE_TRANSITION_CONFIRMATIONS = {
    "crying": 1,
    "danger_action": 1,
}
DEFAULT_AUDIO_POLICY = {
    "priority": "passive",
    "interrupt_user_task": False,
    "defer_if_user_active": False,
}
STATE_AUDIO_POLICIES = {
    "deep_sleep": {
        "priority": "passive",
        "interrupt_user_task": False,
        "defer_if_user_active": False,
    },
    "happy_play": {
        "priority": "passive",
        "interrupt_user_task": False,
        "defer_if_user_active": False,
    },
    "roll_over": {
        "priority": "passive",
        "interrupt_user_task": False,
        "defer_if_user_active": False,
    },
    "just_wake_up": {
        "priority": "passive",
        "interrupt_user_task": False,
        "defer_if_user_active": False,
    },
    "sit_up": {
        "priority": "passive",
        "interrupt_user_task": False,
        "defer_if_user_active": False,
    },
    "side_tummy_sleep": {
        "priority": "advisory",
        "interrupt_user_task": False,
        "defer_if_user_active": True,
    },
    "stand_up": {
        "priority": "advisory",
        "interrupt_user_task": False,
        "defer_if_user_active": True,
    },
    "crying": {
        "priority": "critical",
        "interrupt_user_task": True,
        "defer_if_user_active": False,
    },
    "danger_action": {
        "priority": "critical",
        "interrupt_user_task": True,
        "defer_if_user_active": False,
    },
}


class LangGraphOrchestrator:
    def __init__(self, redis_client, log_callback):
        self.redis_client = redis_client
        self.log_callback = log_callback
        self._last_dispatch_by_state: dict[str, float] = {}
        self._active_state_id = ""
        self._active_state_since = 0.0
        self._pending_state_id = ""
        self._pending_state_count = 0
        self._pending_state_since = 0.0
        self._pending_state_last_at = 0.0
        self.graph = self._build_graph()
        self.log("LangGraphOrchestrator initialized.")

    def log(self, message):
        if self.log_callback:
            self.log_callback(f"[LangGraphOrchestrator] {message}")
        else:
            print(f"[LangGraphOrchestrator] {message}")

    def handle_input_event(self, event_data):
        """统一处理视觉、模拟和历史异常事件。"""
        event = BabyStateEvent.from_mapping(event_data or {}).to_dict()
        self.log(f"Handling input event: {event}")
        initial_state: BabyCareGraphState = {
            "raw_event": event,
            "timestamp": event.get("timestamp", time.time()),
        }
        result = self.graph.invoke(initial_state)
        if result.get("blocked_reason"):
            self.log(f"事件未触发动作: {result['blocked_reason']}")

    def _normalize_event(self, state: BabyCareGraphState) -> BabyCareGraphState:
        raw_event = state.get("raw_event", {})
        event_type = raw_event.get("event", "")
        category = raw_event.get("category", "")
        state_id = raw_event.get("state_id") or CATEGORY_TO_STATE_ID.get(category, "")

        if event_type == "baby_crying_long":
            state_id = "crying"

        source = raw_event.get("source", "unknown")
        if category and source == "unknown":
            source = "vision_api"

        return {
            **state,
            "state_id": state_id,
            "source": source,
            "timestamp": raw_event.get("timestamp", state.get("timestamp", time.time())),
        }

    def _load_state_config(self, state: BabyCareGraphState) -> BabyCareGraphState:
        state_id = state.get("state_id", "")
        state_config = BabyStateConfig.get_state_config(state_id)
        if not state_config:
            return {**state, "blocked_reason": f"未知的状态ID: {state_id or '(空)'}"}

        notification = BabyStateConfig.get_notification_config(state_id)
        return {
            **state,
            "state_name": state_config.get("name", state_id),
            "severity": notification.get("severity", "info"),
        }

    def _apply_debounce(self, state: BabyCareGraphState) -> BabyCareGraphState:
        if state.get("blocked_reason"):
            return state

        state_id = state.get("state_id", "")
        source = state.get("source", "unknown")
        raw_event = state.get("raw_event", {})
        if raw_event.get("force_dispatch"):
            return state
        if raw_event.get("same_state_retrigger"):
            return state
        if source == "ui_simulation":
            return state

        now = time.time()
        cooldown = STATE_DEBOUNCE_SECONDS.get(state_id, DEFAULT_DEBOUNCE_SECONDS)
        last_time = self._last_dispatch_by_state.get(state_id, 0)
        if now - last_time < cooldown:
            return {
                **state,
                "blocked_reason": f"{state.get('state_name', state_id)} 在 {cooldown:.0f}s 防抖窗口内",
            }

        return state

    def _required_transition_confirmations(self, state_id: str) -> int:
        base = STATE_TRANSITION_CONFIRMATIONS.get(state_id, DEFAULT_TRANSITION_CONFIRMATIONS)
        if self._active_state_id in {"deep_sleep", "side_tummy_sleep"}:
            if state_id == "happy_play":
                return max(base, 4)
            if state_id == "just_wake_up":
                return max(base, 3)
        if self._active_state_id == "happy_play" and state_id in {"deep_sleep", "side_tummy_sleep"}:
            return max(base, 2)
        return base

    def _apply_state_transition_gate(self, state: BabyCareGraphState) -> BabyCareGraphState:
        if state.get("blocked_reason"):
            return state

        source = state.get("source", "unknown")
        raw_event = state.get("raw_event", {})
        if raw_event.get("force_dispatch"):
            return state
        if source == "ui_simulation" or source not in VISION_EVENT_SOURCES:
            return state

        state_id = state.get("state_id", "")
        if not state_id:
            return state

        now = time.time()
        if state_id == self._active_state_id:
            self._pending_state_id = ""
            self._pending_state_count = 0
            if raw_event.get("same_state_retrigger"):
                self._active_state_since = now
                return state
            return {
                **state,
                "blocked_reason": f"{state.get('state_name', state_id)} 状态保持中，不重复触发",
            }

        raw_event = state.get("raw_event", {})
        required = 1 if raw_event.get("stable_confirmed") else self._required_transition_confirmations(state_id)
        if required <= 1:
            self._active_state_id = state_id
            self._active_state_since = now
            self._pending_state_id = ""
            self._pending_state_count = 0
            return state

        if state_id != self._pending_state_id or now - self._pending_state_since > TRANSITION_CONFIRMATION_WINDOW_SECONDS:
            self._pending_state_id = state_id
            self._pending_state_count = 1
            self._pending_state_since = now
            self._pending_state_last_at = now
            return {
                **state,
                "blocked_reason": (
                    f"{state.get('state_name', state_id)} 候选状态 1/{required}，等待稳定确认"
                ),
            }

        if now - self._pending_state_last_at < TRANSITION_CONFIRMATION_MIN_GAP_SECONDS:
            return {
                **state,
                "blocked_reason": f"{state.get('state_name', state_id)} 候选状态间隔过短，等待下一次确认",
            }

        self._pending_state_count += 1
        self._pending_state_last_at = now
        if self._pending_state_count < required:
            return {
                **state,
                "blocked_reason": (
                    f"{state.get('state_name', state_id)} 候选状态 "
                    f"{self._pending_state_count}/{required}，等待稳定确认"
                ),
            }

        self._active_state_id = state_id
        self._active_state_since = now
        self._pending_state_id = ""
        self._pending_state_count = 0
        return state

    def _build_audio_command(self, state: BabyCareGraphState) -> BabyCareGraphState:
        if state.get("blocked_reason"):
            return state

        state_id = state.get("state_id", "")
        state_name = state.get("state_name", state_id)
        source = state.get("source", "unknown")
        raw_event = state.get("raw_event", {})
        audio_config = BabyStateConfig.get_audio_config(state_id)
        scene_environment = get_scene_environment(state_id)
        tts_params = scene_environment.get("tts_params", {})
        scene_audio = scene_environment.get("audio", {})
        if not audio_config:
            return {**state, "should_audio": False}

        audio_policy = dict(DEFAULT_AUDIO_POLICY)
        audio_policy.update(STATE_AUDIO_POLICIES.get(state_id, {}))

        audio_type = audio_config.get("type", "tts")
        if audio_type == "tts":
            fallback_text = audio_config.get("text", audio_config.get("fallback_tts", ""))
            command = {
                "command": "play_text_to_speech",
                "text": get_random_dialogue(state_id, fallback_text),
                "state_id": state_id,
                "state_name": state_name,
                "source": source,
                "category": raw_event.get("category", ""),
                "scene_audio": scene_audio,
                "tts_params": tts_params,
                "audio_policy": audio_policy,
                "timestamp": state.get("timestamp", time.time()),
            }
        elif audio_type == "white_noise":
            command = {
                "command": "play_white_noise",
                "state_id": state_id,
                "state_name": state_name,
                "source": source,
                "category": raw_event.get("category", ""),
                "fallback_tts": audio_config.get("fallback_tts", ""),
                "scene_audio": scene_audio,
                "tts_params": tts_params,
                "audio_policy": audio_policy,
                "timestamp": state.get("timestamp", time.time()),
            }
        elif audio_type == "music":
            command = {
                "command": "play_music",
                "state_id": state_id,
                "state_name": state_name,
                "source": source,
                "category": raw_event.get("category", ""),
                "scene_audio": scene_audio,
                "tts_params": tts_params,
                "audio_policy": audio_policy,
                "timestamp": state.get("timestamp", time.time()),
            }
        else:
            return {**state, "should_audio": False, "blocked_reason": f"未知的音频类型: {audio_type}"}

        command = SoothingCommand.from_mapping(command).to_dict()
        return {**state, "should_audio": True, "audio_command": command}

    def _build_notification_command(self, state: BabyCareGraphState) -> BabyCareGraphState:
        if state.get("blocked_reason"):
            return state

        state_id = state.get("state_id", "")
        source = state.get("source", "unknown")
        if source == "ui_simulation":
            return {**state, "should_notify": False}

        notification_config = BabyStateConfig.get_notification_config(state_id)
        if not notification_config or not notification_config.get("enabled", False):
            return {**state, "should_notify": False}

        notification_command = {
            "type": notification_config.get("type", "wechat"),
            "message": notification_config.get("message", "宝宝状态变化提醒"),
            "anomaly_type": state_id,
            "severity": notification_config.get("severity", "info"),
            "timestamp": state.get("timestamp", time.time()),
        }

        notification_command = NotificationCommand.from_mapping(notification_command).to_dict()
        return {**state, "should_notify": True, "notification_command": notification_command}

    def _dispatch_actions(self, state: BabyCareGraphState) -> BabyCareGraphState:
        if state.get("blocked_reason"):
            return state

        self.log(f"LangGraph决策状态: {state.get('state_name')} ({state.get('state_id')})")
        state_id = state.get("state_id", "")

        if state.get("should_audio") and state.get("audio_command"):
            self.redis_client.publish(SOOTHING_COMMANDS_CHANNEL, state["audio_command"])
            self.log(f"已发送音频命令: {state['audio_command']}")

        if state.get("should_notify") and state.get("notification_command"):
            self.redis_client.publish(NOTIFICATION_COMMANDS_CHANNEL, state["notification_command"])
            self.log(f"已发送推送命令: {state['notification_command']}")

        if not state.get("should_audio") and not state.get("should_notify"):
            return {**state, "blocked_reason": f"{state.get('state_name')} 无需音频或通知动作"}

        if state_id:
            self._last_dispatch_by_state[state_id] = time.time()
        return state

    def _build_graph(self):
        """构建统一的状态决策图。"""
        graph = StateGraph(BabyCareGraphState)

        graph.add_node("normalize_event", self._normalize_event)
        graph.add_node("load_state_config", self._load_state_config)
        graph.add_node("apply_debounce", self._apply_debounce)
        graph.add_node("apply_state_transition_gate", self._apply_state_transition_gate)
        graph.add_node("build_audio_command", self._build_audio_command)
        graph.add_node("build_notification_command", self._build_notification_command)
        graph.add_node("dispatch_actions", self._dispatch_actions)

        graph.add_edge(START, "normalize_event")
        graph.add_edge("normalize_event", "load_state_config")
        graph.add_edge("load_state_config", "apply_debounce")
        graph.add_edge("apply_debounce", "apply_state_transition_gate")
        graph.add_edge("apply_state_transition_gate", "build_audio_command")
        graph.add_edge("build_audio_command", "build_notification_command")
        graph.add_edge("build_notification_command", "dispatch_actions")
        graph.add_edge("dispatch_actions", END)

        return graph.compile()
