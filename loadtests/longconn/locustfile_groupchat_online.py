from __future__ import annotations

import json
import math
import queue
import random
import re
import string
import sys
import threading
import time
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from typing import Any, Optional, TypedDict

import gevent
from gevent import sleep as gevent_sleep
from locust import User, events, task
from locust.runners import LocalRunner, MasterRunner, WorkerRunner

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "src"):
    sp = str(p)
    if sp not in sys.path:
        sys.path.insert(0, sp)

from loadtests.common.config_center import LoadtestConfigCenter
from loadtests.common.longconn_cli import add_longconn_transport_args, resolve_longconn_transport
from loadtests.common.locust_runtime import (
    cli_num_users,
    env_flag,
    global_user_index_for_worker,
    local_worker_count,
    local_worker_index,
)
from utils.media_message import (
    AUDIO_SUFFIXES,
    IMAGE_SUFFIXES,
    MediaFilePool,
    default_authorization,
    download_received_media,
    normalize_message_type,
    resolve_media_dir,
    scene_media_block,
    upload_then_send,
)
from utils.msync_client import MsyncClient


@events.init_command_line_parser.add_listener
def _(parser):
    add_longconn_transport_args(parser)
    parser.add_argument("--group-count", type=int, default=1, help="群组数量")
    parser.add_argument("--members-per-group", type=int, default=100, help="每个群的完整成员数")
    parser.add_argument("--online-ratio", type=float, default=0.1, help="每个群上线比例，例如 0.1 表示 10%")
    parser.add_argument("--sender-per-group", type=int, default=1, help="每个群在线发送者人数")
    parser.add_argument("--group-msg-rps", type=float, default=1.0, help="每个发送者目标发送速率（条/秒）")
    parser.add_argument("--group-id-seed", type=str, default="", help="群 ID 起点，例如 group_10 会生成 group_10..group_N；空则读取 data_seed.group_id")
    parser.add_argument("--user-start-index", type=int, default=1, help="用户编号起点，例如 100000 会从 yc100000 开始")
    parser.add_argument("--group-message", type=str, default="", help="群消息正文，空则使用 config 中默认")
    parser.add_argument("--group-message-multiplier", type=int, default=1, help="群消息正文重复倍数")
    parser.add_argument(
        "--message-type",
        choices=("text", "image", "audio"),
        default=None,
        help="场景消息类型：text|image|audio；默认 text",
    )
    parser.add_argument("--media-image-dir", type=str, default="", help="图片目录（message_type=image）")
    parser.add_argument("--media-audio-dir", type=str, default="", help="音频目录（message_type=audio）")
    parser.add_argument(
        "--group-message-bytes",
        type=int,
        default=0,
        help="生成指定 UTF-8 字节数的群消息正文；>0 时覆盖 message * multiplier 逻辑",
    )
    parser.add_argument(
        "--group-message-pattern",
        choices=("formal", "repeat", "random"),
        default="formal",
        help="指定 --group-message-bytes 时的正文模式：formal=业务 JSON，repeat=高压缩重复文本，random=低压缩随机文本",
    )
    parser.add_argument(
        "--group-send-schedule",
        type=str,
        default="",
        help="所有用户在线后，激活发消息群数的时间表，格式 秒:群数,秒:群数；空表示所有群立即发送",
    )
    parser.add_argument(
        "--group-send-step-groups",
        type=int,
        default=0,
        help="默认递增时间表的每阶新增群数；0 表示不启用递增，所有群立即发送",
    )
    parser.add_argument(
        "--group-send-step-interval-s",
        type=float,
        default=300.0,
        help="默认递增时间表每阶间隔秒数",
    )
    parser.add_argument(
        "--group-send-start-online-users",
        type=int,
        default=0,
        help="达到多少在线用户后开始发消息；0 表示等本次目标用户全部在线后再开始",
    )
    parser.add_argument(
        "--group-target-users",
        type=int,
        default=0,
        help="本次群组压测目标在线用户数；0 表示按 -u/配置推导",
    )
    parser.add_argument(
        "--group-user-ramp-schedule",
        type=str,
        default="",
        help="运行中调整目标用户数的时间表，格式 秒:用户数,秒:用户数；空表示不调整",
    )
    parser.add_argument(
        "--group-user-ramp-spawn-rate",
        type=float,
        default=20.0,
        help="用户数分阶段调整时的拉起速率（用户/秒）",
    )
    parser.add_argument(
        "--enable-lz4-compression",
        action="store_true",
        help="启用 transport 级 LZ4 压缩；默认读取 config，传入则强制开启",
    )
    parser.add_argument(
        "--disable-lz4-compression",
        action="store_true",
        help="关闭 transport 级 LZ4 压缩；优先级高于 config 和 --enable-lz4-compression",
    )
    parser.add_argument("--worker-count", type=int, default=None, help="分布式 worker 总数；K8s 多 worker 时用于稳定分配用户编号")
    parser.add_argument("--enable-receive-metrics", action="store_true", help="开启下行收包解析指标；默认关闭以减少压测机开销")
    parser.add_argument("--enable-ack-metrics", action="store_true", help="开启 send_to_ack 指标；默认关闭以减少压测机开销")


