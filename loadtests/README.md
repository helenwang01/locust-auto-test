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

一键脚本（推荐）：

```bash
scripts/run_speech_pressure.sh 20 5 5m
```

指定总 QPS（可选）：

```bash
scripts/run_speech_pressure.sh 1000 20 15m 180 0
```

也可直接在 locust 命令里传：

```bash
locust -f loadtests/http/locustfile_speech_transcriptions.py --headless -u 1000 -r 20 -t 15m --target-qps 180 --shape-hold-seconds 0 --csv out/speech_transcriptions
```

说明：

- 用户数与爬升由 `-u/-r` 控制（Load Shape 使用 common options）
- 用户行为模型会按 `target_qps / 当前在线用户数` 动态控速
- `shape-hold-seconds` 为 0 表示由 `-t` 控制结束时间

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
- 聊天室场景读取 `locust.scenes` 中 `name: jingqi-chatroom`
- `-u/-r/-t` 以 Locust 运行参数为准（命令行或 Web UI）
- 其余聊天室参数支持“命令行扩展参数覆盖 + config 场景默认值”：
  - `room_count` / `users_per_room` / `sender_per_room` / `room_msg_rps`
- 聊天室 ID 由 `data_seed.room_id` + `room_count` 自动生成
  - 例如 `room_id=room_1`、`room_count=20` -> `room_1..room_20`

分布式 K8s 压测建议：
- `scripts/start_chatroom_pressure.sh` 默认使用 `loadtests/longconn/locustfile_chatroom_online.py`。
- `WORKER_PROCESSES_PER_POD` 控制每个 worker Pod 内启动多少个 Locust worker 进程。
- `EXPECT_WORKERS` 是 master 等待接入的 worker 进程总数；脚本按 `EXPECT_WORKERS / WORKER_PROCESSES_PER_POD` 自动选择 `worker-0..N`。
- 压测结果与问题沉淀见 [record/](../record/README.md)

启动脚本参数顺序：

```text
scripts/start_chatroom_pressure.sh USERS SPAWN_RATE RUN_TIME ROOM_COUNT USERS_PER_ROOM SENDER_PER_ROOM ROOM_MSG_RPS EXPECT_WORKERS
```

参数说明：

| 参数 | 含义 |
|---|---|
| `USERS` | Locust 总虚拟用户数，即目标在线连接数 |
| `SPAWN_RATE` | 每秒启动的用户数 |
| `RUN_TIME` | 压测持续时间，例如 `20m` |
| `ROOM_COUNT` | 聊天室数量 |
| `USERS_PER_ROOM` | 每个聊天室配置的在线用户数 |
| `SENDER_PER_ROOM` | 每个聊天室中作为发送者的用户数 |
| `ROOM_MSG_RPS` | 每个聊天室目标发送速率，单位为条/秒 |
| `EXPECT_WORKERS` | master 期望接入的 Locust worker 进程总数 |

示例：

```bash
WORKER_PROCESSES_PER_POD=3 \
  scripts/start_chatroom_pressure.sh 3000 100 20m 1 300 2 5 18
```

这个示例表示：
- 目标启动 `3000` 个虚拟用户，每秒拉起 `100` 个，运行 `20m`。
- 配置 `1` 个聊天室，每个聊天室 `300` 个用户，其中 `2` 个发送者。
- 每个聊天室目标发送速率是 `5` 条/秒。
- master 等待 `18` 个 worker 进程；每个 worker Pod 起 `3` 个进程，所以会使用 `6` 个 worker Pod。
- 注意 `USERS` 通常应小于等于 `ROOM_COUNT * USERS_PER_ROOM`，否则用户池配置和目标在线用户数不一致。

停止同一组压测进程：

```bash
WORKER_PROCESSES_PER_POD=3 \
  scripts/stop_chatroom_pressure.sh 18
```

停止脚本参数说明：
- `18` 是本次启动时的 `EXPECT_WORKERS`。
- `WORKER_PROCESSES_PER_POD=3` 必须和启动时保持一致；脚本会按 `18 / 3 = 6` 自动停止 `worker-0..worker-5` 和 master 上的 Locust 进程。

### 聊天室文本消息 updated 脚本

脚本：`loadtests/longconn/locustfile_chatroom_updated.py`

独立启动/停止、CSV 报告、ACK 指标与指标口径见 [locustfile_chatroom_updated-README.md](locustfile_chatroom_updated-README.md)。
