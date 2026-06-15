# 2026-05-13 解耦基础层变更记录

## 2026-05-21 视频文件 video/upload 接入

- 2026-05-21 补充：按 APIfox 最新地址把 video/upload 端口从 8000 调整为 8123，代码默认值、运行配置和文档示例保持一致。
- 2026-05-21 补充：新增 `services/vision/periodic_video_uploader.py`，摄像头预览帧流每 4 秒独立切片上传一次视频；不依赖动作识别结果，也不进入 LangGraph。
- 新增 `adapters/video_api/remote_video_client.py`，把 `/api/v1/video/upload` 的 `device_id` query、multipart `file` 字段、异步 HTTP、超时和错误处理封在独立适配器里。
- `RemoteVideoUploadRequest` 使用 Pydantic 校验 `device_id` 和本地视频文件路径，发送前确保不会缺少 body.file。
- `FaceRecognitionSystem` 只把 `VideoRecorder.save_video()` 生成的本地文件路径交给封装 client，不直接关心 multipart 细节。
- `config.json` 增加 `vision_api.video_upload_*` 配置，旧 `upload_url` 仅作为新接口关闭时的后备。
- 新增 `tests/test_remote_video_upload_client.py`，覆盖 query 参数、文件字段和返回 URL 提取。

## 2026-05-19 初步性能瘦身

本次按 `RULES.md` 的边界做减法：不改 LangGraph 状态机，不动 Redis 事件总线，只把当前不用、还会占麦克风和 CPU 的旧运行项下线。

- 删除音频哭声检测运行链路：`IntegratedVoiceAssistant` 不再创建哭声监听后台任务，`app/lifecycle.py` 不再注入哭声回调，UI 也不再在“开始监控”时补启动哭声监听。
- 删除旧哭声检测配置入口：`config.json` 移除 `audio_cry_detection` 和 `script_defaults.cry_monitor_mic_check`，`AudioConfig` 不再读取这块配置。
- 删除旧哭声检测服务导出：`services/audio/__init__.py` 不再导出 `build_audio_cry_event`，远端同步时会移除 `services/audio/cry_monitor.py`、`core/cry_sound_detector.py`、`scripts/cry_monitor_mic_check.py`。
- 保留 `crying` 业务状态和现有 LangGraph/VideoAgent 状态契约，后续轻量哭声模型只需要按标准事件接入，不需要把检测逻辑塞进 Graph。
- 摄像头旧入口也做清理：硬件测试脚本不再默认回退到 `/dev/video0`，压力测试移除 `camera_index` 参数，统一走 `camera_device`、`camera_candidates` 和自动发现服务。
- 摄像头配置改成 `camera_device=auto`，因为 USB 摄像头在测试中发生过断开重枚举，固定 `/dev/video65` 会在节点变成 `/dev/video66` 后拖慢启动。

结果：启动时少一个常驻音频检测循环，麦克风资源只留给语音助手当前链路；摄像头测试也不会再绕回旧的不可用设备。

## 2026-05-19 唤醒麦克风配置修正

现象：GUI 日志显示语音助手已启动，但唤醒“小宝助手”没反应，随后 `MicMonitor` 报 `Failed to read from device`。

排查结果：
- ALSA 能看到 USB Camera 麦克风，`arecord -D plughw:CARD=Camera,DEV=0` 可以录音。
- PvRecorder 的设备序号和 ALSA/sounddevice 不一致，USB Camera 在 PvRecorder 里是 `index=4`。
- 原配置 `voice.pv_device_index=0` 实际指向 `Monitor of Built-in Audio Stereo`，会复现读帧失败。

改动：
- `voice.pv_device_index` 改为 `4`，唤醒词监听走 USB Camera 麦克风。
- `script_defaults.human_voice_command.device_index` 改为 `4`，保持音乐/语音命令脚本与主唤醒链路一致。
- 不改 `audio_input.device_index=0`，它仍保留给 sounddevice/ALSA 语义下的 USB Camera 设备。

边界：只改配置，不改 LangGraph、VoiceAgent、MicMonitor 结构。

## 2026-05-19 重启后 PvRecorder 麦克风自动选择

现象：远端重启后，PvRecorder 设备序号再次变化。之前能用的 `index=4` 变成 Monitor 设备，真实摄像头麦克风 `EMEET SmartCam S600` 变成 `index=0`。

改动：
- 新增 `services/audio/pv_device.py`，只负责按设备名称选择 PvRecorder 输入设备。
- `VoiceAgent` 初始化 `MicMonitor` 前调用 `resolve_pvrecorder_device_index()`，优先匹配 `EMEET / SmartCam / USB Camera / Camera`，避开 `Monitor / Built-in / HDMI`。
- `config.json` 将 `voice.pv_device_index` 改为 `-1`，并新增 `voice.pv_device_keywords`。以后重启导致序号变化时，主语音助手会按名称自动修正。
- 新增 `tests/test_pv_device.py`，覆盖“配置 index 失效但摄像头麦克风换到 index 0”的场景。

边界：设备选择逻辑放在 `services/audio`，`VoiceAgent` 只消费解析后的 index；不改 LangGraph、唤醒词算法、ASR、摄像头或 Redis。

## 2026-05-19 GUI 中文与符号显示修正

现象：远端 Linux 桌面上，视频识别叠加文字和部分 GUI 文案出现中文乱码、方框或符号不兼容。

排查结果：
- 视频识别叠字默认找 `simhei.ttf`，远端没有该字体时会退回 PIL 默认英文字体，中文容易显示成乱码/方框。
- GUI 里大量控件指定 Windows 字体 `Microsoft YaHei`，Linux 端不稳定。
- 部分 emoji 图标在当前桌面字体里支持不好，容易显示成缺字框。

改动：
- 新增 `ui/text_utils.py`，集中定义 Linux 可用中文字体 `WenQuanYi Zen Hei`，并提供 GUI 文本符号清洗。
- `agents/ui_agent.py` 和 `ui/vision_panel.py` 的控件字体改用 `GUI_FONT_FAMILY`，日志框和状态文字会先清洗不兼容符号。
- 视频叠字 `services/vision/text_overlay.py` 改为自动寻找中文字体，优先使用文泉驿、Droid/Noto CJK，避免中文识别说明乱码。
- 旧的 `FaceRecognitionSystem.draw_multiline_text_cv()` 也改用同一套中文字体查找。
- 状态模拟按钮不再使用 emoji，改为“睡/侧/醒/坐/翻/站/玩/哭/险”等稳定中文短标识。

边界：只改显示层和状态按钮图标配置，不改识别 API、摄像头采集、LangGraph 状态机、Redis 事件结构。

本文记录本次为后续项目整体解耦做的基础设施改动，方便后续调查问题、回溯设计意图和继续拆分模块。

## 修改目标

本次修改的目标是先建立“类型边界”和“可替换接口”，尽量不改变现有运行行为。

核心原则：

- 现有 Redis 发布/订阅仍然传普通 `dict`。
- 现有 `main.py`、Agent、LangGraph 的业务流程不整体改写。
- 新增 contract 类型只用于规范 payload 结构，并通过 `.to_dict()` 回到原来的 dict。
- 新增配置模型和事件总线接口，先作为可复用基础层落地，后续再逐步接入主流程。
- 不记录任何明文密钥，只记录环境变量名。

## 新增文件

### `core/contracts/`

新增事件和命令模型，用于把原来散落的隐式 dict payload 显式化。

文件：

- `core/contracts/base.py`
- `core/contracts/events.py`
- `core/contracts/commands.py`
- `core/contracts/__init__.py`

模型：

- `BabyStateEvent`
- `AudioCryEvent`
- `VisionDetectionEvent`
- `SoothingCommand`
- `NotificationCommand`

公共能力：

- `from_mapping(data, **overrides)`：从现有 dict 或 contract 对象构造模型。
- `to_dict(include_none=False)`：转回普通 dict，默认不输出 `None` 字段。
- `extra`：保留未知字段，避免旧 payload 字段被丢弃。

