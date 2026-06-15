# Baby Agent System 项目框架图与解耦说明

本文基于当前项目的目录树、入口文件和主要模块依赖关系整理，用于后续整体解耦、模块边界重划和测试补齐。

## 1. 当前项目目录框架

```text
baby_agent_system唤醒对接视觉2.0/
├─ main.py                         # 当前系统总装配入口，负责创建 UI、Agent、Redis、外部 API、语音助手和音乐控制
├─ config.json                     # 项目级运行配置，集中保存脚本路径、设备 ID、音乐清单路径等
├─ .env                            # 环境变量与敏感配置，例如讯飞 APP_ID/API_KEY/API_SECRET
├─ requirements.txt                # Python 依赖
├─ README.md                       # 项目说明
├─ music_manifest.json             # 本地音乐资源索引
├─ agents/                         # 面向运行时功能的 Agent 层
│  ├─ ui_agent.py                  # 桌面 GUI、按钮操作、运行状态展示、运行日志入口
│  ├─ video_agent.py               # 摄像头采集、人脸/动作识别、视觉事件发布
│  ├─ voice_agent.py               # 语音助手、ASR、LLM、TTS、哭声监听、安抚音频播放
│  └─ notification_agent.py         # 通知命令处理和外部通知发送
├─ core/                           # 核心基础设施、流程编排和外部服务封装
│  ├─ langgraph_orchestrator.py    # 被动事件决策流，生成安抚和通知命令
│  ├─ external_api_services.py     # 视觉 API、雷达 API、TTS/LLM 健康检查统一封装
│  ├─ redis_client.py              # Redis Pub/Sub 封装
│  ├─ vision_api_client.py         # 视觉接口轮询、状态解析和回调
│  ├─ radar_data_client.py         # 雷达接口轮询和状态回调
│  ├─ iflytek_ws_asr.py            # 讯飞 WebSocket ASR 客户端
│  ├─ iflytek_ws_auth.py           # 讯飞 WebSocket 鉴权签名
│  ├─ local_tts.py                 # 本地或外部 TTS 调用
│  ├─ music_thread_llm_chat.py     # 音乐/故事线程中的 LLM 对话能力
│  ├─ cry_sound_detector.py        # 哭声检测
│  ├─ vision_state_classifier.py   # 视觉状态分类辅助
│  ├─ state_detector.py            # 状态检测辅助逻辑
│  ├─ env_loader.py                # .env 加载
│  └─ script_runtime_config.py     # scripts 目录运行时配置读取
├─ config/                         # 静态配置和业务配置
│  ├─ settings.py                  # Redis、频道名、资源目录等基础常量
│  ├─ baby_state_config.py         # 婴儿状态和业务策略配置
│  ├─ scene_environment.py         # 场景音频和环境配置
│  ├─ dialogue_loader.py           # 对话配置加载
│  ├─ wake_words.json              # 唤醒词配置
│  └─ dialogues_*.json             # 多场景话术资源
├─ scripts/                        # 独立运行的工具脚本和诊断脚本
│  ├─ human_voice_command.py       # 音乐语音控制、讯飞 ASR、音乐播放/故事生成
│  ├─ music_manager_ui.py          # 音乐资源管理 UI
│  ├─ cry_monitor_mic_check.py     # 麦克风和哭声检测调试
│  ├─ iflytek_auth_check.py        # 讯飞鉴权检查
│  └─ diagnose_iflytek_env.py      # 讯飞环境变量诊断
├─ tests/                          # 单元、集成、硬件、冒烟、性能和模拟测试
│  ├─ unit/                        # 无外部依赖的逻辑测试
│  ├─ integration/                 # Redis、API 和讯飞联调
│  ├─ hardware/                    # GUI 与实体硬件测试
│  ├─ smoke/                       # 导入和对象创建检查
│  ├─ performance/                 # 压力与稳定性测试
│  ├─ simulation/                  # 事件流模拟
│  └─ manual/                      # 人工验收说明
├─ docs/                           # 项目文档和变更记录
├─ cache/                          # 运行期缓存，例如音频缓存
├─ logs/                           # UI 和运行日志
├─ music/                          # 本地音乐目录
├─ soothing_audio/                 # 安抚音频资源
└─ keywords/                       # 历史唤醒相关目录，目前已不承载 Picovoice 功能
```

