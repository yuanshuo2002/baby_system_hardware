from typing import TypedDict, Literal
from langgraph.graph import StateGraph, START, END
from config.settings import SOOTHING_COMMANDS_CHANNEL, NOTIFICATION_COMMANDS_CHANNEL
from config.baby_state_config import BabyStateConfig
import time

class SystemState(TypedDict):
    status: Literal["idle", "monitoring", "crying_detected", "soothing", "notifying"]
    crying_duration: float
    last_event_time: float

class LangGraphOrchestrator:
    def __init__(self, redis_client, log_callback):
        self.redis_client = redis_client
        self.log_callback = log_callback
        self.graph = self._build_graph()
        self.log("LangGraphOrchestrator initialized.")

    def log(self, message):
        if self.log_callback:
            self.log_callback(f"[LangGraphOrchestrator] {message}")
        else:
            print(f"[LangGraphOrchestrator] {message}")

    def handle_input_event(self, event_data):
        """处理输入事件（如视频检测结果或模拟状态触发）"""
        self.log(f"Handling input event: {event_data}")

        event_type = event_data.get("event")
        state_id = event_data.get("state_id")  # 新增: 支持直接传递状态ID
        
        # 兼容旧的哭泣事件
        if event_type == "baby_crying_long":
            duration = event_data.get("duration_seconds", 60)
            self._handle_baby_state("crying", event_data)
        # 新增: 支持所有婴儿状态
        elif state_id:
            self._handle_baby_state(state_id, event_data)
        else:
            self.log(f"Unhandled event type: {event_type}")

    def _handle_baby_state(self, state_id: str, event_data = None):
        """统一处理婴儿状态变化"""
        if event_data is None:
            event_data = {}
        
        state_config = BabyStateConfig.get_state_config(state_id)
        if not state_config:
            self.log(f"未知的状态ID: {state_id}")
            return
        
        state_name = state_config.get("name", state_id)
        self.log(f"检测到状态: {state_name} ({state_id})")
        
        # 触发音频播放
        self._trigger_audio(state_id, event_data)
        
        # 触发推送通知
        if BabyStateConfig.should_notify(state_id):
            self._trigger_notification_for_state(state_id, event_data)

    def _trigger_audio(self, state_id: str, event_data=None):
        """根据状态触发音频播放"""
        self.log(f"触发音频播放: {state_id}")
        
        audio_config = BabyStateConfig.get_audio_config(state_id)
        if not audio_config:
            self.log(f"状态 {state_id} 没有音频配置")
            return
        
        audio_type = audio_config.get("type", "tts")
        
        # 构建音频命令
        if audio_type == "tts":
            text = audio_config.get("text", audio_config.get("fallback_tts", ""))
            command = {
                "command": "play_text_to_speech",
                "text": text,
                "state_id": state_id,
                "timestamp": event_data.get("timestamp", time.time()) if event_data else time.time()
            }
        elif audio_type == "white_noise":
            command = {
                "command": "play_white_noise",
                "state_id": state_id,
                "fallback_tts": audio_config.get("fallback_tts", ""),
                "timestamp": event_data.get("timestamp", time.time()) if event_data else time.time()
            }
        elif audio_type == "music":
            command = {
                "command": "play_music",
                "state_id": state_id,
                "timestamp": event_data.get("timestamp", time.time()) if event_data else time.time()
            }
        else:
            self.log(f"未知的音频类型: {audio_type}")
            return
        
        self.redis_client.publish(SOOTHING_COMMANDS_CHANNEL, command)
        self.log(f"已发送音频命令: {command}")

    def _trigger_notification_for_state(self, state_id: str, event_data=None):
        """根据状态触发推送通知"""
        self.log(f"触发推送通知: {state_id}")
        
        notification_config = BabyStateConfig.get_notification_config(state_id)
        if not notification_config:
            self.log(f"状态 {state_id} 没有推送配置")
            return
        
        notification_command = {
            "type": notification_config.get("type", "wechat"),
            "message": notification_config.get("message", "宝宝状态变化提醒"),
            "anomaly_type": state_id,
            "severity": notification_config.get("severity", "info"),
            "timestamp": event_data.get("timestamp", time.time()) if event_data else time.time()
        }
        
        self.redis_client.publish(NOTIFICATION_COMMANDS_CHANNEL, notification_command)
        self.log(f"已发送推送命令: {notification_command}")

    # 保留旧方法以兼容现有代码
    def _trigger_soothing(self, event_data=None):
        """触发安抚流程（兼容旧代码）"""
        self._trigger_audio("crying", event_data)

    def _trigger_notification(self, duration_seconds=60):
        """触发通知流程（兼容旧代码）"""
        self._trigger_notification_for_state("crying", {"duration_seconds": duration_seconds})

    def _build_graph(self):
        """构建 LangGraph 图（简化版本）"""
        # 这是一个简化的图结构
        # 在实际应用中，可以根据需要扩展状态和转换
        graph = StateGraph(SystemState)

        # 定义节点
        def idle_node(state: SystemState):
            return {"status": "idle"}

        def monitoring_node(state: SystemState):
            return {"status": "monitoring"}

        def crying_detected_node(state: SystemState):
            return {"status": "crying_detected"}

        def soothing_node(state: SystemState):
            self._trigger_soothing()
            return {"status": "soothing"}

        def notifying_node(state: SystemState):
            self._trigger_notification()
            return {"status": "notifying"}

        # 添加节点
        graph.add_node("idle", idle_node)
        graph.add_node("monitoring", monitoring_node)
        graph.add_node("crying_detected", crying_detected_node)
        graph.add_node("soothing", soothing_node)
        graph.add_node("notifying", notifying_node)

        # 定义转换
        graph.add_edge(START, "idle")
        graph.add_edge("idle", "monitoring")
        graph.add_edge("monitoring", "crying_detected")
        graph.add_edge("crying_detected", "soothing")
        graph.add_edge("soothing", "notifying")
        graph.add_edge("notifying", END)

        # 条件转换（示例）
        def should_soothe(state: SystemState):
            return state["crying_duration"] >= 60

        def should_notify(state: SystemState):
            # 可以添加更复杂的通知逻辑
            return True

        graph.add_conditional_edges("crying_detected", should_soothe, {"soothing": "soothing"})
        graph.add_conditional_edges("soothing", should_notify, {"notifying": "notifying"})

        return graph.compile()

    # 在实际使用中，可以调用 self.graph.invoke(state) 来执行图