# 测试目录说明

所有正式测试资产统一放在本目录，业务代码和工具脚本目录不再混放测试入口。

| 目录 | 用途 | 是否适合自动执行 |
|---|---|---|
| `unit/` | 纯逻辑、映射、状态策略和本地假对象测试 | 是 |
| `integration/` | 本地 HTTP 服务、Redis、远端 API 和讯飞联调 | 部分 |
| `hardware/` | GUI、摄像头、麦克风和实体设备验证 | 否 |
| `smoke/` | 依赖导入和核心对象创建 | 是 |
| `performance/` | 摄像头链路性能与稳定性压力测试 | 人工批准 |
| `simulation/` | Redis 事件和业务流程模拟 | 需要 Redis |
| `manual/` | 人工验收步骤和测试记录模板 | 否 |
| `fakes/` | 跨测试复用的假对象 | 不单独执行 |

## 常用命令

项目根目录执行：

```bash
~/.local/bin/uv run python -m unittest discover -s tests/unit -p "test_*.py"
~/.local/bin/uv run python -m unittest tests.integration.test_remote_video_upload_client
~/.local/bin/uv run python tests/smoke/import_smoke.py
~/.local/bin/uv run python tests/smoke/agent_creation_smoke.py
```

需要外部环境或实体设备的测试：

```bash
~/.local/bin/uv run python tests/integration/system_redis_integration.py
~/.local/bin/uv run python tests/integration/vision_api_live.py
~/.local/bin/uv run python tests/simulation/run_simulation.py
~/.local/bin/uv run python tests/hardware/gui_smoke.py
~/.local/bin/uv run python tests/performance/stress_test.py --mode synthetic --duration 20
```

讯飞联调：

```bash
~/.local/bin/uv run python tests/integration/iflytek_ws_handshake.py
~/.local/bin/uv run python tests/integration/iflytek_dialect_api.py path/to/sample.wav --speach-type sichuan
```

## 自动测试边界

默认自动验证只运行 `unit/`、`smoke/` 和使用本地临时 HTTP 服务的集成测试。

以下测试不得在无人值守时强行执行：

- 会打开 GUI 或摄像头的测试。
- 会占用麦克风或扬声器的测试。
- 会连接生产 Redis 或生产 API 的测试。
- 长时间性能压力测试。
- 可能向数据库写入真实记录的测试。
