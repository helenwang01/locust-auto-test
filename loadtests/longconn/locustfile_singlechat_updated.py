from __future__ import annotations

import json
import queue
import random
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
from utils.msync_client import MsyncClient


@events.init_command_line_parser.add_listener
def _(parser):
    add_longconn_transport_args(parser)
    parser.add_argument("--worker-count", type=int, default=None, help="distributed worker count for stable user mapping")
    parser.add_argument("--singlechat-user-count", type=int, default=None, help="effective single-chat user pool size")
    parser.add_argument("--user-start-index", type=int, default=None, help="first account index, for example 1001 uses yc1001")
    parser.add_argument("--singlechat-message", type=str, default="", help="single-chat message body; empty uses config")
    parser.add_argument(
        "--singlechat-message-interval-s",
        type=float,
        default=None,
        help="seconds between messages per online user; empty uses config",
    )
    parser.add_argument("--singlechat-message-multiplier", type=int, default=1, help="repeat message body N times")
    parser.add_argument(
        "--singlechat-message-bytes",
        type=int,
        default=0,
        help="generate a message body with this UTF-8 byte size; >0 overrides multiplier",
    )
    parser.add_argument(
        "--singlechat-message-pattern",
        choices=("repeat", "random"),
        default="repeat",
        help="message body pattern when --singlechat-message-bytes > 0",
    )
    parser.add_argument(
        "--singlechat-send-schedule",
        type=str,
        default="",
        help=(
            "active sender schedule after all users are online, format seconds:count,seconds:count; "
            "empty defaults to 100 users every 5 minutes until all users"
        ),
    )
    parser.add_argument(
        "--singlechat-send-start-delay-s",
        type=float,
        default=0.0,
        help="seconds to wait after all target users are online before enabling message sends",
    )
    parser.add_argument(
        "--singlechat-send-step-users",
        type=int,
        default=100,
        help="default schedule step size when --singlechat-send-schedule is empty",
    )
    parser.add_argument(
        "--singlechat-send-step-interval-s",
        type=float,
        default=300.0,
        help="default schedule step interval in seconds when --singlechat-send-schedule is empty",
    )
    parser.add_argument("--enable-receive-metrics", action="store_true", help="enable receive/end-to-end metrics")
    parser.add_argument("--enable-ack-metrics", action="store_true", help="enable send_to_ack metrics")
    parser.add_argument("--enable-lz4-compression", action="store_true", help="force enable transport LZ4 compression")
    parser.add_argument("--disable-lz4-compression", action="store_true", help="force disable transport LZ4 compression")


@events.init.add_listener
def _init_runtime(environment, **_kwargs):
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


@dataclass(frozen=True)
class TcpSingleChatConfig:
    user_count: int
    message_interval_s: float
    user_prefix: str
    user_start_index: int
    pad: int
    password: str
    message: str
    message_body: str
    message_multiplier: int
    message_bytes: int
    message_pattern: str
    send_start_delay_s: float
    send_schedule: tuple[tuple[float, int], ...]
    max_active_senders: int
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
    enable_receive_metrics: bool
    enable_ack_metrics: bool


class TcpConnectKwargs(TypedDict):
    ip: str
    port: int
    transport: str
    use_ssl: bool


