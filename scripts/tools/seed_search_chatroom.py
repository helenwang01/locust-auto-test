#!/usr/bin/env python3
"""为消息搜索场景 3 新建聊天室并造文本。

20 个聊天室，每室 500 名成员、1000 条文本，全部是当前发送的文本（落在最近 7 天内，且在成员加入之后）。
用户按聊天室切开。第 i 室成员是 sr{(i-1)*500+1} .. sr{i*500}，房主是第一个。
唯一词：search-room-{i:06d}，每室只出现在第 1 条。
第 2～151 条是两个高频词，其余条是一个高频词（项目 / 会议 / 预算）。
室 1～5 是后续搜索里的热点聊天室，造数本身每室都是 1000 条。
另建 20 个非成员 sro1..sro20，不加入任何聊天室。

示例（在 Pod 的 /app 下）：

  python3 scripts/tools/seed_search_chatroom.py --room-start 1 --room-end 7 --target-qps 50
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import requests

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "src"):
    sp = str(p)
    if sp not in sys.path:
        sys.path.insert(0, sp)

from utils.config import load_yaml_config, rest_ctx


ROOM_COUNT = 20
MEMBERS_PER_ROOM = 500
MESSAGES_PER_ROOM = 1000
OUTSIDER_COUNT = 20
HIGH_FREQ = ("项目", "会议", "预算")
TWO_WORD = (("项目", "会议"), ("会议", "预算"), ("项目", "预算"))
USER_PREFIX = "sr"
OUTSIDER_PREFIX = "sro"
CREATE_BATCH = 50
MEMBER_BATCH = 50
RETRY_STATUS = {408, 429, 500, 502, 503, 504}

_THREAD_LOCAL = threading.local()
_PRINT_LOCK = threading.Lock()


def room_members(room_index: int, members_per_room: int = MEMBERS_PER_ROOM) -> list[str]:
    if room_index < 1:
        raise ValueError(f"room_index 必须 >= 1，当前 {room_index}")
    if members_per_room < 1:
        raise ValueError(f"members_per_room 必须 >= 1，当前 {members_per_room}")
    start = (room_index - 1) * members_per_room + 1
    return [f"{USER_PREFIX}{start + offset}" for offset in range(members_per_room)]


def outsider_users(count: int = OUTSIDER_COUNT) -> list[str]:
    if count < 1:
        raise ValueError(f"outsider count 必须 >= 1，当前 {count}")
    return [f"{OUTSIDER_PREFIX}{index}" for index in range(1, count + 1)]


def custom_room_id(room_index: int) -> str:
    if room_index < 1:
        raise ValueError(f"room_index 必须 >= 1，当前 {room_index}")
    return f"sr_{room_index:04d}"


def unique_keyword(room_index: int) -> str:
    if room_index < 1:
        raise ValueError(f"room_index 必须 >= 1，当前 {room_index}")
    return f"search-room-{room_index:06d}"


def message_text(room_index: int, seq: int) -> str:
    """seq 从 0 开始。0 为唯一词，1..150 为两个高频词，其余为一个高频词。"""
    if seq < 0:
        raise ValueError(f"seq 必须 >= 0，当前 {seq}")
    if seq == 0:
        return unique_keyword(room_index)
    if seq <= 150:
        left, right = TWO_WORD[(seq - 1) % len(TWO_WORD)]
        return f"{left} {right}"
    return HIGH_FREQ[(seq - 151) % len(HIGH_FREQ)]


def message_sender(room_index: int, seq: int, members_per_room: int = MEMBERS_PER_ROOM) -> str:
    members = room_members(room_index, members_per_room)
    return members[seq % len(members)]


def extract_room_id(body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    data = body.get("data")
    if isinstance(data, dict):
        rid = data.get("id") or data.get("roomid")
        if rid is not None:
            return str(rid)
    if isinstance(data, list) and data and isinstance(data[0], dict):
        rid = data[0].get("id") or data[0].get("roomid")
        if rid is not None:
            return str(rid)
    rid = body.get("id") or body.get("roomid")
    return str(rid) if rid is not None else ""


def _log(message: str) -> None:
    with _PRINT_LOCK:
        print(message, flush=True)


def _session() -> requests.Session:
    session = getattr(_THREAD_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        _THREAD_LOCAL.session = session
    return session


class QpsLimiter:
    def __init__(self, qps: float) -> None:
        if qps <= 0:
            raise ValueError("target_qps 必须大于 0")
        self.interval = 1.0 / qps
        self.next_ts = 0.0
        self.lock = threading.Lock()

    def acquire(self) -> None:
        with self.lock:
            now = time.monotonic()
            slot = max(now, self.next_ts)
            self.next_ts = slot + self.interval
            delay = slot - now
        if delay > 0:
            time.sleep(delay)


def _checkpoint_path(room_start: int, room_end: int) -> Path:
    return Path(f"/tmp/seed-search-chatroom-{room_start}-{room_end}.json")


def load_state(path: Path) -> tuple[dict[int, dict[str, Any]], set[int], dict[int, int]]:
    if not path.exists():
        return {}, set(), {}
    data = json.loads(path.read_text(encoding="utf-8"))
    rooms = {int(key): value for key, value in (data.get("rooms") or {}).items()}
    done = {int(item) for item in data.get("done_rooms") or []}
    partial = {int(key): int(value) for key, value in (data.get("partial") or {}).items()}
    return rooms, done, partial


def save_state(
    path: Path,
    rooms: dict[int, dict[str, Any]],
    done: set[int],
    partial: dict[int, int],
) -> None:
    payload = {
        "rooms": {str(key): value for key, value in sorted(rooms.items())},
        "done_rooms": sorted(done),
        "done_count": len(done),
        "partial": {str(key): value for key, value in sorted(partial.items())},
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _is_duplicate_user(resp: requests.Response) -> bool:
    text = (resp.text or "").lower()
    return resp.status_code in (400, 409) and ("duplicate" in text or "exist" in text)


def _is_already_member(resp: requests.Response) -> bool:
    text = (resp.text or "").lower()
    return resp.status_code in (400, 409) and ("already" in text or "exist" in text or "member" in text)


def _password() -> str:
    cfg = load_yaml_config()
    seed = cfg.get("data_seed") or {}
    password = str(seed.get("user_password") or "").strip()
    if not password:
        raise RuntimeError("data_seed.user_password 为空")
    return password


def create_users(
    room_start: int,
    room_end: int,
    *,
    members_per_room: int,
    password: str,
    timeout: float,
    with_outsiders: bool,
) -> None:
    ctx = rest_ctx(load_yaml_config())
    url = ctx.users_url()
    headers = ctx.headers()
    usernames: list[str] = []
    for room_index in range(room_start, room_end + 1):
        usernames.extend(room_members(room_index, members_per_room))
    if with_outsiders:
        usernames.extend(outsider_users())
    users = [{"username": username, "password": password} for username in usernames]
    created = 0
    existed = 0
    session = requests.Session()
    total_batches = (len(users) + CREATE_BATCH - 1) // CREATE_BATCH
    for batch_index, offset in enumerate(range(0, len(users), CREATE_BATCH), 1):
        group = users[offset : offset + CREATE_BATCH]
        resp = session.post(url, headers=headers, json=group, timeout=timeout)
        if 200 <= resp.status_code < 300:
            created += len(group)
        elif _is_duplicate_user(resp):
            existed += len(group)
        else:
            raise RuntimeError(
                f"创建用户失败 batch={batch_index}/{total_batches} "
                f"status={resp.status_code} body={resp.text[:300]}"
            )
        if batch_index == 1 or batch_index == total_batches or batch_index % 10 == 0:
            _log(
                f"[seed-users] batch {batch_index}/{total_batches} "
                f"created={created} existed={existed}"
            )
    _log(f"[seed-users] done created={created} existed={existed} users={len(users)}")


def _create_room_once(
    url: str,
    headers: dict[str, str],
    room_index: int,
    owner: str,
    timeout: float,
) -> requests.Response:
    custom_id = custom_room_id(room_index)
    name = f"search-room-{room_index:04d}"
    payload = {
        "roomid": custom_id,
        "name": name,
        "description": "search room",
        "maxusers": 2000,
        "owner": owner,
        "members": [],
    }
    return requests.post(url, headers=headers, json=payload, timeout=timeout)


def _add_members(
    base_url: str,
    headers: dict[str, str],
    room_id: str,
    members: list[str],
    timeout: float,
) -> None:
    session = requests.Session()
    for offset in range(0, len(members), MEMBER_BATCH):
        batch = members[offset : offset + MEMBER_BATCH]
        resp = session.post(
            f"{base_url}/chatrooms/{room_id}/users",
            headers=headers,
            json={"usernames": batch},
            timeout=timeout,
        )
        if 200 <= resp.status_code < 300 or _is_already_member(resp):
            continue
        raise RuntimeError(
            f"加成员失败 room_id={room_id} status={resp.status_code} body={resp.text[:300]}"
        )


def create_rooms(args: argparse.Namespace, checkpoint: Path) -> dict[int, dict[str, Any]]:
    ctx = rest_ctx(load_yaml_config())
    url = f"{ctx.base}/{ctx.org}/{ctx.app}/chatrooms"
    base_url = f"{ctx.base}/{ctx.org}/{ctx.app}"
    headers = ctx.headers()
    rooms, done, partial = load_state(checkpoint)
    for room_index in range(args.room_start, args.room_end + 1):
        current = rooms.get(room_index) or {}
        members = room_members(room_index, args.members_per_room)
        owner = members[0]
        room_id = str(current.get("id") or "")
        if not room_id:
            resp = _create_room_once(url, headers, room_index, owner, args.timeout)
            body: Any
            try:
                body = resp.json()
            except Exception:
                body = {}
            if 200 <= resp.status_code < 300:
                room_id = extract_room_id(body) or custom_room_id(room_index)
            elif resp.status_code in (400, 409) and "exist" in (resp.text or "").lower():
                room_id = custom_room_id(room_index)
            else:
                raise RuntimeError(
                    f"建聊天室失败 room={room_index} status={resp.status_code} body={resp.text[:300]}"
                )
            rooms[room_index] = {"id": room_id, "custom_id": custom_room_id(room_index), "members_ready": False}
            save_state(checkpoint, rooms, done, partial)
        if not rooms[room_index].get("members_ready"):
            _add_members(base_url, headers, room_id, members[1:], args.timeout)
            rooms[room_index]["members_ready"] = True
            save_state(checkpoint, rooms, done, partial)
        _log(
            f"[seed-rooms] room={room_index} id={room_id} "
            f"owner={owner} members={len(members)}"
        )
    _log(f"[seed-rooms] done rooms={args.room_start}..{args.room_end}")
    return rooms


def _send_once(
    url: str,
    headers: dict[str, str],
    sender: str,
    room_id: str,
    text: str,
    timeout: float,
) -> requests.Response:
    body = {
        "from": sender,
        "to": [room_id],
        "type": "txt",
        "body": {"msg": text},
        "sync_device": False,
    }
    return _session().post(url, headers=headers, json=body, timeout=timeout)


def send_room(
    room_index: int,
    room_id: str,
    *,
    members_per_room: int,
    messages_per_room: int,
    start_seq: int,
    url: str,
    headers: dict[str, str],
    limiter: QpsLimiter,
    timeout: float,
    retries: int,
    on_progress=None,
) -> tuple[int, int]:
    sent = 0
    for seq in range(start_seq, messages_per_room):
        sender = message_sender(room_index, seq, members_per_room)
        text = message_text(room_index, seq)
        ok = False
        last_status = 0
        last_body = ""
        for attempt in range(1, retries + 1):
            limiter.acquire()
            try:
                resp = _send_once(url, headers, sender, room_id, text, timeout)
            except requests.RequestException as exc:
                last_status = 0
                last_body = f"{type(exc).__name__}: {exc}"
                time.sleep(min(attempt, 3))
                continue
            last_status = resp.status_code
            if 200 <= resp.status_code < 300:
                ok = True
                break
            last_body = (resp.text or "")[:240]
            rate_limited = resp.status_code == 403 and "14008" in last_body
            if not rate_limited and resp.status_code not in RETRY_STATUS:
                break
            if attempt == retries:
                break
            time.sleep(2 if rate_limited else min(attempt, 3))
        if ok:
            sent += 1
            if on_progress is not None and (seq == 0 or (seq + 1) % 50 == 0):
                on_progress(seq + 1)
        else:
            raise RuntimeError(
                f"room={room_index} seq={seq} {sender}->{room_id} "
                f"status={last_status} body={last_body}"
            )
    return sent, 0


def seed_messages(args: argparse.Namespace, checkpoint: Path) -> None:
    ctx = rest_ctx(load_yaml_config())
    url = f"{ctx.base}/{ctx.org}/{ctx.app}/messages/chatrooms"
    headers = ctx.headers()
    rooms, done, partial = load_state(checkpoint)
    pending = [i for i in range(args.room_start, args.room_end + 1) if i not in done]
    _log(
        f"[seed-messages] rooms={args.room_start}..{args.room_end} "
        f"pending={len(pending)} done={len(done)} messages_per_room={args.messages_per_room} "
        f"target_qps={args.target_qps:g} url_host={ctx.base}"
    )
    if not pending:
        _log("[seed-messages] nothing to send")
        return

    limiter = QpsLimiter(args.target_qps)
    lock = threading.Lock()
    started = time.monotonic()
    sent_total = 0
    failures: list[str] = []

    def _run(room_index: int) -> None:
        nonlocal sent_total
        record = rooms.get(room_index) or {}
        room_id = str(record.get("id") or "")
        if not room_id or not record.get("members_ready"):
            raise RuntimeError(f"room={room_index} 还没有建好")

        def _progress(next_seq: int) -> None:
            with lock:
                partial[room_index] = next_seq
                save_state(checkpoint, rooms, done, partial)

        try:
            sent, _failed = send_room(
                room_index,
                room_id,
                members_per_room=args.members_per_room,
                messages_per_room=args.messages_per_room,
                start_seq=partial.get(room_index, 0),
                url=url,
                headers=headers,
                limiter=limiter,
                timeout=args.timeout,
                retries=args.retries,
                on_progress=_progress,
            )
        except RuntimeError as exc:
            with lock:
                marker = " seq="
                text = str(exc)
                if marker in text:
                    seq_text = text.split(marker, 1)[1].split(" ", 1)[0]
                    partial[room_index] = int(seq_text)
                    save_state(checkpoint, rooms, done, partial)
            raise
        with lock:
            done.add(room_index)
            partial.pop(room_index, None)
            sent_total += sent
            save_state(checkpoint, rooms, done, partial)
            elapsed = max(time.monotonic() - started, 0.001)
            _log(
                f"[seed-messages] room={room_index} id={room_id} sent_room={sent} "
                f"done={len(done)} sent_total={sent_total} qps={sent_total / elapsed:.1f}"
            )

    workers = min(args.workers, len(pending))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(_run, room_index) for room_index in pending]
        for future in as_completed(futures):
            try:
                future.result()
            except Exception as exc:
                failures.append(str(exc))
                _log(f"[seed-messages] fail {exc}")
                if len(failures) >= args.max_failures:
                    for item in futures:
                        item.cancel()
                    break
    if failures:
        raise SystemExit(f"[seed-messages] failures={len(failures)} first={failures[0]}")
    _log(f"[seed-messages] finished sent_total={sent_total} checkpoint={checkpoint}")


def main() -> None:
    parser = argparse.ArgumentParser(description="新建聊天室并造消息搜索文本")
    parser.add_argument("--room-start", type=int, default=1)
    parser.add_argument("--room-end", type=int, default=ROOM_COUNT)
    parser.add_argument("--members-per-room", type=int, default=MEMBERS_PER_ROOM)
    parser.add_argument("--messages-per-room", type=int, default=MESSAGES_PER_ROOM)
    parser.add_argument("--target-qps", type=float, default=50.0)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--retries", type=int, default=5)
    parser.add_argument("--max-failures", type=int, default=10)
    parser.add_argument("--create-only", action="store_true")
    args = parser.parse_args()
    if args.room_start < 1 or args.room_end < args.room_start:
        raise SystemExit("room 范围不合法")
    if args.members_per_room < 2:
        raise SystemExit("members-per-room 必须 >= 2")
    if args.messages_per_room < 1:
        raise SystemExit("messages-per-room 必须 >= 1")
    checkpoint = _checkpoint_path(args.room_start, args.room_end)
    create_users(
        args.room_start,
        args.room_end,
        members_per_room=args.members_per_room,
        password=_password(),
        timeout=args.timeout,
        with_outsiders=args.room_start == 1,
    )
    create_rooms(args, checkpoint)
    if args.create_only:
        return
    seed_messages(args, checkpoint)


if __name__ == "__main__":
    main()
