from __future__ import annotations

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
from loadtests.common.longconn_cli import require_configured_endpoint
from loadtests.longconn.chatroom_target import target_send_rps
from loadtests.longconn.chatroom_delivery import receive_latency_ms
from loadtests.common.locust_runtime import (
    cli_num_users,
    env_flag,
    global_user_index_for_worker,
    local_worker_count,
    local_worker_index,
)
from utils.msync_client import MsyncClient


@events.init_command_line_parser.add_listener
def _(parser):
    parser.add_argument("--room-count", type=int, default=None, help="聊天室数量；不传则读取 locust.scenes 默认值")
    parser.add_argument("--users-per-room", type=int, default=None, help="个聊天室在线人数；不传则读取场景默认值")
    parser.add_argument("--sender-per-room", type=int, default=None, help="每个聊天室发送者人数；不传则读取场景默认值")
    parser.add_argument("--room-msg-rps", type=float, default=None, help="每个聊天室目标发送速率（条/秒）；不传则读取场景默认值")
    parser.add_argument("--chatroom-message", type=str, default="", help="聊天室消息正文，空则使用 config 中默认")
    parser.add_argument("--chatroom-message-kb", type=int, default=0, help="聊天室消息倍数；0 表示使用 1 份原始 message，N 表示重复 N 份原始 message")
    parser.add_argument(
        "--chatroom-message-bytes",
        type=int,
        default=0,
        help="生成指定 UTF-8 字节数的文本消息；>0 时覆盖 --chatroom-message-kb",
    )
    parser.add_argument(
        "--chatroom-send-schedule",
        type=str,
        default="0:10,600:15,1200:20",
        help="开始发送后的发送人数阶梯，格式为 秒:人数,秒:人数；默认立刻 10 人、10 分钟 15 人、20 分钟 20 人",
    )
    parser.add_argument("--sender-message-interval-s", type=float, default=1.0, help="每个 active sender 的发送间隔秒数")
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
    parser.add_argument("--enable-delivery-latency", action="store_true", help="开启采样端到端接收耗时")
    parser.add_argument("--delivery-latency-sample-every", type=int, default=1000, help="按全局用户编号每 N 人采样一个；1 为全部用户")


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
    elif isinstance(runner, WorkerRunner):
        runner.register_message(_MSG_SEND_START, _handle_send_start)

    gevent.spawn(_online_users_reporter, environment)


@events.quitting.add_listener
def _ignore_request_failure_exit_code(environment, **_kwargs):
    if getattr(environment, "process_exit_code", 0):
        environment.process_exit_code = 0


_CENTER = LoadtestConfigCenter.get()
_SEED = _CENTER.data_seed_config()


@dataclass(frozen=True)
class ChatroomScenarioConfig:
    room_count: int
    users_per_room: int
    sender_per_room: int
    room_msg_rps: float
    task_interval_s: float
    send_schedule: tuple[tuple[float, int], ...]
    max_active_senders: int
    user_prefix: str
    pad: int
    password: str
    message: str
    message_kb: float
    message_bytes: int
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
    chatroom_ids: tuple[str, ...]
    enable_receive_metrics: bool
    enable_ack_metrics: bool
    enable_delivery_latency: bool
    delivery_latency_sample_every: int


class ConnectKwargs(TypedDict):
    ip: str
    port: int
    transport: str
    use_ssl: bool


class ChatroomConnectError(RuntimeError):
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
_CONNECT_RETRY_COOLDOWN_S = 1.0
_ONLINE_USERS_REPORT_INTERVAL_S = 1.0
_MSG_ONLINE_USERS_REPORT = "chatroom_online_users_report"
_MSG_SEND_START = "chatroom_send_start"
_SCENARIO_CACHE: ChatroomScenarioConfig | None = None
_SCENARIO_CACHE_LOCK = threading.Lock()
_RUN_TARGET_USERS: int | None = None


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
    configured_total = cfg.room_count * cfg.users_per_room
    if _RUN_TARGET_USERS is not None and _RUN_TARGET_USERS >= 1:
        return min(_RUN_TARGET_USERS, configured_total)
    return configured_total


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
            name="chatroom_send_start",
            response_time=float(online_users),
            response_length=0,
            exception=None,
            context={
                "online_users": online_users,
                "target_total_users": target_total_users,
                "source": source,
            },
        )