class SingleChatConnectError(RuntimeError):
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
_SEND_READY_MONO: float | None = None
_SEND_START_REPORTED = False
_SEND_START_REPORTED_LOCK = threading.Lock()
_WORKER_ONLINE_COUNTS: dict[str, int] = {}
_WORKER_ONLINE_COUNTS_LOCK = threading.Lock()
_ONLINE_USERS_REPORT_INTERVAL_S = 1.0
_MSG_ONLINE_USERS_REPORT = "singlechat_online_users_report"
_MSG_SEND_START = "singlechat_send_start"
_SCENARIO_CACHE: TcpSingleChatConfig | None = None
_SCENARIO_CACHE_LOCK = threading.Lock()
_CONNECT_RETRY_COOLDOWN_S = 1.0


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
    return cfg.user_count if cfg is not None else 0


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
        raise RuntimeError("--singlechat-send-schedule 不能为空")

    points: list[tuple[float, int]] = []
    for item in text.split(","):
        part = item.strip()
        if not part:
            continue
        offset_raw, sep, count_raw = part.partition(":")
        if not sep:
            raise RuntimeError(f"--singlechat-send-schedule 格式错误: {part}，应为 秒:人数")
        offset_s = _parse_duration_s(offset_raw, "--singlechat-send-schedule")
        try:
            count = int(str(count_raw).strip())
        except ValueError as exc:
            raise RuntimeError(f"--singlechat-send-schedule 人数格式错误: {part}") from exc
        if count < 0:
            raise RuntimeError(f"--singlechat-send-schedule 人数必须 >= 0，当前={part}")
        points.append((offset_s, count))

    if not points:
        raise RuntimeError("--singlechat-send-schedule 至少需要一个阶梯")
    points.sort(key=lambda p: p[0])
    return tuple(points)


def _build_default_send_schedule(*, user_count: int, step_users: int, step_interval_s: float) -> tuple[tuple[float, int], ...]:
    if step_users < 1:
        raise RuntimeError("--singlechat-send-step-users 必须 >= 1")
    if step_interval_s <= 0:
        raise RuntimeError("--singlechat-send-step-interval-s 必须 > 0")
    points: list[tuple[float, int]] = []
    active = step_users
    offset_s = 0.0
    while active < user_count:
        points.append((offset_s, active))
        active += step_users
        offset_s += step_interval_s
    points.append((offset_s, user_count))
    return tuple(points)


def _active_sender_count(cfg: TcpSingleChatConfig) -> int:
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
            name="singlechat_send_start",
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
    global _SEND_READY_MONO
    runner = getattr(environment, "runner", None)
    target_total_users = _target_online_users()
    if target_total_users < 1 or _SEND_START_EVENT.is_set():
        return
    cfg = _SCENARIO_CACHE
    send_start_delay_s = cfg.send_start_delay_s if cfg is not None else 0.0

    if isinstance(runner, MasterRunner):
        online_users = _total_reported_online_users()
        if online_users >= target_total_users:
            now = time.monotonic()
            if _SEND_READY_MONO is None:
                _SEND_READY_MONO = now
            if now - _SEND_READY_MONO < send_start_delay_s:
                return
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
            now = time.monotonic()
            if _SEND_READY_MONO is None:
                _SEND_READY_MONO = now
            if now - _SEND_READY_MONO < send_start_delay_s:
                return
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


