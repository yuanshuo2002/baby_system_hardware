# Baby Agent System - Agent Development Guide

## Project Overview

智能婴儿看护助手系统 - 多Agent协作架构，通过 Redis Pub/Sub 和 LangGraph 进行消息传递和任务编排。

### Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                      SmartCribApp (UI)                           │
│              负责界面显示、用户交互、事件触发                       │
└───────────────────────────┬─────────────────────────────────────┘
                            │ publish
                            ▼
┌─────────────────────────────────────────────────────────────────┐
│                         Redis Pub/Sub                            │
│  Channels:                                                         │
│  - VIDEO_ANOMALY_CHANNEL (video → orchestrator)                   │
│  - LANGGRAPH_INPUT_CHANNEL (orchestrator → agents)                │
│  - SOOTHING_COMMANDS_CHANNEL (orchestrator → voice_agent)         │
│  - NOTIFICATION_COMMANDS_CHANNEL (orchestrator → notification)    │
└───────────────────────────┬─────────────────────────────────────┘
                            │
        ┌───────────────────┼───────────────────┐
        ▼                   ▼                   ▼
┌───────────────┐  ┌───────────────────┐  ┌───────────────────┐
│  VideoAgent   │  │ VoiceAgent        │  │ NotificationAgent │
│  视频检测      │  │ 语音对话/安抚     │  │ 推送通知          │
│  - 婴儿状态    │  │ - 智能对话        │  │ - 公众号推送      │
│  - 异常检测    │  │ - 安抚措施        │  │ - 电话通知        │
│  - 人脸识别    │  │ - 播放音乐        │  │                  │
└───────┬───────┘  └─────────┬─────────┘  └───────────────────┘
        │                    │
        │ publish            │ subscribe
        ▼                    ▼
┌─────────────────────────────────────────────────────────────────┐
│                  LangGraphOrchestrator                           │
│            决策引擎：根据婴儿状态生成安抚策略                       │
└─────────────────────────────────────────────────────────────────┘
```

### Agent Responsibilities

- **VideoAgent**: 检测婴儿状态（熟睡/哭闹/危险），发布异常事件
- **VoiceAgent**: 接收安抚指令，执行 TTS 播放、播放音乐、播放父母录音
- **NotificationAgent**: 推送异常通知（公众号/电话）
- **LangGraphOrchestrator**: 决策中心，根据异常类型选择安抚策略

## Build & Test Commands

```bash
# 进入项目目录
cd baby_agent_system