@events.init.add_listener
def _keep_running_when_requests_fail(environment, **_kwargs):
    parsed = getattr(environment, "parsed_options", None)
    if parsed is not None and hasattr(parsed, "exit_code_on_error"):
        parsed.exit_code_on_error = 0
    _load_runtime_scenario(environment)

    def _handle_online_users_report(environment, msg):
        data = msg.data if isinstance(msg.data, dict) else {}
        try:
            online_users = int(data.get("online_users", 0))
        except Exception:
            online_users = 0
        with _WORKER_ONLINE_COUNTS_LOCK:
            _WORKER_ONLINE_COUNTS[str(msg.node_id)] = max(0, online_users)
        _maybe_broadcast_send_start(environment)

    def _handle_send_start(environment, msg):
        data = msg.data if isinstance(msg.data, dict) else {}
        try:
            online_users = int(data.get("online_users", 0))
        except Exception:
            online_users = _local_online_users_count()
        try:
            target_total_users = int(data.get("target_total_users", 0))
        except Exception:
            target_total_users = _target_online_users()
        _enable_send_start(
            environment,
            online_users=max(0, online_users),
            target_total_users=max(0, target_total_users),
            source="worker",
        )

    runner = getattr(environment, "runner", None)
    if isinstance(runner, MasterRunner):
        runner.register_message(_MSG_ONLINE_USERS_REPORT, _handle_online_users_report)
        _start_user_ramp_scheduler(environment)
    elif isinstance(runner, WorkerRunner):
        runner.register_message(_MSG_SEND_START, _handle_send_start)
    elif isinstance(runner, LocalRunner):
        _start_user_ramp_scheduler(environment)

    gevent.spawn(_online_users_reporter, environment)


@events.quitting.add_listener
def _ignore_request_failure_exit_code(environment, **_kwargs):
    if getattr(environment, "process_exit_code", 0):
        environment.process_exit_code = 0


_CENTER = LoadtestConfigCenter.get()
_SEED = _CENTER.data_seed_config()


@dataclass(frozen=True)
class GroupchatScenarioConfig:
    group_count: int
    members_per_group: int
    online_ratio: float
    online_members_per_group: int
    sender_per_group: int
    group_msg_rps: float
    task_interval_s: float
    user_prefix: str
    user_start_index: int
    pad: int
    password: str
    message: str
    message_multiplier: int
    message_bytes: int
    message_pattern: str
    message_type: str
    media_image_dir: str
    media_audio_dir: str
    send_schedule: tuple[tuple[float, int], ...]
    max_active_groups: int
    send_start_online_users: int
    app_key: str
    host: str
    port: int
    mode: str
    use_ssl: bool
    path: str
    client_resource: str
    debug: bool
    console_log: bool
    enable_lz4_compression: bool
    msync_compress_algorimth: int
    ntp_key: str
    group_ids: tuple[str, ...]
    enable_receive_metrics: bool
    enable_ack_metrics: bool


_MEDIA_POOL: MediaFilePool | None = None
_MEDIA_POOL_KEY: tuple[str, str] | None = None
_MEDIA_POOL_LOCK = threading.Lock()


def _get_media_pool(cfg: GroupchatScenarioConfig) -> MediaFilePool:
    global _MEDIA_POOL, _MEDIA_POOL_KEY
    if cfg.message_type == "image":
        key = ("image", cfg.media_image_dir)
        if not cfg.media_image_dir:
            raise RuntimeError("message_type=image 需要 --media-image-dir 或 scene media.image_dir")
        with _MEDIA_POOL_LOCK:
            if _MEDIA_POOL is None or _MEDIA_POOL_KEY != key:
                _MEDIA_POOL = MediaFilePool(cfg.media_image_dir, IMAGE_SUFFIXES, kind="image")
                _MEDIA_POOL_KEY = key
            return _MEDIA_POOL
    if cfg.message_type == "audio":
        key = ("audio", cfg.media_audio_dir)
        if not cfg.media_audio_dir:
            raise RuntimeError("message_type=audio 需要 --media-audio-dir 或 scene media.audio_dir")
        with _MEDIA_POOL_LOCK:
            if _MEDIA_POOL is None or _MEDIA_POOL_KEY != key:
                _MEDIA_POOL = MediaFilePool(cfg.media_audio_dir, AUDIO_SUFFIXES, kind="audio")
                _MEDIA_POOL_KEY = key
            return _MEDIA_POOL
    raise RuntimeError(f"no media pool for message_type={cfg.message_type}")


class ConnectKwargs(TypedDict):
    ip: str
    port: int
    transport: str
    use_ssl: bool


class GroupchatConnectError(RuntimeError):
    def __init__(self, stage: str, detail: str):
        super().__init__(f"{stage}: {detail}")
        self.stage = stage
        self.detail = detail


_USER_COUNTER = count(1)
_ONLINE_USERS: set[str] = set()
_ONLINE_USERS_SNAPSHOT: tuple[str, ...] = ()
_ONLINE_USERS_LOCK = threading.Lock()
_ONLINE_USERS_READY_REPORTED = False
_ONLINE_USERS_READY_LOCK = threading.Lock()
_SEND_START_EVENT = threading.Event()
_SEND_START_MONO: float | None = None
_SEND_START_REPORTED = False
_SEND_START_REPORTED_LOCK = threading.Lock()
_WORKER_ONLINE_COUNTS: dict[str, int] = {}
_WORKER_ONLINE_COUNTS_LOCK = threading.Lock()
_ONLINE_USERS_REPORT_INTERVAL_S = 1.0
_MSG_ONLINE_USERS_REPORT = "groupchat_online_users_report"
_MSG_SEND_START = "groupchat_send_start"
_SCENARIO_CACHE: GroupchatScenarioConfig | None = None
_SCENARIO_CACHE_LOCK = threading.Lock()
_RUN_TARGET_USERS: int | None = None
_USER_RAMP_GREENLET = None


def _fmt_user(prefix: str, idx: int, pad: int) -> str:
    if pad > 0:
        return f"{prefix}{idx:0{pad}d}"
    return f"{prefix}{idx}"


def _refresh_online_users_snapshot_locked() -> None:
    global _ONLINE_USERS_SNAPSHOT
    _ONLINE_USERS_SNAPSHOT = tuple(_ONLINE_USERS)


def _mark_online_users_ready_reported() -> bool:
    global _ONLINE_USERS_READY_REPORTED
    with _ONLINE_USERS_READY_LOCK:
        if _ONLINE_USERS_READY_REPORTED:
            return False
        _ONLINE_USERS_READY_REPORTED = True
        return True


def _mark_send_start_reported() -> bool:
    global _SEND_START_REPORTED
    with _SEND_START_REPORTED_LOCK:
        if _SEND_START_REPORTED:
            return False
        _SEND_START_REPORTED = True
        return True


