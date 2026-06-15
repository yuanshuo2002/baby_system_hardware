# 智能婴儿监护系统 (Baby Agent System)

基于 LangGraph、Redis Pub/Sub、视觉识别、语音交互和音乐播放的智能婴儿监护系统。系统支持 9 种婴儿状态识别、随机台词播报、情景化背景音、主动语音音乐控制、异常通知和树莓派 Ubuntu 适配。

## 分支协作

当前树莓派适配分支：

```bash
feature/raspberry-pi-adaptation
```

同事首次参与协作：

```bash
git clone <仓库地址>
cd <项目目录>
git fetch origin
git checkout -b feature/raspberry-pi-adaptation origin/feature/raspberry-pi-adaptation
```

已有项目时切换分支：

```bash
git fetch origin
git checkout feature/raspberry-pi-adaptation
git pull
```

提交修改：

```bash
git add .
git commit -m "fix: 描述本次修改"
git push
```

## 启动方式

### Windows 开发环境

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

如果已经安装过依赖，直接运行：

```powershell
.\.venv\Scripts\python.exe main.py
```

### Ubuntu / 树莓派

首次安装：

```bash
bash setup.sh
```

启动主程序：

```bash
./run_raspberry_pi.sh
```

如果没有执行权限：

```bash
chmod +x run_raspberry_pi.sh
./run_raspberry_pi.sh
```

也可以直接启动：

```bash
.venv/bin/python main.py
```

树莓派音频检查：

```bash
aplay -l
speaker-test -t wav -c 2
```

### Redis 说明

系统优先使用本机 Redis：

```bash
redis-server
```

如果 Redis 不可用，程序会自动退回本地内存 Pub/Sub。内存模式只适合同一进程内调试，不适合多进程或多设备协作。

## 数据和资源存放地址

### 系统配置

- `config.json`：主配置文件，包含 ASR、TTS、LLM、音乐、视觉 API、雷达 API 等接口地址。
- `.env`：本地私密配置文件，用于存放 API Key。不要提交到公开仓库。
- `config/settings.py`：Redis 频道、默认路径等基础常量。

### 9 种状态台词

- `config/dialogues_config.json`：9 种婴儿状态的总配置，包含 `environment.audio` 和 `environment.tts_params`。
- `config/dialogues_deep_sleep.json`：熟睡台词。
- `config/dialogues_side_tummy_sleep.json`：侧睡趴睡台词。
- `config/dialogues_just_wake_up.json`：刚睡醒台词。
- `config/dialogues_sit_up.json`：坐起台词。
- `config/dialogues_roll_over.json`：翻身台词。
- `config/dialogues_stand_up.json`：站立台词。
- `config/dialogues_happy_play.json`：高兴玩耍台词。
- `config/dialogues_crying.json`：哭闹台词。
- `config/dialogues_danger_action.json`：危险动作台词。

修改台词时，优先修改对应的单独 JSON 文件。每个状态建议保留 10 条以上台词，系统会随机读取并避免短时间重复。

### 被动情景音频

放在：

```text
soothing_audio/
```

当前约定文件：

- `soothing_audio/white_noise_sleep.wav`：熟睡白噪音。
- `soothing_audio/soothing_music.wav`：高兴玩耍或默认安抚音乐。
- `soothing_audio/calm_white_noise.wav`：哭闹安抚白噪音，可后续添加。
- `soothing_audio/danger_alarm.wav`：危险动作提示音，可后续添加。
- `soothing_audio/parent_voice.wav`：父母录音，可后续添加。

对应关系在 `config/dialogues_config.json` 的 `environment.audio.file_path` 中配置。

示例：

```json
"environment": {
  "audio": {
    "type": "music",
    "file_path": "soothing_audio/soothing_music.wav",
    "loop": true,
    "volume": 0.45
  },
  "tts_params": {
    "volume": 0.72,
    "speed": 1.08,
    "emotion": "cheerful",
    "style": "bright",
    "pitch": "normal"
  }
}
```

注意：如果新增的 `.wav` 不是标准 PCM 格式，系统会自动转换并缓存到 `cache/scene_audio/`。

### 主动音乐库

放在：

```text
music/
├── sleep/   # 睡眠音乐
├── play/    # 玩耍音乐
└── learn/   # 学习音乐
```

用户可以通过音乐管理界面导入，也可以直接复制音乐文件到对应目录。音乐索引和云端音乐配置在：

```text
music_manifest.json
```

主动播放优先级高于被动播放。用户语音主动播放、切歌、播放云端音乐时，会挂起状态触发的被动背景音；用户说“停止播放”后，后续状态识别才会重新触发被动情景音。

### 唤醒词

- `config/wake_words.json`：唤醒词配置。

### 缓存和临时文件

- `cache/scene_audio/`：被动情景音频自动转码缓存。
- `cache/music_audio/`：主动音乐 pygame 兜底转码缓存。
- `cache/audio/`：TTS 音频缓存。

缓存可以删除，程序会按需重新生成。

## 主要目录结构

```text
agents/
  ui_agent.py              # GUI 主界面
  video_agent.py           # 摄像头、视觉识别、报警音
  voice_agent.py           # TTS、被动情景音、状态安抚
  notification_agent.py    # 通知推送
core/
  langgraph_orchestrator.py # LangGraph 状态决策
  redis_client.py           # Redis / 内存 Pub/Sub
  local_tts.py              # 本地 TTS 兜底
config/
  dialogues_config.json     # 状态、台词、环境音和 TTS 参数总配置
  scene_environment.py      # 情景环境调度函数
scripts/
  human_voice_command.py    # 语音听写、主动音乐控制、故事生成
  music_manager_ui.py       # 本地音乐管理界面
soothing_audio/             # 被动情景音效
music/                      # 主动播放音乐库
main.py                     # 主程序入口
setup.sh                    # Ubuntu / 树莓派安装脚本
run_raspberry_pi.sh         # 树莓派启动脚本
```

## 常用验证命令

语法检查：

```bash
python -m py_compile main.py agents/voice_agent.py agents/video_agent.py core/langgraph_orchestrator.py
```

导入测试：

```bash
python tests/smoke/import_smoke.py
```

模拟测试：

```bash
python tests/simulation/run_simulation.py
```

GUI 测试：

```bash
python tests/hardware/gui_smoke.py
```

完整测试分类和运行方式见 `tests/README.md`。

## 协作修改建议

- 改台词：优先改 `config/dialogues_*.json`。
- 改某个状态是否播放背景音：改 `config/dialogues_config.json` 的 `environment.audio`。
- 改某个状态的语气、音量、语速：改 `environment.tts_params`。
- 加被动音效：把文件放到 `soothing_audio/`，再更新 `dialogues_config.json`。
- 加主动音乐：把文件放到 `music/sleep`、`music/play` 或 `music/learn`。
- 改语音指令识别：看 `scripts/human_voice_command.py`。
- 改状态决策、防抖、通知和音频命令：看 `core/langgraph_orchestrator.py`。

修改完成后建议先本地运行 `py_compile`，再启动 `main.py` 或 `run_raspberry_pi.sh` 做一次模拟状态验证。
