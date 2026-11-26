# IM 压测与联调

本仓库用于两类工作：
- REST 数据准备与管理（`apis/`）
- Locust 压测（HTTP + IM 长连接）

统一规则见主规范：
- [docs/specs/core.md](./docs/specs/core.md)

## 快速开始

原生协议迁移进行中：token 登录载荷依赖 `easemob-sdk==5.1.0+py.2.0.1`。在 macOS ARM64、Python 3.10 及以上环境中，先安装对应的 SDK wheel：

```bash
python -m pip install /path/to/easemob_sdk-5.1.0+py.2.0.1-cp310-abi3-macosx_11_0_arm64.whl
```

此 wheel 不能用于 Linux Pod；Linux 需要相同版本的兼容平台包。当前仍保留部分 Python protobuf 编解码及 `protobuf` 依赖，迁移尚未完成。

1. 配置
- 编辑 `config/config.yaml` 与 `config/.env`（YAML）
- 统一通过 `active_env` 选择环境
- `rest` 按环境分组
- `locust` 为“环境连接参数”结构
- 造数据变量统一在 `data_seed`

2. HTTP 单接口压测（语音转写）
```bash
locust -f loadtests/http/locustfile_speech_transcriptions.py --headless -u 20 -r 5 -t 5m --csv out/speech_transcriptions
```

3. HTTP 单接口压测（语音识别）
```bash
locust -f loadtests/http/locustfile_speech_recognitions.py --headless -u 20 -r 5 -t 5m --csv out/speech_recognitions
```

语音识别音频样本已放在 `loadtests/http/assets/`，pod 内也可直接用相对路径读取。

4. 长连接单聊压测
```bash
locust -f loadtests/longconn/locustfile_singlechat_online.py --headless -u 20 -r 1 -t 7m --csv out/singlechat_online
```

5. 长连接聊天室压测
- 推荐使用 `scripts/chatroom/start_chatroom_pressure.sh` 启动分布式压测。
- 聊天室文本消息 updated 脚本见 [locustfile_chatroom_updated-README.md](loadtests/locustfile_chatroom_updated-README.md)。
- 该脚本默认支持每个 worker Pod 起多个 worker 进程，适合把单 Pod CPU 推到更高利用率。
- 压测记录放在 `record/`（该目录不入库）。

6. NTP 压测
- 推荐使用 `scripts/ntp/start_ntp_pressure.sh` 启动分布式压测。未传 host 时，入口回退到 `msync-gateway.easemob-sandbox.svc.cluster.local`。
- 参数顺序见 [loadtests/ntp/README.md](./loadtests/ntp/README.md)。
- NTP 协议包独立放在 `utils/ntp/`，不与业务 protobuf 混用。
- 最简用法：`NTP_HOST=... NTP_PORT=4123 NTP_KEY=... scripts/ntp/start_ntp_pressure.sh`

## 目录
- `docs/specs/core.md`：唯一主规范（SSOT）
- `loadtests/`：HTTP 与长连接压测脚本
- `apis/`：REST API 封装
- `utils/`：配置与基础能力
- `pb/msync/`：现有 IM/MSync 协议生成模块，使用 `from pb.msync import msync_pb2`
- `pb/imfusion/`：全域通讯协议生成模块，使用 `from pb.imfusion import gateway_pb2`
- `proto/imfusion/`：全域通讯协议源文件与生成说明
- `tests/`：回归与校验
- `record/`：压测记录、问题记录、改动记录
