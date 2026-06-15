# 压力测试 README

本文档用于项目经理独立验证视频/语音相关优化后的稳定性，重点观察摄像头开启后的卡顿、闪退、CPU/内存持续上涨等问题。

## 测试前准备

1. 进入项目根目录：

   ```powershell
   cd D:\BaiduNetdiskDownload\baby_agent_system唤醒对接视觉2.0
   ```

2. 使用项目虚拟环境运行测试，不需要单独激活虚拟环境：

   ```powershell
   .\.venv\Scripts\python.exe tests\performance\stress_test.py --help
   ```

3. 摄像头压力测试会独占摄像头。运行 `--mode camera` 前，请先关闭正在使用摄像头的主程序、会议软件、浏览器页面等。

## 快速冒烟测试

先跑 1 分钟合成视频流，确认测试脚本和视频处理链路能正常工作。当前默认按边缘设备优化为 20 FPS 预览、10 FPS 人脸检测：

```powershell
.\.venv\Scripts\python.exe tests\performance\stress_test.py --mode synthetic --duration 60 --process-video-agent --realtime --fps 20
```

通过标准：

- 命令退出码为 `0`。
- 输出 JSON 中 `fps` 接近 `20`。
- `frame_ms_p95` 小于 `120`。
- `slow_ratio` 小于 `0.1`。

## 摄像头压力测试

### 1. 摄像头基础读取

只测试摄像头读取和基础颜色转换，不跑 `VideoAgent.process_frame`：

```powershell
.\.venv\Scripts\python.exe tests\performance\stress_test.py --mode camera --duration 300 --realtime --fps 15
```

### 2. 摄像头 + 视频 Agent 处理

这是最接近主程序摄像头预览压力的测试：

```powershell
.\.venv\Scripts\python.exe tests\performance\stress_test.py --mode camera --duration 300 --process-video-agent --realtime --fps 15
```

RK3576 或 8GB 内存边缘板建议使用 20 FPS：

```powershell
.\.venv\Scripts\python.exe tests\performance\stress_test.py --mode camera --duration 300 --process-video-agent --realtime --fps 20
```

建议至少跑 5 分钟；如果要验证长期稳定性，跑 30 到 60 分钟：

```powershell
.\.venv\Scripts\python.exe tests\performance\stress_test.py --mode camera --duration 3600 --process-video-agent --realtime --fps 15
```

## 输出字段说明

测试结束会输出 JSON：

```json
{
  "frames": 200,
  "duration_sec": 10.266,
  "fps": 19.48,
  "open_ms": 586.96,
  "frame_ms_avg": 0.523,
  "frame_ms_p95": 0.568,
  "frame_ms_p99": 15.69,
  "frame_ms_max": 32.619,
  "slow_threshold_ms": 120.0,
  "slow_frames": 0,
  "slow_ratio": 0.0,
  "mode": "camera",
  "process_video_agent": true,
  "target_fps": 20,
  "realtime": true
}
```

重点看这些字段：

- `fps`：实际帧率。目标 20 FPS 时，建议不低于 18；目标 15 FPS 时，建议不低于 13.5。
- `open_ms`：摄像头打开耗时。偶发偏高可以接受，持续很高需要检查摄像头驱动或占用。
- `frame_ms_p95`：95% 帧处理耗时。建议小于 `slow_threshold_ms`，默认 120ms。
- `slow_ratio`：慢帧比例。建议小于 0.1，越低越好。

脚本退出码：

- `0`：通过。
- `2`：慢帧比例或 P95 超过阈值。
- 其他：摄像头打开失败、依赖异常或运行错误。

## 主程序联动观察

压测脚本通过后，再运行主程序做真实联动观察：

```powershell
.\.venv\Scripts\python.exe main.py
```

建议操作顺序：

1. 启动程序后等待 1 分钟，不开摄像头，观察是否稳定。
2. 开启摄像头监控，连续运行 10 分钟。
3. 同时开启语音监听，只说非唤醒词的普通话，观察是否不会频繁识别和回复。
4. 说唤醒词加指令，例如“小宝助手，播放音乐”，确认能正常响应。
5. 打开 Windows 任务管理器，记录 Python 进程 CPU 和内存。内存不应持续无上限上涨。

