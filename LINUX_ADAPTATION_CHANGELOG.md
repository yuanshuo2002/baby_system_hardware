# Linux/树莓派适配修改日志

本文记录相对 Windows 原版代码的 Linux 部署适配改动，方便后续回溯和测试。

## 2026-04-27

### 1. 启动脚本增加图形环境检查

- 修改文件：`run.sh`
- 原版问题：从 SSH、Cursor 远程终端或 tty 启动时没有 `DISPLAY/WAYLAND_DISPLAY`，Tkinter 会直接报 `_tkinter.TclError: no display name and no $DISPLAY environment variable`。
- 修改内容：启动前检查图形显示环境；没有显示环境时输出中文说明并退出，避免报 Python 堆栈。
- 测试方法：
  - 在无图形终端执行 `./run.sh`，应看到“未检测到图形显示环境”的提示。
  - 在树莓派桌面终端执行 `./run.sh`，应继续进入 Redis 和 Python 启动流程。

### 2. 语音 TTS 音色配置补齐和容错

- 修改文件：`config.json`、`agents/voice_agent.py`
- 原版问题：`IntegratedVoiceAssistant` 直接读取 `self.tts_config["voice"]`，但 `config.json` 的 `tts` 节没有 `voice` 字段，点击“开始监控”启动语音助手时可能触发 `KeyError: 'voice'`。
- 修改内容：
  - 在 `config.json` 的 `tts` 中新增 `"voice": "001"`。
  - 代码改为 `self.tts_config.get("voice", "001")`，配置遗漏时默认使用 `001`。
- 测试方法：
  - 执行 `.venv/bin/python -c "from agents.voice_agent import IntegratedVoiceAssistant"` 验证导入。
  - GUI 中点击“开始监控”，观察日志不再出现 `KeyError: 'voice'`。

### 3. 音频启动文案改为跨平台描述

- 修改文件：`main.py`
- 原版问题：日志写着 `PvRecorder/WASAPI`，其中 WASAPI 是 Windows 音频栈，在 Linux 上容易误导排查。
- 修改内容：改为 `PvRecorder/系统默认音频设备`。
- 测试方法：点击“开始监控”，确认日志显示新的跨平台文案。

### 4. 摄像头打开失败时增加提示和状态回退

- 修改文件：`agents/ui_agent.py`
- 原版问题：Linux 上如果 `/dev/video0` 不存在、权限不足或摄像头编号不是 0，代码仍会继续进入监控状态，用户只看到画面不更新。
- 修改内容：
  - `cv2.VideoCapture(0)` 后检查 `isOpened()`。
  - 打开失败时写入 UI 日志，释放资源，按钮恢复为“开始监控”，视频区域显示错误提示。
  - 读取帧失败时写入 UI 日志。
- 测试方法：
  - 正常插入摄像头后点击“开始监控”，画面应显示。
  - 拔掉摄像头或占用 `/dev/video0` 后点击“开始监控”，应看到明确错误提示。

### 5. requirements 清理和 Linux 漏依赖补充

- 修改文件：`requirements.txt`
- 原版问题：
  - `asyncio`、`pathlib` 是 Python 标准库，不应作为 pip 依赖。
  - `core/radar_data_client.py` 使用 `dateutil.parser`，但原依赖清单没有显式列出。
- 修改内容：
  - 删除 `asyncio` 和 `pathlib`。
  - 新增 `python-dateutil>=2.8.0`。
- 测试方法：
  - 在干净虚拟环境执行 `pip install -r requirements.txt`。
  - 执行 `.venv/bin/python tests/smoke/import_smoke.py` 和 `.venv/bin/python tests/smoke/agent_creation_smoke.py`。

## 仍需按机器环境确认

- 桌面显示：GUI 必须在树莓派桌面终端运行，远程无显示终端不能直接打开窗口。
- 麦克风设备：如默认 `pv_device_index=-1` 选错设备，需要在 `config.json` 的 `voice` 节增加 `pv_device_index` 并按设备列表调整。
- 中文字体：Linux 默认可能没有 `Microsoft YaHei` 或 `simhei.ttf`，如出现中文方块，需安装中文字体或改字体路径。
- 外部 API：视觉、ASR、TTS、LLM、雷达接口均依赖公网地址，需要单独测试网络连通性。
