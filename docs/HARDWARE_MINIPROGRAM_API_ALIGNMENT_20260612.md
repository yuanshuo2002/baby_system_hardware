# 硬件端与小程序后端 API 对齐交接说明

> 更新日期：2026-06-12  
> 硬件项目：Baby Agent Linux / RK3576  
> 当前设备序列号：`BB20240003`  
> 当前生产 API 基础地址：`http://223.247.96.246:8123/api/v1`

## 一、本文目的

本文用于交接当前阶段已经完成的硬件端改造，并帮助后端负责人对齐：

- 《硬件端与小程序适配修改规划》
- 《硬件端 API 接口指南》
- 当前实际运行的硬件程序
- `8123` 端口线上接口的真实行为

后端修改时请以本文列出的“当前已验证契约”为准，不要直接照搬规划文档中的示例代码。

## 二、本阶段硬件端已经完成的内容

### 2.1 设备注册与心跳

硬件端已经增加独立设备 API 适配层和生命周期服务：

- 程序启动后请求设备注册。
- 已注册设备返回 HTTP `409` 时，不视为程序故障，继续执行心跳。
- 启动后立即发送一次心跳。
- 后续默认每 60 秒发送一次心跳。
- 心跳失败只记录日志，不阻塞摄像头、毫米波、语音或 GUI。
- 程序退出时会停止并回收心跳线程。

### 2.2 动态获取 baby_id

硬件端不再写死 `baby_id=22` 或 `baby_id=92`。

现在的流程是：

1. 读取统一的 `device_sn=BB20240003`。
2. 调用硬件心跳接口。
3. 从响应中读取 `is_bound`、`baby_id`、`family_id` 和 `work_mode`。
4. 将绑定结果保存到线程安全的运行时状态。
5. 毫米波上传和视频识别状态上传通过显式依赖读取当前 `baby_id`。
6. 未绑定或心跳暂时失败时省略 `baby_id`，不让采集和识别主流程崩溃。

2026-06-12 线上实测结果：

```json
{
  "device_sn": "BB20240003",
  "is_bound": true,
  "baby_id": 111,
  "family_id": 28,
  "work_mode": "co_sleep",
  "online_status": 1
}
```

### 2.3 毫米波数据上传

毫米波继续使用 JSON Body 上传，动态加入心跳获得的 `baby_id`。

线上实测：

- HTTP 状态：`200`
- API 结果：`code=0`
- 测试入库记录 ID：`6941`

### 2.4 视频识别状态上传

视频识别状态只保留以下五种：

- `sleeping`
- `awake`
- `playing`
- `crying`
- `danger`

状态上传已从旧接口：

```text
POST /api/v1/status/log
```

改为当前接口：

```text
POST /api/v1/sensor/status/upload
```

该接口使用 Query 参数，不使用 JSON Body。

线上实测：

- HTTP 状态：`200`
- API 结果：`code=0`
- 测试入库记录 ID：`38`、`39`

### 2.5 配置与解耦

- API 基础地址集中放在 `hardware_api.base_url`。
- 环境变量 `BABY_HARDWARE_API_BASE_URL` 可覆盖配置。
- 删除雷达和状态上传里写死的 `baby_id`。
- 删除未被视频客户端使用的旧 `video_upload_device_id`。
- 视频上传继续从统一设备身份配置读取 `device_sn`。
- 未修改 LangGraph、Redis 通道、摄像头识别规则和毫米波状态判断逻辑。

## 三、当前已验证的接口契约

### 3.1 设备注册

```text
POST http://223.247.96.246:8123/api/v1/device/register
Content-Type: application/json
```

请求 Body：

```json
{
  "device_sn": "BB20240003",
  "device_name": "宝宝婴儿床",
  "device_model": "BB-Pro-V1"
}
```

当前真实行为：

- 首次注册应返回成功。
- 已注册 SN 当前返回 HTTP `409`：

```json
{
  "code": 409,
  "message": "设备序列号已注册",
  "data": null
}
```

后端可以保留 `409`，硬件端已经兼容；也可以改为幂等的 HTTP `200`，但应保持响应 JSON 格式稳定。

### 3.2 硬件心跳

```text
POST http://223.247.96.246:8123/api/v1/hardware/heartbeat
```

参数位置：Query。

当前硬件端发送：

```text
device_sn=BB20240003
online_status=1
```

可选参数：

```text
work_mode
cpu_percent
memory_percent
```

当前硬件端默认不发送 `work_mode`，原因见第四章。

后端必须返回：

```json
{
  "code": 0,
  "message": "success",
  "data": {
    "device_sn": "BB20240003",
    "is_bound": true,
    "baby_id": 111,
    "family_id": 28,
    "work_mode": "co_sleep",
    "online_status": 1,
    "last_bind_at": "2026-06-12T17:33:15"
  }
}
```

