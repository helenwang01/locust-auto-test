# 2026-06-30 Chatroom Connect Errors

## 现象

在聊天室分布式压测中，worker 日志反复出现：

- `DISCONNECTED user=... reason=tcp peer closed while reading frame header`
- 偶发 `LOGIN TIMEOUT user=... timeout=10.0s`
- 某些轮次出现 `connect_error`

## 涉及位置

- `utils/msync_client.py`
- `loadtests/longconn/locustfile_chatroom_online.py`

## 解释

- 错误发生在客户端读 socket 帧头时，说明对端主动关闭了连接，或连接已被中间层重置。
- 这类错误不是单纯的“发送消息失败”。
- 在高并发和重连场景下，会被放大成大量断连日志。

## 处理结果

- 通过增加 worker 进程数，CPU 利用率上升更快。
- 但连接层异常也会更明显，失败率在部分轮次上升。

## 建议

- 后续优先检查服务端和网关日志。
- 如果继续压测，建议同步采集 master、worker 和服务端日志。