def _local_online_users_count() -> int:
    with _ONLINE_USERS_LOCK:
        return len(_ONLINE_USERS)


def _target_online_users() -> int:
    cfg = _SCENARIO_CACHE
    if cfg is None:
        return 0
    configured_total = cfg.group_count * cfg.online_members_per_group
    if _RUN_TARGET_USERS is not None and _RUN_TARGET_USERS >= 1:
        return min(_RUN_TARGET_USERS, configured_total)
    return configured_total


def _send_start_online_users() -> int:
    cfg = _SCENARIO_CACHE
    target_total_users = _target_online_users()
    if cfg is None or cfg.send_start_online_users < 1:
        return target_total_users
    return min(cfg.send_start_online_users, target_total_users)


def _total_reported_online_users() -> int:
    with _WORKER_ONLINE_COUNTS_LOCK:
        return sum(_WORKER_ONLINE_COUNTS.values())


def _enable_send_start(environment: Any, *, online_users: int, target_total_users: int, source: str) -> None:
    global _SEND_START_MONO
    if _SEND_START_EVENT.is_set():
        return
    _SEND_START_MONO = time.monotonic()
    _SEND_START_EVENT.set()
    if _mark_send_start_reported():
        events.request.fire(
            request_type="im",
            name="groupchat_send_start",
            response_time=float(online_users),
            response_length=0,
            exception=None,
            context={
                "online_users": online_users,
                "target_total_users": target_total_users,
                "source": source,
            },
        )


def _maybe_broadcast_send_start(environment: Any) -> None:
    runner = getattr(environment, "runner", None)
    target_total_users = _target_online_users()
    send_start_online_users = _send_start_online_users()
    if target_total_users < 1 or _SEND_START_EVENT.is_set():
        return

    if isinstance(runner, MasterRunner):
        online_users = _total_reported_online_users()
        if online_users >= send_start_online_users:
            _enable_send_start(
                environment,
                online_users=online_users,
                target_total_users=target_total_users,
                source="master",
            )
            runner.send_message(
                _MSG_SEND_START,
                data={
                    "online_users": online_users,
                    "target_total_users": target_total_users,
                    "send_start_online_users": send_start_online_users,
                    "ts_ms": int(time.time() * 1000),
                },
            )
    elif isinstance(runner, LocalRunner):
        online_users = _local_online_users_count()
        if online_users >= send_start_online_users:
            _enable_send_start(
                environment,
                online_users=online_users,
                target_total_users=target_total_users,
                source="local",
            )


def _online_users_reporter(environment: Any) -> None:
    while True:
        gevent_sleep(_ONLINE_USERS_REPORT_INTERVAL_S)
        try:
            runner = getattr(environment, "runner", None)
            _maybe_broadcast_send_start(environment)
            if isinstance(runner, WorkerRunner) and not _SEND_START_EVENT.is_set():
                runner.send_message(
                    _MSG_ONLINE_USERS_REPORT,
                    data={
                        "online_users": _local_online_users_count(),
                        "target_total_users": _target_online_users(),
                        "send_start_online_users": _send_start_online_users(),
                        "ts_ms": int(time.time() * 1000),
                    },
                )
        except Exception:
            continue


def _build_group_ids(seed_group_id: str, group_count: int) -> tuple[str, ...]:
    seed = str(seed_group_id or "").strip() or "group_1"
    m = re.match(r"^(.*?)(\d+)$", seed)
    if m:
        prefix = m.group(1)
        start = int(m.group(2))
        return tuple(f"{prefix}{start + i}" for i in range(group_count))
    base = seed if seed.endswith("_") else f"{seed}_"
    return tuple(f"{base}{i}" for i in range(1, group_count + 1))


def _parse_duration_s(raw: str, field: str) -> float:
    text = str(raw or "").strip().lower()
    if not text:
        raise RuntimeError(f"{field} 时间不能为空")
    try:
        if text.endswith("ms"):
            return float(text[:-2]) / 1000.0
        if text.endswith("s"):
            return float(text[:-1])
        if text.endswith("m"):
            return float(text[:-1]) * 60.0
        if text.endswith("h"):
            return float(text[:-1]) * 3600.0
        return float(text)
    except ValueError as exc:
        raise RuntimeError(f"{field} 时间格式错误: {raw}") from exc


def _parse_send_schedule(raw: str) -> tuple[tuple[float, int], ...]:
    text = str(raw or "").strip()
    if not text:
        raise RuntimeError("--group-send-schedule 不能为空")

    points: list[tuple[float, int]] = []
    for item in text.split(","):
        part = item.strip()
        if not part:
            continue
        offset_raw, sep, count_raw = part.partition(":")
        if not sep:
            raise RuntimeError(f"--group-send-schedule 格式错误: {part}，应为 秒:群数")
        offset_s = _parse_duration_s(offset_raw, "--group-send-schedule")
        try:
            count = int(str(count_raw).strip())
        except ValueError as exc:
            raise RuntimeError(f"--group-send-schedule 群数格式错误: {part}") from exc
        if count < 0:
            raise RuntimeError(f"--group-send-schedule 群数必须 >= 0，当前={part}")
        points.append((offset_s, count))

    if not points:
        raise RuntimeError("--group-send-schedule 至少需要一个阶梯")
    points.sort(key=lambda p: p[0])
    return tuple(points)


def _parse_user_ramp_schedule(raw: str) -> tuple[tuple[float, int], ...]:
    text = str(raw or "").strip()
    if not text:
        return ()

    points: list[tuple[float, int]] = []
    for item in text.split(","):
        part = item.strip()
        if not part:
            continue
        offset_raw, sep, count_raw = part.partition(":")
        if not sep:
            raise RuntimeError(f"--group-user-ramp-schedule 格式错误: {part}，应为 秒:用户数")
        offset_s = _parse_duration_s(offset_raw, "--group-user-ramp-schedule")
        try:
            count = int(str(count_raw).strip())
        except ValueError as exc:
            raise RuntimeError(f"--group-user-ramp-schedule 用户数格式错误: {part}") from exc
        if count < 1:
            raise RuntimeError(f"--group-user-ramp-schedule 用户数必须 >= 1，当前={part}")
        points.append((offset_s, count))

    points.sort(key=lambda p: p[0])
    return tuple(points)


