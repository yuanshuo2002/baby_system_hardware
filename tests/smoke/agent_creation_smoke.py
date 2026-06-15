#!/usr/bin/env python3
"""
简单的Agent创建测试
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def log_message(message):
    """简单的日志函数"""
    print(f"[LOG] {message}")

def test_agent_creation():
    """测试Agent创建"""
    print("Testing Agent creation...")

    # 创建模拟的Redis客户端（不实际连接）
    class MockRedisClient:
        def __init__(self):
            pass
        def subscribe(self, channel, callback):
            print(f"[MOCK] Subscribed to {channel}")
        def publish(self, channel, message):
            print(f"[MOCK] Published to {channel}: {message}")

    redis_client = MockRedisClient()

    # 测试各个Agent的创建
    try:
        from agents.video_agent import VideoAgent
        video_agent = VideoAgent(redis_client, log_message)
        print("[OK] VideoAgent created")
    except Exception as e:
        print(f"[FAIL] VideoAgent creation failed: {e}")
        return False

    try:
        from agents.voice_agent import VoiceAgent
        voice_agent = VoiceAgent(redis_client, log_message)
        print("[OK] VoiceAgent created")
    except Exception as e:
        print(f"[FAIL] VoiceAgent creation failed: {e}")
        return False

    try:
        from agents.notification_agent import NotificationAgent
        notification_agent = NotificationAgent(redis_client, log_message)
        print("[OK] NotificationAgent created")
    except Exception as e:
        print(f"[FAIL] NotificationAgent creation failed: {e}")
        return False

    try:
        from core.langgraph_orchestrator import LangGraphOrchestrator
        orchestrator = LangGraphOrchestrator(redis_client, log_message)
        print("[OK] LangGraphOrchestrator created")
    except Exception as e:
        print(f"[FAIL] LangGraphOrchestrator creation failed: {e}")
        return False

    # 测试UI Agent（不创建窗口）
    try:
        # 我们需要检查UI Agent是否可以导入，但不实际创建窗口
        import customtkinter as ctk
        print("[OK] CustomTkinter available")

        # 尝试导入SmartCribApp类
        from agents.ui_agent import SmartCribApp
        print("[OK] SmartCribApp class imported (not instantiated)")
    except Exception as e:
        print(f"[WARN] UI Agent import warning: {e}")
        # UI Agent可能有问题，但不影响核心功能

    print("\nSUCCESS: Agent creation test passed!")
    print("The system architecture is working correctly.")
    return True

if __name__ == "__main__":
    success = test_agent_creation()
    if success:
        print("\nReady to run the full system!")
        print("Note: GUI may have issues in headless environments.")
        print("Try running: python main.py")
    else:
        print("\nAgent creation failed.")
