# BabyAgent Loop Engineering 技术实施指南

> 更新日期：2026-06-15  
> 适用项目：BabyAgent Linux 硬件端  
> 约束文件：项目根目录 `RULES.md`

## 一、实施目标

在不重构现有业务框架的前提下，为 BabyAgent 建立一个轻量 Harness，使开发任务可以按以下流程执行：

```text
读取任务契约
→ 检查工作区
→ 建立检查点
→ 执行允许的修改
→ 运行分级验证
→ 收集证据
→ 判断是否满足验收条件
→ 修复或停止
```

第一版只支持软件层自动闭环。摄像头、音频、毫米波、GUI、系统安装和生产 API 必须经过人工批准。

## 二、必须遵守的架构边界

任何 Harness 或 Loop 代码都不能破坏现有分层：

- `main.py`：只负责程序入口。
- `app/container.py`：只创建对象和注入依赖。
- `app/lifecycle.py`：只负责启动、停止和资源回收。
- `adapters/*`：负责外部 API、串口、文件和设备协议。
- `services/*`：负责可复用能力。
- `agents/*`：负责 Agent 业务入口。
- `core/langgraph_orchestrator.py`：只负责事件决策和图编排。
- `scripts/harness/*`：只负责开发验证，不进入业务运行链路。

禁止：

- Harness 直接修改运行中的 LangGraph State。
- Harness 在摄像头读取线程中执行测试控制。
- Harness 绕过 lifecycle 强制结束业务线程。
- Harness 把测试结果写入业务 Redis 通道。
- 为测试再复制一套业务实现。

## 三、建议目录

```text
harness/
  README.md
  policies/
    command_allowlist.json
    execution_levels.json
    resource_limits.json
  task_specs/
    example_api_mapping.json
  fixtures/
    radar/
    vision/
    audio/
    api/

scripts/harness/
  run_checks.py
  validate_task_spec.py
  collect_evidence.py
  resource_guard.py
  hardware_smoke.py

artifacts/harness_runs/
  <run_id>/
    task.json
    summary.json
    commands.jsonl
    tests.log
    resources.jsonl
    git_status.txt
    patch.diff
```

`artifacts/harness_runs/` 应加入 `.gitignore`，避免运行证据污染源码。

## 四、执行等级

### 4.1 safe

默认等级，可以自动执行。

允许：

- JSON 配置解析。
- Python 语法编译。
- 模块导入。
- 单元测试。
- Fake API 测试。
- Git diff 和静态搜索。

禁止：

- 打开摄像头。
- 访问麦克风。
- 打开毫米波串口。
- 启动 GUI。
- 写真实 API。
- 安装系统依赖。

### 4.2 simulation

可以自动执行，但只能使用固定样本和 Fake。

允许：

- 读取测试视频文件。
- 读取毫米波样本 JSON。
- 读取 WAV 样本。
- 模拟 HTTP 响应。
- 模拟超时、断网、未绑定和错误数据。

禁止访问真实硬件和生产数据库。

### 4.3 hardware

必须人工批准。

允许在限定时间内：

- 打开摄像头。
- 测试音频输入输出。
- 打开 `/dev/ttyS8`。
- 运行 GUI 短测。
- 读取设备资源和温度。

要求：

- 必须设置超时。
- 必须记录 PID。
- 必须在结束时释放设备。
- 必须保存资源数据。
- 达到阈值立即停止。

### 4.4 production

必须单独人工批准。

包括：

- 写真实数据库 API。
- 修改生产配置。
- Git push。
- 安装系统包。
- 删除文件。
- 修改系统服务、音频、驱动或网络。

## 五、任务契约

第一版使用 JSON，避免为了 YAML 新增依赖。

示例：`harness/task_specs/example_api_mapping.json`

```json
{
  "task_id": "api-status-upload-001",
  "title": "对齐视频状态上传接口",
  "goal": "状态上传使用 Query 参数并携带动态 baby_id",
  "execution_level": "safe",
  "allowed_paths": [
    "adapters/external_api/",
    "services/vision/status_log.py",
    "tests/unit/test_video_status_log.py",
    "config.json"
  ],
  "forbidden_paths": [
    "core/langgraph_orchestrator.py",
    "agents/ui_agent.py"
  ],
  "acceptance": [
    {
      "type": "command",
      "command": "~/.local/bin/uv run python -m unittest tests.unit.test_video_status_log",
      "expected_exit_code": 0
    },
    {
      "type": "search_absent",
      "path": "config.json",
      "pattern": "status_log_baby_id"
    }
  ],
  "budgets": {
    "max_iterations": 5,
    "timeout_minutes": 20,
    "max_consecutive_failures": 2
  },
  "permissions": {
    "network": false,
    "hardware": false,
    "production_write": false,
    "git_push": false
  }
}
```

