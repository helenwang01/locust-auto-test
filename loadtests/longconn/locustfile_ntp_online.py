from __future__ import annotations

import random
import string
import sys
import threading
import time
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from typing import Optional, TypedDict

from locust import User, constant_pacing, events, task

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "src"):
    sp = str(p)
    if sp not in sys.path:
        sys.path.insert(0, sp)

from apis.token_api import get_token as http_get_token
from loadtests.common.config_center import LoadtestConfigCenter
from loadtests.common.locust_runtime import require_cli_num_users
from utils.msync_client import MsyncClient


@events.init_command_line_parser.add_listener
def _(parser):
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


_CENTER = LoadtestConfigCenter.get()


@dataclass(frozen=True)
class NtpScenarioConfig:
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
    token_url: str
    token_headers: dict[str, str]
    enable_lz4_compression: bool
    msync_compress_algorimth: int
    ntp_key: str


class ConnectKwargs(TypedDict):
    ip: str
    port: int
    transport: str
    use_ssl: bool


_USER_COUNTER = count(1)
_CONNECT_RETRY_COOLDOWN_S = 1.0
_SCENARIO_CACHE: NtpScenarioConfig | None = None
_SCENARIO_CACHE_LOCK = threading.Lock()


def _fmt_user(prefix: str, idx: int, pad: int) -> str:
    if pad > 0:
        return f"{prefix}{idx:0{pad}d}"
    return f"{prefix}{idx}"


def _mask_token(token: Optional[str]) -> str:
    if not token:
        return "<empty>"
    if len(token) <= 12:
        return f"{token[:2]}***{token[-2:]}(len={len(token)})"
    return f"{token[:6]}...{token[-6:]}(len={len(token)})"


def _client_options(cfg: NtpScenarioConfig) -> dict[str, object]:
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


def _connect_kwargs(cfg: NtpScenarioConfig) -> ConnectKwargs:
    transport = "websocket" if cfg.mode in ("ws", "wss", "websocket") else "tcp"
    return {
        "ip": cfg.host,
        "port": cfg.port,
        "transport": transport,
        "use_ssl": bool(cfg.use_ssl),
    }


def _load_runtime_scenario(environment) -> NtpScenarioConfig:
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

        _SCENARIO_CACHE = NtpScenarioConfig(
            user_prefix=lc.user_prefix,
            pad=lc.user_pad,
            password=lc.user_password,
            app_key=lc.app_key,
            host=lc.host,
            port=lc.port,
            mode=lc.mode,
            use_ssl=lc.use_ssl,
            path=lc.path,
            client_resource=lc.client_resource,
            debug=lc.debug,
            console_log=lc.console_log,
            token_url=lc.token_url,
            token_headers=lc.token_headers,
            enable_lz4_compression=enable_lz4_compression,
            msync_compress_algorimth=lc.msync_compress_algorimth,
            ntp_key=ntp_key,
        )
        return _SCENARIO_CACHE


class NtpOnlineUser(User):
    wait_time = constant_pacing(30)

    def __init__(self, environment):
        super().__init__(environment)
        self.cfg = _load_runtime_scenario(environment)
        self.user_idx = next(_USER_COUNTER)
        self.username = _fmt_user(self.cfg.user_prefix, self.user_idx, self.cfg.pad)
        self.secret = self.cfg.password
        self.token: Optional[str] = None
        self.client: Optional[MsyncClient] = None
        self.is_online = False
        self._last_connect_error_at_mono = 0.0
        self._connect_retry_cooldown_s = _CONNECT_RETRY_COOLDOWN_S * (0.8 + 0.4 * random.random())

    def _ensure_token(self, force_refresh: bool = False) -> str:
        del force_refresh
        self.token = http_get_token(
            self.username,
            self.secret,
            url=self.cfg.token_url,
            headers=self.cfg.token_headers,
        )
        return self.token

    def _connect(self):
        if self.client is not None and self.is_online:
            return

        client = MsyncClient(_client_options(self.cfg))
        try:
            conn = _connect_kwargs(self.cfg)
            client.connect(
                ip=conn["ip"],
                port=conn["port"],
                transport=conn["transport"],
                use_ssl=conn["use_ssl"],
            )
            token = self._ensure_token()
            if not token:
                raise RuntimeError(f"failed to get token for {self.username}")
            ok = client.login(self.username, token, password=self.secret)
            if not ok:
                token = self._ensure_token(force_refresh=True)
                ok = client.login(self.username, token, password=self.secret)
            if not ok:
                raise RuntimeError(
                    f"login failed for {self.username}; "
                    f"code={client.last_login_error_code}({client.last_login_error_name}); "
                    f"reason={client.last_login_reason}; "
                    f"host={self.cfg.host}:{self.cfg.port}; mode={self.cfg.mode}; app_key={self.cfg.app_key}; "
                    f"token_preview={_mask_token(token)}"
                )
        except Exception:
            client.disconnect()
            raise

        self.client = client
        self.is_online = True

    def _disconnect(self):
        if self.client is not None:
            self.client.disconnect()
        self.client = None
        self.is_online = False

    def _can_retry_connect(self) -> bool:
        now = time.monotonic()
        return (now - self._last_connect_error_at_mono) >= self._connect_retry_cooldown_s

    def on_start(self):
        try:
            self._connect()
        except Exception:
            self._last_connect_error_at_mono = time.monotonic()
            raise

    def on_stop(self):
        self._disconnect()

    @task
    def keepalive(self):
        if not self.is_online:
            if not self._can_retry_connect():
                return
            try:
                self._connect()
                self._last_connect_error_at_mono = 0.0
            except Exception:
                self._last_connect_error_at_mono = time.monotonic()
                return

        # NTP 场景只关心登录/长连接保持，不主动发任何业务消息。
        return
