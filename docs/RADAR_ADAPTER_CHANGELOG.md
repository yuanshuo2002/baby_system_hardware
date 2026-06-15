# 毫米波适配器结构变更说明

## 结构变更说明

- 修改模块：`adapters/radar_api`、`core/external_api_services.py`、`config.json`。
- 新增适配器：`adapters/radar_api/client.py`，负责毫米波 HTTP API 轮询、最近数据快照、启动/停止和退避。
- 删除重复实现：`core/radar_data_client.py`。毫米波接口属于外设/API 适配器，不再放在核心层。
- State 字段变化：无。
- 新增状态：无。
- 对旧状态影响：无。当前毫米波数据只作为独立快照进入 UI 展示，还未参与 LangGraph 状态判断。
- 副作用位置：HTTP 请求和后台线程只在 `RadarDataClient` 适配器内；生命周期由 `ExternalApiServices` 启动/停止。
- Redis 通道变化：无。
- Agent 生命周期变化：无。
- UI 边界：UI 继续通过 `get_last_data()` 读取快照，不直接请求毫米波 API。
- 验证命令：
  - `uv run python -m py_compile adapters/radar_api/client.py core/external_api_services.py`
  - `uv run python -m unittest tests.unit.test_radar_api_client`
  - `uv run python scripts/radar_startup_check.py --duration 2 --request-timeout 2`
  - `uv run python tests/smoke/import_smoke.py`
  - `uv run python scripts/linux_env_check.py`
