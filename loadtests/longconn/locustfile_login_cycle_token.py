"""Login cycle that authenticates with a pre-fetched user token.

Tokens are read from a JSONL file. This script does not call the token API.
"""

from __future__ import annotations

import random
import string
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from gevent import sleep as gevent_sleep
from gevent import spawn as gevent_spawn
from locust import User, events, task

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "src"):
    sp = str(p)
    if sp not in sys.path:
        sys.path.insert(0, sp)

from loadtests.common.config_center import LoadtestConfigCenter
from loadtests.longconn.login_cycle_tokens import (
    account_names,
    earliest_remaining_s,
    load_token_file,
    require_account_tokens,
)
from utils.msync_client import MsyncClient

# 50 分钟内每 5 分钟加 200 次/秒，45 分钟时到 2000，最后 5 分钟保持。
# 分布式启动脚本会把这一档总速率平分到每个 Locust 进程。
DEFAULT_LOGIN_QPS_SCHEDULE = (
    "0:200,300:400,600:600,900:800,1200:1000,1500:1200,1800:1400,2100:1600,2400:1800,2700:2000"
)
DEFAULT_TOKEN_FILE = "out/login_cycle_tokens.jsonl"


@events.init_command_line_parser.add_listener
def _(parser):
    parser.add_argument("--user-start-index", type=int, default=1, help="first account index; 1 uses yc1")
    parser.add_argument(
        "--login-account-count",
        type=int,
        default=100000,
        help="account pool size rotated from --user-start-index",
    )
    parser.add_argument(
        "--login-qps-schedule",
        type=str,
        default=DEFAULT_LOGIN_QPS_SCHEDULE,
        help="login QPS steps as offset_seconds:qps, for example 0:200,60:400,540:2000",
    )
    parser.add_argument("--ntp-key", type=str, default="", help="覆盖 config 中的 ntp_key；空则使用 config 默认值")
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
    parser.add_argument(
        "--token-file",
        type=str,
        default=DEFAULT_TOKEN_FILE,
        help="压测前准备好的 token JSONL。相对路径相对仓库根目录。",
    )
    parser.add_argument(
        "--token-min-remaining-s",
        type=float,
        default=0.0,
        help="token 剩余有效期必须大于该秒数，0 表示只要当前未过期。",
    )


_CENTER = LoadtestConfigCenter.get()


@dataclass(frozen=True)
class LoginCycleConfig:
    user_prefix: str
    pad: int
    password: str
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
    user_start_index: int
    account_count: int
    qps_schedule: tuple[tuple[float, float], ...]


class ConnectKwargs(TypedDict):
    ip: str
    port: int
    transport: str
    use_ssl: bool


_SCENARIO_CACHE: LoginCycleConfig | None = None
_SCENARIO_CACHE_LOCK = threading.Lock()
_ACCOUNT_LOCK = threading.Lock()
_ACCOUNT_SEQ = 0
_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_NEXT_TS = 0.0
_TEST_START_MONO = 0.0
_ANNOUNCED_QPS: float | None = None
_ACHIEVED_LOCK = threading.Lock()
_SLOT_GRANTS = 0
_REPORTER_STOP = False
_REPORTER_GREENLET = None
_REPORT_INTERVAL_S = 30.0
_LAG_RATIO = 0.9
_TOKEN_BY_USER: dict[str, str] = {}


def _token_file_path(raw: str) -> Path:
    path = Path(str(raw or "").strip())
    if not str(path):
        raise RuntimeError("--token-file 不能为空")
    if not path.is_absolute():
        path = ROOT / path
    return path


def _fmt_user(prefix: str, idx: int, pad: int) -> str:
    if pad > 0:
        return f"{prefix}{idx:0{pad}d}"
    return f"{prefix}{idx}"


def _parse_qps_schedule(raw: str) -> tuple[tuple[float, float], ...]:
    text = str(raw or "").strip()
    if not text:
        raise RuntimeError("--login-qps-schedule 不能为空")

    points: list[tuple[float, float]] = []
    for item in text.split(","):
        part = item.strip()
        if not part:
            continue
        offset_raw, sep, qps_raw = part.partition(":")
        if not sep:
            raise RuntimeError(f"--login-qps-schedule 格式错误: {part}，应为 秒:登录QPS")
        try:
            offset_s = float(offset_raw.strip())
            qps = float(qps_raw.strip())
        except ValueError as exc:
            raise RuntimeError(f"--login-qps-schedule 格式错误: {part}，应为 秒:登录QPS") from exc
        if offset_s < 0:
            raise RuntimeError(f"--login-qps-schedule 秒数必须 >= 0，当前={part}")
        if qps < 0:
            raise RuntimeError(f"--login-qps-schedule QPS 必须 >= 0，当前={part}")
        points.append((offset_s, qps))

    if not points:
        raise RuntimeError("--login-qps-schedule 至少需要一个阶梯")
    points.sort(key=lambda item: item[0])
    return tuple(points)


