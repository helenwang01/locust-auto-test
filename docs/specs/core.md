# Core Spec（唯一规范）

版本：v2.1  日期：2026-04-29

## 1. 目标
- 统一 REST 与 Locust 压测的配置来源、执行方式和可观测标准。
- 统一通过 `active_env` 选择环境，避免不同脚本使用不同环境。

## 2. 配置规范（SSOT）

### 2.1 配置文件
- 非敏感配置：`config/config.yaml`
- 敏感配置：`config/.env`（YAML）

### 2.2 读取方式
- 统一通过 `utils/config.py` 的 `load_yaml_config()` 读取。
- 读取顺序：`config.yaml` -> `.env` 覆盖同路径键。

### 2.3 环境选择
- 顶层 `active_env` 为唯一环境开关。
- `rest` 必须按环境分组（如 `qa/hsb/ebs`）。
- `locust` 的连接参数必须按环境分组（`locust.<active_env>`）。
- 造数据与通用变量必须放在非环境分组段，不随 `active_env` 变化。
- 不再支持平铺单环境结构。

### 2.4 分组模型（按场景）
- 配置应按场景组织，至少包含：
  - `rest`：REST 相关配置（按环境分组）
  - `locust`：Locust 压测配置（公共参数平铺 + 环境连接参数）
  - `data_seed`（或等价命名）：造数据与公共变量（不分环境）
- 字段必须精简，不保留同义冗余键。
- 每个字段必须附注释，明确用途与单位（如 `_s` 表示秒）。

### 2.5 默认值策略
- 连接与身份类关键字段缺失必须直接报错，例如 REST 地址、AppKey、长连接 host/port（在没有 CLI 覆盖时）。
- 场景行为参数可以有显式默认值，缺省不等于配置错误。例如聊天室长连接场景未写时，`sender_per_room` 默认 `1`，`room_msg_rps` 默认 `18`。
- 文档必须写明某个默认值属于“关键字段”还是“行为默认”。不能把所有默认值都当成缺陷，也不能靠删掉默认值来消掉和本文的文字差异。

## 3. 公共配置中心

### 3.1 统一入口
- `loadtests/common/config_center.py`

### 3.2 作用
- REST 压测读取 `rest.<active_env>` + `locust` 公共字段。
- 长连接压测读取 `locust.<active_env>` 连接字段 + `locust` 平铺公共字段。
- 长连接压测涉及造数据/取 token 的 REST 调用，也必须由公共配置中心统一提供 `rest runtime`（如 `token_url`、headers、org/app）。
- 向上层脚本提供结构化配置对象。

### 3.3 约束
- IM 长连接与 HTTP 压测脚本复用该公共类，不各自重新解析 `config.yaml`。
- 例外：`loadtests/ntp/locustfile_ntp_pressure.py` 是纯 UDP NTP，只读 CLI 与 `NTP_*` 环境变量，不读配置中心，也不读 `locust.<active_env>`。

## 4. 压测脚本规范

### 4.1 HTTP 压测
- 脚本：`loadtests/http/locustfile_speech_transcriptions.py` / `loadtests/http/locustfile_speech_recognitions.py`
- `host` 必须从 `rest.<active_env>.rest_url` 派生。
- 失败日志必须包含可定位信息（状态码、URL、错误类型、响应片段）。

### 4.2 长连接压测
- 单聊入口示例：`loadtests/longconn/locustfile_singlechat_online.py`。聊天室、群聊各自有独立 locustfile，不共用这一个文件。
- 连接参数默认来自 `locust.<active_env>` 的 `mode`、`host`、`port`、`path`、`use_ssl`。
- 使用长连接 CLI 的脚本可以用命令行覆盖，优先级高于配置：`--longconn-mode`、`--longconn-host`、`--longconn-port`、`--longconn-path`、`--longconn-use-ssl`、`--longconn-no-ssl`。未传的字段仍用配置。`ws` 视为 websocket；`wss` 视为 websocket 且开启 SSL。
- 其它行为参数来自 `locust` 场景字段（以配置中心定义为准），并可由该 locustfile 自己的 CLI 覆盖。
- 长连接场景中的 REST 依赖配置（token、造数据）必须来自统一配置中心，不允许脚本内自行拼接。纯 NTP 入口不适用本条。

### 4.3 指标要求
- “必须支持”和“本次必须启用”分开。脚本要能产出下列指标，但默认可以关闭。关闭时报告里没有对应行，不能据此认定运行失败；也不能用发送成功计数代替 ACK 或端到端延迟。
- 单聊 updated：`send_to_ack` 仅在 ACK 指标开启时出现；`end_to_end` 仅在接收指标开启时出现。配置和 CLI 默认都是关闭（`enable_ack_metrics` / `enable_receive_metrics` 为 false，除非显式打开）。
- 聊天室 updated：`send_to_ack` 需要 `ENABLE_ACK_METRICS=true` 或 `--enable-ack-metrics`。`send_room_{room_id}`、`join_chatroom` 的 `response_time` 当前是计数，不是延迟。
- 需要在线观察的场景使用各自的 `online_users` 事件；该字段经常把人数放在 `response_time`，不是响应时间。
- 需支持 Locust CSV 输出并可复盘。

## 5. 安全规范
- 日志与异常中不得输出明文 Token。
- Token 仅允许存放在 `config/.env`。
- 文档示例中的敏感字段必须脱敏。

## 6. 测试规范
- 必须覆盖：
  - `active_env` 环境选择正确性
  - 公共配置类正常路径
  - 缺失字段直接报错路径
- 推荐测试文件：
  - `tests/test_config_loader.py`
  - `tests/test_loadtests_config_center.py`

## 7. 文档维护规范
- 规则只写在本文件；`agents/` 与 `skills/` 仅写执行清单。
- 脚本路径或配置字段变化时，同步更新本文件和仓库根目录 `README.md`。
