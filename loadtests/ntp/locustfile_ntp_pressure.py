from __future__ import annotations

import os
import random
import string
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from locust import User, events, task
from gevent import sleep as gevent_sleep

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "src"):
    sp = str(p)
    if sp not in sys.path:
        sys.path.insert(0, sp)

from utils.ntp.ntp_client import NTP_KEY_SIZE, ntp_check, validate_key


@events.init_command_line_parser.add_listener
def _(parser):
    parser.add_argument(
        "--ntp-host",
        type=str,
        default=None,
        help="NTP 服务 host；默认读取环境变量 NTP_HOST，或使用 msync-gateway.easemob-sandbox.svc.cluster.local",
    )
    parser.add_argument("--ntp-port", type=int, default=None, help="NTP 服务 port；默认读取环境变量 NTP_PORT 或 4123")
    parser.add_argument("--ntp-key", type=str, default=None, help="NTP 32字节密钥；默认读取环境变量 NTP_KEY")
    parser.add_argument("--timeout", type=float, default=5.0, help="单次 NTP 请求超时（秒）")
    parser.add_argument("--interval", type=float, default=0.0, help="单用户两次 NTP 请求之间的等待时间（秒）")
    parser.add_argument(
        "--target-qps",
        type=float,
        default=0.0,
        help="限制整个进程内的 NTP 总 QPS；0 表示不限制，默认读取环境变量 NTP_TARGET_QPS",
    )
    parser.add_argument(
        "--stop-on-parse-failure",
        action="store_true",
        help="当返回时间字段无法正常解析或校验失败时，直接让任务失败",
    )


@dataclass(frozen=True)
class NtpPressureConfig:
    host: str
    port: int
    key: bytes
    timeout: float
    interval: float
    target_qps: float
    stop_on_parse_failure: bool


_SCENARIO_CACHE: NtpPressureConfig | None = None
_SCENARIO_LOCK = threading.Lock()
_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_NEXT_TS = 0.0
_RESULT_LOCK = threading.Lock()
_RESULTS = {
    "total": 0,
    "success": 0,
    "timeout": 0,
    "start_ts": 0.0,
    "end_ts": 0.0,
}


def _load_runtime_scenario(environment) -> NtpPressureConfig:
    global _SCENARIO_CACHE
    with _SCENARIO_LOCK:
        if _SCENARIO_CACHE is not None:
            return _SCENARIO_CACHE

        parsed = getattr(environment, "parsed_options", None)
        if parsed is None:
            raise RuntimeError("locust runtime options not initialized")

        host = str(
            getattr(parsed, "ntp_host", "")
            or os.environ.get("NTP_HOST", "")
            or "msync-gateway.easemob-sandbox.svc.cluster.local"
        ).strip()
        port_raw = getattr(parsed, "ntp_port", None)
        if port_raw is None:
            port_raw = os.environ.get("NTP_PORT", "4123")
        port = int(port_raw)
        key_raw = str(getattr(parsed, "ntp_key", "") or os.environ.get("NTP_KEY", "")).strip()
        timeout = float(getattr(parsed, "timeout", 5.0))
        interval = float(getattr(parsed, "interval", 0.0))
        target_qps = float(getattr(parsed, "target_qps", 0.0) or os.environ.get("NTP_TARGET_QPS", "0") or 0.0)
        stop_on_parse_failure = bool(getattr(parsed, "stop_on_parse_failure", False))

        if not host:
            raise RuntimeError("NTP host is required; set --host or NTP_HOST")
        if not key_raw:
            raise RuntimeError("NTP key is required; set --key or NTP_KEY")

        key = key_raw.encode("utf-8")
        if not validate_key(key):
            raise RuntimeError(f"NTP key must be {NTP_KEY_SIZE} bytes, got {len(key)}")

        _SCENARIO_CACHE = NtpPressureConfig(
            host=host,
            port=port,
            key=key,
            timeout=timeout,
            interval=interval,
            target_qps=target_qps,
            stop_on_parse_failure=stop_on_parse_failure,
        )
        return _SCENARIO_CACHE