def _repeat_to_bytes(seed: str, target_bytes: int) -> str:
    if target_bytes < 1:
        raise RuntimeError("--singlechat-message-bytes must be >= 1")
    seed_bytes = seed.encode("utf-8")
    if not seed_bytes:
        raise RuntimeError("message seed must not be empty")
    repeats = (target_bytes // len(seed_bytes)) + 2
    text = seed * repeats
    return text.encode("utf-8")[:target_bytes].decode("utf-8", errors="ignore")


def _random_message_bytes(target_bytes: int) -> str:
    if target_bytes < 1:
        raise RuntimeError("--singlechat-message-bytes must be >= 1")
    alphabet = string.ascii_letters + string.digits + "-_"
    return "".join(random.choices(alphabet, k=target_bytes))


def _build_message_body(*, base_message: str, multiplier: int, target_bytes: int, pattern: str) -> str:
    if target_bytes <= 0:
        return base_message * multiplier
    if pattern == "repeat":
        return _repeat_to_bytes(base_message or "hello", target_bytes)
    if pattern == "random":
        return _random_message_bytes(target_bytes)
    raise RuntimeError("--singlechat-message-pattern must be repeat or random")


def _build_instrumented_message(body: str, *, sender: str, peer: str, seq: int) -> tuple[str, dict[str, object]]:
    del peer
    ts_ms = int(time.time() * 1000)
    lt_msg_id = f"{sender}-{seq}-{ts_ms}"
    meta = {
        "lt_msg_id": lt_msg_id,
        "lt_ts_ms": ts_ms,
    }
    return json.dumps(
        {
            "i": lt_msg_id,
            "t": ts_ms,
            "b": body,
        },
        ensure_ascii=True,
        separators=(",", ":"),
    ), meta


def _extract_pressure_meta(text: str) -> dict[str, object] | None:
    if not text or '"t"' not in text:
        return None
    try:
        payload = json.loads(text)
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    try:
        ts_ms = int(payload.get("t", 0))
    except Exception:
        return None
    if ts_ms <= 0:
        return None
    return {
        "lt_msg_id": str(payload.get("i") or ""),
        "send_ts_ms": ts_ms,
    }


def _client_options(cfg: TcpSingleChatConfig) -> dict[str, object]:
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


def _connect_kwargs(cfg: TcpSingleChatConfig) -> TcpConnectKwargs:
    transport = "websocket" if cfg.mode in ("ws", "wss", "websocket") else "tcp"
    return {
        "ip": cfg.host,
        "port": cfg.port,
        "transport": transport,
        "use_ssl": bool(cfg.use_ssl),
    }


def _load_runtime_scenario(environment) -> TcpSingleChatConfig:
    global _SCENARIO_CACHE
    with _SCENARIO_CACHE_LOCK:
        if _SCENARIO_CACHE is not None:
            return _SCENARIO_CACHE

        lc = _CENTER.singlechat()
        parsed = getattr(environment, "parsed_options", None)
        if parsed is None:
            raise RuntimeError("locust runtime options not initialized")

        run_users = cli_num_users(environment)
        user_count_raw = getattr(parsed, "singlechat_user_count", None)
        user_count = int(user_count_raw or run_users or 0)
        user_start_index = int(getattr(parsed, "user_start_index", None) or lc.user_start_index)
        message_interval_raw = getattr(parsed, "singlechat_message_interval_s", None)
        message_interval_s = lc.message_interval_s if message_interval_raw is None else float(message_interval_raw)
        message_multiplier = int(getattr(parsed, "singlechat_message_multiplier", 1) or 1)
        message_bytes = int(getattr(parsed, "singlechat_message_bytes", 0) or 0)
        message_pattern = str(getattr(parsed, "singlechat_message_pattern", "repeat") or "repeat").strip().lower()
        send_schedule_raw = str(getattr(parsed, "singlechat_send_schedule", "") or "").strip()
        send_start_delay_s = float(getattr(parsed, "singlechat_send_start_delay_s", 0.0) or 0.0)
        send_step_users = int(getattr(parsed, "singlechat_send_step_users", 100) or 100)
        send_step_interval_s = float(getattr(parsed, "singlechat_send_step_interval_s", 300.0) or 300.0)
        msg = str(getattr(parsed, "singlechat_message", "") or "").strip()
        enable_receive_metrics = bool(getattr(parsed, "enable_receive_metrics", False) or lc.enable_receive_metrics)
        enable_ack_metrics = bool(getattr(parsed, "enable_ack_metrics", False) or lc.enable_ack_metrics)
        enable_lz4_cli = bool(getattr(parsed, "enable_lz4_compression", False))
        disable_lz4_cli = bool(getattr(parsed, "disable_lz4_compression", False))

        if user_count < 1:
            raise RuntimeError("--singlechat-user-count or -u/--users must be >= 1")
        if user_start_index < 1:
            raise RuntimeError("--user-start-index must be >= 1")
        if message_interval_s <= 0:
            raise RuntimeError("--singlechat-message-interval-s must be > 0")
        if message_multiplier < 1:
            raise RuntimeError("--singlechat-message-multiplier must be >= 1")
        if message_bytes < 0:
            raise RuntimeError("--singlechat-message-bytes must be >= 0")
        if message_pattern not in ("repeat", "random"):
            raise RuntimeError("--singlechat-message-pattern must be repeat or random")
        if send_start_delay_s < 0:
            raise RuntimeError("--singlechat-send-start-delay-s must be >= 0")
        send_schedule = (
            _parse_send_schedule(send_schedule_raw)
            if send_schedule_raw
            else _build_default_send_schedule(
                user_count=user_count,
                step_users=send_step_users,
                step_interval_s=send_step_interval_s,
            )
        )
        max_active_senders = min(user_count, max(count for _offset_s, count in send_schedule))
        host, port, mode, use_ssl, path = resolve_longconn_transport(parsed, lc)

        enable_lz4_compression = bool(lc.enable_lz4_compression)
        if enable_lz4_cli:
            enable_lz4_compression = True
        if disable_lz4_cli:
            enable_lz4_compression = False

        base_message = msg or lc.message or "hello"
        message = _build_message_body(
            base_message=base_message,
            multiplier=message_multiplier,
            target_bytes=message_bytes,
            pattern=message_pattern,
        )

        _SCENARIO_CACHE = TcpSingleChatConfig(
            user_count=user_count,
            message_interval_s=message_interval_s,
            user_prefix=lc.user_prefix,
            user_start_index=user_start_index,
            pad=lc.pad,
            password=lc.password,
            message=message,
            message_body=message,
            message_multiplier=message_multiplier,
            message_bytes=message_bytes,
            message_pattern=message_pattern,
            send_start_delay_s=send_start_delay_s,
            send_schedule=send_schedule,
            max_active_senders=max_active_senders,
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
            enable_receive_metrics=enable_receive_metrics,
            enable_ack_metrics=enable_ack_metrics,
        )
        return _SCENARIO_CACHE


class TcpSingleChatUser(User):
    def wait_time(self) -> float:
        cfg = getattr(self, "cfg", None)
        interval_s = getattr(cfg, "message_interval_s", 1.0)
        return min(0.01, max(0.001, interval_s * 0.1))

    def _pace_before_send(self) -> None:
        interval_s = max(0.001, self.cfg.message_interval_s)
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
        raw_idx = next(_USER_COUNTER)
        self._ring_total = self.cfg.user_count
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
            self.peer = ""
            self.secret = ""
            self.client = None
            self.is_online = False
            self._last_online_users_report_second = -1
            self._last_connect_error_at_mono = 0.0
            self._connect_retry_cooldown_s = _CONNECT_RETRY_COOLDOWN_S
            self._metric_q = queue.SimpleQueue()
            self._send_seq = 0
            self._next_send_at_mono = None
            self._send_enabled_at_mono = None
            self._last_active_sender_report_second = -1
            return

        account_idx = self.cfg.user_start_index + self.user_idx - 1
        next_idx = (self.user_idx % self._ring_total) + 1
        peer_account_idx = self.cfg.user_start_index + next_idx - 1
        self.username = _fmt_user(self.cfg.user_prefix, account_idx, self.cfg.pad)
        self.peer = _fmt_user(self.cfg.user_prefix, peer_account_idx, self.cfg.pad)
        self.secret = self.cfg.password
        self.client: Optional[MsyncClient] = None
        self.is_online = False
        self._last_online_users_report_second = -1
        self._last_connect_error_at_mono = 0.0
        self._connect_retry_cooldown_s = _CONNECT_RETRY_COOLDOWN_S * (0.8 + 0.4 * random.random())
        self._metric_q: queue.SimpleQueue[tuple[str, float, dict, Optional[Exception]]] = queue.SimpleQueue()
        self._send_seq = 0
        self._next_send_at_mono: Optional[float] = None
        self._send_enabled_at_mono: Optional[float] = None
        self._last_active_sender_report_second = -1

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

    def _on_message_received(self, from_user: str, to_user: str, text: str, msg_id: int) -> None:
        now_ms = time.time() * 1000.0
        context = {"from": from_user, "to": to_user, "msg_id": msg_id, "text_len": len(text or "")}
        self._enqueue_metric("receive_chat", context=context)
        pressure_meta = _extract_pressure_meta(text)
        if pressure_meta is None:
            return
        send_ts_ms = float(pressure_meta["send_ts_ms"])
        self._enqueue_metric(
            "receive_latency",
            response_time=max(0.0, now_ms - send_ts_ms),
            context={**context, **pressure_meta},
        )

    def _connect(self):
        if self.client is not None and self.is_online:
            return

        client = MsyncClient(_client_options(self.cfg))
        if self.cfg.enable_ack_metrics:
            client.on_server_ack = lambda meta_id, server_id, rt_ms: self._enqueue_metric(
                "send_to_ack",
                response_time=rt_ms if rt_ms is not None else 0.0,
                context={"meta_id": meta_id, "server_id": server_id, "user": self.username, "peer": self.peer},
            )
        if self.cfg.enable_receive_metrics:
            client.on_delivery = lambda meta_id, from_user, to_user, rt_ms: self._enqueue_metric(
                "end_to_end",
                response_time=rt_ms if rt_ms is not None else 0.0,
                context={"meta_id": meta_id, "from": from_user, "to": to_user},
            )
            client.on_message_received = self._on_message_received
        client.on_message_sent = lambda meta_id, target, kind: self._enqueue_metric(
            "sync_message_sent",
            context={"meta_id": meta_id, "target": target, "kind": kind, "user": self.username, "peer": self.peer},
        )
        client.on_sync_ql_sent = lambda queue_key, key: self._enqueue_metric(
            "sync_ql_sent",
            context={"queue": queue_key, "key": key, "user": self.username, "peer": self.peer},
        )
        client.on_sync_ql_received = lambda queue_key, meta_count, next_key, is_last: self._enqueue_metric(
            "sync_ql_received",
            context={
                "queue": queue_key,
                "meta_count": meta_count,
                "next_key": next_key,
                "is_last": is_last,
                "user": self.username,
                "peer": self.peer,
            },
        )
        client.on_sync_ql_meta = lambda queue_key, meta_id, ns: self._enqueue_metric(
            "sync_ql_received_meta",
            context={"queue": queue_key, "meta_id": meta_id, "ns": ns, "user": self.username, "peer": self.peer},
        )

        def _on_disconnect(reason: str) -> None:
            with _ONLINE_USERS_LOCK:
                _ONLINE_USERS.discard(self.username)
                _refresh_online_users_snapshot_locked()
            self.is_online = False
            self._send_enabled_at_mono = None
            self._next_send_at_mono = None
            self._enqueue_metric(
                "disconnect",
                context={
                    "user": self.username,
                    "peer": self.peer,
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
                raise SingleChatConnectError(
                    connect_stage,
                    (
                        f"login failed for {self.username}; "
                        f"code={client.last_login_error_code}({client.last_login_error_name}); "
                        f"reason={client.last_login_reason}; "
                        f"host={self.cfg.host}:{self.cfg.port}; mode={self.cfg.mode}; app_key={self.cfg.app_key}"
                    ),
                )
            client.start_receiving(
                lambda _msg: None,
                auto_sync_next_key=True,
                emit_ack_metrics=self.cfg.enable_ack_metrics,
                emit_receive_metrics=self.cfg.enable_receive_metrics,
            )
        except Exception as exc:
            client.disconnect()
            if isinstance(exc, SingleChatConnectError):
                raise
            raise SingleChatConnectError(connect_stage, str(exc)) from exc

        self.client = client
        self.is_online = True
        self._next_send_at_mono = None
        self._send_enabled_at_mono = time.monotonic() + random.uniform(3.0, 5.0)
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
        now = time.monotonic()
        return (now - self._last_connect_error_at_mono) >= self._connect_retry_cooldown_s

    def _report_online_users_metric(self) -> None:
        if self.user_idx != 1:
            return

        current_online_users = len(_ONLINE_USERS_SNAPSHOT)
        context = {
            "online_users": current_online_users,
            "target_total_users": self._ring_total,
            "worker_index": self.worker_index,
            "worker_count": self.worker_count,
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

    def _report_active_sender_metric(self) -> None:
        if self.user_idx != 1 or not _SEND_START_EVENT.is_set():
            return
        elapsed_bucket = int(time.monotonic())
        if elapsed_bucket == self._last_active_sender_report_second:
            return
        self._last_active_sender_report_second = elapsed_bucket
        active_senders = _active_sender_count(self.cfg)
        target_send_rps = active_senders / max(0.001, self.cfg.message_interval_s)
        self._fire_event(
            "active_senders",
            response_time=float(active_senders),
            context={
                "active_senders": active_senders,
                "max_active_senders": self.cfg.max_active_senders,
                "send_start_delay_s": self.cfg.send_start_delay_s,
                "send_schedule": self.cfg.send_schedule,
                "message_interval_s": self.cfg.message_interval_s,
                "target_send_rps": target_send_rps,
            },
        )
        self._fire_event(
            "target_send_rps",
            response_time=float(target_send_rps),
            context={
                "active_senders": active_senders,
                "message_interval_s": self.cfg.message_interval_s,
                "target_send_rps": target_send_rps,
            },
        )

    def on_start(self):
        if self.is_surplus_user:
            return
        try:
            if env_flag("LOCUST_SHOW_USER_MAPPING") and self.user_idx <= min(5, self._ring_total):
                print(
                    "[singlechat_online_user_mapping]",
                    {
                        "worker_index": self.worker_index,
                        "worker_count": self.worker_count,
                        "user_idx": self.user_idx,
                        "username": self.username,
                        "peer": self.peer,
                    },
                )
            self._connect()
        except Exception as exc:
            self._last_connect_error_at_mono = time.monotonic()
            self._fire_event("connect_error", exception=exc, context={"user": self.username, "peer": self.peer})

    def on_stop(self):
        if self.is_surplus_user:
            return
        self._disconnect()

    @task
    def chat_once(self):
        if self.is_surplus_user:
            gevent_sleep(60.0)
            return

        self._flush_metric_queue()
        self._report_online_users_metric()
        self._report_active_sender_metric()

        if not self.is_online:
            if not self._can_retry_connect():
                gevent_sleep(0.05)
                return
            try:
                self._connect()
                self._last_connect_error_at_mono = 0.0
            except Exception as exc:
                self._last_connect_error_at_mono = time.monotonic()
                self._fire_event("connect_error", exception=exc, context={"user": self.username, "peer": self.peer})
                gevent_sleep(0.05)
                return

        if self.client is None:
            gevent_sleep(0.05)
            return

        if not _SEND_START_EVENT.is_set():
            gevent_sleep(0.05)
            self._flush_metric_queue()
            return

        active_senders = _active_sender_count(self.cfg)
        if self.user_idx is None or self.user_idx > active_senders:
            gevent_sleep(0.05)
            self._flush_metric_queue()
            return

        if self._send_enabled_at_mono is not None and time.monotonic() < self._send_enabled_at_mono:
            gevent_sleep(0.05)
            return

        try:
            self._pace_before_send()
            self._send_seq += 1
            message, pressure_meta = _build_instrumented_message(
                self.cfg.message_body,
                sender=self.username,
                peer=self.peer,
                seq=self._send_seq,
            )
            self.client.send_message(self.peer, message)
            self._fire_event(
                "send_chat",
                context={
                    "user": self.username,
                    "peer": self.peer,
                    **pressure_meta,
                },
            )
        except Exception as exc:
            self._fire_event("send_error", exception=exc, context={"user": self.username, "peer": self.peer})
            self._disconnect()
            return
        self._flush_metric_queue()
