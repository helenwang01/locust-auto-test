#!/usr/bin/env python3
"""为消息搜索场景 2 新建群并造群聊文本。

200 个新群，每群 100 名成员、1000 条文本，全部是当前发送的文本（落在最近 7 天内）。
用户按群切开，不和单聊的 sc 用户重叠。第 i 群成员是 sg{(i-1)*100+1} .. sg{i*100}，群主是第一个。
唯一词：search-group-{i:06d}，每群只出现在第 1 条。
第 2～151 条是两个高频词，其余条是一个高频词（项目 / 会议 / 预算）。
群 1～20 是后续搜索里的热点群，造数本身每群都是 1000 条。
另建 20 个非成员 sgo1..sgo20，不加入任何群。

示例（在 Pod 的 /app 下）：

  python3 scripts/tools/seed_search_groupchat.py --create-only --group-start 1 --group-end 67
  python3 scripts/tools/seed_search_groupchat.py --group-start 1 --group-end 67 --target-qps 100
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


GROUP_COUNT = 200
MEMBERS_PER_GROUP = 100
MESSAGES_PER_GROUP = 1000
OUTSIDER_COUNT = 20
HIGH_FREQ = ("项目", "会议", "预算")
TWO_WORD = (("项目", "会议"), ("会议", "预算"), ("项目", "预算"))
USER_PREFIX = "sg"
OUTSIDER_PREFIX = "sgo"
CREATE_BATCH = 50
MEMBER_BATCH = 50
RETRY_STATUS = {408, 429, 500, 502, 503, 504}

_THREAD_LOCAL = threading.local()
_PRINT_LOCK = threading.Lock()


def group_members(group_index: int, members_per_group: int = MEMBERS_PER_GROUP) -> list[str]:
    if group_index < 1:
        raise ValueError(f"group_index 必须 >= 1，当前 {group_index}")
    if members_per_group < 1:
        raise ValueError(f"members_per_group 必须 >= 1，当前 {members_per_group}")
    start = (group_index - 1) * members_per_group + 1
    return [f"{USER_PREFIX}{start + offset}" for offset in range(members_per_group)]


def outsider_users(count: int = OUTSIDER_COUNT) -> list[str]:
    if count < 1:
        raise ValueError(f"outsider count 必须 >= 1，当前 {count}")
    return [f"{OUTSIDER_PREFIX}{index}" for index in range(1, count + 1)]


def custom_group_id(group_index: int) -> str:
    if group_index < 1:
        raise ValueError(f"group_index 必须 >= 1，当前 {group_index}")
    return f"sg_{group_index:04d}"


def unique_keyword(group_index: int) -> str:
    if group_index < 1:
        raise ValueError(f"group_index 必须 >= 1，当前 {group_index}")
    return f"search-group-{group_index:06d}"


def message_text(group_index: int, seq: int) -> str:
    """seq 从 0 开始。0 为唯一词，1..150 为两个高频词，其余为一个高频词。"""
    if seq < 0:
        raise ValueError(f"seq 必须 >= 0，当前 {seq}")
    if seq == 0:
        return unique_keyword(group_index)
    if seq <= 150:
        left, right = TWO_WORD[(seq - 1) % len(TWO_WORD)]
        return f"{left} {right}"
    return HIGH_FREQ[(seq - 151) % len(HIGH_FREQ)]


def message_sender(group_index: int, seq: int, members_per_group: int = MEMBERS_PER_GROUP) -> str:
    members = group_members(group_index, members_per_group)
    return members[seq % len(members)]


def extract_group_id(body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    data = body.get("data")
    if isinstance(data, dict):
        gid = data.get("groupid") or data.get("id")
        if gid is not None:
            return str(gid)
    if isinstance(data, list) and data and isinstance(data[0], dict):
        gid = data[0].get("groupid") or data[0].get("id")
        if gid is not None:
            return str(gid)
    gid = body.get("groupid") or body.get("id")
    return str(gid) if gid is not None else ""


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


def _checkpoint_path(group_start: int, group_end: int) -> Path:
    return Path(f"/tmp/seed-search-groupchat-{group_start}-{group_end}.json")


def load_state(path: Path) -> tuple[dict[int, dict[str, Any]], set[int], dict[int, int]]:
    if not path.exists():
        return {}, set(), {}
    data = json.loads(path.read_text(encoding="utf-8"))
    groups = {int(key): value for key, value in (data.get("groups") or {}).items()}
    done = {int(item) for item in data.get("done_groups") or []}
    partial = {int(key): int(value) for key, value in (data.get("partial") or {}).items()}
    return groups, done, partial


def save_state(
    path: Path,
    groups: dict[int, dict[str, Any]],
    done: set[int],
    partial: dict[int, int],
) -> None:
    payload = {
        "groups": {str(key): value for key, value in sorted(groups.items())},
        "done_groups": sorted(done),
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
    group_start: int,
    group_end: int,
    *,
    members_per_group: int,
    password: str,
    timeout: float,
    with_outsiders: bool,
) -> None:
    ctx = rest_ctx(load_yaml_config())
    url = ctx.users_url()
    headers = ctx.headers()
    usernames: list[str] = []
    for group_index in range(group_start, group_end + 1):
        usernames.extend(group_members(group_index, members_per_group))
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


def _create_group_once(
    url: str,
    headers: dict[str, str],
    group_index: int,
    owner: str,
    timeout: float,
) -> requests.Response:
    custom_id = custom_group_id(group_index)
    title = f"search-group-{group_index:04d}"
    payload = {
        "groupid": custom_id,
        "groupname": title,
        "members": [],
        "mute": False,
        "scale": "normal",
        "allowinvites": True,
        "max_users": 200,
        "public": True,
        "invite_need_confirm": False,
        "members_only": False,
        "owner": owner,
        "description": "search group",
        "title": title,
    }
    return requests.post(url, headers=headers, json=payload, timeout=timeout)


def _add_members(
    base_url: str,
    headers: dict[str, str],
    group_id: str,
    members: list[str],
    timeout: float,
) -> None:
    session = requests.Session()
    for offset in range(0, len(members), MEMBER_BATCH):
        batch = members[offset : offset + MEMBER_BATCH]
        resp = session.post(
            f"{base_url}/chatgroups/{group_id}/users/",
            headers=headers,
            params={"need_notify": "false"},
            json={"usernames": batch},
            timeout=timeout,
        )
        if 200 <= resp.status_code < 300 or _is_already_member(resp):
            continue
        raise RuntimeError(
            f"加成员失败 group_id={group_id} status={resp.status_code} body={resp.text[:300]}"
        )


def create_groups(args: argparse.Namespace, checkpoint: Path) -> dict[int, dict[str, Any]]:
    ctx = rest_ctx(load_yaml_config())
    url = f"{ctx.base}/{ctx.org}/{ctx.app}/chatgroups"
    base_url = f"{ctx.base}/{ctx.org}/{ctx.app}"
    headers = ctx.headers()
    groups, done, partial = load_state(checkpoint)
    for group_index in range(args.group_start, args.group_end + 1):
        current = groups.get(group_index) or {}
        members = group_members(group_index, args.members_per_group)
        owner = members[0]
        group_id = str(current.get("id") or "")
        if not group_id:
            resp = _create_group_once(url, headers, group_index, owner, args.timeout)
            body: Any
            try:
                body = resp.json()
            except Exception:
                body = {}
            if 200 <= resp.status_code < 300:
                group_id = extract_group_id(body)
            elif resp.status_code in (400, 409) and "exist" in (resp.text or "").lower():
                group_id = custom_group_id(group_index)
            else:
                raise RuntimeError(
                    f"建群失败 group={group_index} status={resp.status_code} body={resp.text[:300]}"
                )
            if not group_id:
                raise RuntimeError(f"建群成功但没有 group id，group={group_index} body={resp.text[:300]}")
            groups[group_index] = {"id": group_id, "custom_id": custom_group_id(group_index), "members_ready": False}
            save_state(checkpoint, groups, done, partial)
        if not groups[group_index].get("members_ready"):
            _add_members(base_url, headers, group_id, members[1:], args.timeout)
            groups[group_index]["members_ready"] = True
            save_state(checkpoint, groups, done, partial)
        _log(
            f"[seed-groups] group={group_index} id={group_id} "
            f"owner={owner} members={len(members)}"
        )
    _log(f"[seed-groups] done groups={args.group_start}..{args.group_end}")
    return groups


def _send_once(
    url: str,
    headers: dict[str, str],
    sender: str,
    group_id: str,
    text: str,
    timeout: float,
) -> requests.Response:
    body = {
        "from": sender,
        "to": [group_id],
        "type": "txt",
        "body": {"msg": text},
        "sync_device": False,
    }
    return _session().post(url, headers=headers, json=body, timeout=timeout)


def send_group(
    group_index: int,
    group_id: str,
    *,
    members_per_group: int,
    messages_per_group: int,
    start_seq: int,
    url: str,
    headers: dict[str, str],
    limiter: QpsLimiter,
    timeout: float,
    retries: int,
    on_progress=None,
) -> tuple[int, int]:
    sent = 0
    failed = 0
    for seq in range(start_seq, messages_per_group):
        sender = message_sender(group_index, seq, members_per_group)
        text = message_text(group_index, seq)
        ok = False
        last_status = 0
        last_body = ""
        for attempt in range(1, retries + 1):
            limiter.acquire()
            try:
                resp = _send_once(url, headers, sender, group_id, text, timeout)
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
            failed += 1
            raise RuntimeError(
                f"group={group_index} seq={seq} {sender}->{group_id} "
                f"status={last_status} body={last_body}"
            )
    return sent, failed


def seed_messages(args: argparse.Namespace, checkpoint: Path) -> None:
    ctx = rest_ctx(load_yaml_config())
    url = f"{ctx.base}/{ctx.org}/{ctx.app}/messages/chatgroups"
    headers = ctx.headers()
    groups, done, partial = load_state(checkpoint)
    pending = [i for i in range(args.group_start, args.group_end + 1) if i not in done]
    _log(
        f"[seed-messages] groups={args.group_start}..{args.group_end} "
        f"pending={len(pending)} done={len(done)} messages_per_group={args.messages_per_group} "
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

    def _run(group_index: int) -> None:
        nonlocal sent_total
        record = groups.get(group_index) or {}
        group_id = str(record.get("id") or "")
        if not group_id or not record.get("members_ready"):
            raise RuntimeError(f"group={group_index} 还没有建好")

        def _progress(next_seq: int) -> None:
            with lock:
                partial[group_index] = next_seq
                save_state(checkpoint, groups, done, partial)

        try:
            sent, _failed = send_group(
                group_index,
                group_id,
                members_per_group=args.members_per_group,
                messages_per_group=args.messages_per_group,
                start_seq=partial.get(group_index, 0),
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
                    partial[group_index] = int(seq_text)
                    save_state(checkpoint, groups, done, partial)
            raise
        with lock:
            done.add(group_index)
            partial.pop(group_index, None)
            sent_total += sent
            save_state(checkpoint, groups, done, partial)
            elapsed = max(time.monotonic() - started, 0.001)
            _log(
                f"[seed-messages] group={group_index} id={group_id} sent_group={sent} "
                f"done={len(done)} sent_total={sent_total} qps={sent_total / elapsed:.1f}"
            )

    workers = min(args.workers, len(pending))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(_run, group_index) for group_index in pending]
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
    parser = argparse.ArgumentParser(description="新建群并造消息搜索群聊文本")
    parser.add_argument("--group-start", type=int, default=1)
    parser.add_argument("--group-end", type=int, default=GROUP_COUNT)
    parser.add_argument("--members-per-group", type=int, default=MEMBERS_PER_GROUP)
    parser.add_argument("--messages-per-group", type=int, default=MESSAGES_PER_GROUP)
    parser.add_argument("--target-qps", type=float, default=100.0)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--retries", type=int, default=5)
    parser.add_argument("--max-failures", type=int, default=3)
    parser.add_argument("--create-only", action="store_true")
    args = parser.parse_args()
    if args.group_start < 1 or args.group_end < args.group_start:
        raise SystemExit("group 范围不合法")
    if args.members_per_group < 2:
        raise SystemExit("members-per-group 必须 >= 2")
    if args.messages_per_group < 1:
        raise SystemExit("messages-per-group 必须 >= 1")
    checkpoint = _checkpoint_path(args.group_start, args.group_end)
    create_users(
        args.group_start,
        args.group_end,
        members_per_group=args.members_per_group,
        password=_password(),
        timeout=args.timeout,
        with_outsiders=args.group_start == 1,
    )
    create_groups(args, checkpoint)
    if args.create_only:
        return
    seed_messages(args, checkpoint)


if __name__ == "__main__":
    main()
