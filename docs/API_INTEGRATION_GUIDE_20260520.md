# 外部 API 接入规范

更新日期：2026-05-20

这份文档用于后续继续接入 APIfox、后端、小程序、数据库接口时统一写法，避免把接口调用散落到 UI、Agent 或 LangGraph 节点里。

## 核心边界

- LangGraph 只负责事件、状态、决策和命令流转，不直接调用 HTTP API。
- UI 只负责展示和用户操作，不直接写数据库接口。
- Agent 只做业务入口和命令处理，不把 `requests.post` 写进业务主循环。
- `adapters/*` 放外部协议适配，比如 HTTP、串口、第三方 SDK。
- `core/external_api_services.py` 只负责把各个 adapter 装配进系统生命周期。
- 新 API 必须有配置开关、超时、失败日志节流，不能让网络请求拖慢摄像头、雷达、语音线程。

## 推荐接入流程

1. 在 `config.json` 增加对应配置：
   - `enabled` 或独立开关。
   - `api_url` 或明确的业务 URL 名称。
   - `timeout_sec`。
   - `interval_sec` 或触发条件。
   - 必要的业务参数，例如 `deviceid`。

2. 在 `adapters/` 下创建对应模块：
   - 通用 HTTP 调用使用 `adapters.external_api.ExternalApiClientFactory`。
   - 业务字段转换写成独立 mapper。
   - 长时间运行或高频上传写成 worker，业务线程只提交数据，不等待 HTTP。

3. 在 `core/external_api_services.py` 装配：
   - 创建 endpoint。
   - 创建 mapper/worker。
   - 在 `start_monitors()` 启动。
   - 在 `stop_monitors()` 停止。
   - 在回调里只做转发和 submit。

4. 加测试：
   - 使用 fake session，不直接依赖真实后端。
   - 测 mapper 字段是否和 APIfox 文档一致。
   - 测 worker 不重复上传同一份数据。

## 禁止写法

不要在这些地方直接写外部 API 调用：

```python
# 禁止：LangGraph 节点里直接访问外部服务
requests.post("http://...", json=payload)

# 禁止：UI 更新函数里顺手写数据库
def update_xxx_ui(...):
    requests.post(...)

# 禁止：串口/摄像头采集线程里同步等待 HTTP
def on_frame(...):
    requests.post(..., timeout=30)
```

## 当前示例：毫米波雷达上传

当前已接入 APIfox 的毫米波传感器数据添加接口：

```text
POST http://223.247.96.246:30006/api/r60abd1/add
```

配置位置：

```json
"radar": {
  "upload_enabled": true,
  "upload_url": "http://223.247.96.246:30006/api/r60abd1/add",
  "upload_deviceid": "R60ABD2",
  "upload_interval_sec": 5.0,
  "upload_timeout_sec": 5.0
}
```

代码位置：

- `adapters/external_api/client.py`：通用 HTTP endpoint/factory。
- `adapters/radar_api/uploader.py`：毫米波 payload mapper 和后台上传 worker。
- `core/external_api_services.py`：系统启动/停止时装配和回收。

## 当前示例：视频文件上传

当前已接入本地录制视频到远程视频上传接口：

```text
POST http://223.247.96.246:8123/api/v1/video/upload?device_id=R60ABD2
Content-Type: multipart/form-data
field: file
```

配置位置：

```json
"vision_api": {
  "video_upload_enabled": true,
  "video_upload_url": "http://223.247.96.246:8123/api/v1/video/upload",
  "video_upload_device_id": "R60ABD2",
  "video_upload_timeout_sec": 30.0,
  "periodic_video_upload_enabled": true,
  "periodic_video_upload_interval_sec": 4.0,
  "periodic_video_upload_fps": 3,
  "periodic_video_upload_frame_max_width": 360,
  "periodic_video_upload_dir": "cache/video_uploads"
}
```

代码位置：

- `adapters/video_api/remote_video_client.py`：只负责 video/upload 的 query 参数校验、multipart file 字段、异步 POST、超时和错误处理。
- `services/vision/face_recognition.py`：只把 `VideoRecorder.save_video()` 生成的本地文件路径交给封装 client，不直接写 multipart/HTTP 细节。
- `services/vision/periodic_video_uploader.py`：在摄像头预览帧流中按 4 秒切片保存短视频，并复用同一个封装 client 上传；它不依赖视觉识别结果，也不进入 LangGraph。
- `tests/test_remote_video_upload_client.py`：验证 query `device_id` 和 body `file` 字段，避免出现 `body.file missing` 的 422。
- `tests/test_periodic_video_uploader.py`：验证定时切片上传不会保留本地临时文件，禁用时不会上传。

后续新增 API 时，优先照这个结构补一个独立 adapter，不要改大函数，不要把接口调用塞进已有业务线程。
