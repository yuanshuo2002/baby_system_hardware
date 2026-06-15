# 婴儿状态被动式交互系统 - 测试指南

## 概述

本系统已完成**音频(听觉)** 和 **推送(交互)** 两种被动式功能的开发,支持9种婴儿状态的自动检测和响应。屏幕(视觉)类交互暂时跳过。

## 已实现的9种婴儿状态

| 状态ID | 中文名称 | Emoji | 音频类型 | 推送通知 |
|--------|----------|-------|----------|----------|
| deep_sleep | 熟睡 | 😴 | 白噪音 | 睡眠报告 |
| side_prone_sleep | 侧睡趴睡 | ⚠️ | TTS引导 | 姿势告警 |
| just_woke | 刚睡醒 | 🌅 | TTS问候 | 护理提醒 |
| sitting_up | 坐起 | 🪑 | TTS鼓励 | 成长记录 |
| rolling_over | 翻身 | 🔄 | TTS赞美 | 里程碑通知 |
| standing | 站立 | 🧍 | TTS激动 | 重要记录 |
| happy_playing | 高兴玩耍 | 😊 | TTS互动 | 正面反馈 |
| crying | 哭闹 | 😭 | TTS安抚 | 告警 |
| dangerous_action | 危险动作 | 🚨 | TTS警示 | 紧急告警 |

## 系统架构

### 1. 婴儿状态配置模块 (`config/baby_state_config.py`)
- 定义所有9种状态的配置信息
- 包含音频内容、推送消息模板、严重等级等
- 提供统一的配置访问接口

### 2. LangGraph编排器 (`core/langgraph_orchestrator.py`)
- 统一处理所有婴儿状态变化事件
- 根据状态ID自动触发相应的音频和推送
- 支持事件溯源和状态机管理

### 3. 语音代理 (`agents/voice_agent.py`)
- 支持TTS文字转语音
- 支持播放白噪音(如有音频文件)
- 支持播放背景音乐
- 每个音频命令都关联状态ID便于日志追踪

### 4. 推送代理 (`agents/notification_agent.py`)
- 支持微信公众号推送
- 根据严重等级(info/moderate/danger)区分推送类型
- 支持短信和App推送(预留接口)

### 5. UI界面 (`agents/ui_agent.py`)
- 添加了"婴儿状态模拟"测试区域
- 提供9个模拟按钮,每个对应一种婴儿状态
- 点击按钮可触发相应的音频和推送流程

### 6. 状态检测器接口 (`core/state_detector.py`)
- 定义了抽象的状态检测器基类
- 当前使用模拟检测器(SimulationDetector)
- 预留人脸识别检测器(FaceRecognitionDetector)接口
- 预留多传感器融合检测器(MultiSensorDetector)接口

## 测试步骤

### 前提条件
1. 确保Redis服务已启动
2. 确保微信推送API可访问(如需测试推送功能)
3. 确保TTS服务可访问

### 测试流程

#### 1. 启动系统
```bash
cd D:\dev\baby_agent_system
python main.py
```

#### 2. 启动监控
- 点击界面右上角的 "▶ 开始监控" 按钮
- 等待语音系统初始化完成(日志中会显示"✅ 语音助手启动成功")

#### 3. 测试各种状态

在左侧"婴儿状态模拟"区域,依次点击9个状态按钮进行测试:

##### a) 测试熟睡状态
- 点击 "😴 熟睡" 按钮
- **预期结果:**
  - 日志显示: `[LangGraphOrchestrator] 检测到婴儿状态: 熟睡 (deep_sleep)`
  - 音频: 播放白噪音(如有文件)或TTS: "宝贝睡得真香,继续甜甜睡"
  - 推送: 微信收到消息 "宝宝今晚熟睡时长已达2小时,呼吸心率正常"

##### b) 测试侧睡趴睡状态
- 点击 "⚠️ 侧睡趴睡" 按钮
- **预期结果:**
  - 音频: TTS播放 "宝贝翻个身,侧睡更舒服"
  - 推送: 微信收到告警 "检测到趴睡,建议调整为侧卧或仰卧以保障呼吸通畅"

##### c) 测试刚睡醒状态
- 点击 "🌅 刚睡醒" 按钮
- **预期结果:**
  - 音频: TTS播放 "宝贝早上好,妈妈来抱抱"
  - 推送: 微信收到提醒 "宝宝刚醒,建议及时换尿布并喂养"

##### d) 测试坐起状态
- 点击 "🪑 坐起" 按钮
- **预期结果:**
  - 音频: TTS播放 "哇,宝贝会坐啦,真厉害"
  - 推送: 微信收到记录 "宝宝首次独立坐起,已记录到成长档案"

##### e) 测试翻身状态
- 点击 "🔄 翻身" 按钮
- **预期结果:**
  - 音频: TTS播放 "翻身翻得真好,宝贝最棒了"
  - 推送: 微信收到通知 "宝宝今日翻身次数增加,发育正常"