设计意图：

- 先不强行引入 Pydantic 等新依赖。
- 用 dataclass 降低迁移成本。
- 保留旧字段兼容性，避免 Redis 消费端因字段缺失异常。

### `core/app_config.py`

新增统一配置模型。

暴露配置对象：

- `RedisConfig`
- `AudioConfig`
- `VisionConfig`
- `MusicConfig`
- `ApiKeysConfig`
- `AppConfig`

加载逻辑：

- 默认项目根目录为 `core/app_config.py` 的上一级目录。
- 默认读取 `.env`，也支持 `BABY_ENV_PATH` 指定路径。
- 默认读取 `config.json`，也支持 `BABY_CONFIG_PATH` 指定路径。
- `.env` 加载时不覆盖已存在的系统环境变量。

当前映射：

- `RedisConfig`：来自 `config/settings.py` 默认值，若 `config.json` 中有 `redis` 节可覆盖。
- `AudioConfig`：读取 `audio_input`、`audio_output`、`voice`、`asr`、`tts`、`audio_cry_detection`。
- `VisionConfig`：读取 `vision_api`、`radar`。
- `MusicConfig`：读取 `music`、`cloud_music`，并把相对路径解析到项目根目录。
- `ApiKeysConfig`：读取讯飞环境变量名，默认：
  - `IFLYTEK_APP_ID`
  - `IFLYTEK_API_KEY`
  - `IFLYTEK_API_SECRET`

安全说明：

- `ApiKeysConfig.redacted()` 只返回脱敏后的值。
- 本文档不记录 `.env` 中任何明文 key。

### `core/event_bus.py`

新增事件总线接口层。

内容：

- `EventBus`：Protocol 接口，定义 `publish(channel, event)` 和 `subscribe(channel, handler)`。
- `RedisEventBus`：包装现有 `RedisClient`，不改变原 Redis 行为。
- `InMemoryEventBus`：内存事件总线，给单元测试和局部解耦验证使用。
- `event_to_dict()`：支持 contract 对象或普通 mapping 转 dict。

`InMemoryEventBus` 特性：

- 同步分发为默认行为，便于测试断言。
- 可选 `async_dispatch=True` 使用线程异步分发。
- `published(channel=None)` 可查看历史发布事件。
- `clear()` 可清空历史记录。

## 修改文件

### `main.py`

引入：

- `AudioCryEvent`
- `VisionDetectionEvent`

修改点：

- `_on_danger_detected()` 中视觉检测事件改为 `VisionDetectionEvent(...).to_dict()`。
- `_publish_audio_cry_event()` 中哭声事件改为 `AudioCryEvent.from_mapping(...).to_dict()`。

行为影响：

- Redis 发布的仍是 dict。
- 字段含义保持原逻辑。
- 缺失字段仍通过默认值补齐。

### `core/langgraph_orchestrator.py`

引入：

- `BabyStateEvent`
- `SoothingCommand`
- `NotificationCommand`

修改点：

- `handle_input_event()` 先把输入事件规范为 `BabyStateEvent`，再进入 LangGraph。
- `_build_audio_command()` 输出前转为 `SoothingCommand`。
- `_build_notification_command()` 输出前转为 `NotificationCommand`。

行为影响：

- LangGraph 的内部状态结构不变。
- Redis 输出仍是 dict。
- 未知字段会进入 `extra` 后再输出，兼容旧 payload。

### `agents/video_agent.py`

引入：

- `BabyStateEvent`
- `SoothingCommand`
- `VisionDetectionEvent`

修改点：

- 摄像头分析结果事件改为 `VisionDetectionEvent`。
- 发布到 LangGraph 的摄像头动作事件改为 `VisionDetectionEvent`。
- 陌生人语音提醒命令改为 `SoothingCommand`。
- 长时间哭声事件改为 `BabyStateEvent`。

行为影响：

- 原有发布频道不变。
- 原有字段保持。
- `detected_at` 字段已保留在 `VisionDetectionEvent` 中，兼容中间回调。

### `agents/voice_agent.py`

引入：

- `AudioCryEvent`

修改点：

- 麦克风哭声监听触发事件改为 `AudioCryEvent.from_mapping(...).to_dict()`。

行为影响：

- 原有哭声事件字段保持。
- `result.to_event_metadata()` 的扩展字段继续保留。

### `agents/ui_agent.py`

引入：

- `BabyStateEvent`
- `SoothingCommand`

修改点：

- UI 手动播报命令改为 `SoothingCommand`。
- UI 模拟婴儿状态事件改为 `BabyStateEvent`。

行为影响：

- UI 仍向原频道发布 dict。
- 模拟事件仍带 `state_id`、`timestamp`、`source=ui_simulation`。

## 验证记录

已执行 Python 编译检查：

```powershell
.\.venv\Scripts\python.exe -m py_compile main.py agents\ui_agent.py agents\video_agent.py agents\voice_agent.py core\langgraph_orchestrator.py core\contracts\base.py core\contracts\events.py core\contracts\commands.py core\contracts\__init__.py core\app_config.py core\event_bus.py
```

结果：通过。

已执行配置模型最小加载验证：

```powershell
.\.venv\Scripts\python.exe -c "from core.app_config import AppConfig; c=AppConfig.load(); print(c.redis.host, c.redis.port, c.audio.frame_length, c.vision.camera_index, c.music.manifest_path.name, c.api_keys.has_iflytek_credentials())"
```

结果：可读取 Redis、音频、视觉、音乐路径和讯飞密钥存在性。

已执行事件总线最小验证：

```powershell
.\.venv\Scripts\python.exe -c "from core.contracts import BabyStateEvent, SoothingCommand; from core.event_bus import InMemoryEventBus; got=[]; bus=InMemoryEventBus(); bus.subscribe('x', got.append); bus.publish('x', BabyStateEvent(state_id='crying', source='test')); bus.publish('x', SoothingCommand(command='play_text_to_speech', text='hi')); print(got)"
```

结果：contract 对象能自动转为 dict 并被内存总线接收。

已执行原项目导入检查：

```powershell
.\.venv\Scripts\python.exe test_imports.py
```

结果：通过，所有模块导入成功。

## 后续排查建议

如果后续出现事件字段缺失：

- 先看 `core/contracts/events.py` 或 `core/contracts/commands.py` 中对应模型是否声明了该字段。
- 再看未知字段是否被放入 `extra` 并由 `to_dict()` 合并输出。

如果后续出现 Redis 消费端行为异常：

- 确认发布出去的 payload 仍为 dict。
- 检查生成点是否调用了 `.to_dict()`。
- 检查 `None` 字段是否因为 `include_none=False` 被省略。

如果后续要正式替换 Redis：

- 先在局部测试中使用 `InMemoryEventBus`。
- 再用 `RedisEventBus` 包装现有 `RedisClient`。
- 最后把 `BabyAgentSystem`、`LangGraphOrchestrator`、Agent 的构造参数从 `redis_client` 逐步改成 `EventBus`。

如果后续要统一配置：

- 优先让新代码使用 `AppConfig.load()`。
- 暂时不要一次性替换全部 `config.json` 和 `config/settings.py` 读取点。
- 等各服务模块拆出后，再按服务注入 `AudioConfig`、`VisionConfig`、`MusicConfig` 等子配置。

## 当前未做的事

- 未把主流程强制切换到 `EventBus`。
- 未删除现有 `RedisClient`。
- 未重构 `main.py` 的生命周期装配。
- 未拆分 `VoiceAgent`、`VideoAgent` 的大文件职责。
- 未改变外部 API、ASR、TTS、音乐播放、UI 逻辑。

这次改动是“解耦前置层”，不是完整服务化拆分。

## 2026-05-13 第 2 阶段目录贴合与高密度模块拆分