任务开始前必须验证：

- `task_id` 唯一。
- `allowed_paths` 不为空。
- `forbidden_paths` 没有与允许路径冲突。
- `max_iterations` 有上限。
- 至少存在一条可执行验收条件。
- 权限等级与命令一致。

## 六、统一检查入口

建议实现：

```bash
~/.local/bin/uv run python scripts/harness/run_checks.py --level safe
```

第一版 `safe` 检查顺序：

1. 解析 `config.json`。
2. 检查项目关键文件存在。
3. 对本次修改文件执行 `py_compile`。
4. 运行 `tests/smoke/import_smoke.py`。
5. 运行 `tests/unit/`。
6. 运行本次任务指定的定向测试。
7. 搜索禁止的硬编码字段。
8. 执行 `git diff --check`。
9. 输出结构化总结。

建议保留的现有命令：

```bash
~/.local/bin/uv run python tests/smoke/import_smoke.py
~/.local/bin/uv run python scripts/linux_env_check.py
~/.local/bin/uv run python -m unittest discover -s tests/unit -p "test_*.py"
```

硬件命令不要放进默认 `safe` 检查。

## 七、命令白名单

`harness/policies/command_allowlist.json` 示例：

```json
{
  "safe": [
    "git status --short",
    "git diff --check",
    "git diff",
    "~/.local/bin/uv run python -m py_compile",
    "~/.local/bin/uv run python -m unittest",
    "~/.local/bin/uv run python tests/smoke/import_smoke.py"
  ],
  "simulation": [
    "~/.local/bin/uv run python tests/simulation/run_simulation.py"
  ],
  "hardware_approval_required": [
    "~/.local/bin/uv run python scripts/camera_probe.py",
    "~/.local/bin/uv run python scripts/camera_hardware_profile.py",
    "~/.local/bin/uv run python scripts/radar_startup_check.py",
    "~/.local/bin/uv run python scripts/ui_async_camera_smoke.py",
    "~/.local/bin/uv run python main.py"
  ],
  "production_approval_required": [
    "git push",
    "sudo apt",
    "systemctl",
    "curl"
  ],
  "forbidden": [
    "git reset --hard",
    "git clean -fd",
    "rm -rf /"
  ]
}
```

白名单应按命令前缀校验，不允许把任意用户输入拼接进 Shell。

## 八、资源守卫

`resource_guard.py` 至少监控：

- CPU 使用率。
- 可用内存。
- Swap 使用率。
- 磁盘剩余空间。
- 设备温度。
- 主程序 PID。
- 子线程和子进程数量。

建议初始阈值：

| 指标 | 警告 | 强制停止 |
|---|---:|---:|
| CPU 持续时间 | 85% 持续 60 秒 | 95% 持续 30 秒 |
| 可用内存 | 低于 800 MB | 低于 400 MB |
| Swap 使用率 | 高于 50% | 高于 80% |
| 根分区剩余 | 低于 3 GB | 低于 1 GB |
| 温度 | 高于 75°C | 高于 85°C |
| GUI 短测 | 5 分钟 | 10 分钟自动停止 |

阈值必须从配置读取，不能散落硬编码在业务模块中。

停止时按顺序执行：

1. 请求 lifecycle 正常停止。
2. 等待线程 join。
3. 检查摄像头、音频和串口是否释放。
4. 只有正常停止失败时，才对本次记录的 PID 执行终止。
5. 不允许按进程名称批量结束无关进程。

## 九、模拟数据建设

### 9.1 毫米波

保存脱敏样本：

```text
harness/fixtures/radar/sleeping.json
harness/fixtures/radar/awake.json
harness/fixtures/radar/danger.json
harness/fixtures/radar/malformed.json
```

必须覆盖：

- 正常心率和呼吸。
- 无人状态。
- 串口半包。
- 非法字段。
- 时间戳缺失。
- 未绑定 `baby_id`。

### 9.2 摄像头

使用短视频或固定帧验证：

- 熟睡。
- 刚醒。
- 玩耍。
- 哭闹。
- 危险动作。
- 无人。
- 模糊和低光。

Simulation 不打开真实摄像头。

### 9.3 音频

保存短 WAV：

- 正常唤醒词。
- 无唤醒词。
- 静音。
- 噪声。
- 普通话和方言。

禁止把真实家庭隐私音频提交到仓库。

### 9.4 API

Fake 响应至少覆盖：

- HTTP 200、`code=0`。
- HTTP 200、业务 `code!=0`。
- 404。
- 409。
- 422。
- 500。
- 超时。
- 非 JSON 响应。
- `baby_id=null`。

## 十、循环控制

自动循环必须同时具备以下停止条件：

