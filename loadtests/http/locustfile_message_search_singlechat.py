"""场景 1：单聊文本搜索。

2000 对 sc 用户，每对 1 个 participantPairs。
80% 搜 1 个高频词，15% 搜 2 个词且 keywordMatch=all，5% 搜该对唯一词。
限流是每个 Locust 进程一份。两台 worker 要各传一半 QPS，例如每台 --target-qps 25，合计 50。
"""

from __future__ import annotations

import random
import sys
import threading
import time
import uuid
from pathlib import Path

from gevent import sleep as gevent_sleep
from locust import constant, events, task
from locust.contrib.fasthttp import FastHttpUser

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "src"):
    sp = str(p)
    if sp not in sys.path:
        sys.path.insert(0, sp)

from loadtests.common.config_center import LoadtestConfigCenter


PAIR_COUNT = 2000
HIGH_FREQ = ("项目", "会议", "预算")
TWO_WORD = (("项目", "会议"), ("会议", "预算"), ("项目", "预算"))

_CENTER = LoadtestConfigCenter.get()
_REST = _CENTER.rest
_DEFAULT_HOST = str(_REST.base).rstrip("/")
_ORG = str(_REST.org).strip("/")
_APP = str(_REST.app).strip("/")
_DEFAULT_HEADERS = _REST.headers(authorization=_CENTER.authorization)
_DEFAULT_HEADERS["Content-Type"] = "application/json; charset=utf-8"

_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_NEXT_TS = 0.0
_TARGET_QPS = 25.0
_QPS_SCHEDULE: tuple[tuple[float, float], ...] = ()
_TEST_STARTED_AT = 0.0


def pair_users(pair_index: int) -> tuple[str, str]:
    base = (pair_index - 1) * 2 + 1
    return f"sc{base}", f"sc{base + 1}"


def unique_keyword(pair_index: int) -> str:
    return f"search-chat-{pair_index:06d}"


def build_singlechat_body(pair_index: int, keywords: tuple[str, ...]) -> tuple[str, dict]:
    left, right = pair_users(pair_index)
    data: dict = {
        "keywords": list(keywords),
        "conversationType": "chat",
        "searchMode": "default",
        "sort": "sentTime:desc",
        "page": 1,
        "size": 20,
        "highlightEnable": False,
        "participantPairs": [{"userId1": left, "userId2": right}],
    }
    if len(keywords) > 1:
        data["keywordMatch"] = "all"
    path = f"/{_ORG}/{_APP}/users/{left}/messages/search/get"
    return path, {"data": data}


def parse_qps_schedule(raw: str) -> tuple[tuple[float, float], ...]:
    text = str(raw or "").strip()
    if not text:
        return ()
    points: list[tuple[float, float]] = []
    for part in text.split(","):
        left, right = part.split(":", 1)
        points.append((float(left), float(right)))
    if not points or points[0][0] != 0:
        raise RuntimeError("--qps-schedule 必须从 0 秒开始，例如 0:50,120:150")
    if any(qps <= 0 for _, qps in points):
        raise RuntimeError("--qps-schedule 里的 QPS 必须大于 0")
    return tuple(points)


def current_qps(elapsed_s: float, schedule: tuple[tuple[float, float], ...], fallback: float) -> float:
    if not schedule:
        return fallback
    chosen = schedule[0][1]
    for at_s, qps in schedule:
        if elapsed_s >= at_s:
            chosen = qps
    return chosen


def _acquire_qps_slot(target_qps: float) -> None:
    if target_qps <= 0:
        return
    global _RATE_LIMIT_NEXT_TS
    now = time.monotonic()
    with _RATE_LIMIT_LOCK:
        next_ts = max(now, _RATE_LIMIT_NEXT_TS)
        _RATE_LIMIT_NEXT_TS = next_ts + (1.0 / target_qps)
    delay = next_ts - now
    if delay > 0:
        gevent_sleep(delay)


@events.init_command_line_parser.add_listener
def _add_cli_args(parser):
    parser.add_argument("--target-qps", type=float, default=25.0, help="本进程单聊搜索 QPS。未设置 --qps-schedule 时使用。两台 worker 各自一份。")
    parser.add_argument("--qps-schedule", type=str, default="", help="本进程阶梯，格式 0:50,120:150。时间单位秒。")


@events.test_start.add_listener
def _on_test_start(environment, **kwargs):
    del kwargs
    global _TARGET_QPS, _QPS_SCHEDULE, _RATE_LIMIT_NEXT_TS, _TEST_STARTED_AT
    opts = getattr(environment, "parsed_options", None)
    target_qps = float(getattr(opts, "target_qps", 25.0) if opts else 25.0)
    schedule = parse_qps_schedule(getattr(opts, "qps_schedule", "") if opts else "")
    if target_qps <= 0:
        raise RuntimeError("--target-qps 必须大于 0")
    _TARGET_QPS = target_qps
    _QPS_SCHEDULE = schedule
    _TEST_STARTED_AT = time.monotonic()
    _RATE_LIMIT_NEXT_TS = 0.0
    print(
        f"[singlechat-search] target_qps={target_qps:g} "
        f"qps_schedule={schedule or '-'} pairs=1..{PAIR_COUNT} host={_DEFAULT_HOST}"
    )


class SingleChatSearchUser(FastHttpUser):
    host = _DEFAULT_HOST
    wait_time = constant(0)
    network_timeout = 30.0
    connection_timeout = 5.0
    max_retries = 0
    insecure = True

    def on_start(self):
        self.headers = dict(_DEFAULT_HEADERS)

    def _post(self, name: str, keywords: tuple[str, ...]) -> None:
        elapsed = time.monotonic() - _TEST_STARTED_AT
        _acquire_qps_slot(current_qps(elapsed, _QPS_SCHEDULE, _TARGET_QPS))
        pair_index = random.randint(1, PAIR_COUNT)
        path, body = build_singlechat_body(pair_index, keywords)
        headers = dict(self.headers)
        headers["X-Request-Id"] = uuid.uuid4().hex
        self.client.post(path, json=body, headers=headers, name=name)

    @task(80)
    def search_one_keyword(self):
        self._post("search_chat_one", (random.choice(HIGH_FREQ),))

    @task(15)
    def search_two_keywords(self):
        self._post("search_chat_all", random.choice(TWO_WORD))

    @task(5)
    def search_unique_keyword(self):
        pair_index = random.randint(1, PAIR_COUNT)
        elapsed = time.monotonic() - _TEST_STARTED_AT
        _acquire_qps_slot(current_qps(elapsed, _QPS_SCHEDULE, _TARGET_QPS))
        path, body = build_singlechat_body(pair_index, (unique_keyword(pair_index),))
        headers = dict(self.headers)
        headers["X-Request-Id"] = uuid.uuid4().hex
        self.client.post(path, json=body, headers=headers, name="search_chat_unique")
