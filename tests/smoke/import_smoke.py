#!/usr/bin/env python3
"""
测试所有模块导入是否正常
"""

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def test_imports():
    print("Testing imports...")

    try:
        import customtkinter as ctk
        print("[OK] customtkinter imported")
    except ImportError as e:
        print(f"[FAIL] customtkinter import failed: {e}")
        return False

    try:
        import redis
        print("[OK] redis imported")
    except ImportError as e:
        print(f"[FAIL] redis import failed: {e}")
        return False

    try:
        import cv2
        print("[OK] cv2 imported")
    except ImportError as e:
        print(f"[FAIL] cv2 import failed: {e}")
        return False

    try:
        from PIL import Image
        print("[OK] PIL imported")
    except ImportError as e:
        print(f"[FAIL] PIL import failed: {e}")
        return False

    try:
        from pvrecorder import PvRecorder
        print("[OK] pvrecorder imported")
    except ImportError as e:
        print(f"[FAIL] pvrecorder import failed: {e}")
        return False

    try:
        import sounddevice as sd
        print("[OK] sounddevice imported")
    except ImportError as e:
        print(f"[FAIL] sounddevice import failed: {e}")
        return False

    try:
        import soundfile as sf
        print("[OK] soundfile imported")
    except ImportError as e:
        print(f"[FAIL] soundfile import failed: {e}")
        return False

    try:
        import torch
        print("[OK] torch imported")
    except ImportError as e:
        print(f"[FAIL] torch import failed: {e}")
        return False

    try:
        from silero_vad import load_silero_vad
        print("[OK] silero_vad imported")
    except ImportError as e:
        print(f"[FAIL] silero_vad import failed: {e}")
        return False

    try:
        import langchain
        print("[OK] langchain imported")
    except ImportError as e:
        print(f"[FAIL] langchain import failed: {e}")
        return False

    try:
        import langgraph
        print("[OK] langgraph imported")
    except ImportError as e:
        print(f"[FAIL] langgraph import failed: {e}")
        return False

    # 测试我们的自定义模块
    try:
        from core.redis_client import RedisClient
        print("[OK] RedisClient imported")
    except ImportError as e:
        print(f"[FAIL] RedisClient import failed: {e}")
        return False

    try:
        from config.settings import REDIS_HOST
        print("[OK] settings imported")
    except ImportError as e:
        print(f"[FAIL] settings import failed: {e}")
        return False

    try:
        from agents.video_agent import VideoAgent
        print("[OK] VideoAgent imported")
    except ImportError as e:
        print(f"[FAIL] VideoAgent import failed: {e}")
        return False

    try:
        from agents.voice_agent import VoiceAgent
        print("[OK] VoiceAgent imported")
    except ImportError as e:
        print(f"[FAIL] VoiceAgent import failed: {e}")
        return False

    try:
        from agents.notification_agent import NotificationAgent
        print("[OK] NotificationAgent imported")
    except ImportError as e:
        print(f"[FAIL] NotificationAgent import failed: {e}")
        return False

    try:
        from core.langgraph_orchestrator import LangGraphOrchestrator
        print("[OK] LangGraphOrchestrator imported")
    except ImportError as e:
        print(f"[FAIL] LangGraphOrchestrator import failed: {e}")
        return False

    try:
        from agents.ui_agent import SmartCribApp
        print("[OK] SmartCribApp imported")
    except ImportError as e:
        print(f"[FAIL] SmartCribApp import failed: {e}")
        return False

    print("\nSUCCESS: All imports successful!")
    return True

if __name__ == "__main__":
    success = test_imports()
    if success:
        print("\nSUCCESS: All modules imported successfully! Ready to run the system.")
        print("Run: python main.py")
    else:
        print("\nFAIL: Some imports failed. Please check the error messages above.")