本节记录在前置层之后继续进行的目录结构贴合和模块拆分。

### 目录结构调整

根据目标结构新增了以下顶层目录：

- `app/`
- `contracts/`
- `services/`
- `adapters/`
- `ui/`

同时补齐了这些子目录：

- `services/audio/`
- `services/vision/`
- `services/music/`
- `services/decision/`
- `services/notification/`
- `adapters/redis_bus/`
- `adapters/vision_api/`
- `adapters/radar_api/`
- `adapters/speech_iflytek/`
- `adapters/tts/`
- `adapters/notification_channels/`
- `scripts/diagnostics/`
- `tests/unit/`
- `tests/integration/`
- `tests/fakes/`

### contracts 迁移

将原先新增在 `core/contracts/` 下的模型迁移到顶层 `contracts/`：

- `contracts/payloads.py`
- `contracts/events.py`
- `contracts/commands.py`
- `contracts/__init__.py`

兼容处理：

- `core/contracts/` 仍保留，但现在只作为兼容导入壳。
- 现有业务代码已改为优先从 `contracts` 导入。

### 配置模型迁移

将统一配置模型迁移到：

- `config/app_config.py`

兼容处理：

- `core/app_config.py` 仍保留，但只从 `config.app_config` 重新导出。

### EventBus 迁移

将事件总线接口迁移到：

- `adapters/redis_bus/event_bus.py`

暴露：

- `EventBus`
- `RedisEventBus`
- `InMemoryEventBus`
- `event_to_dict`

兼容处理：

- `core/event_bus.py` 仍保留，但只从 `adapters.redis_bus.event_bus` 重新导出。
- `tests/fakes/__init__.py` 重新导出 `InMemoryEventBus`，方便测试使用。

### app 与 ui 入口

新增：

- `app/main.py`
- `app/container.py`
- `app/lifecycle.py`
- `ui/desktop_app.py`

当前策略：

- 根目录 `main.py` 仍保留为原有运行入口。
- `app/main.py` 是目标结构下的新入口壳。
- `ui/desktop_app.py` 重新导出 `agents.ui_agent.SmartCribApp`。
- `app/container.py` 提供 `build_container()`，但暂未强制替换现有 `main.py` 装配流程。

### voice_agent 拆分

从 `agents/voice_agent.py` 拆出了以下服务模块：

- `services/audio/audio_input.py`
- `services/audio/playback_service.py`
- `services/audio/tts_service.py`
- `services/audio/cry_monitor.py`
- `services/audio/asr_service.py`
- `services/audio/dialogue_service.py`

已迁出的内容：

- `MicMonitor`
- `VadModelAdapter`
- `load_compatible_vad_model`
- `PlaybackReferenceBuffer`
- `resample_linear`
- `normalized_cross_correlation`
- `normalize_tts_text`
- `is_valid_tts_audio`
- `build_audio_cry_event`

保留策略：

- `IntegratedVoiceAssistant` 和 `VoiceAgent` 仍保留在 `agents/voice_agent.py`。
- `IntegratedVoiceAssistant` 现在持有 `self.asr_service` 和 `self.dialogue_service`，用于建立下一步迁移边界。
- ASR 和 LLM 的大方法体暂未一次性搬迁，避免影响复杂语音链路。

### video_agent 拆分

从 `agents/video_agent.py` 拆出了以下服务模块：

- `services/vision/camera_capture.py`
- `services/vision/face_recognition.py`
- `services/vision/vision_state_adapter.py`
- `services/vision/video_event_publisher.py`

已迁出的内容：

- `VideoRecorder`
- `FaceRecognitionSystem`
- `scene_signature_distance`
- `is_critical_category`
- `build_camera_action_event`
- `build_unknown_person_alert_command`
- `build_long_crying_event`

保留策略：

- `agents/video_agent.py` 现在主要保留 `VideoAgent` 协调层。
- 摄像头动作分析、人脸识别和事件构造已迁往 `services/vision/`。
- 对外导入 `VideoAgent` 的方式不变。
- `services/vision/face_recognition.py` 中的人脸模型路径已按新目录层级修正为项目根目录。

### music 服务拆分

将原 `scripts/human_voice_command.py` 中的可复用业务整体迁移到：

- `services/music/voice_control.py`

新增：

- `services/music/__init__.py`
- `scripts/run_music_voice_control.py`

兼容处理：

- `scripts/human_voice_command.py` 现在是薄 CLI 兼容壳。
- 旧代码如果仍从 `scripts.human_voice_command` 导入，仍可工作。
- `main.py` 和 `agents/voice_agent.py` 已改为从 `services.music` 导入音乐业务能力。

注意：

- `services/music/voice_control.py` 中的 `PROJECT_ROOT` 已按新路径改为 `Path(__file__).resolve().parents[2]`，确保继续指向项目根目录。
- 两个脚本入口都补了项目根目录 `sys.path` 注入，支持直接执行。

### adapters 目录

新增适配器入口：

- `adapters/vision_api/__init__.py`：重新导出 `VisionAPIClient`
- `adapters/radar_api/__init__.py`：重新导出 `RadarDataClient`
- `adapters/speech_iflytek/__init__.py`：重新导出讯飞 WebSocket ASR 和鉴权函数
- `adapters/tts/__init__.py`：重新导出本地 TTS 函数
- `adapters/notification_channels/__init__.py`：预留通知通道适配器位置

### 验证记录

已执行编译检查：

```powershell
.\.venv\Scripts\python.exe -m py_compile main.py app\main.py app\container.py app\lifecycle.py ui\desktop_app.py agents\ui_agent.py agents\video_agent.py agents\voice_agent.py core\langgraph_orchestrator.py contracts\payloads.py contracts\events.py contracts\commands.py contracts\__init__.py config\app_config.py adapters\redis_bus\event_bus.py services\audio\audio_input.py services\audio\playback_service.py services\audio\tts_service.py services\audio\cry_monitor.py services\audio\asr_service.py services\audio\dialogue_service.py services\vision\camera_capture.py services\vision\face_recognition.py services\vision\vision_state_adapter.py services\vision\video_event_publisher.py services\vision\__init__.py services\music\voice_control.py services\music\__init__.py scripts\human_voice_command.py scripts\run_music_voice_control.py
```

结果：通过。

已执行服务层导入验证：

```powershell
.\.venv\Scripts\python.exe -c "from contracts import BabyStateEvent; from config.app_config import AppConfig; from adapters.redis_bus import InMemoryEventBus; from services.vision import FaceRecognitionSystem; from services.music import parse_music_command; c=AppConfig.load(); print(BabyStateEvent(state_id='crying').to_dict(), c.music.manifest_path.name, bool(FaceRecognitionSystem), parse_music_command('下一首', 'sleep')['action'])"
```

结果：通过。

已执行脚本入口帮助信息验证：

```powershell
.\.venv\Scripts\python.exe scripts\human_voice_command.py --help
.\.venv\Scripts\python.exe scripts\run_music_voice_control.py --help
```

结果：通过。

已执行原项目导入检查：

```powershell
.\.venv\Scripts\python.exe test_imports.py
```

结果：通过。

### 当前仍未做的事

- 未删除旧的 `agents/voice_agent.py`、`agents/video_agent.py` 入口。
- 未把根目录 `main.py` 完全迁移到 `app/main.py`。
- 未把 `IntegratedVoiceAssistant` 的 ASR、LLM、TTS 大方法体全部搬入 service。
- 未把所有外部供应商调用完全改为 adapters 注入。
- 未调整测试用例到 `tests/unit/`、`tests/integration/`。

本次是第二阶段的低风险拆分：目标目录已经落地，部分高密度模块已经拆出，旧入口保持兼容。

## 2026-05-13 第 3 阶段：main.py 入口变薄与运行时装配迁移

本节记录按“入口、容器、生命周期”边界继续收束 `BabyAgentSystem` 装配职责的改动。

