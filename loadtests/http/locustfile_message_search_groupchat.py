"""场景 2：群聊文本搜索。

200 个群 sg_0001..sg_0200。群 1～20 是热点群，承担 50% 的请求。
90% 的请求带 1 个 groupIds，10% 带 5 个。
70% 搜 1 个高频词，20% 搜 2～3 个词且 keywordMatch=all，10% 搜高频词并开启高亮。
搜索用户是第一个目标群的成员。限流是每个 Locust 进程一份，两台 worker 各自一份。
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


GROUP_COUNT = 200
HOT_COUNT = 20
MEMBERS_PER_GROUP = 100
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


def group_id(group_index: int) -> str:
    if group_index < 1 or group_index > GROUP_COUNT:
        raise ValueError(f"group_index 必须在 1..{GROUP_COUNT}，当前 {group_index}")
    return f"sg_{group_index:04d}"


def member_username(group_index: int, member_offset: int) -> str:
    if member_offset < 0 or member_offset >= MEMBERS_PER_GROUP:
        raise ValueError(f"member_offset 必须在 0..{MEMBERS_PER_GROUP - 1}，当前 {member_offset}")
    return f"sg{(group_index - 1) * MEMBERS_PER_GROUP + 1 + member_offset}"


def choose_group_indexes(rng: random.Random) -> list[int]:
    pool = range(1, HOT_COUNT + 1) if rng.random() < 0.5 else range(HOT_COUNT + 1, GROUP_COUNT + 1)
    count = 1 if rng.random() < 0.9 else 5
    return rng.sample(list(pool), count)


def choose_query(rng: random.Random) -> tuple[str, tuple[str, ...], bool]:
    roll = rng.random()
    if roll < 0.70:
        return "search_group_one", (rng.choice(HIGH_FREQ),), False
    if roll < 0.90:
        if rng.random() < 0.5:
            return "search_group_multi", rng.choice(TWO_WORD), False
        return "search_group_multi", HIGH_FREQ, False
    return "search_group_highlight", (rng.choice(HIGH_FREQ),), True


def build_group_body(
    group_indexes: list[int],
    keywords: tuple[str, ...],
    highlight: bool,
    member_offset: int,
) -> tuple[str, dict]:
    primary = group_indexes[0]
    username = member_username(primary, member_offset)
    data: dict = {
        "keywords": list(keywords),
        "conversationType": "groupchat",
        "searchMode": "default",
        "sort": "relevance:desc",
        "page": 1,
        "size": 20,
        "highlightEnable": highlight,
        "groupIds": [group_id(index) for index in group_indexes],
    }
    if len(keywords) > 1:
        data["keywordMatch"] = "all"
    path = f"/{_ORG}/{_APP}/users/{username}/messages/search/get"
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
        raise RuntimeError("--qps-schedule 必须从 0 秒开始，例如 0:200,120:400")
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
    parser.add_argument("--target-qps", type=float, default=25.0, help="本进程群聊搜索 QPS。未设置 --qps-schedule 时使用。两台 worker 各自一份。")
    parser.add_argument("--qps-schedule", type=str, default="", help="本进程阶梯，格式 0:200,120:400。时间单位秒。")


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
        f"[groupchat-search] target_qps={target_qps:g} "
        f"qps_schedule={schedule or '-'} groups=1..{GROUP_COUNT} host={_DEFAULT_HOST}"
    )


class GroupChatSearchUser(FastHttpUser):
    host = _DEFAULT_HOST
    wait_time = constant(0)
    network_timeout = 30.0
    connection_timeout = 5.0
    max_retries = 0
    insecure = True

    def on_start(self):
        self.headers = dict(_DEFAULT_HEADERS)

    @task
    def search_group(self):
        elapsed = time.monotonic() - _TEST_STARTED_AT
        _acquire_qps_slot(current_qps(elapsed, _QPS_SCHEDULE, _TARGET_QPS))
        indexes = choose_group_indexes(random)
        name, keywords, highlight = choose_query(random)
        name = f"{name}_g{len(indexes)}"
        path, body = build_group_body(indexes, keywords, highlight, random.randint(0, MEMBERS_PER_GROUP - 1))
        headers = dict(self.headers)
        headers["X-Request-Id"] = uuid.uuid4().hex
        self.client.post(path, json=body, headers=headers, name=name)