```text
验收全部通过
或达到最大轮数
或达到最大运行时间
或连续失败达到阈值
或越权访问
或资源达到强制停止阈值
或修改了禁止路径
```

推荐默认值：

```json
{
  "max_iterations": 5,
  "timeout_minutes": 20,
  "max_consecutive_failures": 2
}
```

禁止使用：

```text
while not success:
    keep_editing()
```

每一轮必须记录：

- 修改文件。
- 执行命令。
- 命令退出码。
- 测试结果。
- 资源数据。
- 失败原因。
- 下一轮计划。

## 十一、Git 与回退

开始自动循环前：

1. 检查 `git status --short`。
2. 记录已有用户修改。
3. 不允许自动覆盖或回退未知修改。
4. 使用独立分支或 worktree。
5. 保存开始时的 commit SHA。
6. 保存本轮 patch。

推荐：

```bash
git switch -c loop/<task-id>
```

或：

```bash
git worktree add ../babyagent-loop-<task-id> -b loop/<task-id>
```

失败回退只允许处理本轮生成的文件和补丁。不得使用：

```bash
git reset --hard
git clean -fd
```

除非人工明确批准。

当前远端工作区存在大量未提交文件。在开始 Loop 自动化前，必须先人工整理基线，否则不允许自动回退。

## 十二、证据格式

每次运行生成 `summary.json`：

```json
{
  "run_id": "20260615-api-status-001",
  "task_id": "api-status-upload-001",
  "level": "safe",
  "started_at": "2026-06-15T10:00:00+08:00",
  "finished_at": "2026-06-15T10:08:00+08:00",
  "iterations": 2,
  "result": "passed",
  "changed_files": [
    "services/vision/status_log.py",
    "tests/unit/test_video_status_log.py"
  ],
  "checks": [
    {
      "name": "unit_tests",
      "status": "passed",
      "exit_code": 0
    }
  ],
  "hardware_accessed": false,
  "production_written": false,
  "residual_risks": []
}
```

最终结果只允许使用：

- `passed`
- `failed`
- `blocked`
- `aborted_by_guard`

不要使用含义模糊的“基本通过”。

## 十三、CI 建议

在 Git 工作区整理完成后增加 GitHub Actions。

CI 只运行 `safe` 和 `simulation`：

```text
配置解析
→ py_compile
→ 单元测试
→ 模拟测试
→ diff/架构规则检查
```

CI 不应：

- 访问真实摄像头。
- 访问音频设备。
- 打开毫米波串口。
- 写生产 API。
- 启动 GUI。

真实硬件测试应保留在受控远端设备上，由人工触发。

## 十四、实施顺序

### 第一批：必须完成

1. 整理 Git 基线。
2. 完善 `.gitignore`。
3. 新建 Harness 目录。
4. 实现任务契约校验。
5. 实现 `safe` 统一检查。
6. 实现证据归档。
7. 实现最大轮数和超时。

### 第二批：提高覆盖

1. 建立毫米波 Fixture。
2. 建立 API Fake。
3. 建立摄像头和音频样本。
4. 实现 `simulation`。
5. 增加架构规则检查。

### 第三批：硬件保护

1. 实现资源守卫。
2. 包装现有硬件诊断脚本。
3. 增加 PID 跟踪。
4. 增加设备释放检查。
5. 实现人工批准的 `hardware` 等级。

### 第四批：协作自动化

1. 增加 CI。
2. 建立任务模板。
3. 统一 API 联调报告。
4. 建立变更和验收文档自动生成。

## 十五、第一版验收标准

最小 Harness 完成时应满足：

- 一条命令可以运行所有安全检查。
- 默认不会访问真实硬件和生产 API。
- 任务必须声明允许修改的路径。
- 循环最多执行 5 轮。
- 超过 20 分钟自动结束。
- 连续失败 2 次自动结束。
- 每轮保存命令和测试证据。
- 修改禁止路径时立即中止。
- 能明确输出 `passed/failed/blocked/aborted_by_guard`。
- 不修改现有 BabyAgent 业务启动方式。
- 不改变 LangGraph、Redis 和硬件生命周期职责。

## 十六、技术红线

- 不以“自动化”为理由删除现有测试。
- 不为了让测试通过而降低业务验收标准。
- 不允许 Harness 直接写生产数据库。
- 不允许在没有超时的情况下运行硬件脚本。
- 不允许自动修改 `RULES.md` 来绕开约束。
- 不允许自动回退用户未提交的代码。
- 不允许自动提高设备负载直到成功。
- 不允许测试文件成为第二套业务实现。
- 不允许把秘密、Token、家庭视频或音频写入运行证据。

完成以上基础后，BabyAgent 才具备稳定执行 Loop Engineering 的工程条件。