### 入口调整

新增根目录薄入口：

- `main.py`

当前职责：

- 仅从 `app.main` 导入并调用 `main()`。
- 兼容性重新导出 `app.lifecycle.BabyAgentSystem`。
- 不再放置 Agent 创建、Redis 订阅、线程启动、UI 清理等业务逻辑。

新增目标结构入口：

- `app/main.py`

当前职责：

- 创建 `SmartCribApp`。
- 确认 UI 初始化出的 `_system` 已启动。
- 进入 `mainloop()`。
- 退出时调用 `BabyAgentSystem.stop()` 做统一清理。

### 容器装配

新增：

- `app/container.py`

新增对象：

- `DeferredCallback`
- `RedisSubscription`
- `BabyAgentContainer`
- `build_container()`

当前容器职责：

- 加载 `AppConfig` 和 `config.json`。
- 创建并注入 `RedisClient`。
- 创建 `VideoAgent`、`VoiceAgent`、`NotificationAgent`、`LangGraphOrchestrator`。
- 创建 `ExternalApiServices`，并通过 `DeferredCallback` 延迟绑定视觉危险事件回调。
- 将 `ui_app.redis_client` 绑定到同一个 Redis 客户端，保持 UI 模拟事件和手动安抚命令路径不变。
- 维护 Redis 频道到 Agent handler 的订阅清单。

Redis 订阅关系保持不变：

- `VIDEO_ANOMALY_CHANNEL` -> `video_agent.handle_anomaly_event`
- `LANGGRAPH_INPUT_CHANNEL` -> `orchestrator.handle_input_event`
- `SOOTHING_COMMANDS_CHANNEL` -> `voice_agent.handle_soothing_command`
- `NOTIFICATION_COMMANDS_CHANNEL` -> `notification_agent.handle_notification_command`

### 生命周期迁移

调整：

- `app/lifecycle.py`

当前职责：

- `BabyAgentSystem` 保留在 `app/lifecycle.py`，没有复制第二份系统类。
- `start()` 负责触发 Redis 绑定、Agent 基础线程启动、外部 API 监控启动。
- `stop()` 负责音乐语音监听、语音助手、场景音频、视频 Agent、Redis 客户端清理。
- `_setup_agent_subscriptions()` 改为委托 `container.bind_redis_subscriptions()`，订阅清单本身集中在 `app/container.py`。
- 修正迁移后音乐直控和故事生成读取配置时的项目根路径，避免从 `app/` 目录误找 `config.json` 或音乐资源。

未改动：

- `core/langgraph_orchestrator.py`

说明：

- LangGraph 仍只负责事件决策。
- 输入频道和输出频道保持原关系。
- 本阶段未修改 LangGraph 图结构、节点、状态流转或命令构造逻辑。

### UI 绑定调整

调整：

- `agents/ui_agent.py`

修改点：

- 新增 `_create_baby_system()`，通过 `build_container(self)` + `BabyAgentSystem(container)` 创建运行时系统。
- 原来多处 `from main import BabyAgentSystem` 改为走 `app.container` / `app.lifecycle`。
- `_ui_ensure_baby_system()` 会确保系统存在并调用幂等的 `start()`。
- `_initialize_system()` 初始化后调用 `start()`，保持旧构造函数中自动启动 Agent 和外部监控的行为。
- `on_close()` 改为调用 `self._system.stop()` 统一清理，不再由 UI 分散停止音乐语音和语音助手。

未改动：

- UI 布局、控件、文案结构和界面表现。

### 验证记录

已执行编译检查：

```powershell
.\.venv\Scripts\python.exe -m py_compile main.py app\main.py app\container.py app\lifecycle.py app\__init__.py agents\ui_agent.py agents\video_agent.py agents\voice_agent.py core\langgraph_orchestrator.py core\external_api_services.py
```

结果：通过。

已执行入口和模块导入检查：

```powershell
.\.venv\Scripts\python.exe -c "from main import BabyAgentSystem, main; from app.container import BabyAgentContainer, build_container; from app.lifecycle import BabyAgentSystem as LifecycleSystem; from agents.ui_agent import SmartCribApp; print('imports ok', BabyAgentSystem is LifecycleSystem)"
```

结果：通过，`main.BabyAgentSystem` 与 `app.lifecycle.BabyAgentSystem` 为同一个类。

已执行容器最小构建验证：

```powershell
.\.venv\Scripts\python.exe -c "from types import SimpleNamespace; from app.container import build_container; from app.lifecycle import BabyAgentSystem; ui=SimpleNamespace(current_identity='nanny', log_msg=lambda msg: None, update_vision_data=lambda items: None, update_radar_data=lambda data: None, apply_video_config=lambda cfg: None); c=build_container(ui); s=BabyAgentSystem(c); print(type(c).__name__, bool(ui.redis_client), s.config_path.endswith('config.json'), len(c.redis_subscriptions()))"
```

结果：通过。当前机器 Redis 未连接时仍按原逻辑切换到本地内存 Pub/Sub；容器生成 4 条订阅关系，验证过程中未启动 Agent 线程或外部 API 监控。

### 当前仍未做的事

- 未删除 `agents/voice_agent.py`、`agents/video_agent.py` 作为对外入口。
- 未把 `IntegratedVoiceAssistant` 的 ASR、LLM、TTS 大方法体全部搬入 service。
- 未把所有外部供应商调用完全改为 adapters 注入。
- 未调整测试用例到 `tests/unit/`、`tests/integration/`。

本阶段完成了 `main.py` 变薄、容器装配补齐、生命周期统一启动停止，以及 UI 到新装配路径的绑定切换。

### 运行期修复：视频服务去除 VisionAPIClient 类依赖

问题：

- 启动并打开监控后，`VideoAgent` 周期性记录：
  - `逻辑处理出错: name 'VisionAPIClient' is not defined`

原因：

- `services/vision/face_recognition.py` 中 `_should_save_video()` 仍引用 `VisionAPIClient.CATEGORY_KEYWORDS`。
- 解耦后 `VisionAPIClient` 属于外部视觉列表 API client，不应作为视频识别业务服务的规则来源。

修复：

- `services/vision/face_recognition.py` 改为从 `core.vision_state_classifier` 导入 `CATEGORY_KEYWORDS`。
- `_should_save_video()` 直接使用视觉状态分类规则，不再依赖 `VisionAPIClient`。

边界说明：

- 没有把 `VisionAPIClient` 导回 `face_recognition.py`。
- 没有修改 `main.py`、`app/container.py` 或 LangGraph 框架。
- 视频业务规则仍留在视觉服务层，外部 API client 继续由 `ExternalApiServices` 管理。

验证：

```powershell
.\.venv\Scripts\python.exe -m py_compile services\vision\face_recognition.py agents\video_agent.py app\container.py app\lifecycle.py main.py
.\.venv\Scripts\python.exe -c "from services.vision.face_recognition import FaceRecognitionSystem; f=FaceRecognitionSystem.__new__(FaceRecognitionSystem); print(f._should_save_video('宝宝正在哭闹'))"
```

结果：通过，最小行为验证输出 `True`。

已重新启动 `main.py` 并查看运行日志：

- 最新日志未再出现 `VisionAPIClient`。
- 最新日志未再出现 `逻辑处理出错`。
- `VideoAgent` 可持续输出动作识别 API 响应。

## 2026-05-14 语音唤醒词识别解耦修复

问题：

- 同样的唤醒词在其他语音识别模型中能识别，但本程序待机唤醒存在漏识别。
- 典型表现为日志只出现：
  - `wake_not_matched text_len=...`
- 旧逻辑主要依赖原始 ASR 文本中直接包含完整唤醒词，例如 `小宝助手`、`小度小度`。
- 当 ASR 输出 `小宝，助手`、`小度 小度`、句末标点、空格、或近音字时，原逻辑容易漏判。

修复边界：

