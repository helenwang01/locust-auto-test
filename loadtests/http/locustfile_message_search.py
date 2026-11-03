"""消息全文搜索压测。

单次请求里 participantPairs、groupIds、chatroomIds 合计不能超过 20。
脚本拆成单聊、群聊、聊天室三条请求，每条把对应过滤打满 20，
并用 keywords + keywordMatch=all 做多关键词 AND。
"""

from __future__ import annotations

import re
import sys
import threading
import time
import uuid
from dataclasses import dataclass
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


_MAX_SESSIONS = 20
_MAX_KEYWORDS = 5
_MAX_KEYWORD_CHARS = 120
_DEFAULT_KEYWORDS = "hello,会议,预算,项目,搜索"

_CENTER = LoadtestConfigCenter.get()
_REST = _CENTER.rest
_DEFAULT_HOST = str(_REST.base).rstrip("/")
_ORG = str(_REST.org).strip("/")
_APP = str(_REST.app).strip("/")
_DEFAULT_HEADERS = _REST.headers(authorization=_CENTER.authorization)
_DEFAULT_HEADERS["Content-Type"] = "application/json; charset=utf-8"

_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_NEXT_TS = 0.0
_REQUESTS: tuple["SearchCall", ...] = ()
_TARGET_QPS = 10.0


@dataclass(frozen=True)
class SearchCall:
    name: str
    path: str
    body: dict


def parse_keywords(raw: str) -> tuple[str, ...]:
    parts = [part.strip() for part in str(raw or "").split(",")]
    keywords: list[str] = []
    for part in parts:
        if part and part not in keywords:
            keywords.append(part)
    if len(keywords) < 2:
        raise RuntimeError("keywords 去重后至少 2 个，用英文逗号分隔")
    if len(keywords) > _MAX_KEYWORDS:
        raise RuntimeError(f"keywords 去重后最多 {_MAX_KEYWORDS} 个")
    for keyword in keywords:
        if len(keyword) > _MAX_KEYWORD_CHARS:
            raise RuntimeError(f"单个关键词最长 {_MAX_KEYWORD_CHARS} 个字符: {keyword}")
    total = sum(len(keyword) for keyword in keywords)
    if total > _MAX_KEYWORD_CHARS:
        raise RuntimeError(f"keywords 去重后合计长度不能超过 {_MAX_KEYWORD_CHARS} 个字符，当前 {total}")
    return tuple(keywords)


def build_sequential_ids(seed: str, count: int) -> tuple[str, ...]:
    if count < 1 or count > _MAX_SESSIONS:
        raise RuntimeError(f"会话过滤数量必须在 1..{_MAX_SESSIONS}，当前 {count}")
    text = str(seed or "").strip()
    if not text:
        raise RuntimeError("会话 ID 种子不能为空")
    matched = re.match(r"^(.*?)(\d+)$", text)
    if matched:
        prefix = matched.group(1)
        start = int(matched.group(2))
        return tuple(f"{prefix}{start + i}" for i in range(count))
    base = text if text.endswith("_") else f"{text}_"
    return tuple(f"{base}{i}" for i in range(1, count + 1))


def format_user(prefix: str, index: int, pad: int) -> str:
    if index < 1:
        raise RuntimeError(f"用户编号必须 >= 1，当前 {index}")
    if pad > 0:
        return f"{prefix}{index:0{pad}d}"
    return f"{prefix}{index}"


def build_participant_pairs(username: str, peer_start_index: int, count: int, *, prefix: str, pad: int) -> list[dict[str, str]]:
    if count < 1 or count > _MAX_SESSIONS:
        raise RuntimeError(f"participantPairs 数量必须在 1..{_MAX_SESSIONS}，当前 {count}")
    user = str(username or "").strip()
    if not user:
        raise RuntimeError("单聊发起用户不能为空")
    pairs: list[dict[str, str]] = []
    for offset in range(count):
        peer = format_user(prefix, peer_start_index + offset, pad)
        if peer == user:
            raise RuntimeError(f"单聊对端与发起用户相同: {user}")
        pairs.append({"userId1": user, "userId2": peer})
    return pairs