## 边缘设备参数

当前 `config.json` 的视频参数位于 `vision_api`：

- `preview_fps`: 20，摄像头预览目标帧率。
- `preview_face_detect_fps`: 10，人脸检测目标频率；检测在线程中异步执行，不阻塞预览。
- `face_confidence_threshold`: 0.6，本地人脸检测阈值；手机屏幕、侧脸、弱光场景通常需要低于原来的 0.9。
- `action_recognition_without_face`: true，动作识别不再依赖人脸检测；背对、侧身、手机屏幕图片也会按识别间隔送后端分析。
- `recognition_interval_sec`: 2.0，动作识别接口最短触发间隔。
- `state_transition_confirmations`: 2，普通新状态需要连续确认 2 次才触发，降低误触。
- `sleep_to_happy_confirmations`: 4，睡眠状态下短暂笑一下不会切到高兴玩耍，必须连续多次稳定确认。
- `sleep_to_wake_confirmations`: 3，睡眠到刚睡醒需要更稳的确认，避免睁眼一下又睡回去时误触发。
- `danger_action_confirmations` / `crying_confirmations`: 1，危险动作和哭闹保持快速触发。
- `action_api_timeout_sec`: 12，动作识别请求超时，避免网络异常时线程长时间占用。
- `record_fps`: 10，事件录像采样帧率。
- `record_frame_max_width`: 480，事件录像缓冲会降采样，避免内存暴涨。
- `unknown_person_alert_text`: 检测到未知人员啦。
- `unknown_person_alert_cooldown_sec`: 90，未知人员语音提醒冷却时间；正常使用时不会一直响。
- `unknown_person_alert_min_confirmations`: 1，默认首次识别即提醒；如果现场误报多，可改成 2。

如果移植到算力较弱的传统树莓派，可以先改为：

```json
{
  "preview_fps": 15,
  "preview_face_detect_fps": 5,
  "face_confidence_threshold": 0.6,
  "action_recognition_without_face": true,
  "recognition_interval_sec": 3.0,
  "state_transition_confirmations": 2,
  "sleep_to_happy_confirmations": 4,
  "sleep_to_wake_confirmations": 3,
  "danger_action_confirmations": 1,
  "crying_confirmations": 1,
  "record_fps": 8,
  "record_frame_max_width": 480,
  "unknown_person_alert_cooldown_sec": 120,
  "unknown_person_alert_min_confirmations": 1
}
```

如果使用图中 RK3576 8GB/6TOPS 板卡，可以先保持当前 20 FPS 配置。注意：当前代码使用 OpenCV CPU DNN，人脸检测不会自动调用 RK3576 NPU；要使用 NPU 需要后续把模型转成 RKNN 并接入 RKNN Runtime。

## 语音指令回归

当前保留并已解析通过的语音控制命令：

- 播放音乐
- 播放睡眠音乐 / 播放睡眠第一首 / 来点哄睡音乐
- 播放学习音乐 / 播放学习第一首
- 下一首 / 切下一首 / 换一首 / 切歌
- 上一首 / 切上一首
- 暂停 / 暂停一下
- 继续播放
- 停止播放 / 别播了
- 讲个故事

其中本地音乐资源现状：

- `sleep`：有 1 首本地音乐。
- `learn`：有 1 首本地音乐。
- `play`：当前没有本地音乐，只有占位在线地址；如果要稳定播放“玩耍音乐”，需要补本地文件或可用云端地址。

## 测试记录模板

```text
测试人：
测试时间：
机器型号：
摄像头型号：
测试命令：
运行时长：
是否通过：
输出 JSON：
CPU 峰值：
内存起始/结束：
是否闪退：
是否明显卡顿：
备注：
```

## 当前参考结果

开发机在 2026-05-08 的 10 秒摄像头 + VideoAgent 测试结果为：

- `fps`: 19.48
- `frame_ms_p95`: 0.568ms
- `slow_ratio`: 0.0
- 结论：短时摄像头链路通过，建议继续按上面的 5 分钟和 60 分钟流程做长稳验证。