- 新增 `services/audio/wake_word.py`，把唤醒词归一化和匹配逻辑从 `agents/voice_agent.py` 拆出。
- `agents/voice_agent.py` 只负责调用 `WakeWordMatcher`，不再自己维护复杂匹配规则。
- 未改 `main.py`、`app/container.py`、`app/lifecycle.py` 和 LangGraph。

新增能力：

- 归一化 ASR 文本：去除空格、中文/英文标点、全半角差异。
- 支持配置别名，例如 `小杜小杜`、`小嘟小嘟`、`小保助手`。
- 支持唤醒词出现在开头附近，允许前面有少量语气词。
- 支持 1 字编辑距离的轻量模糊匹配，用于修正 ASR 单字误识别。
- 失败日志现在可记录 `asr_text`、`normalized` 和 `reason`，方便后续定位真实 ASR 输出。

配置调整：

- `config/wake_words.json` 补充常见 ASR 近音别名：
  - `小宝助理`
  - `小保助手`
  - `小包助手`
  - `小杜小杜`
  - `小嘟小嘟`

`config.json` 的 `voice` 节新增：

- `wake_words_path`
- `wake_max_prefix_chars`
- `wake_fuzzy_distance`
- `wake_debug_log_text`

验证：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.unit.test_wake_word_matcher
.\.venv\Scripts\python.exe -m py_compile main.py app\main.py app\container.py app\lifecycle.py agents\voice_agent.py services\audio\wake_word.py services\audio\__init__.py
.\.venv\Scripts\python.exe -c "from agents.voice_agent import IntegratedVoiceAssistant; print('voice import ok')"
```

结果：通过。

覆盖场景：

- `小宝助手`
- `小宝，助手，讲个故事`
- `小度 小度 播放音乐`
- `小杜小杜`
- `小宝助守`
- 晚出现的非唤醒句子不会误触发：`请你转告一下小宝助手`

## 2026-05-14 视频动作识别实时化与状态防抖解耦

问题：

- 视频识别看起来存在约 4 秒卡顿。
- 原因之一是动作识别 API 失败时，`FaceRecognitionSystem` 按识别间隔指数退避，第一次失败可能出现 `4s` 等待。
- 同时动作识别请求频率和状态防抖逻辑容易被混淆：前者影响画面识别更新，后者影响是否向 LangGraph 重复发布状态。

修复边界：

- 新增 `services/vision/recognition_gate.py`。
- `RecognitionRequestGate` 只负责外部动作识别 API 请求节流、busy 保护和失败退避。
- `VideoAgent` 中的状态防抖逻辑保持不变：
  - `state_transition_confirmations`
  - `state_transition_window_sec`
  - `state_transition_min_gap_sec`
  - `same_state_scene_min_gap_sec`
- 未修改 LangGraph。
- 未把识别频率控制放进 `main.py` 或 UI。

配置调整：

`config.json` 的 `vision_api` 节：

- `recognition_interval_sec` 从 `2.0` 改为 `0.0`
  - 表示上一帧动作识别请求结束后，下一帧可立即发起识别。
- 新增 `api_error_backoff_initial_sec: 0.25`
- 新增 `api_error_backoff_max_sec: 1.0`
  - 避免外部接口异常时打满请求，同时不再出现 4 秒级别等待。

行为说明：

- 识别更新更接近实时。
- 外部动作识别 API 仍然同一时间只跑一个请求，避免并发堆积。
- 状态事件仍经过 `VideoAgent` 防抖后才发给 LangGraph，不会因为实时识别而频繁重复触发安抚/通知。

验证：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.unit.test_recognition_gate tests.unit.test_wake_word_matcher
.\.venv\Scripts\python.exe -m py_compile services\vision\recognition_gate.py services\vision\face_recognition.py services\vision\__init__.py agents\video_agent.py app\container.py app\lifecycle.py main.py
.\.venv\Scripts\python.exe -c "from services.vision.face_recognition import FaceRecognitionSystem; f=FaceRecognitionSystem(log_callback=lambda m: None, vision_config={'recognition_interval_sec':0.0,'api_error_backoff_initial_sec':0.25,'api_error_backoff_max_sec':1.0}); print(f._recognition_interval, f._request_gate.record_failure(now=100.0))"
```

结果：通过，最小实例输出 `0.0 0.25`。

已重新启动 `main.py` 查看运行日志：

- 最新日志连续输出 `VideoAgent API响应`。
- 未再出现 `暂停摄像头动作识别请求 4s 后重试`。
- 预览 FPS 维持在约 13-16 FPS。

## 2026-05-14 视觉状态列表刷新实时化与 UI 重绘去抖

问题：

- 用户观察到视频识别仍然会在 4-5 秒状态刷新时出现卡顿。
- 这次卡顿不来自 `VideoAgent` 的状态防抖，而是外部视觉状态列表默认按 5 秒轮询。
- UI 每次收到视觉列表后会重建右侧列表，Tk 主线程重绘可能短暂影响左侧摄像头预览。

修复边界：

- `core/vision_api_client.py` 只负责外部视觉状态轮询频率和数据变更判断。
- `core/external_api_services.py` 只负责把配置传给 `VisionAPIClient`。
- `agents/ui_agent.py` 的界面布局和组件表现不改。
- `VideoAgent` 的状态识别防抖机制保持不变。
- 未修改 LangGraph。

实现：

- `VisionAPIClient.set_check_interval()` 支持小于 1 秒的刷新间隔，最低保护值为 `0.2` 秒。
- `config.json` 的 `vision_api.check_interval_sec` 新增默认值 `0.5`，外部视觉状态列表不再 5 秒刷新一次。
- `VisionAPIClient._update_ui()` 新增视觉列表签名判断：
  - 视觉列表内容未变化时，不再触发 UI callback。
  - 视觉列表内容变化时，才通知 UI 刷新。
- 这样可以让状态轮询更接近实时，同时避免重复数据导致 UI 主线程反复重建列表。

行为说明：

- 外部视觉状态列表按 `0.5` 秒轮询。
- 动作识别请求仍由 `RecognitionRequestGate` 控制，避免并发堆积。
- 状态发布仍由 `VideoAgent` 原有防抖参数控制，避免重复触发 LangGraph 安抚/通知。
- UI 刷新频率变高，但只有数据变化时才真正重绘，降低预览卡顿。

