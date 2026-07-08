# locustfile_chatroom_updated

脚本：`loadtests/longconn/locustfile_chatroom_updated.py`

用途：
- 发送聊天室文本消息：`MessageBody.Type.CHATROOM + Content.Type.TEXT`
- 消息正文会追加递增序号：`seq` 为跨 sender 的全局递增序号，`local_seq` 为单 sender 本地序号
- 支持按参数指定文本消息大小倍数，`CHATROOM_MESSAGE_KB=N` 表示发送 `N * config.message`
- 等全部目标用户登录并加入聊天室后，再开始发送聊天室消息
- 支持发送人数阶梯递增；默认开始发送后立刻允许 10 个 sender，10 分钟允许 15 个 sender，20 分钟允许 20 个 sender，每个 active sender 1 条/秒
- 使用独立启动/停止脚本，避免影响原 `locustfile_chatroom_online.py`
- master 默认输出 CSV 报告到 `/tmp/logs`

## 启动

推荐使用封装脚本：

```bash
scripts/start_chatroom_updated_pressure.sh 30000 100 20m 60 500 2 5 12
```

参数顺序：

```text
USERS SPAWN_RATE RUN_TIME ROOM_COUNT USERS_PER_ROOM SENDER_PER_ROOM ROOM_MSG_RPS EXPECT_WORKERS
```

## 分布式原生命令

master：

```bash
mkdir -p /tmp/logs

locust -f loadtests/longconn/locustfile_chatroom_updated.py \
  --master \
  --headless \
  --expect-workers 12 \
  --worker-count 12 \
  -u 30000 \
  -r 100 \
  -t 20m \
  --room-count 60 \
  --users-per-room 500 \
  --sender-per-room 2 \
  --room-msg-rps 5 \
  --chatroom-message-kb 1 \
  --chatroom-send-schedule 0:10,600:15,1200:20 \
  --sender-message-interval-s 1.0 \
  --csv /tmp/logs/chatroom_updated \
  --csv-full-history
```

worker：

```bash
locust -f loadtests/longconn/locustfile_chatroom_updated.py \
  --worker \
  --master-host shijian-jmeter-qa-sdb-64c-master.shijiange-jmeter-qa.svc.cluster.local \
  --master-port 5557 \
  --worker-count 12 \
  --chatroom-message-kb 1 \
  --chatroom-send-schedule 0:10,600:15,1200:20 \
  --sender-message-interval-s 1.0
```

如需统计发送文本消息到服务端 ACK 的响应时间，master 和 worker 都要加：

```bash
--enable-ack-metrics
```

如需开启下行收包解析指标，master 和 worker 都要加：

```bash
--enable-receive-metrics
```

## 停止

```bash
scripts/stop_chatroom_updated_pressure.sh 12
```

## CSV 报告

默认 CSV 报告前缀：

```text
/tmp/logs/chatroom_updated
```

默认生成在 master Pod：

```text
/tmp/logs/chatroom_updated_stats.csv
/tmp/logs/chatroom_updated_stats_history.csv
/tmp/logs/chatroom_updated_failures.csv
/tmp/logs/chatroom_updated_exceptions.csv
```

CSV 文件含义：
- `*_stats.csv`：结束后的汇总统计；主要看请求数、失败数、RPS、P90 等。
- `*_stats_history.csv`：压测过程时间序列；用于看用户拉起、RPS、失败、响应时间趋势。
- `*_failures.csv`：失败分类汇总；用于看 `connect_error`、`send_error` 等业务失败原因。
- `*_exceptions.csv`：Locust/脚本运行异常汇总；用于看 Python 异常或 worker 未捕获错误。

## 环境变量

```bash
CSV_PREFIX=/tmp/logs/chatroom_text \
ENABLE_ACK_METRICS=true \
ENABLE_RECEIVE_METRICS=false \
CHATROOM_SEND_SCHEDULE=0:10,600:15,1200:20 \
SENDER_MESSAGE_INTERVAL_S=1.0 \
CHATROOM_MESSAGE_KB=1 \
scripts/start_chatroom_updated_pressure.sh 30000 100 20m 60 500 2 5 12
```

说明：
- `CSV_PREFIX` 默认 `/tmp/logs/chatroom_updated`，脚本会在 master Pod 中自动 `mkdir -p`。
- `ENABLE_ACK_METRICS` 默认 `false`；设为 `true` 后 master/worker 都会加 `--enable-ack-metrics`，报告中出现 `send_to_ack`，可作为发送文本消息到服务端 ACK 的响应时间。
- `ENABLE_RECEIVE_METRICS` 默认 `false`；设为 `true` 后开启下行收包解析指标，开销更高。
- `CHATROOM_SEND_SCHEDULE` 默认 `0:10,600:15,1200:20`，含义是开始发送后立刻允许 10 人发、第 10 分钟允许 15 人发、第 20 分钟允许 20 人发，直到压测结束。
- `SENDER_MESSAGE_INTERVAL_S` 默认 `1.0`，表示每个 active sender 每秒 1 条。
- `CHATROOM_MESSAGE_KB` 默认 `0`，表示使用 1 份 config 中原始 `message`；设置为正整数 N 时发送 `N * config.message`，并追加递增序号元信息。

## 指标口径

- 分布式模式下 worker 负责建连接、登录、入聊天室、发送文本消息和上报事件。
- master 负责汇总 worker 上报的 Locust request event，并生成 UI/console/CSV 报告。
- worker 会周期性向 master 上报本 worker 进程已入房在线数；master 汇总达到目标在线数后广播 `chatroom_send_start`，sender 收到开始信号后才发消息。
- 目标在线数优先使用本次 Locust `-u/--users`，并且不超过 `room_count * users_per_room`。
- sender 候选按全局用户序号选择，默认最多 20 个 sender；当前允许发送人数由 `CHATROOM_SEND_SCHEDULE` 按开始发送后的 elapsed 时间决定。
- 递增消息序号按 `global_seq=(local_seq-1)*max_active_senders+sender_rank` 生成，避免 20 个 sender 各自从 `seq=1` 开始造成重复。
- 消息大小由 `CHATROOM_MESSAGE_KB` / `--chatroom-message-kb` 控制；脚本先重复 config 中的 `message`，再追加递增序号元信息。
- 成功率、失败率从 `*_stats.csv` 的 `Request Count` 与 `Failure Count` 计算。
- `connect_error`、`send_error` 带 exception，会计入失败。
- `chatroom_send_start` 是全局开始发送事件，`response_time` 字段放的是开始发送时的在线数，不是响应时间。
- `send_room_{room_id}` 是发送成功计数，当前 `response_time=0`，不是业务响应时间。
- `join_chatroom` 是入房成功计数，当前 `response_time=0`，不是入房耗时。
- `online_users` / `online_users_ready` 是在线人数事件，当前把人数放在 `response_time` 字段，不是响应时间；多 worker 下需按脚本上报口径解释，不能直接当全局连接数。
- 真实 ACK 响应时间看 `send_to_ack`，前提是启动时设置 `ENABLE_ACK_METRICS=true`。