def _parse_duration_s(raw: str, path: str) -> float:
    value = str(raw).strip().lower()
    if not value:
        raise RuntimeError(f"{path} 不能为空")
    multiplier = 1.0
    if value.endswith("ms"):
        multiplier = 0.001
        value = value[:-2]
    elif value.endswith("s"):
        value = value[:-1]
    elif value.endswith("m"):
        multiplier = 60.0
        value = value[:-1]
    elif value.endswith("h"):
        multiplier = 3600.0
        value = value[:-1]
    try:
        seconds = float(value) * multiplier
    except ValueError as exc:
        raise RuntimeError(f"{path} 时间格式错误: {raw}") from exc
    if seconds < 0:
        raise RuntimeError(f"{path} 必须 >= 0，当前={raw}")
    return seconds


def _parse_send_schedule(raw: str) -> tuple[tuple[float, int], ...]:
    text = str(raw or "").strip()
    if not text:
        raise RuntimeError("--chatroom-send-schedule 不能为空")

    points: list[tuple[float, int]] = []
    for item in text.split(","):
        part = item.strip()
        if not part:
            continue
        offset_raw, sep, count_raw = part.partition(":")
        if not sep:
            raise RuntimeError(f"--chatroom-send-schedule 格式错误: {part}，应为 秒:人数")
        offset_s = _parse_duration_s(offset_raw, "--chatroom-send-schedule")
        try:
            count = int(str(count_raw).strip())
        except ValueError as exc:
            raise RuntimeError(f"--chatroom-send-schedule 人数格式错误: {part}") from exc
        if count < 0:
            raise RuntimeError(f"--chatroom-send-schedule 人数必须 >= 0，当前={part}")
        points.append((offset_s, count))

    if not points:
        raise RuntimeError("--chatroom-send-schedule 至少需要一个阶梯")
    points.sort(key=lambda p: p[0])
    return tuple(points)


def _active_sender_count(cfg: ChatroomScenarioConfig) -> int:
    if not _SEND_START_EVENT.is_set() or _SEND_START_MONO is None:
        return 0
    elapsed_s = max(0.0, time.monotonic() - _SEND_START_MONO)
    active = 0
    for offset_s, count in cfg.send_schedule:
        if elapsed_s >= offset_s:
            active = count
        else:
            break
    return min(active, cfg.max_active_senders)


def _utf8_size(text: str) -> int:
    return len(text.encode("utf-8"))


def _repeat_message_body(base: str, multiplier: int) -> str:
    if multiplier <= 0:
        return base
    return base * multiplier


def _repeat_to_bytes(seed: str, target_bytes: int) -> str:
    if target_bytes < 1:
        raise RuntimeError("--chatroom-message-bytes 必须 >= 1")
    seed_bytes = seed.encode("utf-8")
    if not seed_bytes:
        raise RuntimeError("message seed must not be empty")
    repeats = (target_bytes // len(seed_bytes)) + 2
    return (seed * repeats).encode("utf-8")[:target_bytes].decode("utf-8", errors="ignore")


def _fit_to_bytes(prefix: str, suffix: str, target_bytes: int) -> str:
    if target_bytes < 1:
        raise RuntimeError("--chatroom-message-bytes 必须 >= 1")
    suffix_bytes = suffix.encode("utf-8")
    if len(suffix_bytes) >= target_bytes:
        return suffix_bytes[-target_bytes:].decode("utf-8", errors="ignore")
    prefix_target = target_bytes - len(suffix_bytes)
    return _repeat_to_bytes(prefix or "x", prefix_target) + suffix


def _maybe_broadcast_send_start(environment: Any) -> None:
    runner = getattr(environment, "runner", None)
    target_total_users = _target_online_users()
    if target_total_users < 1 or _SEND_START_EVENT.is_set():
        return

    if isinstance(runner, MasterRunner):
        online_users = _total_reported_online_users()
        if online_users >= target_total_users:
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
                    "ts_ms": int(time.time() * 1000),
                },
            )
    elif isinstance(runner, LocalRunner):
        online_users = _local_online_users_count()
        if online_users >= target_total_users:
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
                        "ts_ms": int(time.time() * 1000),
                    },
                )
        except Exception:
            continue