def build_search_body(
    *,
    keywords: tuple[str, ...],
    conversation_type: str,
    participant_pairs: list[dict[str, str]] | None = None,
    group_ids: tuple[str, ...] | None = None,
    chatroom_ids: tuple[str, ...] | None = None,
) -> dict:
    pairs = list(participant_pairs or [])
    groups = list(group_ids or [])
    rooms = list(chatroom_ids or [])
    session_count = len(pairs) + len(groups) + len(rooms)
    if session_count < 1 or session_count > _MAX_SESSIONS:
        raise RuntimeError(f"单次请求会话数必须在 1..{_MAX_SESSIONS}，当前 {session_count}")
    if len(keywords) < 2:
        raise RuntimeError("keywords 至少 2 个")
    data: dict = {
        "keywords": list(keywords),
        "keywordMatch": "all",
        "conversationType": conversation_type,
        "searchMode": "default",
        "sort": "relevance:desc",
        "page": 1,
        "size": 20,
        "highlightEnable": False,
    }
    if pairs:
        data["participantPairs"] = pairs
    if groups:
        data["groupIds"] = groups
    if rooms:
        data["chatroomIds"] = rooms
    return {"data": data}


def build_search_calls(
    *,
    org: str,
    app: str,
    keywords: tuple[str, ...],
    filter_count: int,
    user_prefix: str,
    user_pad: int,
    chat_user_start_index: int,
    group_user_start_index: int,
    group_id_seed: str,
    chatroom_user_start_index: int,
    chatroom_id_seed: str,
) -> tuple[SearchCall, ...]:
    chat_user = format_user(user_prefix, chat_user_start_index, user_pad)
    group_user = format_user(user_prefix, group_user_start_index, user_pad)
    chatroom_user = format_user(user_prefix, chatroom_user_start_index, user_pad)
    pairs = build_participant_pairs(
        chat_user,
        chat_user_start_index + 1,
        filter_count,
        prefix=user_prefix,
        pad=user_pad,
    )
    group_ids = build_sequential_ids(group_id_seed, filter_count)
    chatroom_ids = build_sequential_ids(chatroom_id_seed, filter_count)
    return (
        SearchCall(
            name="search_chat",
            path=f"/{org}/{app}/users/{chat_user}/messages/search/get",
            body=build_search_body(
                keywords=keywords,
                conversation_type="chat",
                participant_pairs=pairs,
            ),
        ),
        SearchCall(
            name="search_groupchat",
            path=f"/{org}/{app}/users/{group_user}/messages/search/get",
            body=build_search_body(
                keywords=keywords,
                conversation_type="groupchat",
                group_ids=group_ids,
            ),
        ),
        SearchCall(
            name="search_chatroom",
            path=f"/{org}/{app}/users/{chatroom_user}/messages/search/get",
            body=build_search_body(
                keywords=keywords,
                conversation_type="chatroom",
                chatroom_ids=chatroom_ids,
            ),
        ),
    )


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
    parser.add_argument("--target-qps", type=float, default=10.0, help="进程内总搜索 QPS。App Key 默认上限 100。")
    parser.add_argument(
        "--keywords",
        type=str,
        default=_DEFAULT_KEYWORDS,
        help="英文逗号分隔的多关键词，keywordMatch 固定为 all。去重后 2-5 个，合计不超过 120 个字符。",
    )
    parser.add_argument("--filter-count", type=int, default=_MAX_SESSIONS, help="每条请求的会话过滤数量，最大 20。")
    parser.add_argument("--user-prefix", type=str, default="yc", help="用户名前缀。")
    parser.add_argument("--user-pad", type=int, default=0, help="用户编号补零位数，0 表示不补零。")
    parser.add_argument("--chat-user-start-index", type=int, default=4000, help="单聊发起用户编号。对端从下一个编号起连续取。")
    parser.add_argument("--group-user-start-index", type=int, default=1, help="群聊发起用户编号，需是这些群的成员。")
    parser.add_argument("--group-id-seed", type=str, default="5_group_1", help="群 ID 起点，例如 5_group_1 生成连续 20 个群。")
    parser.add_argument("--chatroom-user-start-index", type=int, default=3000, help="聊天室发起用户编号，需是这些聊天室的成员。")
    parser.add_argument("--chatroom-id-seed", type=str, default="room_1", help="聊天室 ID 起点，例如 room_1 生成连续 20 个聊天室。")