##### f) 测试站立状态
- 点击 "🧍 站立" 按钮
- **预期结果:**
  - 音频: TTS播放 "宝贝会站啦,妈妈好骄傲"
  - 推送: 微信收到记录 "宝宝首次站立,建议记录视频到成长档案。确保周围无尖锐物"

##### g) 测试高兴玩耍状态
- 点击 "😊 高兴玩耍" 按钮
- **预期结果:**
  - 音频: TTS播放 "宝贝笑得真甜,来一起玩摇铃"
  - 推送: 微信收到反馈 "宝宝情绪高涨,今日互动质量优秀"

##### h) 测试哭闹状态
- 点击 "😭 哭闹" 按钮
- **预期结果:**
  - 音频: TTS播放 "不哭不哭,抱抱就好了"
  - 推送: 微信收到告警 "宝宝哭闹持续,可能尿布湿或不适,建议检查体温"

##### i) 测试危险动作状态
- 点击 "🚨 危险动作" 按钮
- **预期结果:**
  - 音频: TTS播放 "宝贝小心,往中间来"(音量稍高)
  - 推送: 微信收到紧急告警 "高风险！宝宝探出床围,请立即干预"

#### 4. 查看日志
在右侧"系统日志"区域可以看到详细的执行日志,包括:
- 状态检测日志
- 音频播放日志
- 推送发送日志
- 错误提示(如有)

## 常见问题

### Q1: 点击按钮没反应
**A:** 检查是否已点击"开始监控"按钮,只有监控启动后Redis客户端才会初始化。

### Q2: 没有听到音频
**A:** 
1. 检查TTS服务是否可访问
2. 检查系统音量是否开启
3. 查看日志中是否有"TTS生成失败"的错误

### Q3: 没有收到推送
**A:**
1. 检查微信推送API是否可访问
2. 检查`notification_agent.py`中的`wechat_openid`是否正确配置
3. 查看日志中是否有推送失败的错误

### Q4: 如何添加自定义音频文件?
**A:** 
1. 白噪音文件放在 `SOOTHING_AUDIO_DIR/white_noise.wav`
2. 背景音乐放在 `SOOTHING_AUDIO_DIR/soothing_music.wav`
3. 如果文件不存在,系统会自动降级为TTS播放

## 后续对接人脸识别模型

当真实婴儿硬件准备就绪后,可以按以下步骤对接人脸识别模型:

### 1. 实现检测器类
在 `core/state_detector.py` 中实现 `FaceRecognitionDetector` 类:

```python
class FaceRecognitionDetector(BabyStateDetector):
    def __init__(self, model_path: str):
        # 加载你的人脸识别模型
        self.model = load_your_model(model_path)
        self._is_ready = True
    
    def detect_state(self, input_data) -> Optional[Dict]:
        # input_data 是摄像头图像帧
        # 1. 预处理图像
        # 2. 模型推理
        # 3. 返回检测结果
        result = self.model.predict(input_data)
        return {
            "state_id": result.state_id,
            "confidence": result.confidence,
            "timestamp": time.time(),
            "metadata": {}
        }
```

### 2. 修改Video Agent
在 `agents/video_agent.py` 中集成检测器:

```python
from core.state_detector import create_detector

class VideoAgent:
    def __init__(self, ...):
        # 创建检测器
        self.detector = create_detector("face_recognition", model_path="path/to/model")
    
    def process_frame(self, frame):
        # 使用检测器检测状态
        state_event = self.detector.detect_state(frame)
        if state_event:
            # 发布状态事件到LangGraph
            self.redis_client.publish(LANGGRAPH_INPUT_CHANNEL, state_event)
```

### 3. 移除模拟按钮
对接完成后,可以在UI中隐藏或移除"婴儿状态模拟"区域。

## 文件清单

### 新增文件
- `config/baby_state_config.py` - 婴儿状态配置模块
- `core/state_detector.py` - 状态检测器抽象接口

### 修改文件
- `core/langgraph_orchestrator.py` - 扩展支持所有状态
- `agents/voice_agent.py` - 增加白噪音播放、状态日志
- `agents/ui_agent.py` - 添加9个模拟按钮

### 未修改文件
- `agents/notification_agent.py` - 推送逻辑无需修改
- `config/settings.py` - 配置无需修改
- `core/redis_client.py` - Redis客户端无需修改

## 技术栈
- **LangGraph**: 状态编排和事件处理
- **Redis**: 事件总线和消息发布订阅
- **TTS**: 文字转语音服务
- **微信公众号API**: 推送通知
- **CustomTkinter**: UI界面

## 开发者备注

1. **模块化设计**: 每个状态的配置独立管理,便于后续调整
2. **可扩展性**: 预留了多种检测器接口,支持人脸识别、声音检测、传感器融合等
3. **兼容性**: 保留了旧的哭泣事件处理逻辑,确保向后兼容
4. **日志追踪**: 所有操作都关联状态ID,便于问题排查

## 联系方式
如有问题,请查看系统日志或联系开发团队。