验证：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.unit.test_vision_api_client tests.unit.test_recognition_gate
.\.venv\Scripts\python.exe -m py_compile core\vision_api_client.py core\external_api_services.py services\vision\recognition_gate.py services\vision\face_recognition.py agents\ui_agent.py agents\video_agent.py app\container.py app\lifecycle.py main.py
.\.venv\Scripts\python.exe main.py
```

结果：

- 单元测试通过，共 7 个用例。
- 编译检查通过。
- 最新运行日志 `logs/ui_runtime_20260514_110306.md` 显示：`[VisionAPI] 视觉API监控已启动，检查间隔: 0.5秒`。
- 日志未出现 `暂停摄像头动作识别请求 4s 后重试`。
- 运行期间 `VideoAgent API响应` 连续输出，预览 FPS 约 15-18 FPS。

## 2026-05-14 状态检测栏渲染与视频预览解耦

问题：

- 用户确认核心卡顿发生在状态判别结果刷新后，状态检测栏更新会让视频预览卡顿一次。
- 原因是 `agents/ui_agent.py` 的 `update_vision_data()` 每次刷新都会：
  - 遍历状态检测栏所有子控件。
  - `destroy()` 旧控件。
  - 重新创建最多 10 条状态卡片和多个 label。
- 这些控件销毁/创建和摄像头预览 `video_label.configure(image=...)` 都运行在 Tk 主线程上，状态栏重建会阻塞同一条 UI 队列里的视频帧更新。

修复边界：

- 新增 `ui/vision_panel.py`，专门负责视觉/状态检测栏的展示更新。
- `agents/ui_agent.py` 只保留调度入口，不再负责逐项创建状态卡片。
- `core/vision_api_client.py`、`VideoAgent`、状态防抖、LangGraph 均未修改。
- UI 布局和视觉表现保持原样，仅调整刷新方式。

实现：

- `VisionPanelUpdater` 预创建并复用固定槽位，不再每次刷新时 destroy/recreate。
- `VisionItemSlot` 只在显示内容变化时 configure 文本、分类标签和边框。
- 空状态 label 复用，不再重复创建。
- `SmartCribApp.update_vision_data()` 增加 80ms 合并窗口：
  - 短时间连续到来的状态栏刷新只保留最新一份数据。
  - 避免多个状态栏重绘任务堆在视频帧更新前面。
- 状态分类显示改为复用 `core.vision_state_classifier.classify_baby_state()`，去掉 UI 内重复关键词判断。
- `ui/__init__.py` 改为懒加载 `SmartCribApp`，避免 `agents.ui_agent -> ui.vision_panel -> ui.__init__` 的循环导入。

行为说明：

- 状态识别、状态防抖、LangGraph 触发规则不变。
- 状态检测栏仍显示最新视觉数据。
- 刷新状态栏时不再整栏重建控件，减少 Tk 主线程阻塞，从而切断状态栏刷新导致视频预览卡顿的链路。

验证：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.unit.test_vision_panel tests.unit.test_vision_api_client tests.unit.test_recognition_gate
.\.venv\Scripts\python.exe -m py_compile agents\ui_agent.py ui\vision_panel.py ui\__init__.py core\vision_api_client.py core\external_api_services.py agents\video_agent.py app\container.py app\lifecycle.py main.py
.\.venv\Scripts\python.exe main.py
```

结果：

- 单元测试通过，共 10 个用例。
- 编译检查通过。
- 主程序可进入 GUI 主循环。
- 最新运行日志 `logs/ui_runtime_20260514_111509.md` 未出现 `视觉分析界面更新异常`。
- 本次启动时外部视觉列表接口返回 502，因此没有可用于人工观察的真实列表刷新，但 UI 初始化链路正常。

## 2026-05-14 视觉分析刷新卡顿二次拆解

问题：

- 右侧视觉分析栏已避免整栏重建后，用户仍观察到每次状态刷新时摄像头识别内容卡顿一次。
- 进一步检查发现还有两条耦合链：
  - 视觉分析卡片文字变化时，label 高度和分类标签 pack/forget 仍可能触发右侧栏布局重算。
  - 摄像头画面上的识别文字每一帧都调用 PIL 重新加载字体、逐字测宽、绘制中文、再转回 OpenCV 图像；状态识别文本变化时会放大帧处理耗时。

修复边界：

- `ui/vision_panel.py` 继续只负责视觉分析栏渲染。
- 新增 `services/vision/text_overlay.py`，专门负责摄像头画面识别文字叠加。
- `agents/video_agent.py` 只调用叠字服务，不再把中文叠字的耗时细节放在视频协调层。
- 不修改状态识别、状态防抖、LangGraph。

实现：

- `VisionItemSlot` 改成固定高度卡片，并关闭 `pack_propagate`：
  - 时间、内容、分类标签区域高度固定。
  - 分类标签不再 pack/forget，改为固定区域内清空或更新文本。
  - `VisionPanelUpdater` 初始化时预创建固定槽位，刷新时不再创建新控件。
- `CachedTextOverlayRenderer` 将摄像头识别文字渲染为缓存叠层：
  - 只有文字、画面尺寸、位置、字号变化时才重新使用 PIL 排版绘制。
  - 每帧只做小范围 alpha blend，不再每帧加载字体和逐字测宽。
- `VisionAPIClient` 成功拉取日志改为 10 秒节流，避免视觉列表高频轮询时持续刷新系统日志文本框。

行为说明：

- 视觉分析栏仍实时显示最新状态。
- 摄像头画面仍显示识别文字。
- 状态事件防抖、识别请求节流、LangGraph 决策均保持原逻辑。
- 这次切断的是 UI 布局重算、日志刷新、视频叠字重绘对摄像头帧更新的阻塞链。

