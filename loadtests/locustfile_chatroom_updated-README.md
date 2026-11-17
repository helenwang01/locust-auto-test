# locustfile_chatroom_updated

脚本：`loadtests/longconn/locustfile_chatroom_updated.py`

用途：
- 发送聊天室文本消息：`MessageBody.Type.CHATROOM + Content.Type.TEXT`
- 消息正文会追加递增序号：`seq` 为跨 sender 的全局递增序号，`local_seq` 为单 sender 本地序号
- 文本大小有两种模式，字节模式优先。包装脚本默认传 `CHATROOM_MESSAGE_BYTES=80`，此时 `--chatroom-message-bytes > 0`，不会按 `CHATROOM_MESSAGE_KB` 重复消息。要用倍数模式，必须显式设 `CHATROOM_MESSAGE_BYTES=0`，再设 `CHATROOM_MESSAGE_KB=N`（发送 `N * config.message`；`0` 表示 1 份原始 message）
- 等全部目标用户登录并加入聊天室后，再开始发送聊天室消息
- 发送人数阶梯有两套默认值，不要混用：
  - 原生入口 `--chatroom-send-schedule` 默认 `0:10,600:15,1200:20`：开始发送后立刻 10 人、第 10 分钟 15 人、第 20 分钟 20 人。这一档最多 20 个 sender
  - 包装脚本未设置 `CHATROOM_SEND_SCHEDULE` 时不使用上一档。它按 `CHATROOM_SEND_STEP_USERS`（默认 100）和 `CHATROOM_SEND_STEP_INTERVAL_S`（默认 60 秒）生成阶梯，最终人数默认等于 `USERS`（可用 `CHATROOM_FINAL_SENDERS` 覆盖）
- 阶梯时间从允许开始发送时计算。运行时间不够时，后面的阶梯到不了
- 每个 active sender 的默认间隔是 `SENDER_MESSAGE_INTERVAL_S=1.0`（1 条/秒）
- 使用独立启动/停止脚本，避免影响原 `locustfile_chatroom_online.py`
- master 默认输出 CSV 报告到 `/tmp/logs`

## 启动

推荐使用封装脚本：

```bash
scripts/chatroom/start_chatroom_updated_pressure.sh 30000 100 20m 60 500 2 5 12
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
scripts/chatroom/stop_chatroom_updated_pressure.sh 12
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
CHATROOM_MESSAGE_BYTES=0 \
CHATROOM_MESSAGE_KB=1 \
CHATROOM_SEND_SCHEDULE=0:10,600:15,1200:20 \
SENDER_MESSAGE_INTERVAL_S=1.0 \
scripts/chatroom/start_chatroom_updated_pressure.sh 30000 100 20m 60 500 2 5 12
```

说明：
- `CSV_PREFIX` 默认 `/tmp/logs/chatroom_updated`，脚本会在 master Pod 中自动 `mkdir -p`。
- `ENABLE_ACK_METRICS` 默认 `false`；设为 `true` 后 master/worker 都会加 `--enable-ack-metrics`，报告中出现 `send_to_ack`，可作为发送文本消息到服务端 ACK 的响应时间。未开启时，报告里没有这项不能当成发送失败。
- `ENABLE_RECEIVE_METRICS` 默认 `false`；设为 `true` 后开启下行收包解析指标，开销更高。
- 不设置 `CHATROOM_SEND_SCHEDULE` 时，包装脚本自动生成阶梯，而不是原生默认的 `0:10,600:15,1200:20`。要复现原生 10/15/20 人档，必须像上面一样显式传入，并确认 `RUN_TIME` 长于最后一档的偏移。
- `SENDER_MESSAGE_INTERVAL_S` 默认 `1.0`，表示每个 active sender 每秒 1 条。
- `CHATROOM_MESSAGE_BYTES` 默认 `80`。大于 0 时覆盖 `CHATROOM_MESSAGE_KB`。`CHATROOM_MESSAGE_KB` 默认 `0`（1 份原始 `message`）；只有 `CHATROOM_MESSAGE_BYTES=0` 时，正整数 N 才表示发送 `N * config.message`。

