#!/usr/bin/env python3
"""
测试Baby Agent System的核心功能（不启动GUI）
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from agents.video_agent import VideoAgent
from agents.voice_agent import VoiceAgent
from agents.notification_agent import NotificationAgent
from core.langgraph_orchestrator import LangGraphOrchestrator
from core.redis_client import RedisClient
from config.settings import REDIS_HOST, REDIS_PORT, REDIS_DB, VIDEO_ANOMALY_CHANNEL, LANGGRAPH_INPUT_CHANNEL, SOOTHING_COMMANDS_CHANNEL, NOTIFICATION_COMMANDS_CHANNEL

def log_message(message):
    """简单的日志函数"""
    print(f"[SYSTEM] {message}")

def test_system():
    """测试系统核心功能"""
    print("Testing Baby Agent System...")

    # 创建Redis客户端
    try:
        redis_client = RedisClient(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB)
        print("[OK] Redis client created")
    except Exception as e:
        print(f"[FAIL] Redis client creation failed: {e}")
        return False

    # 创建各个Agent
    try:
        video_agent = VideoAgent(redis_client, log_message)
        voice_agent = VoiceAgent(redis_client, log_message)
        notification_agent = NotificationAgent(redis_client, log_message)
        orchestrator = LangGraphOrchestrator(redis_client, log_message)
        print("[OK] All agents created successfully")
    except Exception as e:
        print(f"[FAIL] Agent creation failed: {e}")
        return False

    # 测试Redis连接
    try:
        redis_client.client.ping()
        print("[OK] Redis connection successful")
    except Exception as e:
        print(f"[FAIL] Redis connection failed: {e}")
        return False

    # 设置订阅关系
    try:
        redis_client.subscribe(VIDEO_ANOMALY_CHANNEL, video_agent.handle_anomaly_event)
        redis_client.subscribe(LANGGRAPH_INPUT_CHANNEL, orchestrator.handle_input_event)
        redis_client.subscribe(SOOTHING_COMMANDS_CHANNEL, voice_agent.handle_soothing_command)
        redis_client.subscribe(NOTIFICATION_COMMANDS_CHANNEL, notification_agent.handle_notification_command)
        print("[OK] Agent subscriptions set up")
    except Exception as e:
        print(f"[FAIL] Subscription setup failed: {e}")
        return False

    # 测试消息传递
    try:
        # 模拟哭泣事件
        crying_event = {
            "anomaly_type": "crying",
            "duration_seconds": 60,
            "timestamp": 1234567890
        }
        redis_client.publish(VIDEO_ANOMALY_CHANNEL, crying_event)
        print("[OK] Test crying event published")

        # 等待消息处理
        import time
        time.sleep(2)

        # 模拟安抚指令
        soothing_command = {
            "command": "play_music",
            "timestamp": 1234567890
        }
        redis_client.publish(SOOTHING_COMMANDS_CHANNEL, soothing_command)
        print("[OK] Test soothing command published")

        # 等待消息处理
        time.sleep(1)

        # 模拟通知指令
        notification_command = {
            "type": "wechat",
            "message": "Test notification"
        }
        redis_client.publish(NOTIFICATION_COMMANDS_CHANNEL, notification_command)
        print("[OK] Test notification command published")

        # 等待消息处理
        time.sleep(1)

    except Exception as e:
        print(f"[FAIL] Message passing test failed: {e}")
        return False

    # 清理
    try:
        redis_client.stop()
        print("[OK] System shutdown successful")
    except Exception as e:
        print(f"[WARN] System shutdown warning: {e}")

    print("\nSUCCESS: Baby Agent System test completed successfully!")
    return True

if __name__ == "__main__":
    success = test_system()
    if success:
        print("\nThe system is ready! You can now run: python main.py")
    else:
        print("\nSystem test failed. Please check the error messages above.")
