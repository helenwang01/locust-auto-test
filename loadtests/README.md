# Loadtests

压测脚本按类型拆分：

- `loadtests/http/`：单个 HTTP API 压测
- `loadtests/longconn/`：长连接（IM msync）压测

## HTTP 单接口压测（语音转写）

脚本：`loadtests/http/locustfile_speech_transcriptions.py`

示例：

```bash
locust -f loadtests/http/locustfile_speech_transcriptions.py --headless -u 20 -r 5 -t 5m --csv out/speech_transcriptions
```

一键脚本：

```bash
scripts/speech/run_speech_pressure.sh 20 5 5m
```

当前转写入口没有 `--target-qps`、`--shape-hold-seconds`。用户 `wait_time` 为 `constant(0)`，按 Locust 用户数持续打请求，没有按总 QPS 控速。`make run-speech` 直接跑同一条 locustfile，默认用户数、爬升和时长与上面这条命令相同，不经过包装脚本。

说明：

- 用户数与爬升由 `-u/-r` 控制，结束时间由 `-t` 控制

说明：

- 默认读取 `config/config.yaml` + `config/.env`（按 `active_env` 选择环境）
- 请求路径：`/api/sdk/v1/{org}/{app}/speech/transcriptions`
- 默认参数：
  - `username=tst`
  - `fileId=68bd8d90-3c96-11f1-9393-e527a72f81ce`
- 可通过 `config/config.yaml -> locust` 覆盖：
  - `speech_username`
  - `speech_file_id`

## HTTP 单接口压测（语音识别）

脚本：`loadtests/http/locustfile_speech_recognitions.py`

示例：

```bash
locust -f loadtests/http/locustfile_speech_recognitions.py --headless -u 20 -r 5 -t 5m --csv out/speech_recognitions
```

说明：

- 默认读取 `config/config.yaml` + `config/.env`（按 `active_env` 选择环境）
- 请求路径：`/api/sdk/v1/{org}/{app}/speech/recognitions`
- 默认参数：
  - `username=tst`
  - `audio_file_path=loadtests/http/assets/silence_3s.aac`
  - `audio.format=aac`
  - `audio.sampleRate=16000`
  - `audio.bitsPerSample=16`
  - `audio.channels=1`
- 可通过命令行覆盖：
  - `--recognition-username`
  - `--audio-file-path`
  - `--audio-format`
  - `--audio-sample-rate`
  - `--audio-bits-per-sample`
  - `--audio-channels`
  - `--request-id-prefix`

## 长连接单聊压测

脚本：`loadtests/longconn/locustfile_singlechat_online.py`

示例：

```bash
locust -f loadtests/longconn/locustfile_singlechat_online.py --headless -u 20 -r 1 -t 7m --csv out/singlechat_online
```

配置说明（当前结构）：
- 公共参数（不分环境）在 `locust` 下平铺，例如：
  - `client_resource`、`debug`、`console_log`
  - `message`、`singlechat_*`
  - `speech_username`、`speech_file_id`
- 环境差异参数在 `locust.<active_env>`：
  - `mode`、`host`、`port`、`path`、`use_ssl`

## 长连接聊天室压测

脚本：`loadtests/longconn/locustfile_chatroom_online.py`

示例：

```bash
# 完全用命令行覆盖场景参数
locust -f loadtests/longconn/locustfile_chatroom_online.py --headless \
  -u 1200 -r 100 -t 10m \
  --room-count 10 \
  --users-per-room 120 \
  --sender-per-room 1 \
  --room-msg-rps 18 \
  --chatroom-message live-custom-message \
  --csv out/chatroom_online
```

```bash
# 仅使用 config/config.yaml 的场景默认值（chatroom-online-small）
# 只需要传 locust 核心运行参数 -u/-r/-t
locust -f loadtests/longconn/locustfile_chatroom_online.py --headless \
  -u 1200 -r 100 -t 10m \
  --csv out/chatroom_online
```

配置说明：
- 长连接聊天室场景由 `chatroom_longconn_scene()` 选择：显式场景名，否则环境变量 `LOCUST_CHATROOM_SCENE`，否则默认 `chatroom-online-small`。
- `jingqi-chatroom` 若带 `room_tiers`，属于直播分层场景。配置中心会拒绝把它用于本入口，并提示不要指向 `jingqi-chatroom`。
- `-u/-r/-t` 以 Locust 运行参数为准（命令行或 Web UI）
- 其余聊天室参数支持“命令行扩展参数覆盖 + config 场景默认值”：
  - `room_count` / `users_per_room` / `sender_per_room` / `room_msg_rps`
