#!/usr/bin/env python3
"""为消息搜索场景 1 造单聊文本。

2000 对用户，每对 1000 条，全部是当前发送的文本（落在最近 7 天内）。

用户：第 i 对（从 1 开始）是 sc{2i-1} 与 sc{2i}。
唯一词：search-chat-{i:06d}，每对只出现在第 1 条。
第 2～151 条是两个高频词，其余条是一个高频词（项目 / 会议 / 预算）。

示例（在 Pod 的 /app 下）：

  python3 scripts/tools/seed_search_singlechat.py --create-only --pair-start 1 --pair-end 2000
  python3 scripts/tools/seed_search_singlechat.py --pair-start 1 --pair-end 667 --target-qps 100
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "src"):
    sp = str(p)
    if sp not in sys.path:
        sys.path.insert(0, sp)

from utils.config import load_yaml_config, rest_ctx


PAIR_COUNT = 2000
MESSAGES_PER_PAIR = 1000
HIGH_FREQ = ("项目", "会议", "预算")
TWO_WORD = (("项目", "会议"), ("会议", "预算"), ("项目", "预算"))
USER_PREFIX = "sc"
CREATE_BATCH = 50
RETRY_STATUS = {408, 429, 500, 502, 503, 504}

_THREAD_LOCAL = threading.local()
_PRINT_LOCK = threading.Lock()


def pair_users(pair_index: int) -> tuple[str, str]:
    if pair_index < 1:
        raise ValueError(f"pair_index 必须 >= 1，当前 {pair_index}")
    base = (pair_index - 1) * 2 + 1
    return f"{USER_PREFIX}{base}", f"{USER_PREFIX}{base + 1}"


def unique_keyword(pair_index: int) -> str:
    if pair_index < 1:
        raise ValueError(f"pair_index 必须 >= 1，当前 {pair_index}")
    return f"search-chat-{pair_index:06d}"


def message_text(pair_index: int, seq: int) -> str:
    """seq 从 0 开始。0 为唯一词，1..150 为两个高频词，其余为一个高频词。"""
    if seq < 0:
        raise ValueError(f"seq 必须 >= 0，当前 {seq}")
    if seq == 0:
        return unique_keyword(pair_index)
    if seq <= 150:
        left, right = TWO_WORD[(seq - 1) % len(TWO_WORD)]
        return f"{left} {right}"
    return HIGH_FREQ[(seq - 151) % len(HIGH_FREQ)]


def message_direction(pair_index: int, seq: int) -> tuple[str, str]:
    left, right = pair_users(pair_index)
    if seq % 2 == 0:
        return left, right
    return right, left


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


def _checkpoint_path(pair_start: int, pair_end: int) -> Path:
    return Path(f"/tmp/seed-search-singlechat-{pair_start}-{pair_end}.json")


def load_state(path: Path) -> tuple[set[int], dict[int, int]]:
    if not path.exists():
        return set(), {}
    data = json.loads(path.read_text(encoding="utf-8"))
    done = {int(item) for item in data.get("done_pairs") or []}
    partial = {int(key): int(value) for key, value in (data.get("partial") or {}).items()}
    return done, partial


def save_state(path: Path, done: set[int], partial: dict[int, int]) -> None:
    payload = {
        "done_pairs": sorted(done),
        "done_count": len(done),
        "partial": {str(key): value for key, value in sorted(partial.items())},
    }
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.replace(path)


def _is_duplicate_user(resp: requests.Response) -> bool:
    text = (resp.text or "").lower()
    return resp.status_code in (400, 409) and ("duplicate" in text or "exist" in text)


def create_users(pair_start: int, pair_end: int, *, password: str, timeout: float) -> None:
    ctx = rest_ctx(load_yaml_config())
    url = ctx.users_url()
    headers = ctx.headers()
    users = []
    for pair_index in range(pair_start, pair_end + 1):
        for username in pair_users(pair_index):
            users.append({"username": username, "password": password})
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


def _send_once(url: str, headers: dict[str, str], sender: str, receiver: str, text: str, timeout: float) -> requests.Response:
    body = {
        "from": sender,
        "to": [receiver],
        "type": "txt",
        "body": {"msg": text},
        "sync_device": False,
    }
    return _session().post(url, headers=headers, json=body, timeout=timeout)


def send_pair(
    pair_index: int,
    *,
    messages_per_pair: int,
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
    for seq in range(start_seq, messages_per_pair):
        sender, receiver = message_direction(pair_index, seq)
        text = message_text(pair_index, seq)
        ok = False
        last_status = 0
        last_body = ""
        for attempt in range(1, retries + 1):
            limiter.acquire()
            try:
                resp = _send_once(url, headers, sender, receiver, text, timeout)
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
                f"pair={pair_index} seq={seq} {sender}->{receiver} "
                f"status={last_status} body={last_body}"
            )
    return sent, failed


def seed_messages(args: argparse.Namespace) -> None:
    ctx = rest_ctx(load_yaml_config())
    url = f"{ctx.base}/{ctx.org}/{ctx.app}/messages/users"
    headers = ctx.headers()
    headers["Content-Type"] = "application/json"
    checkpoint = _checkpoint_path(args.pair_start, args.pair_end)
    done, partial = load_state(checkpoint)
    pending = [i for i in range(args.pair_start, args.pair_end + 1) if i not in done]
    _log(
        f"[seed-messages] pairs={args.pair_start}..{args.pair_end} "
        f"pending={len(pending)} done={len(done)} messages_per_pair={args.messages_per_pair} "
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

    def _run(pair_index: int) -> None:
        nonlocal sent_total
        def _progress(next_seq: int) -> None:
            with lock:
                partial[pair_index] = next_seq
                save_state(checkpoint, done, partial)

        try:
            sent, _failed = send_pair(
                pair_index,
                messages_per_pair=args.messages_per_pair,
                start_seq=partial.get(pair_index, 0),
                url=url,
                headers=headers,
                limiter=limiter,
                timeout=args.timeout,
                retries=args.retries,
                on_progress=_progress,
            )
        except RuntimeError as exc:
            with lock:
                # 失败信息里带 seq=，续跑从这条开始，避免唯一词被再写一次。
                marker = " seq="
                text = str(exc)
                if marker in text:
                    seq_text = text.split(marker, 1)[1].split(" ", 1)[0]
                    partial[pair_index] = int(seq_text)
                    save_state(checkpoint, done, partial)
            raise
        with lock:
            done.add(pair_index)
            partial.pop(pair_index, None)
            sent_total += sent
            save_state(checkpoint, done, partial)
            elapsed = max(time.monotonic() - started, 0.001)
            _log(
                f"[seed-messages] pair={pair_index} sent_pair={sent} "
                f"done={len(done)} sent_total={sent_total} qps={sent_total / elapsed:.1f}"
            )

    workers = min(args.workers, len(pending))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(_run, pair_index) for pair_index in pending]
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


def _password() -> str:
    cfg = load_yaml_config()
    seed = cfg.get("data_seed") or {}
    password = str(seed.get("user_password") or "").strip()
    if not password:
        raise RuntimeError("data_seed.user_password 为空")
    return password


def main() -> None:
    parser = argparse.ArgumentParser(description="造消息搜索单聊文本")
    parser.add_argument("--pair-start", type=int, default=1)
    parser.add_argument("--pair-end", type=int, default=PAIR_COUNT)
    parser.add_argument("--messages-per-pair", type=int, default=MESSAGES_PER_PAIR)
    parser.add_argument("--target-qps", type=float, default=100.0)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument("--retries", type=int, default=5)
    parser.add_argument("--max-failures", type=int, default=3)
    parser.add_argument("--create-only", action="store_true")
    args = parser.parse_args()
    if args.pair_start < 1 or args.pair_end < args.pair_start:
        raise SystemExit("pair 范围不合法")
    if args.messages_per_pair < 1:
        raise SystemExit("messages-per-pair 必须 >= 1")
    create_users(args.pair_start, args.pair_end, password=_password(), timeout=args.timeout)
    if args.create_only:
        return
    seed_messages(args)


if __name__ == "__main__":
    main()