验证：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.unit.test_text_overlay tests.unit.test_vision_panel tests.unit.test_vision_api_client tests.unit.test_recognition_gate
.\.venv\Scripts\python.exe -m py_compile agents\ui_agent.py ui\vision_panel.py ui\__init__.py services\vision\text_overlay.py services\vision\__init__.py services\vision\face_recognition.py core\vision_api_client.py core\external_api_services.py agents\video_agent.py app\container.py app\lifecycle.py main.py
.\.venv\Scripts\python.exe main.py
```

结果：

- 单元测试通过，共 12 个用例。
- 编译检查通过。
- 主程序可进入 GUI 主循环。
- 最新运行日志 `logs/ui_runtime_20260514_113423.md` 未出现 `视觉分析界面更新异常`。
- 本次启动时外部视觉列表接口仍返回 502，因此无法在该次运行中观察真实列表刷新；启动链路正常。

## 2026-05-14 全局 Configure 刷新与视频暂停解耦

问题：

- 用户继续观察到状态刷新时整个程序都会短暂刷新，呈现“牵一发而动全身”。
- 根因是 `SmartCribApp` 把根窗口 `<Configure>` 事件与视频暂停绑定在一起：
  - `on_window_configure()` 一触发就设置 `is_configuring=True`。
  - `video_loop()` 看到 `is_configuring=True` 会暂停摄像头画面更新。
  - `_update_video()` 也会在 `is_configuring=True` 时跳过当前帧。
- 视觉分析栏、滚动容器或布局内容刷新可能触发 Configure 相关事件，即使顶层窗口尺寸没有真正变化，也会被当成“窗口正在调整大小”，导致全局短暂停顿。
- 上一轮 `CachedTextOverlayRenderer` 将颜色按 OpenCV BGR 转换，导致摄像头识别文字颜色偏黄；需要恢复旧版 PIL 叠字的青蓝色观感。

修复边界：

- 只修改 UI 全局配置事件处理和摄像头叠字颜色兼容。
- 不修改视觉识别、状态防抖、LangGraph。
- 不改变状态检测栏刷新策略。

实现：

- `SmartCribApp.on_window_configure()` 现在只在真正的顶层窗口尺寸变化时设置 `is_configuring=True`：
  - 忽略非根窗口组件事件。
  - 忽略宽高没有变化的 Configure。
  - 忽略小于 2 像素的抖动。
  - 初始化首个 Configure 不再触发视频暂停。
- 真正拖动窗口时的暂停窗口从 300ms 缩短到 120ms，并取消旧的延迟任务，避免连续 resize 后留下多余全局暂停。
- `CachedTextOverlayRenderer` 恢复旧版 PIL 渲染颜色语义，默认识别文字回到原来的青蓝色。

行为说明：

- 状态检测栏刷新不会再打开 `is_configuring`。
- 视频刷新不再因为右侧状态栏或滚动区域局部更新而主动暂停。
- 用户实际调整窗口大小时，仍有很短的保护暂停，避免 resize 期间大量重绘。

验证：

```powershell
.\.venv\Scripts\python.exe -m unittest tests.unit.test_text_overlay tests.unit.test_vision_panel tests.unit.test_vision_api_client tests.unit.test_recognition_gate
.\.venv\Scripts\python.exe -m py_compile agents\ui_agent.py ui\vision_panel.py ui\__init__.py services\vision\text_overlay.py services\vision\__init__.py services\vision\face_recognition.py core\vision_api_client.py core\external_api_services.py agents\video_agent.py app\container.py app\lifecycle.py main.py
.\.venv\Scripts\python.exe main.py
```

结果：

- 单元测试通过，共 13 个用例。
- 编译检查通过。
- 主程序可进入 GUI 主循环。
- 最新运行日志 `logs/ui_runtime_20260514_114226.md` 未出现 `视觉分析界面更新异常`。
- 本次启动时外部视觉列表接口仍返回 502，因此无法在该次运行中观察真实状态列表刷新；启动链路正常。
## 2026-05-18 毫米波雷达 Linux 适配与解耦

这次做的事很明确：把 `babyagnet2` 里的毫米波雷达能力接到 `babyagent`，但不把逻辑塞回核心层，继续保持模块清楚、后续好接 API。

改动内容：
- 原来 `core/radar_data_client.py` 和源项目里的一样，是重复文件，已删除。
- 新的毫米波访问入口放到 `adapters/radar_api/client.py`。
- `adapters/radar_api/__init__.py` 作为对外导出入口，其他模块不直接碰实现细节。
- `core/external_api_services.py` 只负责按配置创建、启动、停止雷达客户端。
- `config.json` 的 `radar` 增加了轮询间隔、请求超时、最大退避、历史数据阈值、错误日志节流、停止等待时间等配置。
- 新增 `scripts/radar_startup_check.py`，只验证启动和停止链路，不判断数据是否正确。
- 新增 `tests/test_radar_api_client.py`，覆盖雷达客户端逻辑和轻量性能测试。
- 新增 `docs/RADAR_ADAPTER_CHANGELOG.md`，单独记录雷达适配层的结构说明。

解耦结果：
- LangGraph 没改。
- State 没改。
- Redis 通道没改。
- UI 不直接请求毫米波 API，只读取最近一次快照。
- HTTP 请求、轮询线程、错误退避都收在 `adapters/radar_api` 里。

验证结果：
- `uv run python -m py_compile adapters/radar_api/client.py core/external_api_services.py scripts/radar_startup_check.py tests/test_radar_api_client.py` 通过。
- `uv run python -m unittest tests.test_radar_api_client` 通过，5 个测试用例 OK，用时约 0.345 秒。
- `uv run python scripts/radar_startup_check.py --duration 2 --request-timeout 2` 通过，启动/停止链路正常，停止后 worker 线程已退出，并且看到过一次雷达返回快照。
- `uv run python test_imports.py` 通过，核心导入链路正常。
- `uv run python scripts/linux_env_check.py` 平台、音频、VLC 检查正常；剩余提示是远端当前没有 DISPLAY/WAYLAND，以及 OpenCV camera index 0 没打开。

剩余注意点：
- 如果要跑 GUI，需要远端有桌面会话或正确的 DISPLAY/WAYLAND。
- 摄像头 index 0 还需要按实际硬件确认。
- 毫米波接口本次只验证启动逻辑和请求链路，不把样例数据当作数据正确性证明。
## 2026-05-18 摄像头硬件加速与 FPS 排查

这次做的是“诊断能力补齐”，不是把摄像头逻辑继续塞进 UI。

- 确认远端机器不是物理树莓派，而是 `pro-rk3576`，所以树莓派专用的 `rpicam/libcamera` 硬件加速不能直接打开。
- 确认 Rockchip 的 MPP/RGA/DRM 通道存在，但当前 OpenCV 没有 GStreamer 支持，主程序仍然走 V4L2 + CPU/NEON。
- 确认 `/dev/video65` 的 V4L2 底层能协商 15/20fps；默认只开 3fps 是为了保护 GUI + 识别 API + 录制缓存这条完整链路不把设备压死。
- 新增 `services/vision/camera_controls.py`，把自动曝光、亮度、增益、背光补偿这些 V4L2 控制放到独立服务里。
- 新增 `scripts/camera_hardware_profile.py`，以后可以不打开 GUI，直接测试摄像头底层通道、OpenCV 读帧、grab 吞吐和曝光影响。
- 保持边界：不改 LangGraph，不改 State，不改 Redis，不让硬件诊断脚本承担业务判断。

## 2026-05-19 摄像头预览均衡档

这次只调摄像头配置，不动状态机。

- 将预览采集从 `640x480@3fps` 调整为 `1280x720@15fps`。
- 实测完整 VideoAgent 入口实际约 `7.48 FPS`，慢帧 `0`。
- 识别节流继续保持：预览重处理 `1fps`，动作识别最短间隔 `6s`，API 上传宽度 `480px`。
- 目的：让桌面预览更清楚，同时不把识别 API、录制缓存和 UI 刷新一起拉满。
- 保持边界：不改 LangGraph，不改 State，不改 Redis。

## 2026-05-19 摄像头异步采集

这次参考“采集线程 + 最新帧缓存”的思路，但按项目架构拆开做。

- 新增 `services/vision/camera_stream.py`，专门负责摄像头异步采集。
- UI 不再直接 `cap.read()`，只从服务里取最新帧。
- 异步服务不排队攒帧，只保存最新一帧，识别或渲染跟不上就自然丢旧帧。
- `VideoAgent` 继续负责识别业务入口和节流，不把识别逻辑写进摄像头服务。
- 新增 `tests/test_camera_stream.py` 做最小验证。
- 新增 `scripts/camera_stream_probe.py` 和 `scripts/ui_async_camera_smoke.py`，用于不手动点 GUI 也能复测摄像头异步链路。
- GUI 短测里预览约 `12.3-13.8 FPS`，采集约 `7.5 FPS`，没有卡死。
- 保持边界：不改 LangGraph，不改 State，不改 Redis。

## 2026-05-19 语音输入设备检查

这次只调整配置，不改语音识别业务逻辑。

- 讯飞 WebSocket 鉴权通过。
- 缓存样本音频听写成功，识别文本为“我在听您说。”。
- 默认输入设备 `-1` 采集强度过低，几乎没有声音输入。
- USB Camera 麦克风设备 `0` 有实际输入，`rms/peak` 明显正常。
- 将 `voice.pv_device_index`、`audio_input.device_index`、`script_defaults.human_voice_command.device_index`、`script_defaults.cry_monitor_mic_check.device_index` 统一为 `0`，让主语音助手和检测脚本默认走 USB Camera 麦克风。
- 保持边界：不改 LangGraph，不改 State，不改 Redis，不改 ASR 调用逻辑。

## 2026-05-20 毫米波雷达串口接入 GUI

这次按 RULES.md 的边界接入毫米波硬件实时数据，不改 LangGraph，不让 GUI 直接操作串口。

- 新增 adapters/radar_serial/，把 R60ABD1 串口读取、协议解析、最新数据缓存放到独立适配器里。
- RadarSerialDataClient 保持和原 HTTP RadarDataClient 类似的 start/stop/is_running/get_last_data 接口，外层不用关心数据来自 HTTP 还是串口。
- config.json 的 radar.source 改为 serial，serial_port 固定为实测可用的 /dev/ttyS8，波特率 115200。
- core/external_api_services.py 只负责按配置选择串口或 HTTP 客户端；串口模式下服务诊断不再把雷达当 HTTP URL 去请求。
- GUI 仍旧通过 radar_data_client.get_last_data() 更新界面，拿到的串口数据会标记 source=serial、is_historical=false。
- 实测 /dev/ttyS8 可解析实时帧：14 帧、0 错误，心率/呼吸/距离/存在状态均有返回。
## 2026-05-20 毫米波雷达上传 API 与接口工厂

- 新增通用外部 API 工厂：后续真实接口统一走 `adapters/external_api`，不要把 `requests` 散写到 UI、Agent 或 LangGraph。
- 新增毫米波雷达上传模块：串口采集只提交最新数据，后台 worker 按配置限频上传到 `/api/r60abd1/add`。
- 雷达上传字段已按 APIfox 文档映射：`presence`、`movement`、`distance`、`motion_param`、三轴方向、呼吸、心率、`deviceid`。
- 增加 `docs/API_INTEGRATION_GUIDE_20260520.md`，后续接入 API 按“配置 -> mapper -> endpoint/factory -> service 装配 -> 测试”的方式写。

## 2026-05-27 毫米波上传时间格式修正

这次只修雷达上传 API 的字段格式，不改采集、GUI、LangGraph、State 和线程结构。

- 修改 `adapters/radar_api/uploader.py`：`timestamp` 和 `collected_at` 统一输出为 `YYYY-MM-DD HH:MM:SS`，避免后端 MySQL 把 `2026-05-27T11:23:14.672Z` 判成非法时间。
- 保持 `device_sn=BB20240003` 的 SN 对接方式，不恢复 `device_id`。
- 保持后台 worker、API 工厂和 mapper 的分层不变，串口采集仍只提交最新雷达数据。
- 更新 `tests/test_radar_sensor_uploader.py` 的时间断言。
- 验证：`uv run python -m unittest tests.test_radar_sensor_uploader tests.test_radar_api_client` 通过，7 个用例 OK。
- 真实接口验证：`/api/v1/sensor/upload` 返回 `200`，入库返回 id `3126`。
- 额外发现：sensor 接口在 `pose_status` 非空如 `playing` 时会返回纯文本 500；雷达串口上传正常不会带这个字段，当前 mapper 默认发送 `null` 可正常入库。

## 2026-05-27 视频上传策略改为事件触发

这次只改 video/upload 的上传策略，不改 LangGraph、State、UI 布局和后端 API Client。

- 原来 `PeriodicVideoUploader` 会在监控开启后持续按 4 秒切片上传，容易把数据库塞满。
- 现在上传器改为事件触发：平时只接收帧但不录制、不上传；只有 `VideoAgent` 确认识别状态为 `哭闹` 或 `危险动作` 后，才开始录制一段 4 秒视频并调用 `/api/v1/video/upload`。
- `config.json` 新增 `event_video_upload_*` 配置，并把旧的 `periodic_video_upload_enabled` 关闭，避免误认为还是周期上传。
- `FaceRecognitionSystem` 里的旧视频保存入口收紧为 legacy fallback：远程 `video/upload` 客户端启用时，不再由识别模块自己上传视频，避免和事件上传器重复上传。
- 仍然保持分层：`VideoAgent` 只负责状态触发，`services/vision/periodic_video_uploader.py` 只负责录像切片和上传调度，`adapters/video_api/remote_video_client.py` 仍只负责 HTTP multipart。
- 验证：`uv run python -m py_compile services/vision/periodic_video_uploader.py agents/video_agent.py services/vision/face_recognition.py` 通过。
- 验证：`uv run python -m unittest tests.test_periodic_video_uploader tests.test_remote_video_upload_client` 通过，7 个用例 OK。

## 2026-05-28 事件视频上传补充识别文字

这次只补 video/upload 的请求字段，不改识别策略、不改 LangGraph、不让 API Client 反向依赖业务状态。

- 选择策略：只上传触发事件那一刻的识别文字，不上传 4 秒内完整逐帧文字。这样更稳定、流畅，也避免数据库重复保存大段相似描述。
- `VideoAgent` 在确认 `哭闹` 或 `危险动作` 后，仍只负责触发事件录像，同时把当前识别事件里的 `description` 传给上传器。
- `services/vision/periodic_video_uploader.py` 保存这次事件的 `video_content_text`，4 秒录像写盘后随文件一起交给远程视频客户端。
- `adapters/video_api/remote_video_client.py` 在 multipart 表单里新增 `video_content_text` 字段，和 `file` 一起发到 `/api/v1/video/upload`。
- DTO 会清理换行和多余空白，并限制最多 500 字，防止接口体过大。
- 验证：更新 `tests.test_periodic_video_uploader` 和 `tests.test_remote_video_upload_client`，覆盖事件文字透传到客户端和 multipart 表单。

## 2026-05-28 视频动作识别 404 业务错误保护

这次只补动作识别响应保护，不改 video/upload、不改状态机、不改 UI 布局。

- 排查结果：`/api/vlm/request_vl_url_multi` 外层 HTTP 返回 200，但 body.message 是 `发送失败，状态码: 404,错误信息:{"detail":"Not Found"}`。
- 这说明 404 来自动作识别服务的下游接口或后端路由，不是 `/api/v1/video/upload`，也不是 `video_content_text` 的 multipart 字段。
- `services/vision/face_recognition.py` 增加业务失败识别：当 HTTP 200 里包着 `发送失败/状态码/错误信息` 时，不再当作正常识别文字。
- GUI 左上角不再显示整段 404 JSON，而是显示 `动作识别服务暂不可用`；该错误也不会进入状态判断或视频上传的 `video_content_text`。
- 增加 `tests/unit/test_face_recognition_response.py`，覆盖“业务失败 message”和正常识别文字的区分。

## 2026-06-12 硬件设备绑定与 baby_id 动态对接

这次按新版硬件接口指南补齐“小程序绑定宝宝 -> 硬件自动取得 baby_id -> 传感器和状态上传复用”的最小闭环。

- 新增 `adapters/cloud_api/device_client.py`：只封装设备注册和硬件心跳，不参与业务判断。
- 新增 `services/device/binding_state.py`：只保存心跳返回的绑定快照，使用锁保证上传线程读取安全。
- 新增 `services/device/lifecycle.py`：只负责注册一次、立即心跳和定时续心跳；注册失败不会阻断主程序。
- `app/container.py` 负责创建并注入绑定状态；`app/lifecycle.py` 负责启动和停止设备服务。
- 毫米波和视频状态上传不再使用写死的 `baby_id=92/22`，而是读取心跳返回的动态 `baby_id`。尚未绑定时按后端可选字段约定暂时省略，不阻塞采集和识别。
- 视频状态接口改为新版 `/api/v1/sensor/status/upload`，并按接口要求使用 Query 参数；毫米波仍使用 `/api/v1/sensor/upload` JSON。
- 视频上传继续使用统一 `device_sn` 读取器，并删除未被代码使用的旧 `video_upload_device_id` 配置。
- 心跳不主动发送 `work_mode`，避免把后端不接受的模式值写入数据库；仅保存后端返回的真实模式。
- 未修改 LangGraph 节点、State 字段、Redis 通道、摄像头识别规则和毫米波状态判断。

结构变更说明：

- 修改模块：外部 API 适配器、设备服务、容器、生命周期、毫米波上传、视频状态日志。
- 新增节点：无。
- 删除节点：无。
- State 字段变化：无。
- 新增状态：无。
- 对旧状态影响：无，五种视频状态映射保持不变。
- 新增副作用：独立后台线程执行设备注册和每 60 秒一次心跳。
- Redis 通道变化：无。
- Agent 生命周期变化：无；仅新增设备服务生命周期，由 `app/lifecycle.py` 统一回收。

## 2026-06-15 测试资产统一分类

本次只整理测试目录和运行说明，不修改业务实现、Agent、LangGraph、硬件采集或 API 上传逻辑。

- 所有活动测试统一放入 `tests/`，按执行边界分为 `unit`、`integration`、`hardware`、`smoke`、`performance`、`simulation` 和 `manual`。
- 原项目根目录和 `scripts/` 中的测试入口已移动到对应分类，避免测试脚本与生产工具混放。
- 移动后的独立脚本显式定位项目根目录，仍可从项目根直接运行。
- 新增 `tests/README.md`，写明每类测试的用途、自动执行边界和常用命令。
- GUI、实体硬件、生产 Redis、生产 API 和长时间压力测试保持人工执行，不进入默认自动验证。
- 删除本轮临时验证脚本、CSV 证据、编辑器交换文件和测试音频；正式回归测试全部保留。
- `.gitignore` 增加本地备份、交换文件和临时证据文件规则，防止后续误提交。

结构变更说明：

- 修改模块：仅测试目录、测试说明和忽略规则。
- 新增节点：无。
- 删除节点：无。
- State 字段变化：无。
- 新增状态：无。
- 对旧状态影响：无。
- 副作用变化：无。
- Redis 通道变化：无。
- Agent 生命周期变化：无。