要求：

- 未绑定时返回 `is_bound=false`。
- 未绑定时 `baby_id`、`family_id` 返回 `null`。
- 不要在未绑定时用 `0`、空字符串或假 ID 代替 `null`。
- 心跳是当前硬件获取 `baby_id` 的唯一来源。

### 3.3 毫米波传感器上传

```text
POST http://223.247.96.246:8123/api/v1/sensor/upload
Content-Type: application/json
```

当前硬件实际发送的主要字段：

```json
{
  "device_sn": "BB20240003",
  "baby_id": 111,
  "collected_at": "2026-05-27 12:10:17",
  "timestamp": "1779883817",
  "presence": 1,
  "movement": 2,
  "distance": 7,
  "motion_param": 9,
  "orientation_x": 92,
  "orientation_y": 38,
  "orientation_z": 53,
  "breath_info": 30,
  "breath_rate": 18,
  "heart_rate": 72,
  "heartbeat": "1",
  "body_movement": 9,
  "distance_cm": 7
}
```

后端要求：

- `device_sn`、`collected_at` 必须可接收。
- `baby_id` 应允许省略，并通过 `device_sn` 查询绑定宝宝。
- 兼容当前毫米波原始字段和通用传感器字段。
- 返回内容必须是合法 JSON。
- 成功响应保持 `code=0`。

### 3.4 视频识别状态上传

```text
POST http://223.247.96.246:8123/api/v1/sensor/status/upload
```

参数位置：Query。

示例：

```text
device_sn=BB20240003
baby_id=111
status_type=awake
status_level=1
started_at=2026-06-12T17:30:00
breath_rate=18
heart_rate=72
pose_status=awake
expression=awake
```

后端要求：

- `baby_id` 可选，缺失时通过 `device_sn` 查询。
- `status_type` 只接收五种约定值。
- `started_at` 接收不带时区的 ISO 时间，例如 `2026-06-12T17:30:00`。
- 成功和失败都返回合法 JSON，不能返回 HTML 或纯文本错误页。

## 四、两份原文档需要修正的冲突

### 4.1 心跳请求格式冲突

《硬件端与小程序适配修改规划》把心跳写成 JSON Body。

《硬件端 API 接口指南》和当前线上 OpenAPI/实测要求使用 Query 参数。

结论：

```text
心跳统一使用 Query 参数。
```

后端文档和 Apifox 示例应删除 JSON Body 版本，避免硬件端再次收到 `422 missing field`。

### 4.2 状态上传请求格式冲突

当前 `/sensor/status/upload` 是 Query 接口，不是 JSON Body 接口。

后端文档、Apifox 和小程序联调人员必须使用 Query 参数测试。

### 4.3 work_mode 枚举不一致

规划文档使用：

```text
sleep_bed
```

当前数据库中的真实值为：

```text
co_sleep
```

实测向心跳发送 `work_mode=sleep_bed` 时，后端返回 HTTP `500`，数据库错误为：

```text
Data truncated for column 'work_mode'
```

当前硬件端的保护措施是：

- 心跳暂不主动上传 `work_mode`。
- 只读取后端返回的真实 `work_mode`。

后端负责人必须统一并公开可接受的枚举值，例如：

```text
co_sleep
play
```

在枚举未确定前，不要要求硬件端发送 `sleep_bed`。

### 4.4 collected_at 时间格式说明不一致

接口指南示例为：

```text
2026-06-10T15:30:00
```

当前毫米波数据库链路实测稳定格式为：

```text
2026-06-10 15:30:00
```

后端最好同时兼容以上两种常见时间格式，并统一入库转换，不要直接把带 `Z` 的 ISO 字符串写入 MySQL DATETIME。

## 五、规划中存在但当前接口指南未提供的端口

以下接口出现在《硬件端与小程序适配修改规划》中，但未出现在当前核心接口指南中，硬件端本阶段没有贸然实现。

| 功能 | 规划中的接口 | 当前状态 | 后端需提供 |
|---|---|---|---|
| 查询当前模式 | `GET /api/v1/hardware/mode/current` | 未接入 | 完整 URL、Query/Body、响应 Schema、模式枚举 |
| 小程序切换模式 | `POST /api/v1/hardware/mode/switch` | 未接入 | 请求方向、调用方、模式枚举、幂等规则 |
| 存储状态查询 | `GET /api/v1/system/storage-status` | 未接入 | 是否由硬件调用、返回字段、轮询频率 |
| 性能数据上报 | `POST /api/v1/system/performance/upload` | 未接入 | Body Schema、采样频率、数据保留策略 |
| 健康状态上报 | `POST /api/v1/system/health/upload` | 未接入 | Body Schema、健康字段和告警规则 |

