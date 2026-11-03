"""场景 3：聊天室文本搜索。

20 个聊天室 sr_0001..sr_0020。室 1～5 是热点，承担 60% 的请求。
90% 的请求带 1 个 chatroomIds，10% 带 5 个。
70% 搜 1 个高频词，20% 使用 phrase 或 fuzzy，10% 开启高亮且 size=50。
搜索用户是第一个目标聊天室的成员。限流是每个 Locust 进程一份。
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


ROOM_COUNT = 20
HOT_COUNT = 5
MEMBERS_PER_ROOM = 500
HIGH_FREQ = ("项目", "会议", "预算")
PHRASES = ("项目 会议", "会议 预算", "项目 预算")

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


def room_id(room_index: int) -> str:
    if room_index < 1 or room_index > ROOM_COUNT:
        raise ValueError(f"room_index 必须在 1..{ROOM_COUNT}，当前 {room_index}")
    return f"sr_{room_index:04d}"


def member_username(room_index: int, member_offset: int) -> str:
    if member_offset < 0 or member_offset >= MEMBERS_PER_ROOM:
        raise ValueError(f"member_offset 必须在 0..{MEMBERS_PER_ROOM - 1}，当前 {member_offset}")
    return f"sr{(room_index - 1) * MEMBERS_PER_ROOM + 1 + member_offset}"


def choose_room_indexes(rng: random.Random) -> list[int]:
    pool = range(1, HOT_COUNT + 1) if rng.random() < 0.6 else range(HOT_COUNT + 1, ROOM_COUNT + 1)
    count = 1 if rng.random() < 0.9 else 5
    return rng.sample(list(pool), count)


def choose_query(rng: random.Random) -> tuple[str, tuple[str, ...], str, bool, int]:
    roll = rng.random()
    if roll < 0.70:
        return "search_room_one", (rng.choice(HIGH_FREQ),), "default", False, 20
    if roll < 0.90:
        if rng.random() < 0.5:
            return "search_room_phrase", (rng.choice(PHRASES),), "phrase", False, 20
        return "search_room_fuzzy", (rng.choice(HIGH_FREQ),), "fuzzy", False, 20
    return "search_room_highlight", (rng.choice(HIGH_FREQ),), "default", True, 50


def build_room_body(
    room_indexes: list[int],
    keywords: tuple[str, ...],
    search_mode: str,
    highlight: bool,
    size: int,
    member_offset: int,
) -> tuple[str, dict]:
    primary = room_indexes[0]
    username = member_username(primary, member_offset)
    data: dict = {
        "keywords": list(keywords),
        "conversationType": "chatroom",
        "searchMode": search_mode,
        "sort": "relevance:desc",
        "page": 1,
        "size": size,
        "highlightEnable": highlight,
        "chatroomIds": [room_id(index) for index in room_indexes],
    }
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
    parser.add_argument("--target-qps", type=float, default=25.0, help="本进程聊天室搜索 QPS。未设置 --qps-schedule 时使用。两台 worker 各自一份。")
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
        f"[chatroom-search] target_qps={target_qps:g} "
        f"qps_schedule={schedule or '-'} rooms=1..{ROOM_COUNT} host={_DEFAULT_HOST}"
    )


class ChatroomSearchUser(FastHttpUser):
    host = _DEFAULT_HOST
    wait_time = constant(0)
    network_timeout = 30.0
    connection_timeout = 5.0
    max_retries = 0
    insecure = True

    def on_start(self):
        self.headers = dict(_DEFAULT_HEADERS)

    @task
    def search_room(self):
        elapsed = time.monotonic() - _TEST_STARTED_AT
        _acquire_qps_slot(current_qps(elapsed, _QPS_SCHEDULE, _TARGET_QPS))
        indexes = choose_room_indexes(random)
        name, keywords, search_mode, highlight, size = choose_query(random)
        name = f"{name}_r{len(indexes)}"
        path, body = build_room_body(
            indexes,
            keywords,
            search_mode,
            highlight,
            size,
            random.randint(0, MEMBERS_PER_ROOM - 1),
        )
        headers = dict(self.headers)
        headers["X-Request-Id"] = uuid.uuid4().hex
        self.client.post(path, json=body, headers=headers, name=name)