def _client_options(cfg: LoginCycleConfig) -> dict[str, object]:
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


def _connect_kwargs(cfg: LoginCycleConfig) -> ConnectKwargs:
    transport = "websocket" if cfg.mode in ("ws", "wss", "websocket") else "tcp"
    return {
        "ip": cfg.host,
        "port": cfg.port,
        "transport": transport,
        "use_ssl": bool(cfg.use_ssl),
    }


def _load_runtime_scenario(environment) -> LoginCycleConfig:
    global _SCENARIO_CACHE
    with _SCENARIO_CACHE_LOCK:
        if _SCENARIO_CACHE is not None:
            return _SCENARIO_CACHE

        lc = _CENTER.longconn()
        parsed = getattr(environment, "parsed_options", None)
        if parsed is None:
            raise RuntimeError("locust runtime options not initialized")

        cli_ntp_key = str(getattr(parsed, "ntp_key", "") or "").strip()
        cli_enable_lz4 = bool(getattr(parsed, "enable_lz4_compression", False))
        cli_disable_lz4 = bool(getattr(parsed, "disable_lz4_compression", False))
        ntp_key = cli_ntp_key or lc.ntp_key
        enable_lz4_compression = bool(lc.enable_lz4_compression)
        if cli_enable_lz4:
            enable_lz4_compression = True
        if cli_disable_lz4:
            enable_lz4_compression = False

        user_start_index = int(getattr(parsed, "user_start_index", 1) or 1)
        if user_start_index < 1:
            raise RuntimeError("--user-start-index must be >= 1")
        account_count = int(getattr(parsed, "login_account_count", 100000) or 100000)
        if account_count < 1:
            raise RuntimeError("--login-account-count must be >= 1")

        schedule = _parse_qps_schedule(
            str(getattr(parsed, "login_qps_schedule", "") or DEFAULT_LOGIN_QPS_SCHEDULE)
        )
        _SCENARIO_CACHE = LoginCycleConfig(
            user_prefix=lc.user_prefix,
            pad=lc.pad,
            password=lc.password,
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
            ntp_key=ntp_key,
            user_start_index=user_start_index,
            account_count=account_count,
            qps_schedule=schedule,
        )
        return _SCENARIO_CACHE


def _elapsed_s() -> float:
    global _TEST_START_MONO
    if _TEST_START_MONO <= 0:
        _TEST_START_MONO = time.monotonic()
    return max(0.0, time.monotonic() - _TEST_START_MONO)


def _qps_at(schedule: tuple[tuple[float, float], ...], elapsed_s: float) -> float:
    current = 0.0
    for offset_s, qps in schedule:
        if elapsed_s + 1e-9 >= offset_s:
            current = qps
        else:
            break
    return current


def _announce_qps(qps: float, elapsed_s: float) -> None:
    global _ANNOUNCED_QPS
    if _ANNOUNCED_QPS == qps:
        return
    _ANNOUNCED_QPS = qps
    print(f"[login-cycle-token] elapsed={elapsed_s:.0f}s login_qps={qps:g}", flush=True)


def _note_slot_granted() -> None:
    global _SLOT_GRANTS
    with _ACHIEVED_LOCK:
        _SLOT_GRANTS += 1


def _achieved_qps_reporter(schedule: tuple[tuple[float, float], ...]) -> None:
    last_mono = time.monotonic()
    last_grants = 0
    while not _REPORTER_STOP:
        gevent_sleep(_REPORT_INTERVAL_S)
        if _REPORTER_STOP:
            return
        now = time.monotonic()
        with _ACHIEVED_LOCK:
            grants = _SLOT_GRANTS
        window_s = now - last_mono
        achieved = (grants - last_grants) / window_s if window_s > 0 else 0.0
        elapsed_s = _elapsed_s()
        qps = _qps_at(schedule, elapsed_s)
        line = (
            f"[login-cycle-token] elapsed={elapsed_s:.0f}s "
            f"target_qps={qps:g} achieved_qps={achieved:.1f}"
        )
        if qps > 0 and achieved < qps * _LAG_RATIO:
            line += " lagging=1"
        print(line, flush=True)
        last_mono = now
        last_grants = grants