@events.test_start.add_listener
def _on_test_start(environment, **kwargs):
    del kwargs
    global _REQUESTS, _TARGET_QPS, _RATE_LIMIT_NEXT_TS
    opts = getattr(environment, "parsed_options", None)
    keywords = parse_keywords(getattr(opts, "keywords", _DEFAULT_KEYWORDS) if opts else _DEFAULT_KEYWORDS)
    filter_count = int(getattr(opts, "filter_count", _MAX_SESSIONS) if opts else _MAX_SESSIONS)
    target_qps = float(getattr(opts, "target_qps", 10.0) if opts else 10.0)
    if target_qps <= 0:
        raise RuntimeError("--target-qps 必须大于 0")
    calls = build_search_calls(
        org=_ORG,
        app=_APP,
        keywords=keywords,
        filter_count=filter_count,
        user_prefix=str(getattr(opts, "user_prefix", "yc") if opts else "yc"),
        user_pad=int(getattr(opts, "user_pad", 0) if opts else 0),
        chat_user_start_index=int(getattr(opts, "chat_user_start_index", 4000) if opts else 4000),
        group_user_start_index=int(getattr(opts, "group_user_start_index", 1) if opts else 1),
        group_id_seed=str(getattr(opts, "group_id_seed", "5_group_1") if opts else "5_group_1"),
        chatroom_user_start_index=int(getattr(opts, "chatroom_user_start_index", 3000) if opts else 3000),
        chatroom_id_seed=str(getattr(opts, "chatroom_id_seed", "room_1") if opts else "room_1"),
    )
    _REQUESTS = calls
    _TARGET_QPS = target_qps
    _RATE_LIMIT_NEXT_TS = 0.0
    print(
        "[message-search] "
        f"target_qps={target_qps:g} keywordMatch=all keywords={','.join(keywords)} filter_count={filter_count}"
    )
    for call in calls:
        data = call.body["data"]
        print(
            "[message-search] "
            f"{call.name} path={call.path} "
            f"pairs={len(data.get('participantPairs') or [])} "
            f"groups={len(data.get('groupIds') or [])} "
            f"rooms={len(data.get('chatroomIds') or [])}"
        )


class MessageSearchUser(FastHttpUser):
    host = _DEFAULT_HOST
    wait_time = constant(0)
    network_timeout = 30.0
    connection_timeout = 5.0
    max_retries = 0
    insecure = True

    def on_start(self):
        self.headers = dict(_DEFAULT_HEADERS)
        self.calls = _REQUESTS or build_search_calls(
            org=_ORG,
            app=_APP,
            keywords=parse_keywords(_DEFAULT_KEYWORDS),
            filter_count=_MAX_SESSIONS,
            user_prefix="yc",
            user_pad=0,
            chat_user_start_index=4000,
            group_user_start_index=1,
            group_id_seed="5_group_1",
            chatroom_user_start_index=3000,
            chatroom_id_seed="room_1",
        )

    def _post(self, call: SearchCall) -> None:
        _acquire_qps_slot(_TARGET_QPS)
        headers = dict(self.headers)
        headers["X-Request-Id"] = uuid.uuid4().hex
        self.client.post(call.path, json=call.body, headers=headers, name=call.name)

    @task
    def search_chat(self):
        self._post(self.calls[0])

    @task
    def search_groupchat(self):
        self._post(self.calls[1])

    @task
    def search_chatroom(self):
        self._post(self.calls[2])