def _build_room_ids(seed_room_id: str, room_count: int) -> tuple[str, ...]:
    m = re.match(r"^(.*?)(\d+)$", seed_room_id.strip())
    if m:
        prefix = m.group(1)
        start = int(m.group(2))
        return tuple(f"{prefix}{start + i}" for i in range(room_count))
    base = seed_room_id if seed_room_id.endswith("_") else f"{seed_room_id}_"
    return tuple(f"{base}{i}" for i in range(1, room_count + 1))


def _client_options(cfg: ChatroomScenarioConfig) -> dict[str, object]:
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


def _connect_kwargs(cfg: ChatroomScenarioConfig) -> ConnectKwargs:
    transport = "websocket" if cfg.mode in ("ws", "wss", "websocket") else "tcp"
    return {
        "ip": cfg.host,
        "port": cfg.port,
        "transport": transport,
        "use_ssl": bool(cfg.use_ssl),
    }


def _load_runtime_scenario(environment) -> ChatroomScenarioConfig:
    global _RUN_TARGET_USERS, _SCENARIO_CACHE
    with _SCENARIO_CACHE_LOCK:
        if _SCENARIO_CACHE is not None:
            return _SCENARIO_CACHE

        lc = _CENTER.longconn()
        parsed = getattr(environment, "parsed_options", None)
        if parsed is None:
            raise RuntimeError("locust runtime options not initialized")

        cr = _CENTER.chatroom_longconn_scene()

        room_count_raw = getattr(parsed, "room_count", None)
        users_per_room_raw = getattr(parsed, "users_per_room", None)
        sender_per_room_raw = getattr(parsed, "sender_per_room", None)
        room_msg_rps_raw = getattr(parsed, "room_msg_rps", None)
        message_kb_raw = getattr(parsed, "chatroom_message_kb", 0.0)
        message_bytes_raw = getattr(parsed, "chatroom_message_bytes", 0)
        send_schedule_raw = getattr(parsed, "chatroom_send_schedule", "0:10,600:15,1200:20")
        sender_message_interval_raw = getattr(parsed, "sender_message_interval_s", 1.0)
        enable_receive_metrics = bool(getattr(parsed, "enable_receive_metrics", False))
        enable_ack_metrics = bool(getattr(parsed, "enable_ack_metrics", False))
        enable_delivery_latency = bool(getattr(parsed, "enable_delivery_latency", False))
        delivery_latency_sample_every = int(getattr(parsed, "delivery_latency_sample_every", 1000))
        enable_lz4_cli = bool(getattr(parsed, "enable_lz4_compression", False))
        disable_lz4_cli = bool(getattr(parsed, "disable_lz4_compression", False))

        def _is_blank(v: object) -> bool:
            return v is None or (isinstance(v, str) and v.strip() == "")

        room_count = int(cr.room_count) if _is_blank(room_count_raw) else int(room_count_raw)
        users_per_room = int(cr.users_per_room) if _is_blank(users_per_room_raw) else int(users_per_room_raw)
        sender_per_room = int(cr.sender_per_room) if _is_blank(sender_per_room_raw) else int(sender_per_room_raw)
        room_msg_rps = float(cr.room_msg_rps) if _is_blank(room_msg_rps_raw) else float(room_msg_rps_raw)
        message_kb = int(message_kb_raw or 0)
        message_bytes = int(message_bytes_raw or 0)
        sender_message_interval_s = float(sender_message_interval_raw)
        send_schedule = _parse_send_schedule(send_schedule_raw)
        msg = str(getattr(parsed, "chatroom_message", "") or "").strip()

        if room_count < 1:
            raise RuntimeError("--room-count 必须 >= 1")
        if users_per_room < 1:
            raise RuntimeError("--users-per-room 必须 >= 1")
        if sender_per_room < 1 or sender_per_room > users_per_room:
            raise RuntimeError("--sender-per-room 必须在 1..users-per-room 范围内")
        if room_msg_rps <= 0:
            raise RuntimeError("--room-msg-rps 必须 > 0")
        if message_kb < 0:
            raise RuntimeError("--chatroom-message-kb 必须 >= 0")
        if message_bytes < 0:
            raise RuntimeError("--chatroom-message-bytes 必须 >= 0")
        if delivery_latency_sample_every < 1:
            raise RuntimeError("--delivery-latency-sample-every 必须 >= 1")
        if enable_delivery_latency and 0 < message_bytes < 100:
            raise RuntimeError("开启接收耗时统计时 --chatroom-message-bytes 必须为 0 或 >= 100，以保留消息元信息")
        if sender_message_interval_s <= 0:
            raise RuntimeError("--sender-message-interval-s 必须 > 0")
        require_configured_endpoint(lc.host, lc.port)

        base_message = msg or cr.message or lc.message
        if message_bytes > 0:
            message = _repeat_to_bytes(base_message or "hello", message_bytes)
        else:
            message = _repeat_message_body(base_message, message_kb)
        room_ids = _build_room_ids(_SEED.room_id, room_count)
        _RUN_TARGET_USERS = cli_num_users(environment)
        enable_lz4_compression = bool(lc.enable_lz4_compression)
        if enable_lz4_cli:
            enable_lz4_compression = True
        if disable_lz4_cli:
            enable_lz4_compression = False

        _SCENARIO_CACHE = ChatroomScenarioConfig(
            room_count=room_count,
            users_per_room=users_per_room,
            sender_per_room=sender_per_room,
            room_msg_rps=room_msg_rps,
            task_interval_s=sender_message_interval_s,
            send_schedule=send_schedule,
            max_active_senders=max(count for _offset_s, count in send_schedule),
            user_prefix=_SEED.user_prefix,
            pad=_SEED.user_pad,
            password=_SEED.user_password,
            message=message,
            message_kb=message_kb,
            message_bytes=message_bytes,
            app_key=lc.app_key,
            host=lc.host,
            port=lc.port,
            mode=lc.mode,
            use_ssl=lc.use_ssl,
            path=lc.path,
            client_resource=lc.client_resource,
            debug=lc.debug,
            console_log=lc.console_log,
            enable_lz4_compression=enable_lz4_compression,
            msync_compress_algorimth=lc.msync_compress_algorimth,
            ntp_key=lc.ntp_key,
            chatroom_ids=room_ids,
            enable_receive_metrics=enable_receive_metrics,
            enable_ack_metrics=enable_ack_metrics,
            enable_delivery_latency=enable_delivery_latency,
            delivery_latency_sample_every=delivery_latency_sample_every,
        )
        return _SCENARIO_CACHE