def _acquire_qps_slot(target_qps: float) -> None:
    if target_qps <= 0:
        return

    global _RATE_LIMIT_NEXT_TS
    now = time.monotonic()
    with _RATE_LIMIT_LOCK:
        next_ts = max(now, _RATE_LIMIT_NEXT_TS)
        _RATE_LIMIT_NEXT_TS = next_ts + (1.0 / target_qps)
    sleep_s = max(0.0, next_ts - now)
    if sleep_s > 0:
        gevent_sleep(sleep_s)


def _record_result(success: bool, error: str | None) -> None:
    now = time.monotonic()
    with _RESULT_LOCK:
        if _RESULTS["start_ts"] <= 0:
            _RESULTS["start_ts"] = now
        _RESULTS["end_ts"] = now
        _RESULTS["total"] += 1
        if success:
            _RESULTS["success"] += 1
        if error == "timeout":
            _RESULTS["timeout"] += 1


def _print_summary() -> None:
    with _RESULT_LOCK:
        total = _RESULTS["total"]
        success = _RESULTS["success"]
        timeout = _RESULTS["timeout"]
        start_ts = _RESULTS["start_ts"]
        end_ts = _RESULTS["end_ts"]

    duration_s = max(0.0, end_ts - start_ts)
    success_rate = (success / total * 100.0) if total else 0.0
    timeout_rate = (timeout / total * 100.0) if total else 0.0
    estimated_effective_qps = (success / duration_s) if duration_s > 0 else 0.0
    print(
        "[ntp-summary] "
        f"total={total} success={success} timeout={timeout} "
        f"success_rate={success_rate:.2f}% timeout_rate={timeout_rate:.2f}% "
        f"estimated_effective_qps={estimated_effective_qps:.2f}"
    )


@events.request.add_listener
def _on_request(request_type, name, response_time, response_length, exception, **kwargs):
    del request_type, name, response_time, response_length, kwargs
    error = None
    success = exception is None
    if exception is not None:
        error = str(exception)
        if "timeout" in error.lower():
            error = "timeout"
    _record_result(success, error)


@events.quitting.add_listener
def _on_quitting(environment, **kwargs):
    del environment, kwargs
    _print_summary()


class NtpPressureUser(User):
    wait_time = lambda self: 0.0  # type: ignore[assignment]

    def __init__(self, environment):
        super().__init__(environment)
        self.cfg = _load_runtime_scenario(environment)

    @task
    def ntp_check_task(self):
        _acquire_qps_slot(self.cfg.target_qps)
        result = ntp_check(self.cfg.host, self.cfg.port, self.cfg.key, timeout=self.cfg.timeout)
        checks = result.get("checks", {})
        response = result.get("response", {}) if result.get("success") else {}
        timestamps_ok = bool(checks.get("timestamps_parsed"))
        events.request.fire(
            request_type="ntp",
            name="ntp_check",
            response_time=float(result.get("rtt_ms", 0.0) or 0.0),
            response_length=0,
            exception=None if result.get("success") else RuntimeError(str(result.get("error"))),
            context={
                "host": self.cfg.host,
                "port": self.cfg.port,
                "offset_ms": result.get("offset_ms"),
                "rtt_ms": result.get("rtt_ms"),
                "checks": checks,
                "response": {
                    "reference_id_text": response.get("reference_id_text"),
                    "reference_ts_unix": response.get("reference_ts_unix"),
                    "originate_ts_unix": response.get("originate_ts_unix"),
                    "receive_ts_unix": response.get("t2_unix"),
                    "transmit_ts_unix": response.get("t3_unix"),
                },
            },
        )
        if self.cfg.target_qps > 0:
            gevent_sleep(0)
        if self.cfg.stop_on_parse_failure and (not result.get("success") or not timestamps_ok):
            raise RuntimeError(
                f"ntp parse failed: host={self.cfg.host} port={self.cfg.port} "
                f"error={result.get('error')} checks={checks} response={response}"
            )
        if self.cfg.interval > 0:
            time.sleep(self.cfg.interval)