这些接口不能只给出路径。至少需要明确：

- 生产端口是否仍为 `8123`。
- HTTP 方法。
- 参数放 Query、JSON Body 还是 multipart。
- 必填字段和类型。
- 时间格式。
- 成功、未绑定、设备不存在和服务器错误的 JSON 示例。
- 是否需要认证。
- 是否要求硬件轮询，以及轮询周期。

## 六、小程序绑定接口的责任边界

规划中还提到：

```text
POST /api/v1/device/bind
```

该接口应由小程序或小程序后端调用，硬件端不直接调用。

正确流程：

1. 小程序扫码得到 `device_sn`。
2. 小程序调用绑定接口，把设备与宝宝关联。
3. 后端保存 `device_sn -> baby_id -> family_id` 关系。
4. 硬件下一次调用 `/hardware/heartbeat`。
5. 后端通过心跳响应把绑定结果返回给硬件。

因此，如果小程序完成绑定但硬件心跳仍返回 `is_bound=false`，需要检查后端绑定表和心跳查询逻辑，不应要求硬件再调用一次绑定接口。

## 七、后端负责人优先处理清单

### P0：必须保持可用

- 保持 `8123/api/v1/device/register` 可用。
- 保持 `8123/api/v1/hardware/heartbeat` Query 契约可用。
- 保持 `8123/api/v1/sensor/upload` JSON 契约可用。
- 保持 `8123/api/v1/sensor/status/upload` Query 契约可用。
- 所有接口无论成功或失败都返回合法 JSON。
- 心跳正确返回绑定后的 `baby_id` 和 `family_id`。
- 传感器和状态接口允许通过 `device_sn` 反查 `baby_id`。

### P1：需要尽快确认

- 统一 `work_mode` 枚举，修复非法枚举导致的 HTTP `500`。
- 明确模式查询和模式切换是否真实需要独立接口。
- 若模式通过心跳响应下发，则可以暂时不增加额外模式查询接口。

### P2：后续扩展

- 存储状态端口。
- 性能上报端口。
- 健康上报端口。
- 对应的数据保留和告警规则。

## 八、当前验证结果

| 验证项 | 结果 | 证据 |
|---|---|---|
| 项目核心导入 | 通过 | `test_imports.py` 全部成功 |
| 定向单元测试 | 通过 | 12 个测试用例全部 OK |
| 设备重复注册 | 可处理 | HTTP 409，硬件继续心跳 |
| 心跳获取绑定 | 通过 | `baby_id=111`、`family_id=28` |
| 心跳线程回收 | 通过 | 启动后可正常停止，`running=False` |
| 毫米波上传 | 通过 | HTTP 200，数据库记录 `id=6941` |
| 状态上传 | 通过 | HTTP 200，数据库记录 `id=38/39` |
| 写死 baby_id | 已清理 | 生效配置中无 `baby_id` 固定值 |
| 旧状态接口 | 已替换 | 已改为 `/sensor/status/upload` |
| 模式切换 | 未接入 | 后端枚举和接口契约尚未对齐 |
| 性能/健康上报 | 未接入 | 当前接口指南未提供完整契约 |

## 九、后端修改后的联调验收

后端修改完成后，至少按以下顺序验证：

1. 使用 `BB20240003` 调用注册接口，首次注册或重复注册均返回合法 JSON。
2. 小程序将 `BB20240003` 绑定到一个真实宝宝。
3. 调用心跳，确认响应包含正确的 `baby_id` 和 `family_id`。
4. 不传 `baby_id` 调用传感器上传，确认后端能通过 `device_sn` 正确入库。
5. 不传 `baby_id` 调用状态上传，确认后端能通过 `device_sn` 正确入库。
6. 查询数据库，确认两类数据都关联到同一个宝宝。
7. 确认未绑定设备不会产生服务器 `500`。
8. 确认非法 `work_mode` 返回明确的 JSON 参数错误，而不是数据库异常。

## 十、硬件端架构边界

当前实现遵循项目 `RULES.md`：

- `main.py` 仍只负责程序入口。
- `app/container.py` 只创建对象并注入依赖。
- `app/lifecycle.py` 只负责启动、停止和线程回收。
- `adapters/cloud_api` 只负责外部接口通信。
- `services/device` 只负责设备绑定状态和心跳生命周期。
- 毫米波和视频状态模块只读取动态 `baby_id`，不复制心跳代码。
- LangGraph、Redis、UI 和识别状态机没有承担 HTTP 副作用。

后续增加模式、性能或健康接口时，也应继续使用：

```text
配置 -> API Adapter -> 独立 Service -> Container 注入 -> Lifecycle 启停
```

不要把新接口直接写进 UI、LangGraph、摄像头循环或毫米波串口读取线程。