## 2. 当前总体架构图

```mermaid
flowchart TB
    User["用户 / 家长"] --> UI["agents.ui_agent.SmartCribApp<br/>桌面 GUI 与人工控制入口"]
    UI --> App["main.BabyAgentSystem<br/>系统总装配与生命周期管理"]

    App --> Redis["core.redis_client.RedisClient<br/>Redis Pub/Sub 事件总线"]
    App --> APIs["core.external_api_services.ExternalApiServices<br/>外部视觉/雷达/API 健康检查"]
    App --> Video["agents.video_agent.VideoAgent<br/>摄像头、本地视觉、视觉事件"]
    App --> Voice["agents.voice_agent.VoiceAgent / IntegratedVoiceAssistant<br/>ASR、LLM、TTS、哭声监听、播放"]
    App --> Notify["agents.notification_agent.NotificationAgent<br/>通知发送"]
    App --> Music["scripts.human_voice_command<br/>音乐语音控制与播放器"]
    App --> Orchestrator["core.langgraph_orchestrator.LangGraphOrchestrator<br/>被动事件决策编排"]

    Camera["摄像头设备<br/>device_id: 0/1 等"] --> Video
    Mic["麦克风设备"] --> Voice
    VisionAPI["视觉列表 API"] --> APIs
    RadarAPI["雷达 API"] --> APIs
    MusicFiles["music/ + music_manifest.json"] --> Music
    Env[".env"] --> App
    ConfigJson["config.json"] --> App
    ConfigPy["config/*.py + config/*.json"] --> App

    APIs -->|"视觉状态 / 雷达状态回调"| App
    Video -->|"本地视觉事件"| Redis
    Voice -->|"哭声 / 主动语音事件"| Redis
    UI -->|"模拟事件 / 控制命令"| Redis

    Redis -->|"langgraph_input_events"| Orchestrator
    Orchestrator -->|"soothing_commands"| Redis
    Orchestrator -->|"notification_commands"| Redis
    Redis -->|"安抚命令"| Voice
    Redis -->|"通知命令"| Notify
    Voice --> Speaker["扬声器 / TTS / 安抚音频"]
    Notify --> Parent["家长通知渠道"]
```

### 架构特点

当前项目是“桌面 GUI + 多 Agent + Redis Pub/Sub + 外部感知 API + 语音音乐子系统”的集成式应用。`main.py` 是最核心的装配层，它把 UI、视频、语音、通知、LangGraph 决策、视觉 API、雷达 API 和音乐控制全部拉到同一个运行时里。

Redis 目前承担内部事件总线职责。感知模块把事件发布到 `langgraph_input_events`，`LangGraphOrchestrator` 根据婴儿状态配置、去抖和状态迁移规则生成命令，再通过 `soothing_commands` 和 `notification_commands` 发给语音安抚模块和通知模块。

## 3. 被动监测与安抚流程

```mermaid
sequenceDiagram
    participant Camera as 摄像头/视觉 API
    participant Video as VideoAgent / VisionAPIClient
    participant Bus as Redis Pub/Sub
    participant Graph as LangGraphOrchestrator
    participant Voice as VoiceAgent
    participant Notify as NotificationAgent
    participant UI as SmartCribApp

    Camera->>Video: 采集画面、识别动作/状态/陌生人
    Video->>Bus: 发布 langgraph_input_events
    Bus->>Graph: 订阅并处理输入事件
    Graph->>Graph: 归一化事件、状态配置、去抖、迁移门控
    Graph->>Bus: 发布 soothing_commands
    Graph->>Bus: 发布 notification_commands
    Bus->>Voice: 播放安抚音频、TTS 或音乐
    Bus->>Notify: 发送家长通知
    Video->>UI: 更新画面、状态和运行日志
    Voice->>UI: 更新音频/语音状态
```

### 关键点

- 输入来源包括本地摄像头识别、外部视觉 API、雷达 API、哭声监听和 UI 模拟事件。
- `LangGraphOrchestrator` 是被动式智能决策的中心，当前主要负责事件归一、去抖、状态迁移确认、音频策略选择和通知策略选择。
- 输出动作分为两类：一类是安抚动作，例如播放音频、TTS、音乐；另一类是通知动作，例如危险动作、陌生人、哭闹等场景下的提醒。

## 4. 主动语音与音乐控制流程