def _start_user_ramp_scheduler(environment: Any) -> None:
    global _USER_RAMP_GREENLET
    if _USER_RAMP_GREENLET is not None:
        return

    runner = getattr(environment, "runner", None)
    if not isinstance(runner, (LocalRunner, MasterRunner)):
        return

    parsed = getattr(environment, "parsed_options", None)
    if parsed is None:
        return

    schedule = _parse_user_ramp_schedule(getattr(parsed, "group_user_ramp_schedule", ""))
    if not schedule:
        return

    spawn_rate = float(getattr(parsed, "group_user_ramp_spawn_rate", 20.0) or 20.0)
    if spawn_rate <= 0:
        raise RuntimeError("--group-user-ramp-spawn-rate 必须 > 0")

    def _run() -> None:
        start_mono = time.monotonic()
        for offset_s, target_users in schedule:
            delay_s = offset_s - (time.monotonic() - start_mono)
            if delay_s > 0:
                gevent_sleep(delay_s)
            try:
                runner.start(user_count=target_users, spawn_rate=spawn_rate)
            except Exception as exc:
                events.request.fire(
                    request_type="im",
                    name="group_user_ramp_error",
                    response_time=0.0,
                    response_length=0,
                    exception=exc,
                    context={"target_users": target_users, "spawn_rate": spawn_rate, "offset_s": offset_s},
                )
                return
            events.request.fire(
                request_type="im",
                name="group_user_ramp",
                response_time=float(target_users),
                response_length=0,
                exception=None,
                context={"target_users": target_users, "spawn_rate": spawn_rate, "offset_s": offset_s},
            )

    _USER_RAMP_GREENLET = gevent.spawn(_run)


def _build_default_send_schedule(*, group_count: int, step_groups: int, step_interval_s: float) -> tuple[tuple[float, int], ...]:
    if step_groups <= 0:
        return ((0.0, group_count),)
    if step_interval_s <= 0:
        raise RuntimeError("--group-send-step-interval-s 必须 > 0")
    points: list[tuple[float, int]] = []
    active = step_groups
    offset_s = 0.0
    while active < group_count:
        points.append((offset_s, active))
        active += step_groups
        offset_s += step_interval_s
    points.append((offset_s, group_count))
    return tuple(points)


def _active_group_count(cfg: GroupchatScenarioConfig) -> int:
    if not _SEND_START_EVENT.is_set() or _SEND_START_MONO is None:
        return 0
    elapsed_s = max(0.0, time.monotonic() - _SEND_START_MONO)
    active = 0
    for offset_s, count in cfg.send_schedule:
        if elapsed_s >= offset_s:
            active = count
        else:
            break
    return min(active, cfg.max_active_groups)


def _utf8_size(text: str) -> int:
    return len(text.encode("utf-8"))


