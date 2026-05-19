# 2026-05-18 摄像头 Linux 适配记录

## 2026-05-19 旧摄像头入口清理

- `CameraOpenConfig` 移除 `camera_index` 字段，运行链路统一使用 `camera_device`、`camera_candidates` 和 Linux 自动发现。
- `scripts/camera_hardware_profile.py` 不再兜底打开 `/dev/video0`，没有配置或自动发现不到设备时直接报错，避免误打开 metadata/不可用节点。
- `tests/stress_test.py` 移除 `--camera-index`，压力测试不再绕过摄像头适配层。
- `config.json` 把 `camera_device` 改为 `auto`、清空固定候选设备；USB 摄像头断开重枚举后可以重新发现当前节点，不再长期卡住旧的 `/dev/video65`。
- 保持 UI、VideoAgent、LangGraph、Redis 边界不变。

目标：把 Linux 下的摄像头设备选择、V4L2 过滤、性能参数放进独立服务，避免 UI 直接硬编码 `cv2.VideoCapture(0)`。

本次原因：
- 当前设备上的 `/dev/video0` 不是可用采集口。
- USB Camera 的真正采集口是 `/dev/video65`。
- `/dev/video66` 是 metadata 设备，不能当画面采集口。
- RKISP 的 `/dev/video31` 是 multiplanar 设备，不适合当前 OpenCV 预览链路直接打开。

改动：
- 新增 `services/vision/camera_device.py`，专门负责摄像头配置、候选设备发现、V4L2 能力过滤和 OpenCV 打开。
- `agents/ui_agent.py` 只调用 `open_camera_capture()`，不再写 Linux 设备探测细节。
- `scripts/linux_env_check.py` 改为复用摄像头服务做诊断。
- 新增 `scripts/camera_probe.py`，用于远端硬件读帧和 FPS 验证。
- 新增 `tests/test_camera_device.py`，覆盖配置解析、V4L2 设备列表解析和 metadata/multiplanar 过滤。
- `config.json` 指定 `camera_device=/dev/video65`，预览帧率降到 `10fps`，缓冲保持 `1`，减少树莓派端堆帧和卡顿风险。

边界：
- LangGraph 未修改。
- State 未修改。
- Redis 通道未修改。
- VideoAgent 识别逻辑未修改。
- UI 只保留显示和调用入口，不承担 Linux 摄像头适配逻辑。

## 2026-05-18 开启监控后死机降载

现象：
- GUI 能启动。
- 点击“开始监控”后，摄像头能打开 `/dev/video65`。
- 日志最后停在摄像头打开和 `VideoAgent API响应` 附近，系统无 OOM/内核错误记录。

判断：
- 不是 `/dev/video65` 打不开。
- 风险点是预览帧、动作识别 API、人脸预览检测、文字叠加、UI 刷新同时跑。
- 原配置 `recognition_interval_sec=0.0`，等于摄像头每帧都可以尝试发动作识别请求；这在 Windows 机器上可能扛得住，在树莓派端风险很高。

改动：
- `VideoAgent.process_frame()` 增加 `preview_processing_fps` 节流。预览可以继续刷新，但重处理/API 调度按配置降频。
- `preview_face_detection_enabled=false` 时，不再为预览画面启动额外人脸检测线程。
- `config.json` 把预览降到 `3fps`，重处理降到 `1fps`。
- `recognition_interval_sec` 从 `0.0` 调整为 `6.0`，动作识别请求最短 6 秒一次。
- 动作识别上传图像降到 `api_frame_max_width=480`、`api_jpeg_quality=60`，减小编码和网络压力。
- 录制缓存降到 `record_fps=3`、`record_frame_max_width=360`，减少内存和写视频压力。
- `CameraOpenConfig` 不再默认追加 `/dev/video0`，避免 Linux 默认配置里继续尝试旧设备。
- `services/vision/__init__.py` 改为懒加载，导入摄像头适配层时不顺手加载人脸识别等重模块。
- `tests/stress_test.py` 改为复用摄像头适配层，不再直接 `cv2.VideoCapture(0)`。

边界：
- 不改 LangGraph。
- 不改 State。
- 不改 Redis 通道。
- 不改 GUI 布局。
- 不删除动作识别能力，只降低树莓派端触发频率和单次处理负载。
# 2026-05-18 摄像头硬件加速与 FPS 排查