## 指标口径

### 采样消息接收耗时

新增可选指标 `chatroom_delivery_latency`：接收端解析消息中的发送时间，在本地收到回调时计算差值（毫秒）。默认关闭，适用于任意在线人数；它是采样接收耗时，**不是全员收齐耗时，也不能证明投递完整**。多个机器必须同步时钟，负耗时和元数据无效的样本记为 `chatroom_delivery_latency_invalid`，不计入耗时分位数；正向时钟偏差无法由本指标自动识别。

使用包装脚本时设置 `ENABLE_DELIVERY_LATENCY=true`，并将 `CHATROOM_MESSAGE_BYTES` 设置为至少 `100`（或设为 `0` 使用非固定字节模式），否则启动时报错。`DELIVERY_LATENCY_SAMPLE_EVERY` 默认 `1000`，按全局用户编号每 N 个用户选择一个；设置为 `1` 采集所有用户，可能产生大量事件并影响压测。该功能启用接收解析，即使未启用 `ENABLE_RECEIVE_METRICS`。原生入口需在 master 和 worker 使用 `--enable-delivery-latency --delivery-latency-sample-every 1000`。

按用户固定采样会让非常小的用户规模出现零样本，此时可调小 N。消息正文中的元信息不带运行标识，因此旧消息、其他运行产生的同格式消息及重复投递可能被计入；必须控制测试环境并核对数据，当前不提供跨消息去重或完整投递确认。统计使用机器墙上时钟，测量值还包含发送前构建消息的少量时间；延迟精度取决于时钟同步与客户端处理开销。

- 分布式模式下 worker 负责建连接、登录、入聊天室、发送文本消息和上报事件。
- master 负责汇总 worker 上报的 Locust request event，并生成 UI/console/CSV 报告。
- worker 会周期性向 master 上报本 worker 进程已入房在线数；master 汇总达到目标在线数后广播 `chatroom_send_start`，sender 收到开始信号后才发消息。
- 目标在线数优先使用本次 Locust `-u/--users`，并且不超过 `room_count * users_per_room`。
- sender 候选按全局用户序号选择。原生默认阶梯最多 20 个 sender；包装脚本未指定阶梯时，最终发送者数默认等于 `USERS`。当前允许发送人数由实际传入的 `--chatroom-send-schedule` 按开始发送后的 elapsed 时间决定。
- 递增消息序号按 `global_seq=(local_seq-1)*max_active_senders+sender_rank` 生成，避免多个 sender 各自从 `seq=1` 开始造成重复。
- 消息大小：`--chatroom-message-bytes > 0` 时按该 UTF-8 字节数生成正文，并按字节大小处理序号元信息，忽略倍数。否则由 `CHATROOM_MESSAGE_KB` / `--chatroom-message-kb` 重复 config 中的 `message`，再追加递增序号元信息。
- 成功率、失败率从 `*_stats.csv` 的 `Request Count` 与 `Failure Count` 计算。
- `connect_error`、`send_error` 带 exception，会计入失败。
- `chatroom_send_start` 是全局开始发送事件，`response_time` 字段放的是开始发送时的在线数，不是响应时间。
- `send_room_{room_id}` 是发送成功计数，当前 `response_time=0`，不是业务响应时间。
- `join_chatroom` 是入房成功计数，当前 `response_time=0`，不是入房耗时。
- `online_users` / `online_users_ready` 是在线人数事件，当前把人数放在 `response_time` 字段，不是响应时间；多 worker 下需按脚本上报口径解释，不能直接当全局连接数。
- 真实 ACK 响应时间看 `send_to_ack`，前提是启动时设置 `ENABLE_ACK_METRICS=true`。