```mermaid
flowchart LR
    UserVoice["用户语音"] --> Mic["麦克风采集"]
    Mic --> ASR["讯飞 ASR<br/>core.iflytek_ws_asr / HTTP ASR"]
    ASR --> Intent["语音意图判断<br/>命令 / 问答 / 音乐"]
    Intent -->|"音乐命令"| MusicSystem["scripts.human_voice_command.SmartMusicSystem"]
    Intent -->|"问答/陪伴"| LLM["LLM 对话<br/>music_thread_llm_chat 等"]
    Intent -->|"婴儿哭声事件"| Bus["Redis langgraph_input_events"]
    MusicSystem --> Player["VLCMusicPlayer / 本地音乐"]
    LLM --> TTS["local_tts / TTS API"]
    TTS --> Speaker["扬声器"]
    Player --> Speaker
```

### 关键点

- 主动语音能力主要集中在 `agents/voice_agent.py` 和 `scripts/human_voice_command.py`。
- `IntegratedVoiceAssistant` 同时承担麦克风采集、ASR、LLM、TTS、打断检测、哭声监听和部分回调分发，功能密度较高，是后续解耦的重点。
- 音乐控制复用了 `scripts/human_voice_command.py` 中的音乐播放器、清单、云音乐和语音指令逻辑，当前既是工具脚本，又被主程序作为运行时模块调用。

## 5. 模块职责细分

### 5.1 根目录

| 文件 | 当前职责 | 解耦关注点 |
| --- | --- | --- |
| `main.py` | 系统总装配、线程启动、Redis 订阅、外部 API 回调、语音助手回调、音乐控制接入 | 职责过重，应拆成应用容器、生命周期管理、事件绑定和运行入口 |
| `config.json` | 集中保存可变运行配置，例如设备 ID、脚本默认路径、音乐清单路径 | 后续可升级为强类型 `AppConfig` |
| `.env` | 保存环境变量和敏感配置，例如讯飞密钥 | 应只承载密钥/环境差异，不承载复杂业务结构 |
| `music_manifest.json` | 本地音乐清单 | 应归入音乐服务的数据层，由音乐服务独立管理 |
| `requirements.txt` | Python 依赖 | 后续可按核心、GUI、音频、测试分组管理 |

### 5.2 agents 层

| 模块 | 当前职责 | 解耦关注点 |
| --- | --- | --- |
| `agents/ui_agent.py` | Tkinter GUI、系统启动/停止、状态表格、摄像头预览、音乐控制面板、日志展示 | UI 不应直接知道大量业务细节，建议只依赖应用服务接口和 UI ViewModel |
| `agents/video_agent.py` | 摄像头采集、录像、人脸检测、陌生人检测、动作 API、视觉状态解析、事件发布 | 可拆为 camera、face_detection、vision_uploader、state_event_adapter |
| `agents/voice_agent.py` | 麦克风、VAD、ASR、LLM、TTS、哭声检测、音频播放、安抚命令处理 | 需要拆为 audio_input、asr_service、dialogue_service、tts_service、playback_service、cry_monitor |
| `agents/notification_agent.py` | 接收通知命令并发送外部通知 | 应抽象通知通道接口，便于替换企业微信、短信、App Push 等 |

### 5.3 core 层

| 模块 | 当前职责 | 解耦关注点 |
| --- | --- | --- |
| `core/langgraph_orchestrator.py` | 被动事件决策编排，处理婴儿状态、去抖、迁移确认、命令生成 | 应把输入/输出事件结构显式化，避免 dict 负载散落 |
| `core/external_api_services.py` | 外部视觉/雷达服务生命周期和健康检查 | 适合作为外部服务聚合器，但 API 适配和业务事件转换可继续拆开 |
| `core/redis_client.py` | Redis 发布订阅封装 | 应形成事件总线接口，方便测试时替换为内存总线 |
| `core/vision_api_client.py` | 轮询视觉 API 并解析状态 | 建议保留为外部适配器，不直接混入业务策略 |
| `core/radar_data_client.py` | 轮询雷达 API | 建议统一成 sensor adapter 风格 |
| `core/iflytek_ws_asr.py` / `core/iflytek_ws_auth.py` | 讯飞 WebSocket ASR 和鉴权 | 应归入 speech provider 适配层 |
| `core/local_tts.py` | TTS 调用 | 应通过 TTS 接口被 voice service 使用 |
| `core/cry_sound_detector.py` | 哭声检测算法 | 适合作为纯算法模块，尽量不感知 UI 和 Redis |
| `core/script_runtime_config.py` | scripts 目录共享配置读取 | 后续可并入统一配置层 |