结论：
- 当前远端硬件不是物理树莓派，`/proc/device-tree/model` 返回 `pro-rk3576`，所以树莓派专用 `rpicam/libcamera` 路径不能直接启用。
- 设备上存在 Rockchip 硬件能力：`/dev/mpp_service`、`/dev/rga`、`/dev/dri/renderD128`，并且 GStreamer 有 `rockchipmpp` 插件。
- 当前 Python 使用的 OpenCV 构建是 `v4l/v4l2: YES`、`GStreamer: NO`，因此主程序不会自动走 Rockchip MPP/RGA，摄像头预览仍是 V4L2 + CPU/NEON 解码。
- `/dev/video65` 是 USB UVC 摄像头的可用采集口，`/dev/video66` 是 metadata，不作为画面输入。

15/20fps 检查：
- V4L2 底层可以协商 `640x480 MJPG 15fps/20fps`。
- OpenCV `read()` 会包含 MJPG 解码和帧转换，20fps 请求下实测约 10fps；这说明瓶颈在应用层读帧/解码/识别链路，不是摄像头完全不支持。
- 主程序默认仍保持 `preview_fps=3`，因为之前死机风险来自 GUI、API 识别、人脸预览检测、录制缓存同时运行，不是单纯摄像头打开失败。

自动曝光与亮度保护：
- 当前摄像头处于 `auto_exposure=3` 自动曝光，`brightness=0`，`backlight_compensation=1`，`power_line_frequency=1`。
- 临时切到手动曝光 `auto_exposure=1, exposure_time_absolute=166` 后，OpenCV 20fps 读帧没有明显提升，因此“只能安全跑 3fps”主要不是自动曝光拖慢，而是整条识别链路负载控制。
- 默认不把手动曝光写死进主程序，避免光线变化时画面过暗或过曝。

改动：
- 新增 `services/vision/camera_controls.py`，只负责 V4L2 控制读取/设置/恢复，保持硬件控制与 UI/Agent 解耦。
- 新增 `scripts/camera_hardware_profile.py`，用于非 GUI 环境下检查板卡、硬件加速通道、V4L2 流能力、OpenCV read/grab 吞吐和曝光影响。
- 这个脚本不启动 GUI、不调用识别 API、不改 LangGraph/State/Redis。

## 2026-05-19 预览清晰度和 FPS 均衡档

现象：
- 旧保护配置是 `640x480@3fps`，能稳，但预览容易显得糊，尤其在桌面窗口里被放大时更明显。
- 摄像头硬件 MJPG 支持更高分辨率；OpenCV 当前瓶颈主要在 V4L2 读帧/CPU 解码，不是识别 API。

测试：
- `1280x720@15fps` 非 GUI 压力测试通过，实际约 `7.48 FPS`，慢帧 `0`。
- `800x600` 和 `1280x720` 在当前 OpenCV 链路下吞吐接近，选择 `1280x720` 可以更明显改善预览清晰度。

改动：
- `config.json` 将摄像头预览采集从 `640x480@3fps` 调整为 `1280x720@15fps`。
- 保留 `preview_processing_fps=1`、`recognition_interval_sec=6.0`、`api_frame_max_width=480`，只提高预览输入质量，不放大识别 API 压力。

边界：
- 不改 LangGraph。
- 不改 State。
- 不改 Redis。
- 不把摄像头性能策略写进 UI 业务逻辑。

## 2026-05-19 异步摄像头采集服务

目标：
- 避免 `cap.read()` 阻塞 UI 预览循环。
- 避免识别或渲染跟不上时堆积帧，导致内存上涨或延迟越来越大。

改动：
- 新增 `services/vision/camera_stream.py`，提供 `LatestFrameVideoStream`。
- 摄像头采集独立线程只保留“最新一帧”，不会建立无限队列。
- UI 预览线程只从 `LatestFrameVideoStream.read()` 拿最新帧，再交给 `VideoAgent.process_frame()`。
- `VideoAgent` 原有识别节流继续生效，识别慢时不影响底层采集持续刷新最新帧。
- 新增 `tests/test_camera_stream.py`，验证异步流只保留最新帧并能正确释放资源。

边界：
- 不改 LangGraph。
- 不改 State。
- 不改 Redis。
- 不把硬件读取、识别节流、UI 刷新揉成一个大函数。

验证：
- `scripts/camera_stream_probe.py --device /dev/video65 --width 1280 --height 720 --fps 15 --display-fps 15 --duration 8 --process-video-agent`
- 异步采集约 `7.35 FPS`，UI 消费循环约 `14.71 FPS`，读帧失败 `0`。
- 对照直读压力测试约 `7.49 FPS`，说明真实新帧上限仍受当前 OpenCV/V4L2 链路限制，但 UI 线程不再被摄像头 I/O 阻塞。
- `scripts/ui_async_camera_smoke.py` 自动化 GUI 短测通过：预览约 `12.3-13.8 FPS`，采集约 `7.5 FPS`，慢帧 `0-1 次/10s`，程序正常清理退出。