def _repeat_to_bytes(seed: str, target_bytes: int) -> str:
    if target_bytes < 1:
        raise RuntimeError("--group-message-bytes 必须 >= 1")
    seed_bytes = seed.encode("utf-8")
    if not seed_bytes:
        raise RuntimeError("message seed must not be empty")
    repeats = (target_bytes // len(seed_bytes)) + 2
    text = seed * repeats
    return text.encode("utf-8")[:target_bytes].decode("utf-8", errors="ignore")


def _random_message_bytes(target_bytes: int) -> str:
    alphabet = string.ascii_letters + string.digits + "-_"
    return "".join(random.choices(alphabet, k=target_bytes))


def _formal_message_bytes(target_bytes: int) -> str:
    if target_bytes < 1:
        raise RuntimeError("--group-message-bytes 必须 >= 1")

    template = {
        "type": "GROUP_CHAT",
        "platform": "android",
        "sdk": "msync",
        "appVersion": "6.0.0",
        "traceId": "trace-0000000000000000",
        "sessionId": "session-0000000000000000",
        "contentType": "text",
        "ext": {
            "source": "locust",
            "region": "tke",
            "route": "groupchat",
            "compress": "lz4",
        },
        "payload": "",
    }
    prefix = json.dumps(template, ensure_ascii=True, separators=(",", ":"))
    marker = '"payload":""'
    marker_pos = prefix.find(marker)
    if marker_pos < 0:
        raise RuntimeError("formal message template missing payload marker")
    head = prefix[: marker_pos + len('"payload":"')]
    tail = prefix[marker_pos + len(marker) - 1 :]
    fixed_size = _utf8_size(head + tail)
    if target_bytes < fixed_size:
        raise RuntimeError(
            f"--group-message-bytes={target_bytes} too small for formal pattern; minimum={fixed_size}"
        )

    filler_size = target_bytes - fixed_size
    fragments = (
        "Lorem ipsum dolor sit amet, consectetur adipiscing elit. "
        "groupchat message payload route normal text ext profile "
    )
    filler = _repeat_to_bytes(fragments, filler_size) if filler_size else ""
    message = head + filler + tail
    actual_size = _utf8_size(message)
    if actual_size != target_bytes:
        raise RuntimeError(f"formal message size mismatch: expected={target_bytes}, actual={actual_size}")
    return message


def _build_message_body(*, base_message: str, multiplier: int, target_bytes: int, pattern: str) -> str:
    if target_bytes <= 0:
        return base_message * multiplier
    if pattern == "formal":
        return _formal_message_bytes(target_bytes)
    if pattern == "repeat":
        return _repeat_to_bytes(base_message or "hello", target_bytes)
    if pattern == "random":
        return _random_message_bytes(target_bytes)
    raise RuntimeError("--group-message-pattern 必须是 formal、repeat 或 random")


def _client_options(cfg: GroupchatScenarioConfig) -> dict[str, object]:
    return {
        "app_key": cfg.app_key,
        "device_uuid": "locust-" + "".join(random.choices(string.ascii_lowercase + string.digits, k=8)),
        "client_resource": cfg.client_resource,
        "using_https": cfg.use_ssl,
        "os_type": 2,
        "sdk_version": "4.16.0",
        "debug_mode": cfg.debug,
        "enable_console_log": cfg.console_log,
        "websocket_path": cfg.path,
        "enable_lz4_compression": cfg.enable_lz4_compression,
        "msync_compress_algorimth": cfg.msync_compress_algorimth,
        "ntp_key": cfg.ntp_key,
    }


def _connect_kwargs(cfg: GroupchatScenarioConfig) -> ConnectKwargs:
    transport = "websocket" if cfg.mode in ("ws", "wss", "websocket") else "tcp"
    return {
        "ip": cfg.host,
        "port": cfg.port,
        "transport": transport,
        "use_ssl": bool(cfg.use_ssl),
    }


def _load_runtime_scenario(environment) -> GroupchatScenarioConfig:
    global _RUN_TARGET_USERS, _SCENARIO_CACHE
    with _SCENARIO_CACHE_LOCK:
        if _SCENARIO_CACHE is not None:
            return _SCENARIO_CACHE

        lc = _CENTER.longconn()
        parsed = getattr(environment, "parsed_options", None)
        if parsed is None:
            raise RuntimeError("locust runtime options not initialized")

        group_count = int(getattr(parsed, "group_count", 1) or 1)
        members_per_group = int(getattr(parsed, "members_per_group", 100) or 100)
        online_ratio = float(getattr(parsed, "online_ratio", 0.1) or 0.1)
        sender_per_group = int(getattr(parsed, "sender_per_group", 1) or 1)
        group_msg_rps = float(getattr(parsed, "group_msg_rps", 1.0) or 1.0)
        group_seed_raw = str(getattr(parsed, "group_id_seed", "") or _SEED.group_id).strip()
        user_start_index = int(getattr(parsed, "user_start_index", 1) or 1)
        message_multiplier = int(getattr(parsed, "group_message_multiplier", 1) or 1)
        message_bytes = int(getattr(parsed, "group_message_bytes", 0) or 0)
        message_pattern = str(getattr(parsed, "group_message_pattern", "formal") or "formal").strip().lower()
        send_schedule_raw = str(getattr(parsed, "group_send_schedule", "") or "").strip()
        send_step_groups = int(getattr(parsed, "group_send_step_groups", 0) or 0)
        send_step_interval_s = float(getattr(parsed, "group_send_step_interval_s", 300.0) or 300.0)
        send_start_online_users = int(getattr(parsed, "group_send_start_online_users", 0) or 0)
        group_target_users = int(getattr(parsed, "group_target_users", 0) or 0)
        msg = str(getattr(parsed, "group_message", "") or "").strip()
        enable_receive_metrics = bool(getattr(parsed, "enable_receive_metrics", False))
        enable_ack_metrics = bool(getattr(parsed, "enable_ack_metrics", False))
        enable_lz4_cli = bool(getattr(parsed, "enable_lz4_compression", False))
        disable_lz4_cli = bool(getattr(parsed, "disable_lz4_compression", False))

        scene_media = scene_media_block(_CENTER.loc)
        message_type = normalize_message_type(
            str(getattr(parsed, "message_type", None) or "text"),
            allowed=("text", "image", "audio"),
            default="text",
        )
        media_image_dir = resolve_media_dir(
            cli_value=getattr(parsed, "media_image_dir", ""),
            scene_media=scene_media,
            key="image_dir",
        )
        media_audio_dir = resolve_media_dir(
            cli_value=getattr(parsed, "media_audio_dir", ""),
            scene_media=scene_media,
            key="audio_dir",
        )

        if group_count < 1:
            raise RuntimeError("--group-count 必须 >= 1")
        if members_per_group < 1:
            raise RuntimeError("--members-per-group 必须 >= 1")
        if online_ratio <= 0 or online_ratio > 1:
            raise RuntimeError("--online-ratio 必须在 0..1 范围内")
        online_members_per_group = math.floor(members_per_group * online_ratio)
        if online_members_per_group < 1:
            raise RuntimeError(
                "--online-ratio 对应的每群在线人数必须 >= 1，"
                f"当前 members_per_group={members_per_group}, online_ratio={online_ratio}"
            )
        if sender_per_group < 1 or sender_per_group > online_members_per_group:
            raise RuntimeError("--sender-per-group 必须在 1..online_members_per_group 范围内")
        if group_msg_rps <= 0:
            raise RuntimeError("--group-msg-rps 必须 > 0")
        if user_start_index < 1:
            raise RuntimeError("--user-start-index 必须 >= 1")
        if message_multiplier < 1:
            raise RuntimeError("--group-message-multiplier 必须 >= 1")
        if message_bytes < 0:
            raise RuntimeError("--group-message-bytes 必须 >= 0")
        if message_pattern not in ("formal", "repeat", "random"):
            raise RuntimeError("--group-message-pattern 必须是 formal、repeat 或 random")
        if send_step_groups < 0:
            raise RuntimeError("--group-send-step-groups 必须 >= 0")
        if send_step_interval_s <= 0:
            raise RuntimeError("--group-send-step-interval-s 必须 > 0")
        if send_start_online_users < 0:
            raise RuntimeError("--group-send-start-online-users 必须 >= 0")
        if group_target_users < 0:
            raise RuntimeError("--group-target-users 必须 >= 0")
        send_schedule = (
            _parse_send_schedule(send_schedule_raw)
            if send_schedule_raw
            else _build_default_send_schedule(
                group_count=group_count,
                step_groups=send_step_groups,
                step_interval_s=send_step_interval_s,
            )
        )
        max_active_groups = min(group_count, max(count for _offset_s, count in send_schedule))

        host, port, mode, use_ssl, path = resolve_longconn_transport(parsed, lc)
        base_message = msg or lc.message or "hello"
        message = _build_message_body(
            base_message=base_message,
            multiplier=message_multiplier,
            target_bytes=message_bytes,
            pattern=message_pattern,
        )
        group_ids = _build_group_ids(group_seed_raw, group_count)
        configured_total = group_count * online_members_per_group
        cli_users = cli_num_users(environment)
        if group_target_users >= 1:
            _RUN_TARGET_USERS = min(group_target_users, configured_total)
        else:
            _RUN_TARGET_USERS = cli_users
        enable_lz4_compression = bool(lc.enable_lz4_compression)
        if enable_lz4_cli:
            enable_lz4_compression = True
        if disable_lz4_cli:
            enable_lz4_compression = False

        _SCENARIO_CACHE = GroupchatScenarioConfig(
            group_count=group_count,
            members_per_group=members_per_group,
            online_ratio=online_ratio,
            online_members_per_group=online_members_per_group,
            sender_per_group=sender_per_group,
            group_msg_rps=group_msg_rps,
            task_interval_s=1.0 / group_msg_rps,
            user_prefix=_SEED.user_prefix,
            user_start_index=user_start_index,
            pad=_SEED.user_pad,
            password=_SEED.user_password,
            message=message,
            message_multiplier=message_multiplier,
            message_bytes=message_bytes,
            message_pattern=message_pattern,
            message_type=message_type,
            media_image_dir=media_image_dir,
            media_audio_dir=media_audio_dir,
            send_schedule=send_schedule,
            max_active_groups=max_active_groups,
            send_start_online_users=send_start_online_users,
            app_key=lc.app_key,
            host=host,
            port=port,
            mode=mode,
            use_ssl=use_ssl,
            path=path,
            client_resource=lc.client_resource,
            debug=lc.debug,
            console_log=lc.console_log,
            enable_lz4_compression=enable_lz4_compression,
            msync_compress_algorimth=lc.msync_compress_algorimth,
            ntp_key=lc.ntp_key,
            group_ids=group_ids,
            enable_receive_metrics=enable_receive_metrics,
            enable_ack_metrics=enable_ack_metrics,
        )
        if message_type in ("image", "audio"):
            _get_media_pool(_SCENARIO_CACHE)
        return _SCENARIO_CACHE


class GroupchatOnlineUser(User):
    abstract = False

    def wait_time(self) -> float:
        if getattr(self, "is_sender", False):
            cfg = getattr(self, "cfg", None)
            interval_s = getattr(cfg, "task_interval_s", 0.01)
            return min(0.01, max(0.001, interval_s * 0.1))
        return 1.0

    def _pace_sender_before_send(self) -> None:
        interval_s = max(0.001, self.cfg.task_interval_s)
        now = time.monotonic()
        next_send_at = self._next_send_at_mono
        if next_send_at is None:
            self._next_send_at_mono = now + interval_s
            return
        if next_send_at > now:
            gevent_sleep(next_send_at - now)
            now = time.monotonic()
        next_send_at += interval_s
        if next_send_at < now:
            next_send_at = now + interval_s
        self._next_send_at_mono = next_send_at

    def __init__(self, environment):
        super().__init__(environment)
        self.cfg = _load_runtime_scenario(environment)
        self._expected_total = self.cfg.group_count * self.cfg.online_members_per_group
        self._ring_total = self._expected_total

        raw_idx = next(_USER_COUNTER)
        self.worker_index = local_worker_index(environment)
        self.worker_count = local_worker_count(environment)
        self.user_idx = global_user_index_for_worker(
            raw_idx,
            ring_total=self._ring_total,
            worker_index=self.worker_index,
            worker_count=self.worker_count,
            allow_surplus=True,
        )
        self.is_surplus_user = self.user_idx is None
        if self.is_surplus_user:
            self.username = ""
            self.secret = ""
            self.group_id = ""
            self.group_seq = 0
            self.group_pos = 0
            self.full_member_pos = 0
            self.is_sender = False
            self.client = None
            self.is_online = False
            self._last_online_users_report_second = -1
            self._connect_exhausted = True
            self._metric_q = queue.SimpleQueue()
            self._target_send_rps_reported = True
            self._next_send_at_mono = None
            self._send_enabled_at_mono = None
            return

        group_seq = ((self.user_idx - 1) // self.cfg.online_members_per_group) + 1
        if group_seq > self.cfg.group_count:
            raise RuntimeError(f"用户分群越界: user_idx={self.user_idx}, group_seq={group_seq}")
        self.group_seq = group_seq
        self.group_id = self.cfg.group_ids[group_seq - 1]
        self.group_pos = ((self.user_idx - 1) % self.cfg.online_members_per_group) + 1
        self.full_member_pos = self.group_pos
        full_member_offset = (group_seq - 1) * self.cfg.members_per_group + self.full_member_pos
        account_idx = self.cfg.user_start_index + full_member_offset - 1
        self.username = _fmt_user(self.cfg.user_prefix, account_idx, self.cfg.pad)
        self.secret = self.cfg.password
        self.is_sender = self.group_pos <= self.cfg.sender_per_group

        self.client: Optional[MsyncClient] = None
        self.is_online = False
        self._last_online_users_report_second = -1
        self._connect_exhausted = False
        self._metric_q: queue.SimpleQueue[tuple[str, float, dict, Optional[Exception]]] = queue.SimpleQueue()
        self._target_send_rps_reported = False
        self._next_send_at_mono: Optional[float] = None
        self._send_enabled_at_mono: Optional[float] = None
        self._last_active_group_report_second = -1

    def _fire_event(self, name: str, exception: Optional[Exception] = None, response_time: float = 0.0, context=None):
        events.request.fire(
            request_type="im",
            name=name,
            response_time=max(0.0, response_time),
            response_length=0,
            exception=exception,
            context=context or {},
        )

    def _enqueue_metric(self, name: str, response_time: float = 0.0, context=None, exception: Optional[Exception] = None):
        self._metric_q.put((name, response_time, context or {}, exception))

    def _flush_metric_queue(self, max_items: int = 500):
        for _ in range(max_items):
            try:
                name, rt, ctx, exc = self._metric_q.get_nowait()
            except queue.Empty:
                break
            self._fire_event(name=name, response_time=rt, context=ctx, exception=exc)

    def _connect(self):
        if self.client is not None and self.is_online:
            return

        client = MsyncClient(_client_options(self.cfg))
        if self.cfg.enable_ack_metrics:
            client.on_server_ack = lambda meta_id, server_id, rt_ms: self._enqueue_metric(
                "send_to_ack",
                response_time=rt_ms if rt_ms is not None else 0.0,
                context={"meta_id": meta_id, "server_id": server_id, "user": self.username, "group_id": self.group_id},
            )
        if self.cfg.enable_receive_metrics:
            client.on_message_received = lambda from_user, to_user, text, msg_id: self._enqueue_metric(
                "receive_groupchat",
                context={
                    "from": from_user,
                    "to": to_user,
                    "msg_id": msg_id,
                    "text_len": len(text or ""),
                    "group_id": self.group_id,
                },
            )

            def _on_content(from_user, to_user, content, msg_id):
                self._enqueue_metric(
                    "receive_content",
                    context={
                        "from": from_user,
                        "to": to_user,
                        "msg_id": msg_id,
                        "content_type": getattr(content, "content_type_name", ""),
                        "group_id": self.group_id,
                    },
                )
                try:
                    download_received_media(
                        content,
                        authorization=default_authorization(),
                        on_metric=lambda name, rt, ctx, exc: self._enqueue_metric(
                            name, response_time=rt, context=ctx, exception=exc
                        ),
                        metric_context={
                            "from": from_user,
                            "to": to_user,
                            "msg_id": msg_id,
                            "group_id": self.group_id,
                        },
                    )
                except Exception as exc:
                    self._enqueue_metric(
                        "download_error",
                        exception=exc,
                        context={"from": from_user, "to": to_user, "msg_id": msg_id, "group_id": self.group_id},
                    )

            client.on_content_received = _on_content
        client.on_message_sent = lambda meta_id, target, kind: self._enqueue_metric(
            "sync_message_sent",
            context={"meta_id": meta_id, "target": target, "kind": kind, "user": self.username, "group_id": self.group_id},
        )
        client.on_sync_ql_sent = lambda queue_key, key: self._enqueue_metric(
            "sync_ql_sent",
            context={"queue": queue_key, "key": key, "user": self.username, "group_id": self.group_id},
        )
        client.on_sync_ql_received = lambda queue_key, meta_count, next_key, is_last: self._enqueue_metric(
            "sync_ql_received",
            context={
                "queue": queue_key,
                "meta_count": meta_count,
                "next_key": next_key,
                "is_last": is_last,
                "user": self.username,
                "group_id": self.group_id,
            },
        )
        client.on_sync_ql_meta = lambda queue_key, meta_id, ns: self._enqueue_metric(
            "sync_ql_received_meta",
            context={"queue": queue_key, "meta_id": meta_id, "ns": ns, "user": self.username, "group_id": self.group_id},
        )

        def _on_disconnect(reason: str) -> None:
            with _ONLINE_USERS_LOCK:
                _ONLINE_USERS.discard(self.username)
                _refresh_online_users_snapshot_locked()
            self.is_online = False
            self._connect_exhausted = True
            self._send_enabled_at_mono = None
            self._next_send_at_mono = None
            self._enqueue_metric(
                "disconnect",
                context={
                    "user": self.username,
                    "group_id": self.group_id,
                    "reason": reason,
                    "user_idx": self.user_idx,
                    "worker_index": self.worker_index,
                    "worker_count": self.worker_count,
                },
            )

        client.on_disconnect = _on_disconnect

        connect_stage = "connect"
        try:
            conn = _connect_kwargs(self.cfg)
            client.connect(
                ip=conn["ip"],
                port=conn["port"],
                transport=conn["transport"],
                use_ssl=conn["use_ssl"],
            )
            connect_stage = "login"
            ok = client.login(self.username, self.secret)
            if not ok:
                raise GroupchatConnectError(
                    connect_stage,
                    (
                        f"login failed for {self.username}; "
                        f"code={client.last_login_error_code}({client.last_login_error_name}); "
                        f"reason={client.last_login_reason}; "
                        f"host={self.cfg.host}:{self.cfg.port}; mode={self.cfg.mode}; app_key={self.cfg.app_key}"
                    ),
                )
            client.start_receiving(lambda _msg: None, emit_metrics=self.cfg.enable_receive_metrics)
            self._enqueue_metric("group_online", context={"user": self.username, "group_id": self.group_id})
        except Exception as exc:
            client.disconnect()
            if isinstance(exc, GroupchatConnectError):
                raise
            raise GroupchatConnectError(connect_stage, str(exc)) from exc

        self.client = client
        self.is_online = True
        self._connect_exhausted = False
        self._next_send_at_mono = None
        if self.is_sender:
            self._send_enabled_at_mono = time.monotonic() + random.uniform(3.0, 5.0)
        else:
            self._send_enabled_at_mono = None

        with _ONLINE_USERS_LOCK:
            _ONLINE_USERS.add(self.username)
            _refresh_online_users_snapshot_locked()
        _maybe_broadcast_send_start(self.environment)

    def _disconnect(self):
        with _ONLINE_USERS_LOCK:
            _ONLINE_USERS.discard(self.username)
            _refresh_online_users_snapshot_locked()
        _maybe_broadcast_send_start(self.environment)

        self._send_enabled_at_mono = None
        self._next_send_at_mono = None

        if self.client is not None:
            self.client.disconnect()
        self.client = None
        self.is_online = False

    def _report_online_users_metric(self) -> None:
        if self.user_idx != 1:
            return

        current_online_users = len(_ONLINE_USERS_SNAPSHOT)
        context = {
            "online_users": current_online_users,
            "target_total_users": self._ring_total,
            "active_groups": self.cfg.group_count,
            "members_per_group": self.cfg.members_per_group,
            "online_ratio": self.cfg.online_ratio,
            "online_members_per_group": self.cfg.online_members_per_group,
            "sender_per_group": self.cfg.sender_per_group,
            "group_msg_rps": self.cfg.group_msg_rps,
            "send_start_online_users": _send_start_online_users(),
        }

        if current_online_users >= self._ring_total:
            if _mark_online_users_ready_reported():
                self._fire_event("online_users_ready", response_time=float(current_online_users), context=context)
            return

        elapsed_bucket = int(time.monotonic())
        if elapsed_bucket == self._last_online_users_report_second:
            return
        self._last_online_users_report_second = elapsed_bucket
        self._fire_event("online_users", response_time=float(current_online_users), context=context)

    def _report_target_send_rps_once(self) -> None:
        if self.user_idx != 1 or self._target_send_rps_reported or self.cfg.send_schedule != ((0.0, self.cfg.group_count),):
            return
        self._target_send_rps_reported = True
        target_send_rps = self.cfg.group_count * self.cfg.sender_per_group * self.cfg.group_msg_rps
        self._fire_event(
            "target_send_rps",
            response_time=target_send_rps,
            context={
                "group_count": self.cfg.group_count,
                "group_msg_rps": self.cfg.group_msg_rps,
                "sender_per_group": self.cfg.sender_per_group,
                "send_start_online_users": _send_start_online_users(),
            },
        )

    def _report_active_group_metric(self) -> None:
        if self.user_idx != 1 or not _SEND_START_EVENT.is_set():
            return
        elapsed_bucket = int(time.monotonic())
        if elapsed_bucket == self._last_active_group_report_second:
            return
        self._last_active_group_report_second = elapsed_bucket
        active_groups = _active_group_count(self.cfg)
        target_send_rps = active_groups * self.cfg.sender_per_group * self.cfg.group_msg_rps
        self._fire_event(
            "active_groups",
            response_time=float(active_groups),
            context={
                "active_groups": active_groups,
                "max_active_groups": self.cfg.max_active_groups,
                "send_schedule": self.cfg.send_schedule,
                "sender_per_group": self.cfg.sender_per_group,
                "group_msg_rps": self.cfg.group_msg_rps,
                "target_send_rps": target_send_rps,
            },
        )
        self._fire_event(
            "target_send_rps",
            response_time=float(target_send_rps),
            context={
                "active_groups": active_groups,
                "sender_per_group": self.cfg.sender_per_group,
                "group_msg_rps": self.cfg.group_msg_rps,
                "target_send_rps": target_send_rps,
            },
        )

    def _report_group_send_count(self) -> None:
        self._fire_event(
            f"send_group_{self.group_id}",
            response_time=0.0,
            context={"group_id": self.group_id, "sender": self.username},
        )

    def _send_group_message(self) -> None:
        if self.cfg.message_type == "text":
            self.client.send_group_message(self.group_id, self.cfg.message)
            self._enqueue_metric(
                "send_text",
                context={"user": self.username, "group_id": self.group_id, "message_type": "text"},
            )
            return

        pool = _get_media_pool(self.cfg)
        file_path = pool.pick(int(self.user_idx or 1))
        upload_then_send(
            self.client,
            chat_kind="groupchat",
            target=self.group_id,
            message_type=self.cfg.message_type,
            file_path=file_path,
            authorization=default_authorization(),
            on_metric=lambda name, rt, ctx, exc: self._enqueue_metric(
                name, response_time=rt, context=ctx, exception=exc
            ),
            metric_context={"user": self.username, "group_id": self.group_id, "file": file_path.name},
        )

    def on_start(self):
        if self.is_surplus_user:
            return
        try:
            if env_flag("LOCUST_SHOW_USER_MAPPING") and self.user_idx <= min(5, self._ring_total):
                print(
                    "[groupchat_online_user_mapping]",
                    {
                        "worker_index": self.worker_index,
                        "worker_count": self.worker_count,
                        "user_idx": self.user_idx,
                        "username": self.username,
                        "group_id": self.group_id,
                        "group_seq": self.group_seq,
                        "group_pos": self.group_pos,
                        "full_member_pos": self.full_member_pos,
                        "is_sender": self.is_sender,
                    },
                )
            self._connect()
        except Exception as exc:
            self._connect_exhausted = True
            self._fire_event("connect_error", exception=exc, context={"user": self.username, "group_id": self.group_id})

    def on_stop(self):
        self._disconnect()

    @task
    def groupchat_send_once(self):
        if self.is_surplus_user:
            gevent_sleep(60.0)
            return
        self._flush_metric_queue()
        self._report_online_users_metric()
        self._report_target_send_rps_once()
        self._report_active_group_metric()

        if not self.is_online:
            gevent_sleep(0.05)
            return

        if self.client is None:
            gevent_sleep(0.05)
            return

        if not self.is_sender:
            self._flush_metric_queue()
            return

        if not _SEND_START_EVENT.is_set():
            gevent_sleep(0.05)
            self._flush_metric_queue()
            return

        if self.group_seq > _active_group_count(self.cfg):
            gevent_sleep(0.05)
            self._flush_metric_queue()
            return

        if self._send_enabled_at_mono is not None and time.monotonic() < self._send_enabled_at_mono:
            gevent_sleep(0.05)
            return

        try:
            self._pace_sender_before_send()
            self._send_group_message()
            self._report_group_send_count()
        except Exception as exc:
            self._fire_event(
                "send_error",
                exception=exc,
                context={"user": self.username, "group_id": self.group_id},
            )
            self._disconnect()
            return

        self._flush_metric_queue()