- 场景里缺省时，配置中心对行为参数有默认值，例如 `sender_per_room=1`、`room_msg_rps=18`。AppKey 等身份字段缺失仍会报错。host/port 可以只写在 `--longconn-host` / `--longconn-port` 上；配置和命令行都没有时，合并之后才报错。
- `target_send_rps` 是当前总目标：活动发送者数 × 每个发送者的 `room_msg_rps`。阶梯变化时会按新的活动人数再报一次。`peak_target_send_rps` 是调度里的峰值，只报一次。
- 聊天室 ID 由 `data_seed.room_id` + `room_count` 自动生成
  - 例如 `room_id=room_1`、`room_count=20` -> `room_1..room_20`
- `ROOM_MSG_RPS` / `--room-msg-rps` 是每个活动发送者的发送速率。入口把发送间隔设为 `task_interval_s = 1.0 / room_msg_rps`。发送者都在发且没有被阻塞时，单房目标速率约为 `活动发送者数 × room_msg_rps`。这不是“每房总共 room_msg_rps 条/秒”，也不是实测速率。

分布式 K8s 压测建议：
- `scripts/chatroom/start_chatroom_pressure.sh` 默认使用 `loadtests/longconn/locustfile_chatroom_online.py`。
- `WORKER_PROCESSES_PER_POD` 控制每个 worker Pod 内启动多少个 Locust worker 进程。
- `EXPECT_WORKERS` 是 master 等待接入的 worker 进程总数；脚本按 `EXPECT_WORKERS / WORKER_PROCESSES_PER_POD` 自动选择 `worker-0..N`。
- 压测结果放在 `record/`（该目录不入库）。

启动脚本参数顺序：

```text
scripts/chatroom/start_chatroom_pressure.sh USERS SPAWN_RATE RUN_TIME ROOM_COUNT USERS_PER_ROOM SENDER_PER_ROOM ROOM_MSG_RPS EXPECT_WORKERS
```

参数说明：

| 参数 | 含义 |
|---|---|
| `USERS` | Locust 总虚拟用户数。目标在线连接数不超过 `ROOM_COUNT * USERS_PER_ROOM` |
| `SPAWN_RATE` | 每秒启动的用户数 |
| `RUN_TIME` | 压测持续时间，例如 `20m` |
| `ROOM_COUNT` | 聊天室数量 |
| `USERS_PER_ROOM` | 每个聊天室配置的在线用户数 |
| `SENDER_PER_ROOM` | 每个聊天室中作为发送者的用户数 |
| `ROOM_MSG_RPS` | 每个活动发送者的目标速率，单位为条/秒。单房合计见上文 |
| `EXPECT_WORKERS` | master 期望接入的 Locust worker 进程总数 |

示例：

```bash
WORKER_PROCESSES_PER_POD=3 \
  scripts/chatroom/start_chatroom_pressure.sh 300 100 20m 1 300 2 5 18
```

这个示例表示：
- 用户池容量是 `1 * 300 = 300`，`USERS=300` 与该容量一致。每秒拉起 `100` 个，运行 `20m`。
- `1` 个聊天室，其中 `2` 个发送者。
- 每个活动发送者目标 `5` 条/秒。两名发送者都在发且没有阻塞时，单房大约 `10` 条/秒，不是 `5` 条/秒。
- master 等待 `18` 个 worker 进程；每个 worker Pod 起 `3` 个进程，所以会使用 `6` 个 worker Pod。
- `USERS` 应小于等于 `ROOM_COUNT * USERS_PER_ROOM`。大于该容量时，多出来的用户不在房间矩阵里，不能把 `USERS` 直接当成在线连接数。

停止同一组压测进程：

```bash
WORKER_PROCESSES_PER_POD=3 \
  scripts/chatroom/stop_chatroom_pressure.sh 18
```

停止脚本参数说明：
- `18` 是本次启动时的 `EXPECT_WORKERS`。
- `WORKER_PROCESSES_PER_POD=3` 必须和启动时保持一致；脚本会按 `18 / 3 = 6` 自动停止 `worker-0..worker-5` 和 master 上的 Locust 进程。

`make run-tcp` / `make run-ws` 使用 `loadtests/longconn/locustfile_singlechat_online.py`，分别加 `--longconn-mode tcp` 和 `--longconn-mode websocket`。`make run-speech` 直接跑转写 locustfile，不经过语音包装脚本。`make docs-check` 调用 `scripts/tools/check_doc_links.py`。

### 聊天室文本消息 updated 脚本

脚本：`loadtests/longconn/locustfile_chatroom_updated.py`

独立启动/停止、CSV 报告、ACK 指标与指标口径见 [locustfile_chatroom_updated-README.md](locustfile_chatroom_updated-README.md)。