# 语法检查（所有模块）
python -m py_compile agents/ui_agent.py agents/voice_agent.py agents/video_agent.py
python -m py_compile main.py core/*.py config/*.py

# 运行导入测试
python tests/smoke/import_smoke.py

# 运行系统测试（需要 Redis）
python tests/integration/system_redis_integration.py

# 运行 GUI 测试
python tests/hardware/gui_smoke.py

# 运行模拟测试
python tests/simulation/run_simulation.py

# 运行单个测试函数
python -c "from tests.smoke.import_smoke import test_imports; test_imports()"

# 运行特定测试文件
python -m pytest tests/unit tests/integration/test_remote_video_upload_client.py -v
python tests/simulation/run_simulation.py
```

## Code Style Guidelines

### Imports

```python
# 标准库
import os
import sys
import json
import time
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, List, Any

# 第三方库
import customtkinter as ctk
import cv2
import numpy as np
import redis
import requests
import aiohttp

# 本地模块（相对导入优先）
from .config.settings import REDIS_HOST
from .core.redis_client import RedisClient
from .agents.base_agent import BaseAgent
```

### Naming Conventions

| Type | Convention | Examples |
|------|------------|----------|
| Classes | PascalCase | `SmartCribApp`, `VideoAgent`, `RedisClient` |
| Functions/variables | snake_case | `handle_anomaly_event`, `voice_assistant` |
| Constants | UPPER_SNAKE_CASE | `REDIS_HOST`, `VIDEO_ANOMALY_CHANNEL` |
| Private methods | `_private_method` | `_silero_vad_process` |
| Threading attributes | `_thread`, `_running` | `_monitor_thread`, `_running_flag` |

### Error Handling

```python
# 使用 try/except 清理资源
def safe_operation(self):
    try:
        result = self._perform_action()
        return result
    except requests.exceptions.ConnectionError as e:
        self.log(f"连接失败: {e}")
        return None
    except Exception as e:
        self.log(f"未知错误: {e}")
        raise  # 重新抛出未知异常
    finally:
        self._cleanup()

# 异步操作的错误处理
async def safe_async_call(self):
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url) as resp:
                return await resp.json()
    except asyncio.TimeoutError:
        self.log("请求超时")
    except aiohttp.ClientError as e:
        self.log(f"客户端错误: {e}")
```

### Threading & Async

```python
# 使用 daemon=True 确保主程序退出时线程终止
threading.Thread(target=self._worker, daemon=True, name="WorkerThread").start()

# 异步循环的正确模式
def _entry_point(self):
    self.loop = asyncio.new_event_loop()
    asyncio.set_event_loop(self.loop)
    try:
        self.loop.run_until_complete(self._main_loop())
    except Exception:
        pass

# 使用 ThreadPoolExecutor 进行阻塞IO操作
self.io_executor = ThreadPoolExecutor(max_workers=4)
result = await self.loop.run_in_executor(self.io_executor, blocking_function)
```

### Logging

```python
def log(self, message):
    if self.log_callback:
        self.log_callback(f"[{self.__class__.__name__}] {message}")
    else:
        print(f"[{self.__class__.__name__}] {message}")

# 在关键操作处添加日志
def handle_event(self, event_data):
    self.log(f"收到事件: {event_data}")
    try:
        result = self._process(event_data)
        self.log(f"处理成功: {result}")
    except Exception as e:
        self.log(f"处理失败: {e}")
```

### File Paths

```python
# 使用绝对路径避免相对路径问题
prototxt_path = r"d:\dev\baby_agent_system\deploy.prototxt"
model_path = r"d:\dev\baby_agent_system\res10_300x300_ssd_iter_140000.caffemodel"

# 或使用 Pathlib
from pathlib import Path
PROJECT_ROOT = Path(__file__).parent.parent
config_path = PROJECT_ROOT / "config.json"
```

### Configuration

```python
# 从 config.json 加载配置，带默认值
def _load_config(self, config_path):
    default_config = {
        "voice": {"wake_word": "小度小度", "sample_rate": 16000},
        "asr": {"api_url": "http://localhost:30021/speech-to-text"},
        "llm": {"model": "qwen2.5-instruct", "temperature": 0.3},
    }
    if os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            user_config = json.load(f)
            for k, v in user_config.items():
                if k in default_config and isinstance(v, dict):
                    default_config[k].update(v)
    return default_config
```

## Key File Locations

```
baby_agent_system/
├── agents/
│   ├── ui_agent.py          # GUI界面
│   ├── voice_agent.py       # 语音处理（含 IntegratedVoiceAssistant）
│   ├── video_agent.py       # 视频/人脸处理
│   └── notification_agent.py # 通知推送
├── core/
│   ├── redis_client.py      # Redis 客户端
│   └── langgraph_orchestrator.py # 决策引擎
├── config/
│   ├── settings.py          # 配置常量
│   └── settings.py
├── main.py                  # 系统入口
├── config.json              # 配置文件
└── tests/
    ├── unit/                # 无外部依赖的单元测试
    ├── integration/         # 网络、Redis 和外部服务联调
    ├── hardware/            # GUI 和实体硬件测试
    ├── smoke/               # 导入与对象创建冒烟测试
    ├── performance/         # 性能与稳定性测试
    ├── simulation/          # 事件模拟
    └── manual/              # 人工验收说明
```
