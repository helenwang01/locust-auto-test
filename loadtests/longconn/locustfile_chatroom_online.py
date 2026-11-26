from __future__ import annotations

import json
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
from loadtests.longconn.chatroom_target import target_send_rps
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
    parser.add_argument("--room-count", type=int, default=None, help="聊天室数量；不传则读取 locust.scenes 默认值")
    parser.add_argument("--users-per-room", type=int, default=None, help="个聊天室在线人数；不传则读取场景默认值")
    parser.add_argument("--sender-per-room", type=int, default=None, help="每个聊天室发送者人数；不传则读取场景默认值")
    parser.add_argument("--room-msg-rps", type=float, default=None, help="每个聊天室目标发送速率（条/秒）；不传则读取场景默认值")
    parser.add_argument("--chatroom-room-seed", type=str, default="", help="聊天室 ID 起点，例如 room_10 会生成 room_10..room_N")
    parser.add_argument("--user-start-index", type=int, default=1, help="用户编号起点，例如 100000 会从 yc100000 开始")
    parser.add_argument("--chatroom-message", type=str, default="", help="聊天室消息正文，空则使用 config 中默认")
    parser.add_argument("--chatroom-send-schedule", type=str, default="", help="开始发送后的每房 sender 放量阶梯，例如 0:1,60:2")
    parser.add_argument("--chatroom-send-start-users-per-room", type=int, default=1, help="每房初始发送用户数；兼容启动脚本")
    parser.add_argument("--chatroom-send-step-users-per-room", type=int, default=1, help="每房每阶梯增加发送用户数；兼容启动脚本")
    parser.add_argument("--chatroom-send-step-interval-s", type=float, default=60.0, help="每房发送用户阶梯间隔秒数；兼容启动脚本")
    parser.add_argument("--chatroom-message-multiplier", type=int, default=1, help="聊天室消息正文重复倍数；最终发送正文为 message * multiplier")
    parser.add_argument(
        "--chatroom-message-bytes",
        type=int,
        default=0,
        help="生成指定 UTF-8 字节数的聊天室消息正文；>0 时覆盖 message * multiplier 逻辑",
    )
    parser.add_argument(
        "--chatroom-message-pattern",
        choices=("formal", "repeat", "random"),
        default="formal",
        help="指定 --chatroom-message-bytes 时的正文模式：formal=业务 JSON，repeat=高压缩重复文本，random=低压缩随机文本",
    )
    parser.add_argument(
        "--chatroom-message-type",
        choices=("text", "custom", "image", "audio"),
        default="custom",
        help="聊天室消息类型：text|custom|image|audio；默认 custom 保持历史行为",
    )
    parser.add_argument("--media-image-dir", type=str, default="", help="图片目录（message_type=image）")
    parser.add_argument("--media-audio-dir", type=str, default="", help="音频目录（message_type=audio）")
    parser.add_argument(
        "--chatroom-strict-join-response",
        action="store_true",
        help="加入聊天室后等待并打印服务端 JOIN 回应；默认异步发送即成功",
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
    max_active_senders_per_room: int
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
    strict_join_response: bool


_MEDIA_POOL: MediaFilePool | None = None
_MEDIA_POOL_KEY: tuple[str, str] | None = None
_MEDIA_POOL_LOCK = threading.Lock()


def _get_media_pool(cfg: ChatroomScenarioConfig) -> MediaFilePool:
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


@dataclass(frozen=True)
class ChatroomCustomPayloadTemplate:
    prefix: str
    suffix: str

    @classmethod
    def build(cls, *, room_id: str, sender: str, body: str) -> "ChatroomCustomPayloadTemplate":
        body_json = json.dumps(str(body), ensure_ascii=True, separators=(",", ":"))
        prefix = (
            '{"type":"chatroom_custom","room_id":'
            + json.dumps(str(room_id), ensure_ascii=True, separators=(",", ":"))
            + ',"sender":'
            + json.dumps(str(sender), ensure_ascii=True, separators=(",", ":"))
            + ',"seq":'
        )
        suffix = ',"ts_ms":' + 'TS_PLACEHOLDER' + ',"body":' + body_json + "}"
        return cls(prefix=prefix, suffix=suffix)

    def render(self, *, seq: int, ts_ms: int) -> str:
        return self.prefix + str(seq) + self.suffix.replace("TS_PLACEHOLDER", str(ts_ms), 1)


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
    """发消息门闩目标人数：房间矩阵内的全部用户（room_count * users_per_room）。

    ``-u`` 若因 worker 对齐被抬高，只取与场景配置的较小值，避免等不到 surplus。
    """
    cfg = _SCENARIO_CACHE
    if cfg is None:
        return 0
    configured_total = cfg.room_count * cfg.users_per_room
    if configured_total < 1:
        return 0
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
            raise RuntimeError(f"--chatroom-send-schedule 格式错误: {part}，应为 秒:每房人数")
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


def _build_default_send_schedule(
    *,
    sender_per_room: int,
    start_users: int,
    step_users: int,
    step_interval_s: float,
) -> tuple[tuple[float, int], ...]:
    if start_users > sender_per_room:
        raise RuntimeError("--chatroom-send-start-users-per-room 不能大于 --sender-per-room")
    points: list[tuple[float, int]] = []
    current = start_users
    offset = 0.0
    while current < sender_per_room:
        points.append((offset, current))
        current += step_users
        offset += step_interval_s
    points.append((offset, sender_per_room))
    return tuple(points)


def _active_senders_per_room(cfg: ChatroomScenarioConfig) -> int:
    if not _SEND_START_EVENT.is_set() or _SEND_START_MONO is None:
        return 0
    elapsed_s = max(0.0, time.monotonic() - _SEND_START_MONO)
    active = 0
    for offset_s, count in cfg.send_schedule:
        if elapsed_s >= offset_s:
            active = count
        else:
            break
    return min(active, cfg.max_active_senders_per_room)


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


def _utf8_size(text: str) -> int:
    return len(text.encode("utf-8"))


def _repeat_to_bytes(seed: str, target_bytes: int) -> str:
    if target_bytes < 1:
        raise RuntimeError("--chatroom-message-bytes 必须 >= 1")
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
        raise RuntimeError("--chatroom-message-bytes 必须 >= 1")

    template = {
        "type": "ROOM_CHAT",
        "platform": "android",
        "sdk": "msync",
        "appVersion": "6.0.0",
        "traceId": "trace-0000000000000000",
        "sessionId": "session-0000000000000000",
        "contentType": "custom",
        "userProfile": {
            "uid": "2021457055",
            "nickname": "loadtest-user",
            "svipLevel": "2",
            "guardLevel": "0",
            "liveNo": "116872562",
        },
        "ext": {
            "source": "locust",
            "region": "tke",
            "route": "chatroom",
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
            f"--chatroom-message-bytes={target_bytes} too small for formal pattern; minimum={fixed_size}"
        )

    filler_size = target_bytes - fixed_size
    fragments = (
        "Lorem ipsum dolor sit amet, consectetur adipiscing elit. "
        "Sed do eiusmod tempor incididunt ut labore et dolore magna aliqua. "
        "chatroom message payload route normal custom ext profile live room "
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
    raise RuntimeError("--chatroom-message-pattern 必须是 formal、repeat 或 random")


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
        room_seed_raw = str(getattr(parsed, "chatroom_room_seed", "") or "").strip()
        user_start_index_raw = getattr(parsed, "user_start_index", 1)
        message_multiplier_raw = getattr(parsed, "chatroom_message_multiplier", 1)
        message_bytes_raw = getattr(parsed, "chatroom_message_bytes", 0)
        message_pattern_raw = str(getattr(parsed, "chatroom_message_pattern", "formal") or "formal").strip().lower()
        message_type_raw = str(getattr(parsed, "chatroom_message_type", "custom") or "custom").strip().lower()
        send_schedule_raw = str(getattr(parsed, "chatroom_send_schedule", "") or "").strip()
        send_start_users_per_room = int(getattr(parsed, "chatroom_send_start_users_per_room", 1) or 1)
        send_step_users_per_room = int(getattr(parsed, "chatroom_send_step_users_per_room", 1) or 1)
        send_step_interval_s = float(getattr(parsed, "chatroom_send_step_interval_s", 60.0) or 60.0)
        enable_receive_metrics = bool(getattr(parsed, "enable_receive_metrics", False))
        enable_ack_metrics = bool(getattr(parsed, "enable_ack_metrics", False))
        strict_join_response = bool(getattr(parsed, "chatroom_strict_join_response", False))
        enable_lz4_cli = bool(getattr(parsed, "enable_lz4_compression", False))
        disable_lz4_cli = bool(getattr(parsed, "disable_lz4_compression", False))
        scene_media = scene_media_block(_CENTER.loc)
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

        def _is_blank(v: object) -> bool:
            return v is None or (isinstance(v, str) and v.strip() == "")

        room_count = int(cr.room_count) if _is_blank(room_count_raw) else int(room_count_raw)
        users_per_room = int(cr.users_per_room) if _is_blank(users_per_room_raw) else int(users_per_room_raw)
        sender_per_room = int(cr.sender_per_room) if _is_blank(sender_per_room_raw) else int(sender_per_room_raw)
        room_msg_rps = float(cr.room_msg_rps) if _is_blank(room_msg_rps_raw) else float(room_msg_rps_raw)
        user_start_index = int(user_start_index_raw or 1)
        message_multiplier = int(message_multiplier_raw or 1)
        message_bytes = int(message_bytes_raw or 0)
        msg = str(getattr(parsed, "chatroom_message", "") or "").strip()

        if room_count < 1:
            raise RuntimeError("--room-count 必须 >= 1")
        if users_per_room < 1:
            raise RuntimeError("--users-per-room 必须 >= 1")
        if sender_per_room < 1 or sender_per_room > users_per_room:
            raise RuntimeError("--sender-per-room 必须在 1..users-per-room 范围内")
        if room_msg_rps <= 0:
            raise RuntimeError("--room-msg-rps 必须 > 0")
        if user_start_index < 1:
            raise RuntimeError("--user-start-index 必须 >= 1")
        if message_multiplier < 1:
            raise RuntimeError("--chatroom-message-multiplier 必须 >= 1")
        if message_bytes < 0:
            raise RuntimeError("--chatroom-message-bytes 必须 >= 0")
        if message_pattern_raw not in ("formal", "repeat", "random"):
            raise RuntimeError("--chatroom-message-pattern 必须是 formal、repeat 或 random")
        message_type_raw = normalize_message_type(
            message_type_raw,
            allowed=("text", "custom", "image", "audio"),
            default="custom",
        )
        if send_start_users_per_room < 1:
            raise RuntimeError("--chatroom-send-start-users-per-room 必须 >= 1")
        if send_step_users_per_room < 1:
            raise RuntimeError("--chatroom-send-step-users-per-room 必须 >= 1")
        if send_step_interval_s <= 0:
            raise RuntimeError("--chatroom-send-step-interval-s 必须 > 0")
        send_schedule = (
            _parse_send_schedule(send_schedule_raw)
            if send_schedule_raw
            else _build_default_send_schedule(
                sender_per_room=sender_per_room,
                start_users=send_start_users_per_room,
                step_users=send_step_users_per_room,
                step_interval_s=send_step_interval_s,
            )
        )
        max_active_senders_per_room = min(sender_per_room, max(count for _offset_s, count in send_schedule))
        host, port, mode, use_ssl, path = resolve_longconn_transport(parsed, lc)

        base_message = msg or cr.message or lc.message
        message = _build_message_body(
            base_message=base_message,
            multiplier=message_multiplier,
            target_bytes=message_bytes,
            pattern=message_pattern_raw,
        )
        room_ids = _build_room_ids(room_seed_raw or _SEED.room_id, room_count)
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
            task_interval_s=1.0 / room_msg_rps,
            user_prefix=_SEED.user_prefix,
            user_start_index=user_start_index,
            pad=_SEED.user_pad,
            password=_SEED.user_password,
            message=message,
            message_multiplier=message_multiplier,
            message_bytes=message_bytes,
            message_pattern=message_pattern_raw,
            message_type=message_type_raw,
            media_image_dir=media_image_dir,
            media_audio_dir=media_audio_dir,
            send_schedule=send_schedule,
            max_active_senders_per_room=max_active_senders_per_room,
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
            chatroom_ids=room_ids,
            enable_receive_metrics=enable_receive_metrics,
            enable_ack_metrics=enable_ack_metrics,
            strict_join_response=strict_join_response,
        )
        if message_type_raw in ("image", "audio"):
            _get_media_pool(_SCENARIO_CACHE)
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
            self.is_sender = False
            self.sender_rank = 0
            self.client = None
            self.is_online = False
            self._last_online_users_report_second = -1
            self._connect_exhausted = True
            self._metric_q = queue.SimpleQueue()
            self._send_seq = 0
            self._peak_target_reported = True
            self._reported_active_senders = -1
            self._next_send_at_mono = None
            self._send_enabled_at_mono = None
            self._custom_payload_template = None
            return
        account_idx = self.cfg.user_start_index + self.user_idx - 1
        self.username = _fmt_user(self.cfg.user_prefix, account_idx, self.cfg.pad)
        self.secret = self.cfg.password

        room_seq = ((self.user_idx - 1) // self.cfg.users_per_room) + 1
        if room_seq > self.cfg.room_count:
            raise RuntimeError(f"用户分房越界: user_idx={self.user_idx}, room_seq={room_seq}")
        self.room_id = self.cfg.chatroom_ids[room_seq - 1]
        self.room_pos = ((self.user_idx - 1) % self.cfg.users_per_room) + 1
        self.is_sender = self.room_pos <= self.cfg.sender_per_room
        self.sender_rank = self.room_pos if self.is_sender else 0

        self.client: Optional[MsyncClient] = None
        self.is_online = False
        self._last_online_users_report_second = -1
        self._connect_exhausted = False
        self._metric_q: queue.SimpleQueue[tuple[str, float, dict, Optional[Exception]]] = queue.SimpleQueue()
        self._send_seq = 0
        self._peak_target_reported = False
        self._reported_active_senders: Optional[int] = None
        self._next_send_at_mono: Optional[float] = None
        self._send_enabled_at_mono: Optional[float] = None
        self._custom_payload_template = ChatroomCustomPayloadTemplate.build(
            room_id=self.room_id,
            sender=self.username,
            body=self.cfg.message,
        )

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
                context={"meta_id": meta_id, "server_id": server_id, "user": self.username, "room_id": self.room_id},
            )
        if self.cfg.enable_receive_metrics:
            client.on_message_received = lambda from_user, to_user, text, msg_id: self._enqueue_metric(
                "receive_chatroom",
                context={
                    "from": from_user,
                    "to": to_user,
                    "msg_id": msg_id,
                    "text_len": len(text or ""),
                    "room_id": self.room_id,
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
                        "room_id": self.room_id,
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
                            "room_id": self.room_id,
                        },
                    )
                except Exception as exc:
                    self._enqueue_metric(
                        "download_error",
                        exception=exc,
                        context={"from": from_user, "to": to_user, "msg_id": msg_id, "room_id": self.room_id},
                    )

            client.on_content_received = _on_content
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
            if self.cfg.strict_join_response:
                client.start_receiving(lambda _msg: None, emit_metrics=self.cfg.enable_receive_metrics)
            connect_stage = "join_chatroom"
            if not client.join_chatroom(self.room_id, strict_response=self.cfg.strict_join_response):
                raise ChatroomConnectError(
                    connect_stage,
                    (
                        f"join chatroom failed: user={self.username}, room_id={self.room_id}, "
                        f"code={client.last_muc_error_code}({client.last_muc_error_name}), reason={client.last_muc_reason}"
                    ),
                )
            client.start_receiving(lambda _msg: None, emit_metrics=self.cfg.enable_receive_metrics)
            self._enqueue_metric("join_chatroom", context={"user": self.username, "room_id": self.room_id})
        except Exception as exc:
            client.disconnect()
            if isinstance(exc, ChatroomConnectError):
                raise
            raise ChatroomConnectError(connect_stage, str(exc)) from exc

        self.client = client
        self.is_online = True
        self._connect_exhausted = False
        self._next_send_at_mono = None
        # 发消息门闩：必须等全员建连并收到 chatroom_send_start 后再错峰，
        # 不能按「个人建连时间」提前武装，否则会在拉起阶段就开始发。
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
            "active_rooms": self.cfg.room_count,
            "sender_per_room": self.cfg.sender_per_room,
            "active_senders_per_room": _active_senders_per_room(self.cfg),
            "room_msg_rps": self.cfg.room_msg_rps,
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
        peak_senders = self.cfg.room_count * self.cfg.max_active_senders_per_room
        peak = target_send_rps(peak_senders, self.cfg.room_msg_rps)
        if not self._peak_target_reported:
            self._peak_target_reported = True
            self._fire_event(
                "peak_target_send_rps",
                response_time=peak,
                context={
                    "target_kind": "peak",
                    "room_count": self.cfg.room_count,
                    "room_msg_rps": self.cfg.room_msg_rps,
                    "max_active_senders_per_room": self.cfg.max_active_senders_per_room,
                    "peak_target_rps": peak,
                    "send_schedule": self.cfg.send_schedule,
                },
            )
        if not _SEND_START_EVENT.is_set():
            return
        active_per_room = _active_senders_per_room(self.cfg)
        if self._reported_active_senders == active_per_room:
            return
        self._reported_active_senders = active_per_room
        current = target_send_rps(self.cfg.room_count * active_per_room, self.cfg.room_msg_rps)
        self._fire_event(
            "target_send_rps",
            response_time=current,
            context={
                "target_kind": "current",
                "room_count": self.cfg.room_count,
                "room_msg_rps": self.cfg.room_msg_rps,
                "active_senders_per_room": active_per_room,
                "current_target_rps": current,
                "peak_target_rps": peak,
                "send_schedule": self.cfg.send_schedule,
            },
        )

    def _report_room_send_count(self) -> None:
        self._fire_event(
            f"send_room_{self.room_id}",
            response_time=0.0,
            context={"room_id": self.room_id, "sender": self.username},
        )

    def _build_custom_message(self) -> str:
        self._send_seq += 1
        return self._custom_payload_template.render(
            seq=self._send_seq,
            ts_ms=int(time.time() * 1000),
        )

    def _send_chatroom_message(self) -> None:
        if self.cfg.message_type == "text":
            self.client.send_chatroom_message(self.room_id, self.cfg.message)
            self._enqueue_metric(
                "send_text",
                context={"user": self.username, "room_id": self.room_id, "message_type": "text"},
            )
            return

        if self.cfg.message_type in ("image", "audio"):
            pool = _get_media_pool(self.cfg)
            file_path = pool.pick(int(self.user_idx or 1))
            upload_then_send(
                self.client,
                chat_kind="chatroom",
                target=self.room_id,
                message_type=self.cfg.message_type,
                file_path=file_path,
                authorization=default_authorization(),
                on_metric=lambda name, rt, ctx, exc: self._enqueue_metric(
                    name, response_time=rt, context=ctx, exception=exc
                ),
                metric_context={"user": self.username, "room_id": self.room_id, "file": file_path.name},
            )
            return

        custom_message = self._build_custom_message()
        self.client.send_chatroom_custom_message(
            self.room_id,
            custom_event="ROOM_CHAT",
            custom_exts={"data": custom_message},
        )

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
            gevent_sleep(0.05)
            return

        if self.client is None:
            gevent_sleep(0.05)
            return

        if not self.is_sender:
            self._flush_metric_queue()
            return

        if self.sender_rank > _active_senders_per_room(self.cfg):
            gevent_sleep(0.05)
            self._flush_metric_queue()
            return

        # 全员进房齐套前只保活/上报，不发聊天室消息。
        if not _SEND_START_EVENT.is_set():
            gevent_sleep(0.05)
            self._flush_metric_queue()
            return

        if self._send_enabled_at_mono is None:
            base = _SEND_START_MONO if _SEND_START_MONO is not None else time.monotonic()
            self._send_enabled_at_mono = base + random.uniform(3.0, 5.0)

        if time.monotonic() < self._send_enabled_at_mono:
            gevent_sleep(0.05)
            return

        try:
            self._pace_sender_before_send()
            self._send_chatroom_message()
            self._report_room_send_count()
        except Exception as exc:
            self._fire_event(
                "send_error",
                exception=exc,
                context={"user": self.username, "room_id": self.room_id},
            )
            self._disconnect()
            return

        self._flush_metric_queue()
