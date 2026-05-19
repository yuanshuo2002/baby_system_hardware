# 后端 API 接入层说明

日期：2026-05-19

这次新增的是独立的后端 HTTP 接入层，目标是承接小程序 API 联调，不把后端接口、数据库访问、认证逻辑塞进 LangGraph、摄像头、语音或 GUI 线程里。

接口数量严格按《后端API接口清单（共82个接口）》注册，不额外注册详细接口文档中的别名路径。

## 分层

- `api_server/main.py`：API 服务入口，负责创建 aiohttp Web 应用。
- `api_server/routes.py`：路由和业务入口，覆盖接口表里的主要小程序路径。
- `api_server/database.py`：数据库访问边界，只认白名单表和字段，避免路由层拼散乱 SQL。
- `api_server/auth.py`：密码哈希和轻量签名 token。
- `api_server/specs.py`：接口路径清单，方便后续对照 Excel 补齐业务。

## 启动

沿用项目当前的 uv 启动方式：

```bash
cd '/home/rpdzkj/babyagent/baby_agent_system唤醒对接视觉2.0/baby_agent_system唤醒对接视觉2.0'
~/.local/bin/uv run python scripts/run_api_server.py
```

数据库和端口仍从 `.env` 或环境变量读取：

```bash
BABY_API_DATABASE_URL='mysql+pymysql://user:password@host:3306/database'
BABY_API_JWT_SECRET='replace-with-a-long-random-secret'
BABY_API_HOST='0.0.0.0'
BABY_API_PORT='8000'
```

当前项目依赖里已经有 `aiohttp`，所以 API 服务不额外引入 FastAPI，避免树莓派环境继续膨胀。

如果要直连 MySQL，需要环境里安装 `PyMySQL`。未配置数据库时，路由仍能启动，`/api/v1/system/health` 会明确返回数据库未配置，涉及落库的接口会返回 `database_not_configured`。

## 当前状态

- 已注册 82 个小程序总表路径，不额外增加接口数量。
- 已经真实落库/查询的方向：用户、家庭、宝宝、设备、传感器、事件、作息、里程碑、周报、灯光、屏幕、父母音色、对话历史。
- 暂时只做路由占位的方向：WiFi 配网、上传文件、互动内容库、温馨瞬间分享下载、学习推荐、真实云同步 worker。
- 后续接小程序时，优先按接口调用失败日志，把占位接口逐个补成真实业务。

## 架构边界

- LangGraph 仍只做事件、状态、决策、命令输出。
- 设备采集线程仍在 `services/` 和 `agents/` 内运行。
- API 层只通过数据库或后续明确的服务适配器交互，不直接操作 UI、摄像头、麦克风。