### 5.4 config 层

| 模块 | 当前职责 | 解耦关注点 |
| --- | --- | --- |
| `config/settings.py` | Redis 地址、频道名、资源目录等全局常量 | 应由配置对象统一注入，减少硬编码 import |
| `config/baby_state_config.py` | 婴儿状态和安抚策略配置 | 可改为数据驱动配置，决策层只读策略模型 |
| `config/scene_environment.py` | 场景环境和音频资源 | 应归入音频/场景服务配置 |
| `config/dialogue_loader.py` | 多场景话术加载 | 应归入 dialogue service |
| `config/wake_words.json` | 唤醒词配置 | 保持纯数据配置即可 |
| `config/dialogues_*.json` | 场景话术 | 可由 dialogue service 统一加载、校验和缓存 |

### 5.5 scripts 层

| 脚本 | 当前职责 | 解耦关注点 |
| --- | --- | --- |
| `scripts/human_voice_command.py` | 可独立运行的音乐语音控制，也被 `main.py` 导入复用 | 建议拆出 `services/music/`，脚本只保留 CLI 包装 |
| `scripts/music_manager_ui.py` | 音乐清单和本地文件管理 UI | 建议依赖音乐库服务，不直接操作清单细节 |
| `scripts/cry_monitor_mic_check.py` | 麦克风与哭声检测诊断 | 保留为诊断入口，复用核心 cry/audio 模块 |
| `scripts/iflytek_*.py` | 讯飞鉴权、握手、方言识别测试 | 保留为诊断入口，复用 speech provider 配置 |
| `scripts/diagnose_iflytek_env.py` | 讯飞环境变量检查 | 保留为环境诊断工具 |

## 6. 当前主要耦合点

1. `main.py` 承担过多职责  
   它既负责对象创建，又负责线程生命周期、Redis 订阅、外部 API 回调、UI 回调、语音助手回调和音乐控制接入。后续改动任何子系统都容易触碰 `main.py`。

2. 事件负载是隐式 dict  
   Redis 频道名在 `config/settings.py` 中集中，但每个频道传输的数据结构没有统一声明。调用方和接收方靠约定字段协作，后续模块拆分和测试都容易出现字段不一致。

3. `VoiceAgent` / `IntegratedVoiceAssistant` 功能密度过高  
   麦克风、ASR、VAD、哭声检测、LLM、TTS、播放器、打断检测和 UI 回调都在同一大模块里，最适合优先拆分。

4. `VideoAgent` 同时处理硬件、算法、API 和事件  
   摄像头读取、视频录制、人脸识别、陌生人判断、视觉 API、状态分类和 Redis 发布混在一起。后续可按“采集、识别、外部接口、事件转换”分层。

5. scripts 既是脚本又是业务模块  
   `human_voice_command.py` 被主程序直接导入复用，说明其中有业务服务能力。更清晰的做法是把可复用能力放到 `services/music/`，脚本只负责命令行启动。

6. 配置来源仍然分散  
   当前已经把 `.env` 和 `config.json` 引入统一方向，但仍有 `config/settings.py`、多个 JSON、脚本默认值和运行参数共同存在。下一步需要一个强类型配置对象统一装配。

7. 外部供应商能力缺少接口边界  
   讯飞 ASR、TTS、视觉 API、雷达 API、通知 API 都是供应商或外部接口。建议全部收敛成 adapter/provider，业务层只依赖接口。

## 7. 建议目标架构

