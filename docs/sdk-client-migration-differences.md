# Python protobuf 客户端与原生 SDK 高级客户端差异

## 范围和结论

本文对照当前仓库的 `utils/msync_client.py` 与 `easemob_sdk-5.1.0+py.2.0.1-cp310-abi3-macosx_11_0_arm64.whl` 中的高级 `MsyncClient`，整理静态检查发现的差异。这里的“当前实现”指本分支工作区中的代码，不代表线上所有部署版本。

登录、发送和接收消息、加入聊天室可以使用 SDK 高级 API，但返回值、回调和压测指标不能简单按方法名直接替换。本文不是线上行为的穷尽性证明：协议兼容、服务端行为、性能与完整调用覆盖仍需联调验证。

## 接口和行为差异

| 功能 | 当前实现 | SDK 高级客户端及迁移注意事项 |
| --- | --- | --- |
| 初始化 | 接受字典或配置对象，并补充部分默认值。 | 从配置对象读取属性；需要转换配置格式并核对默认值。 |
| 建立连接 | `connect(..., timeout=30)`。 | `connect(..., timeout=20)`；建议显式传入原配置，并验证 TCP、WebSocket 和 TLS 行为。 |
| 登录及 token | `login(username, password)` 先通过现有接口获取 token，再使用 token 登录。 | `login(username, token, timeout=70)`；SDK 不替调用方获取 token，需保留现有 token 获取步骤，并核对超时配置。 |
| 登录返回值 | 返回布尔值。 | 返回 `(success, provision)`，失败可返回 `(False, None)`。不能直接按布尔值判断整个元组，因为非空元组为真。当前 `utils/sdk_client_adapter.py` 存在这一风险，现有 mock 测试未覆盖真实返回格式。 |
| token 登录入口 | 另有 `login_with_token(username, token, ...)`。 | 使用 `login(username, token, ...)`；如需兼容原调用方，适配层应保留入口并转发。 |
| 登录后动作 | 当前客户端发送 ping。 | 登录成功后启动心跳；配置了数据同步时还会启动登录数据同步。额外后台任务和请求可能影响压测负载与统计口径，需验证。 |
| 登录错误信息 | 暴露 `last_login_error_code`、`last_login_error_name`、`last_login_reason` 等字段。 | 没有发现同名字段；应从可用的登录响应映射错误，并单独处理超时等没有响应的场景。 |
| 文本消息 | 单聊、群聊和聊天室分别使用 `send_message`、`send_group_message`、`send_chatroom_message`。 | 主要通过 `send_message(..., chat_type=...)` 区分；需封装旧方法并转换聊天类型、接收者和字典形式的消息体。 |
| 聊天室自定义消息 | `send_chatroom_custom_message(room_id, custom_event, custom_exts)`。 | `send_message` 支持 `custom` 消息体；需转换格式并验证接收端内容。 |
| 消息 ID 和协议字段 | 当前客户端自行构造部分 ID、JID 和帧字段。 | 由 SDK 构造，并有自身的 JID 配置；需核对 ID 类型、JID、时间戳与兼容配置。 |
| 加入聊天室 | `join_chatroom(..., strict_response=False)` 返回布尔值。 | `join_chatroom(..., ext="", leave_other_rooms=False, timeout=10)` 返回成功状态及错误信息；参数和返回值需要适配，`strict_response` 是否有等价行为需确认。群组和其他聊天室操作也需逐项核对。 |
| 接收入口 | `start_receiving(on_packet, ...)` 支持原始包回调和指标开关。 | `start_receiving()` 使用 SDK 内部接收逻辑；普通消息可走 SDK 消息回调，但原始包回调和指标开关不能直接照搬。 |
| 消息接收回调 | 当前实现传递的消息 ID 为整数。 | SDK 回调传递字符串形式的消息 ID；需明确转换方式和异常处理。SDK 包含去重处理，重复消息统计口径需验证。 |
| 本地发送事件 | `on_message_sent(meta_id, target, kind)` 表示本地发送。 | SDK 的同名回调参数和触发时机不同，涉及服务端确认；不能仅按名称映射，否则会混淆本地发送与 ACK 指标。 |
| 服务端 ACK | `on_server_ack(meta_id, server_id, rt_ms)` 提供耗时。 | SDK 发送回调提供 ACK 时间戳，不等同于耗时；需记录发送时间并计算耗时，同时处理 ACK 在适配层登记前到达的竞态。 |
| 投递事件 | 现有 `on_delivery` 的触发逻辑与收到消息有关。 | SDK 提供的投递回执事件语义不同；需明确指标统计的是收到消息还是收到投递回执。 |
| 队列同步指标 | 有 `on_sync_ql_sent`、`on_sync_ql_received`、`on_sync_ql_meta` 回调。 | 未发现同名且同语义的公开回调。保留指标需要 SDK 暴露相应事件或增加明确的适配能力；否则应标记不可用，不得伪造。 |
| 断开事件 | 现有行为包括 `on_disconnect(reason)`。 | 未发现同名公开回调；应核对可用的连接状态通知，不能假设断开原因可原样保留。 |
| 协议编解码 | 外层帧、消息和 ACK 等路径仍使用 Python protobuf；`pb_codec` 还提供通用动态编解码。 | 高级客户端在包内部处理协议，也提供原生编解码能力。业务路径可改走高级 API，但通用动态编解码不能因此自动视为已替代，需核对剩余调用方。 |
| 登录底层字段 | 当前代码可构造部分底层登录字段。 | 高级登录接口未逐一暴露相同参数；部分 NTP、网络或压缩相关配置需逐项确认对应配置与默认行为。更具体的原生编码字段差异见 `docs/native-protocol-migration-gaps.md`。 |
| 平台 | 当前 Python protobuf 路径不绑定所给 wheel 的平台。 | 提供的 wheel 面向 macOS ARM64、Python 3.10 及以上，不能直接安装到 Linux Locust Pod；Linux 压测需要对应平台 SDK 或其他经过确认的方案。 |
| protobuf 依赖 | 仓库和依赖中仍存在 Python protobuf 代码。 | SDK 使用原生协议实现，但原生库内部仍有 protobuf 运行时。“去掉 Python protobuf”不等于协议不再使用 protobuf；还需核对和清理实际引用、依赖及相关测试。 |

## 当前状态与待验证事项

- 现有适配器尚未接入全部压测调用路径，仓库仍使用 Python protobuf，迁移尚未完成。
- 优先修正登录返回值处理，覆盖 SDK 实际的成功和失败元组；然后逐项核对回调语义、消息与 ACK 指标。
- 需要确认 Linux 环境可用的 SDK 包，以及配置、依赖安装和运行方式。
- 需要真实服务联调验证 token 登录、单聊、群聊、聊天室、自定义消息、接收、ACK、断开和错误处理。
- 需要对比迁移前后的队列同步、重复消息、延迟和吞吐量统计，明确无法保留的指标。
- 完成调用方审计后，才能确认 Python protobuf 的代码及依赖是否可以移除。