class ChatroomOnlineUser(User):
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
        self._expected_total = self.cfg.room_count * self.cfg.users_per_room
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
            self.room_id = ""
            self.room_pos = 0
            self.sender_rank = 0
            self.is_sender = False
            self.client = None
            self.is_online = False
            self._last_online_users_report_second = -1
            self._last_connect_error_at_mono = 0.0
            self._connect_retry_cooldown_s = 0.0
            self._metric_q = queue.SimpleQueue()
            self._send_seq = 0
            self._peak_target_reported = True
            self._reported_active_senders = -1
            self._next_send_at_mono = None
            self._send_enabled_at_mono = None
            self._connect_exhausted = True
            return
        self.username = _fmt_user(self.cfg.user_prefix, self.user_idx, self.cfg.pad)
        self.secret = self.cfg.password

        room_seq = ((self.user_idx - 1) // self.cfg.users_per_room) + 1
        if room_seq > self.cfg.room_count:
            raise RuntimeError(f"用户分房越界: user_idx={self.user_idx}, room_seq={room_seq}")
        self.room_id = self.cfg.chatroom_ids[room_seq - 1]
        self.room_pos = ((self.user_idx - 1) % self.cfg.users_per_room) + 1
        self.sender_rank = self.user_idx
        self.is_sender = self.sender_rank <= self.cfg.max_active_senders

        self.client: Optional[MsyncClient] = None
        self.is_online = False
        self._last_online_users_report_second = -1
        self._last_connect_error_at_mono = 0.0
        self._connect_retry_cooldown_s = _CONNECT_RETRY_COOLDOWN_S * (0.8 + 0.4 * random.random())
        self._metric_q: queue.SimpleQueue[tuple[str, float, dict, Optional[Exception]]] = queue.SimpleQueue()
        self._send_seq = 0
        self._peak_target_reported = False
        self._reported_active_senders: Optional[int] = None
        self._next_send_at_mono: Optional[float] = None
        self._send_enabled_at_mono: Optional[float] = None
        self._connect_exhausted = False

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

    def _record_received_message(self, from_user, to_user, text, msg_id):
        if self.cfg.enable_receive_metrics:
            self._enqueue_metric("receive_chatroom", context={"from": from_user, "to": to_user,
                "msg_id": msg_id, "text_len": len(text or ""), "room_id": self.room_id})
        if self.cfg.enable_delivery_latency and self.user_idx % self.cfg.delivery_latency_sample_every == 0:
            elapsed = receive_latency_ms(text, received_ms=int(time.time() * 1000))
            if elapsed is None:
                self._enqueue_metric("chatroom_delivery_latency_invalid", context={"room_id": self.room_id})
            else:
                self._enqueue_metric("chatroom_delivery_latency", response_time=elapsed,
                                     context={"msg_id": msg_id, "room_id": self.room_id})

    def _connect(self):
        if self.client is not None and self.is_online:
            return

        client = MsyncClient(_client_options(self.cfg))
        if self.cfg.enable_ack_metrics:
            client.on_server_ack = lambda meta_id, server_id, rt_ms: self._enqueue_metric(
                "send_to_ack",
                response_time=rt_ms if rt_ms is not None else 0.0,
                context={"meta_id": meta_id, "server_id": server_id, "user": self.username, "room_id": self.room_id},
            )
        if self.cfg.enable_receive_metrics or self.cfg.enable_delivery_latency:
            client.on_message_received = self._record_received_message
        client.on_message_sent = lambda meta_id, target, kind: self._enqueue_metric(
            "sync_message_sent",
            context={"meta_id": meta_id, "target": target, "kind": kind, "user": self.username, "room_id": self.room_id},
        )
        client.on_sync_ql_sent = lambda queue_key, key: self._enqueue_metric(
            "sync_ql_sent",
            context={"queue": queue_key, "key": key, "user": self.username, "room_id": self.room_id},
        )
        client.on_sync_ql_received = lambda queue_key, meta_count, next_key, is_last: self._enqueue_metric(
            "sync_ql_received",
            context={
                "queue": queue_key,
                "meta_count": meta_count,
                "next_key": next_key,
                "is_last": is_last,
                "user": self.username,
                "room_id": self.room_id,
            },
        )
        client.on_sync_ql_meta = lambda queue_key, meta_id, ns: self._enqueue_metric(
            "sync_ql_received_meta",
            context={"queue": queue_key, "meta_id": meta_id, "ns": ns, "user": self.username, "room_id": self.room_id},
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
                    "room_id": self.room_id,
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
                raise ChatroomConnectError(
                    connect_stage,
                    (
                        f"login failed for {self.username}; "
                        f"code={client.last_login_error_code}({client.last_login_error_name}); "
                        f"reason={client.last_login_reason}; "
                        f"host={self.cfg.host}:{self.cfg.port}; mode={self.cfg.mode}; app_key={self.cfg.app_key}"
                    ),
                )
            connect_stage = "join_chatroom"
            if not client.join_chatroom(self.room_id):
                raise ChatroomConnectError(
                    connect_stage,
                    (
                        f"join chatroom failed: user={self.username}, room_id={self.room_id}, "
                        f"code={client.last_muc_error_code}({client.last_muc_error_name}), reason={client.last_muc_reason}"
                    ),
                )
            client.start_receiving(lambda _msg: None, emit_metrics=self.cfg.enable_receive_metrics,
                                   emit_receive_metrics=(self.cfg.enable_receive_metrics or self.cfg.enable_delivery_latency))
            self._enqueue_metric("join_chatroom", context={"user": self.username, "room_id": self.room_id})
        except Exception as exc:
            client.disconnect()
            if isinstance(exc, ChatroomConnectError):
                raise
            raise ChatroomConnectError(connect_stage, str(exc)) from exc

        self.client = client
        self.is_online = True
        self._next_send_at_mono = None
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

    def _can_retry_connect(self) -> bool:
        if self._connect_exhausted:
            return False
        now = time.monotonic()
        return (now - self._last_connect_error_at_mono) >= self._connect_retry_cooldown_s

    def _report_online_users_metric(self) -> None:
        if self.user_idx != 1:
            return

        current_online_users = len(_ONLINE_USERS_SNAPSHOT)
        context = {
            "online_users": current_online_users,
            "target_total_users": self._ring_total,
            "active_rooms": self.cfg.room_count,
            "sender_per_room": self.cfg.sender_per_room,
            "room_msg_rps": self.cfg.room_msg_rps,
            "active_senders": _active_sender_count(self.cfg),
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
        if self.user_idx != 1:
            return
        per_sender_rps = 1.0 / self.cfg.task_interval_s
        peak = target_send_rps(self.cfg.max_active_senders, per_sender_rps)
        if not self._peak_target_reported:
            self._peak_target_reported = True
            self._fire_event(
                "peak_target_send_rps",
                response_time=peak,
                context={
                    "target_kind": "peak",
                    "max_active_senders": self.cfg.max_active_senders,
                    "send_schedule": self.cfg.send_schedule,
                    "sender_message_interval_s": self.cfg.task_interval_s,
                    "peak_target_rps": peak,
                },
            )
        active_senders = _active_sender_count(self.cfg)
        if active_senders < 1 or self._reported_active_senders == active_senders:
            return
        self._reported_active_senders = active_senders
        current = target_send_rps(active_senders, per_sender_rps)
        self._fire_event(
            "target_send_rps",
            response_time=current,
            context={
                "target_kind": "current",
                "active_senders": active_senders,
                "current_target_rps": current,
                "peak_target_rps": peak,
                "send_schedule": self.cfg.send_schedule,
                "sender_message_interval_s": self.cfg.task_interval_s,
            },
        )

    def _report_room_send_count(self) -> None:
        self._fire_event(
            f"send_room_{self.room_id}",
            response_time=0.0,
            context={"room_id": self.room_id, "sender": self.username},
        )

    def _build_text_message(self) -> str:
        self._send_seq += 1
        global_seq = ((self._send_seq - 1) * self.cfg.max_active_senders) + self.sender_rank
        meta = f" seq={global_seq} local_seq={self._send_seq} sender_rank={self.sender_rank} ts_ms={int(time.time() * 1000)}"
        if self.cfg.message_bytes > 0:
            return _fit_to_bytes(self.cfg.message, meta, self.cfg.message_bytes)
        return f"{self.cfg.message}{meta}"

    def on_start(self):
        if self.is_surplus_user:
            return
        try:
            if env_flag("LOCUST_SHOW_USER_MAPPING") and self.user_idx <= min(5, self._ring_total):
                print(
                    "[chatroom_online_user_mapping]",
                    {
                        "worker_index": self.worker_index,
                        "worker_count": self.worker_count,
                        "user_idx": self.user_idx,
                        "username": self.username,
                        "room_id": self.room_id,
                        "sender_rank": self.sender_rank,
                        "is_sender": self.is_sender,
                    },
                )
            self._connect()
        except Exception as exc:
            self._connect_exhausted = True
            self._fire_event("connect_error", exception=exc, context={"user": self.username, "room_id": self.room_id})

    def on_stop(self):
        self._disconnect()

    @task
    def chatroom_send_once(self):
        if self.is_surplus_user:
            gevent_sleep(60.0)
            return
        self._flush_metric_queue()
        self._report_online_users_metric()
        self._report_target_send_rps_once()

        if not self.is_online:
            if self._connect_exhausted:
                gevent_sleep(1.0)
                return
            if not self._can_retry_connect():
                gevent_sleep(0.05)
                return
            try:
                self._connect()
                self._last_connect_error_at_mono = 0.0
            except Exception as exc:
                self._last_connect_error_at_mono = time.monotonic()
                self._connect_exhausted = True
                self._fire_event("connect_error", exception=exc, context={"user": self.username, "room_id": self.room_id})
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

        active_senders = _active_sender_count(self.cfg)
        if self.sender_rank > active_senders:
            gevent_sleep(0.05)
            self._flush_metric_queue()
            return

        if self._send_enabled_at_mono is None:
            self._send_enabled_at_mono = time.monotonic() + random.uniform(3.0, 5.0)

        if self._send_enabled_at_mono is not None and time.monotonic() < self._send_enabled_at_mono:
            gevent_sleep(0.05)
            return

        try:
            self._pace_sender_before_send()
            self.client.send_chatroom_message(self.room_id, self._build_text_message())
            self._report_room_send_count()
        except Exception as exc:
            self._fire_event(
                "send_error",
                exception=exc,
                context={"user": self.username, "room_id": self.room_id},
            )
            self._connect_exhausted = True
            self._disconnect()
            return

        self._flush_metric_queue()