```mermaid
flowchart TB
    Entry["app/main.py<br/>薄入口"] --> Container["app/container.py<br/>依赖装配"]
    Container --> Lifecycle["app/lifecycle.py<br/>启动、停止、线程管理"]
    Container --> UI["ui/desktop_app.py<br/>只负责展示和用户操作"]

    Container --> BusIF["ports.event_bus.EventBus<br/>事件总线接口"]
    Container --> Config["config_loader.AppConfig<br/>强类型配置"]

    BusIF --> Decision["services/decision<br/>状态决策和策略执行"]
    BusIF --> Audio["services/audio<br/>麦克风、ASR、TTS、播放、哭声"]
    BusIF --> Vision["services/vision<br/>摄像头、视觉 API、状态事件"]
    BusIF --> Notify["services/notification<br/>通知通道"]
    BusIF --> MusicSvc["services/music<br/>音乐库、播放器、语音音乐指令"]

    Vision --> VisionAdapters["adapters/vision_api<br/>外部视觉供应商"]
    Audio --> SpeechAdapters["adapters/speech<br/>讯飞/其他 ASR TTS"]
    Notify --> NotifyAdapters["adapters/notification<br/>微信/短信/Push"]
    BusIF --> RedisAdapter["adapters/redis_bus<br/>Redis 实现"]
    BusIF --> MemoryAdapter["tests/fakes/memory_bus<br/>测试实现"]
```

目标是让入口变薄、服务有边界、外部依赖通过 adapter 注入、事件结构显式可测。这样后续替换视觉 API、替换 ASR/TTS、替换 Redis、拆 GUI 或接 Web UI 时，不需要重写业务核心。

## 8. 推荐解耦路线

### 第 1 阶段：先定义边界，不大改行为

- 新建 `core/contracts/` 或 `contracts/`，定义事件和命令模型：
  - `BabyStateEvent`
  - `AudioCryEvent`
  - `SoothingCommand`
  - `NotificationCommand`
  - `VisionDetectionEvent`
- 新建统一配置模型，例如 `core/app_config.py`：
  - 加载 `.env`
  - 加载 `config.json`
  - 暴露 `RedisConfig`、`AudioConfig`、`VisionConfig`、`MusicConfig`、`ApiKeysConfig`
- 给 Redis 加接口层：
  - `EventBus.publish(channel, event)`
  - `EventBus.subscribe(channel, handler)`
  - 测试时用 `InMemoryEventBus`

### 第 2 阶段：拆高密度模块

- 拆 `agents/voice_agent.py`：
  - `audio_input.py`：麦克风采集
  - `asr_service.py`：ASR 识别
  - `dialogue_service.py`：LLM 对话
  - `tts_service.py`：TTS
  - `playback_service.py`：音频播放和打断
  - `cry_monitor.py`：哭声监听
- 拆 `agents/video_agent.py`：
  - `camera_capture.py`
  - `face_recognition.py`
  - `vision_state_adapter.py`
  - `video_event_publisher.py`
- 拆 `scripts/human_voice_command.py`：
  - 可复用业务进入 `services/music/`
  - CLI/脚本入口只解析参数并调用服务

### 第 3 阶段：把 `main.py` 变薄

- 新建 `app/container.py` 负责对象创建和依赖注入。
- 新建 `app/lifecycle.py` 负责 start/stop、线程回收、异常处理。
- `main.py` 只保留：
  - 加载配置
  - 创建容器
  - 启动 UI
  - 退出清理

### 第 4 阶段：补测试和替身实现

- 给 `LangGraphOrchestrator` 补事件输入/输出测试。
- 给 `AppConfig` 补配置加载测试。
- 给 `EventBus` 补内存实现，避免单元测试依赖 Redis。
- 给语音、视觉、通知外部接口补 fake adapter。
- 给关键事件流补集成测试：视觉危险事件 -> 决策 -> 安抚命令 -> 通知命令。

## 9. 推荐目标目录草案

```text
app/
├─ main.py
├─ container.py
└─ lifecycle.py

contracts/
├─ events.py
├─ commands.py
└─ payloads.py

services/
├─ decision/
├─ vision/
├─ audio/
├─ music/
└─ notification/

adapters/
├─ redis_bus/
├─ vision_api/
├─ radar_api/
├─ speech_iflytek/
├─ tts/
└─ notification_channels/

ui/
└─ desktop_app.py

config/
├─ app_config.py
├─ baby_state_config.py
├─ scene_environment.py
└─ dialogues/

scripts/
├─ run_music_voice_control.py
├─ diagnose_iflytek_env.py
└─ diagnostics/

tests/
├─ unit/
├─ integration/
└─ fakes/
```

这个目标结构不是要求一次性迁移，而是为后续每次改动提供方向：优先把“可复用业务能力”从脚本和 Agent 大文件里抽出来，把“外部供应商和硬件依赖”放进 adapters，把“运行装配和生命周期”从业务模块里移出去。
