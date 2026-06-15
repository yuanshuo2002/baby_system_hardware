import time
import threading
import sys
from pathlib import Path

# 添加项目根目录到 Python 路径
PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.redis_client import RedisClient
from config.settings import VIDEO_ANOMALY_CHANNEL, LANGGRAPH_INPUT_CHANNEL, SOOTHING_COMMANDS_CHANNEL, NOTIFICATION_COMMANDS_CHANNEL

def simulate_crying_event(redis_client):
    """模拟婴儿哭泣事件"""
    print("Simulating baby crying event...")
    event = {
        "anomaly_type": "crying",
        "duration_seconds": 60,
        "timestamp": time.time()
    }
    redis_client.publish(VIDEO_ANOMALY_CHANNEL, event)
    print("Crying event published.")

def listen_for_responses(redis_client):
    """监听响应事件"""
    def handle_langgraph_event(data):
        print(f"LangGraph input received: {data}")

    def handle_soothing_command(data):
        print(f"Soothing command received: {data}")

    def handle_notification_command(data):
        print(f"Notification command received: {data}")

    redis_client.subscribe(LANGGRAPH_INPUT_CHANNEL, handle_langgraph_event)
    redis_client.subscribe(SOOTHING_COMMANDS_CHANNEL, handle_soothing_command)
    redis_client.subscribe(NOTIFICATION_COMMANDS_CHANNEL, handle_notification_command)

    print("Listening for responses...")

def run_simulation():
    """运行模拟测试"""
    print("Starting simulation test...")

    redis_client = RedisClient()

    # 启动监听线程
    listener_thread = threading.Thread(target=listen_for_responses, args=(redis_client,), daemon=True)
    listener_thread.start()

    # 等待一秒让监听器启动
    time.sleep(1)

    # 发送模拟事件
    simulate_crying_event(redis_client)

    # 等待响应
    time.sleep(5)

    # 清理
    redis_client.stop()
    print("Simulation completed.")

if __name__ == "__main__":
    run_simulation()