def _acquire_login_slot(schedule: tuple[tuple[float, float], ...]) -> None:
    global _RATE_LIMIT_NEXT_TS
    while True:
        elapsed_s = _elapsed_s()
        qps = _qps_at(schedule, elapsed_s)
        _announce_qps(qps, elapsed_s)
        if qps <= 0:
            gevent_sleep(0.2)
            continue
        now = time.monotonic()
        with _RATE_LIMIT_LOCK:
            next_ts = max(now, _RATE_LIMIT_NEXT_TS)
            _RATE_LIMIT_NEXT_TS = next_ts + (1.0 / qps)
        sleep_s = max(0.0, next_ts - now)
        if sleep_s > 0:
            gevent_sleep(sleep_s)
        _note_slot_granted()
        return


def _next_account_index(cfg: LoginCycleConfig) -> int:
    global _ACCOUNT_SEQ
    with _ACCOUNT_LOCK:
        seq = _ACCOUNT_SEQ
        _ACCOUNT_SEQ += 1
    return cfg.user_start_index + (seq % cfg.account_count)


@events.test_start.add_listener
def _(environment, **kwargs):
    del kwargs
    global _TEST_START_MONO, _SLOT_GRANTS, _REPORTER_STOP, _REPORTER_GREENLET, _TOKEN_BY_USER
    _TEST_START_MONO = time.monotonic()
    with _ACHIEVED_LOCK:
        _SLOT_GRANTS = 0
    _REPORTER_STOP = False
    cfg = _load_runtime_scenario(environment)
    parsed = getattr(environment, "parsed_options", None)
    token_path = _token_file_path(getattr(parsed, "token_file", DEFAULT_TOKEN_FILE) if parsed else DEFAULT_TOKEN_FILE)
    min_remaining_s = float(getattr(parsed, "token_min_remaining_s", 0.0) if parsed else 0.0)
    names = account_names(cfg.user_prefix, cfg.user_start_index, cfg.account_count, cfg.pad)
    records = load_token_file(token_path)
    now = time.time()
    _TOKEN_BY_USER = require_account_tokens(records, names, now=now, min_remaining_s=min_remaining_s)
    remaining_s = earliest_remaining_s(records, names, now)
    remaining_text = "never" if remaining_s is None else f"{remaining_s:.0f}s"
    end_index = cfg.user_start_index + cfg.account_count - 1
    schedule = ",".join(f"{offset:g}:{qps:g}" for offset, qps in cfg.qps_schedule)
    print(
        "[login-cycle-token] "
        f"accounts={cfg.user_prefix}{cfg.user_start_index}..{cfg.user_prefix}{end_index} "
        f"pool={cfg.account_count} host={cfg.host}:{cfg.port} mode={cfg.mode} "
        f"app_key={cfg.app_key} schedule={schedule} "
        f"token_file={token_path} tokens={len(_TOKEN_BY_USER)} earliest_remaining={remaining_text}",
        flush=True,
    )
    if _REPORTER_GREENLET is not None:
        _REPORTER_GREENLET.kill(block=False)
    _REPORTER_GREENLET = gevent_spawn(_achieved_qps_reporter, cfg.qps_schedule)


@events.test_stop.add_listener
def _(environment, **kwargs):
    del environment, kwargs
    global _REPORTER_STOP
    _REPORTER_STOP = True
    if _REPORTER_GREENLET is not None:
        _REPORTER_GREENLET.kill(block=False)


class LoginCycleTokenUser(User):
    wait_time = lambda self: 0.0  # type: ignore[assignment]

    def __init__(self, environment):
        super().__init__(environment)
        self.cfg = _load_runtime_scenario(environment)

    @task
    def login_once(self):
        cfg = self.cfg
        _acquire_login_slot(cfg.qps_schedule)
        user_idx = _next_account_index(cfg)
        username = _fmt_user(cfg.user_prefix, user_idx, cfg.pad)
        token = _TOKEN_BY_USER.get(username, "")
        started = time.perf_counter()
        exception: Exception | None = None
        client: MsyncClient | None = None
        try:
            if not token:
                raise RuntimeError(f"token missing for {username}")
            client = MsyncClient(_client_options(cfg))
            conn = _connect_kwargs(cfg)
            client.connect(
                ip=conn["ip"],
                port=conn["port"],
                transport=conn["transport"],
                use_ssl=conn["use_ssl"],
            )
            ok = client.login_with_token(username, token)
            if not ok:
                exception = RuntimeError(
                    f"login failed for {username}; "
                    f"code={client.last_login_error_code}({client.last_login_error_name}); "
                    f"reason={client.last_login_reason}"
                )
        except Exception as exc:
            exception = exc
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if client is not None:
            try:
                client.disconnect()
            except Exception:
                pass
        events.request.fire(
            request_type="longconn",
            name="login_token",
            response_time=elapsed_ms,
            response_length=0,
            exception=exception,
            context={"username": username},
        )
