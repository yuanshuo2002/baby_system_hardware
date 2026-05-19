# API、AI、队列调度协作规范

日期：2026-05-19

这份文档给后续工厂协作使用。目标是把“AI 识别、后台 API、主程序调度”拆清楚，避免后续为了接接口把代码写成一坨。

## 三层边界

### 网络层：`api_client.py`

只负责 HTTP：

- 封装 `requests`。
- 处理 `Authorization: Bearer <token>`。
- 处理超时、重试、JSON 请求和 JSON 响应。
- 根据 `base_url + path` 调后端。

禁止做这些事：

- 不打开摄像头。
- 不跑 AI 模型。
- 不访问 LangGraph。
- 不判断宝宝状态。
- 不直接操作数据库。

### AI 层：`ai_engine.py`

只负责图片输入和识别输出：

- 输入：一张图片或 OpenCV frame。
- 输出：坐标、置信度、标签。

禁止做这些事：

- 不发 HTTP。
- 不写数据库。
- 不读小程序接口。
- 不启动线程。
- 不关心后端有没有在线。

以后替换模型时，只要保持 `AIEngine.detect(image) -> list[AIDetection]` 这个契约即可。

### 调度层：`api_result_dispatcher.py` + 当前 `app/lifecycle.py`

当前项目的根 `main.py` 只做入口转发，实际生命周期总调度在 `app/lifecycle.py`。为了不重写框架，队列线程放在这里启动和停止。

职责：

- 创建 `queue.Queue`。
- 接收 AI 结果。
- 交给后台发送线程。
- 队列满时丢弃旧压力，不阻塞摄像头和 GUI。

禁止做这些事：

- 不写 AI 模型细节。
- 不拼 SQL。
- 不直接更新 UI。
- 不改 LangGraph 状态判断。

## 数据流

```text
摄像头/视觉识别
    -> VideoAgent 产生稳定 AI 结果
    -> ApiResultDispatcher.enqueue_ai_result()
    -> Queue
    -> 后台发送线程
    -> api_client.post_json("/api/v1/sensor/detect", payload)
    -> 后端 API / 数据库
```

## 配置

`config.json` 中预留：

```json
"backend_api": {
  "base_url": "",
  "token": "",
  "timeout_sec": 5,
  "max_retries": 2,
  "retry_sleep_sec": 0.3,
  "ai_result_endpoint": "/api/v1/sensor/detect",
  "queue_max_size": 64
}
```

也可以用环境变量覆盖：

```bash
BABY_BACKEND_API_BASE_URL=http://127.0.0.1:8000
BABY_BACKEND_API_TOKEN=xxx
BABY_BACKEND_API_TIMEOUT=5
BABY_BACKEND_API_RETRIES=2
```

没有配置 `base_url` 时，队列发送线程不会启动，现有 GUI、摄像头、语音、毫米波都照常运行。

## 新人接入规则

- 写后端请求：只改 `api_client.py` 或调用它，不要在业务代码里散写 `requests.post(...)`。
- 写 AI 模型：只改 `ai_engine.py` 或新增同契约实现，不要在模型里发接口。
- 写调度：只碰 `api_result_dispatcher.py` 或 `app/lifecycle.py` 的启动/停止，不要把线程塞进 LangGraph。
- 写状态决策：继续遵守 `RULES.md`，LangGraph 只做事件、状态、决策、命令输出。

## 当前落地状态

- 已新增 `api_client.py`。
- 已新增 `ai_engine.py`。
- 已新增 `api_result_dispatcher.py`。
- `VideoAgent` 只新增一个结果回调出口。
- `app/lifecycle.py` 负责启动/停止后台 API 发送线程。
- 未配置后端地址时不会发送，避免影响当前树莓派实际测试。
