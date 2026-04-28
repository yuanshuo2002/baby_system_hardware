# 智能婴儿监护系统 (Baby Agent System)

一个基于 LangGraph 和 Redis 的多 Agent 智能婴儿监护系统，能够检测婴儿异常并自动触发安抚和通知。

## 架构概述

系统采用多 Agent 架构，通过 LangGraph 进行编排，Redis Pub/Sub 实现消息传递：

- **UI Agent**: 负责用户界面、视频显示和模拟事件触发
- **Video Agent**: 处理视频异常检测（当前为模拟模式）
- **Voice Agent**: 负责语音播放和安抚功能
- **Notification Agent**: 处理多渠道通知（微信、短信、App）
- **LangGraph Orchestrator**: 系统大脑，编排 Agent 行为

## 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

### 2. 启动 Redis 服务

在 Surface Pro 9 上安装并启动 Redis 服务。

### 3. 运行系统

```bash
python main.py
```

### 4. 测试功能

1. 点击"开始监控"
2. 点击"模拟婴儿哭泣"按钮
3. 观察系统日志，查看 Agent 之间的消息传递

## 项目结构

```
baby_agent_system/
├── agents/
│   ├── ui_agent.py          # UI Agent
│   ├── video_agent.py       # Video Agent
│   ├── voice_agent.py       # Voice Agent
│   └── notification_agent.py # Notification Agent
├── core/
│   ├── langgraph_orchestrator.py # LangGraph 编排器
│   └── redis_client.py       # Redis 客户端封装
├── config/
│   └── settings.py          # 配置参数
├── tests/
│   └── simulation_tests.py  # 模拟测试
├── main.py                  # 系统入口
└── README.md               # 项目文档
```

## 主要特性

- ✅ 多 Agent 架构设计
- ✅ LangGraph 状态机编排
- ✅ Redis Pub/Sub 消息传递
- ✅ 模拟视频异常检测
- ✅ 语音安抚功能
- 🔄 通知功能（占位符实现）

## 开发状态

- [x] 基础架构搭建
- [x] Agent 间通信
- [x] 模拟测试功能
- [ ] 真实视频检测集成
- [ ] 微信/短信/App 通知实现
- [ ] 性能优化和实时性改进