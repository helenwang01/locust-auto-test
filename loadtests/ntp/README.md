# NTP Pressure

本目录只放纯 NTP 压测入口，不包含 protobuf 或业务登录逻辑。

## 入口

- `locustfile_ntp_pressure.py`：纯 UDP NTP 压测，使用 Locust 并发模型

## 协议实现

- NTP 协议包独立放在 `utils/ntp/`
- 这里不复用 `utils/im_proto/`，避免和业务 pb 互相影响

## 启动

推荐通过脚本：

```bash
scripts/ntp/start_ntp_pressure.sh 30000 100 20m
```

最简模板：

```bash
NTP_HOST=msync-proxy.easemob-sandbox.svc.cluster.local \
NTP_PORT=4123 \
NTP_KEY='test-ntp-secret-key-32-bytes!!!!' \
scripts/ntp/start_ntp_pressure.sh
```

如果要显式指定参数，也可以直接传位置参数：

```bash
scripts/ntp/start_ntp_pressure.sh \
  30000 \
  100 \
  20m \
  msync-proxy.easemob-sandbox.svc.cluster.local \
  4123 \
  'test-ntp-secret-key-32-bytes!!!!' \
  2
```

可传参覆盖：

```bash
scripts/ntp/start_ntp_pressure.sh 30000 100 20m msync-proxy.easemob-sandbox.svc.cluster.local 4123 'test-ntp-secret-key-32-bytes!!!!' 2
```

参数顺序：

- `USERS`：总用户数，默认 `30000`
- `SPAWN_RATE`：每秒启动用户数，默认 `100`
- `RUN_TIME`：压测时长，默认 `20m`
- `HOST`：NTP 服务 host。来自第 4 个位置参数或 `NTP_HOST`。包装脚本不设默认 host
- `PORT`：NTP 服务端口，默认 `4123`
- `KEY`：NTP 32 字节密钥，默认读取 `NTP_KEY`
- `EXPECT_WORKERS`：master 期望 worker 数，默认按 `worker pod 数 x 每 pod 进程数` 自动计算

也支持环境变量兜底：

- `NTP_USERS`
- `NTP_SPAWN_RATE`
- `NTP_RUN_TIME`
- `NTP_HOST`
- `NTP_PORT`
- `NTP_KEY`
- `NTP_EXPECT_WORKERS`
- `NTP_TARGET_QPS`
- `NTP_STOP_ON_PARSE_FAILURE`

CLI 和 `NTP_HOST` 都未设置时，原生入口回退到 `msync-gateway.easemob-sandbox.svc.cluster.local`。包装脚本不另设默认 host。要打到别的地址，传第 4 个位置参数或 `NTP_HOST`。

本入口不读配置中心，也不读 `locust.<active_env>`。

## 停止

```bash
scripts/ntp/stop_ntp_pressure.sh
```
