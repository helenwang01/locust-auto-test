# 2026-06-30 Chatroom Distributed Pressure Test

## 目的

验证聊天室长连接场景在分布式 worker 模式下的稳定性、CPU 使用率和错误率表现。

## 运行方式

- master pod：`shijian-jmeter-qa-sdb-64c-master-0`
- worker pod：`shijian-jmeter-qa-sdb-64c-worker-0`
- worker pod：`shijian-jmeter-qa-sdb-64c-worker-1`
- 启动方式：`scripts/start_chatroom_pressure.sh`

## 常用参数

- `-u 30000`
- `-r 100`
- `-t 20m`
- `--room-count 60`
- `--users-per-room 500`
- `--sender-per-room 2`
- `--room-msg-rps 5`
- `EXPECT_WORKERS` 曾按 `4`、`6` 测过
- `WORKER_PROCESSES_PER_POD` 曾按 `2`、`3` 测过

## 关键现象

- `tcp peer closed while reading frame header` 在 worker 日志中反复出现。
- 这些断连日志主要出现在 `MsyncClient` 读取帧头阶段，不是发消息时直接报错。
- 一些轮次中 master 侧失败率保持 `0.00%`，后期也出现过失败率上升。
- 6 worker 进程方案下，CPU 会明显抬高，部分轮次接近多核饱和。

## 代码改动

- 新增 `scripts/start_chatroom_pressure.sh`
- 保留并增强 `scripts/stop_chatroom_pressure.sh`
- 将聊天室压测启动/停止入口拆分，方便一键执行

## 结论

- 单个 worker 进程很难充分利用 4 核 Pod。
- 多 worker 进程能提高 CPU 利用率，但也会放大连接抖动和重连成本。
- `tcp peer closed while reading frame header` 更像链路层/服务端连接关闭问题，不像纯粹的压测脚本业务 bug。
