# 原生协议迁移：接口差异（进行中）

对照对象：`easemob-sdk==5.1.0+py.2.0.1` 的公开 `easemob_sdk.native_protocol` Python 接口。此清单尚未完成全量审计。

## 已确认的 Provision 请求差异

- `encode_provision_request` 没有暴露密码字段；调用方改为先获取用户 token，再使用 `auth_token`。
- 该接口没有暴露请求中的 `ntp_key`、`network_type`、`compress_type` 和 `encrypt_type` 字段。当前 token 登录仍通过 Python protobuf 补充这些字段，不能称为完全原生化。
- 原生编码接口的 `compress_types` 与现有请求的 `protocol_compress_type` 的字段对应关系尚需进一步验证；当前仍由 protobuf 填充后者。

## 尚未完成的迁移

正在构建基于 SDK 高层 `MsyncClient` 的适配层。SDK 的 `send_message` 要求字典消息体，聊天室加入返回 `(success, reason)`；适配层需要转换现有调用格式。SDK 的 `on_message_sent` 是服务器 ACK 回调，而现有压测客户端将本地发送和服务器 ACK 分成两个回调，不能直接同名映射。尚未在 SDK 公共接口中找到现有 `on_sync_ql_sent`、`on_sync_ql_received`、`on_sync_ql_meta` 同名队列指标回调，需进一步确认或明确报告指标不可用，不得伪造。

MSync 外层帧、消息、聊天室和群组、接收与 ACK 路径仍使用 Python protobuf。需要分别对照原生类型、字段语义和线上协议行为，不能将其直接等同为原生接口缺失。

目前队列同步上行、未读心跳上行、未读响应及登录响应解码已使用原生接口；外层帧和回调仍保留 protobuf 类型。登录请求目前仍在原生编码后使用 protobuf 补充字段。

提供的 wheel 是 macOS ARM64 版本；Linux Pod 需要兼容的 Linux wheel。尚未完成真实服务登录或 Linux 集成验证。
