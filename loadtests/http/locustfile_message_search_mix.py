"""场景 4：单聊、群聊、聊天室混合文本搜索。

50% 单聊，30% 群聊，20% 聊天室。请求内容分别沿用场景 1～3。
60% 的请求落在该类型前 20% 的搜索用户上。
聊天室搜索用户是目标聊天室成员。限流是每个 Locust 进程一份。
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


HIGH_FREQ = ("项目", "会议", "预算")
TWO_WORD = (("项目", "会议"), ("会议", "预算"), ("项目", "预算"))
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


def _hot(rng: random.Random) -> bool:
    return rng.random() < 0.6


def pair_users(pair_index: int) -> tuple[str, str]:
    base = (pair_index - 1) * 2 + 1
    return f"sc{base}", f"sc{base + 1}"


def build_singlechat(rng: random.Random) -> tuple[str, str, dict]:
    pair_index = rng.randint(1, 400) if _hot(rng) else rng.randint(401, 2000)
    left, right = pair_users(pair_index)
    roll = rng.random()
    if roll < 0.80:
        keywords: tuple[str, ...] = (rng.choice(HIGH_FREQ),)
        name = "mix_chat_one"
    elif roll < 0.95:
        keywords = rng.choice(TWO_WORD)
        name = "mix_chat_all"
    else:
        keywords = (f"search-chat-{pair_index:06d}",)
        name = "mix_chat_unique"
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
    return name, f"/{_ORG}/{_APP}/users/{left}/messages/search/get", {"data": data}


def build_group(rng: random.Random) -> tuple[str, str, dict]:
    hot_group = rng.random() < 0.5
    pool = range(1, 21) if hot_group else range(21, 201)
    indexes = rng.sample(list(pool), 1 if rng.random() < 0.9 else 5)
    primary = indexes[0]
    offset = rng.randint(0, 19) if _hot(rng) else rng.randint(20, 99)
    username = f"sg{(primary - 1) * 100 + 1 + offset}"
    roll = rng.random()
    highlight = False
    if roll < 0.70:
        keywords = (rng.choice(HIGH_FREQ),)
        name = "mix_group_one"
    elif roll < 0.90:
        keywords = rng.choice(TWO_WORD) if rng.random() < 0.5 else HIGH_FREQ
        name = "mix_group_multi"
    else:
        keywords = (rng.choice(HIGH_FREQ),)
        highlight = True
        name = "mix_group_highlight"
    data: dict = {
        "keywords": list(keywords),
        "conversationType": "groupchat",
        "searchMode": "default",
        "sort": "relevance:desc",
        "page": 1,
        "size": 20,
        "highlightEnable": highlight,
        "groupIds": [f"sg_{index:04d}" for index in indexes],
    }
    if len(keywords) > 1:
        data["keywordMatch"] = "all"
    return name + f"_g{len(indexes)}", f"/{_ORG}/{_APP}/users/{username}/messages/search/get", {"data": data}


def build_chatroom(rng: random.Random) -> tuple[str, str, dict]:
    hot_room = rng.random() < 0.6
    pool = range(1, 6) if hot_room else range(6, 21)
    indexes = rng.sample(list(pool), 1 if rng.random() < 0.9 else 5)
    primary = indexes[0]
    offset = rng.randint(0, 99) if _hot(rng) else rng.randint(100, 499)
    username = f"sr{(primary - 1) * 500 + 1 + offset}"
    roll = rng.random()
    highlight = False
    size = 20
    mode = "default"
    if roll < 0.70:
        keywords = (rng.choice(HIGH_FREQ),)
        name = "mix_room_one"
    elif roll < 0.90:
        if rng.random() < 0.5:
            keywords = (rng.choice(PHRASES),)
            mode = "phrase"
            name = "mix_room_phrase"
        else:
            keywords = (rng.choice(HIGH_FREQ),)
            mode = "fuzzy"
            name = "mix_room_fuzzy"
    else:
        keywords = (rng.choice(HIGH_FREQ),)
        highlight = True
        size = 50
        name = "mix_room_highlight"
    data: dict = {
        "keywords": list(keywords),
        "conversationType": "chatroom",
        "searchMode": mode,
        "sort": "relevance:desc",
        "page": 1,
        "size": size,
        "highlightEnable": highlight,
        "chatroomIds": [f"sr_{index:04d}" for index in indexes],
    }
    return name + f"_r{len(indexes)}", f"/{_ORG}/{_APP}/users/{username}/messages/search/get", {"data": data}


def build_mix_call(rng: random.Random) -> tuple[str, str, dict]:
    roll = rng.random()
    if roll < 0.50:
        return build_singlechat(rng)
    if roll < 0.80:
        return build_group(rng)
    return build_chatroom(rng)


def parse_qps_schedule(raw: str) -> tuple[tuple[float, float], ...]:
    text = str(raw or "").strip()
    if not text:
        return ()
    points = [(float(left), float(right)) for left, right in (part.split(":", 1) for part in text.split(","))]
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
    parser.add_argument("--target-qps", type=float, default=25.0, help="本进程混合搜索 QPS。两台 worker 各自一份。")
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
    print(f"[mix-search] target_qps={target_qps:g} qps_schedule={schedule or '-'} host={_DEFAULT_HOST}")


class MixSearchUser(FastHttpUser):
    host = _DEFAULT_HOST
    wait_time = constant(0)
    network_timeout = 30.0
    connection_timeout = 5.0
    max_retries = 0
    insecure = True

    def on_start(self):
        self.headers = dict(_DEFAULT_HEADERS)

    @task
    def search_mix(self):
        elapsed = time.monotonic() - _TEST_STARTED_AT
        _acquire_qps_slot(current_qps(elapsed, _QPS_SCHEDULE, _TARGET_QPS))
        name, path, body = build_mix_call(random)
        headers = dict(self.headers)
        headers["X-Request-Id"] = uuid.uuid4().hex
        self.client.post(path, json=body, headers=headers, name=name)
