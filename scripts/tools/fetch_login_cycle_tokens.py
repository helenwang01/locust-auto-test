#!/usr/bin/env python3
"""Fetch user tokens once and append them to the login-cycle token file.

The request matches:

curl --location '{rest_url}/{org}/{app}/token' \
  --header 'Content-Type: application/json' \
  --data '{"grant_type":"password","username":"<user>","password":"<password>","ttl":36000000}'

Accounts already present and unexpired are skipped.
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

from loadtests.longconn.login_cycle_tokens import account_names, load_token_file
from utils.config import load_yaml_config, rest_ctx


_WRITE_LOCK = threading.Lock()
_THREAD_LOCAL = threading.local()


def _session() -> requests.Session:
    session = getattr(_THREAD_LOCAL, "session", None)
    if session is None:
        session = requests.Session()
        _THREAD_LOCAL.session = session
    return session


def _fetch_token(url: str, username: str, password: str, ttl: int, timeout: float) -> tuple[str, int]:
    body = {
        "grant_type": "password",
        "username": username,
        "password": password,
        "ttl": ttl,
    }
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            response = _session().post(
                url,
                headers={"Content-Type": "application/json"},
                json=body,
                timeout=timeout,
            )
            if response.status_code == 429 or response.status_code >= 500:
                raise RuntimeError(f"HTTP {response.status_code}")
            response.raise_for_status()
            data = response.json()
            token = data.get("access_token")
            if not isinstance(token, str) or not token:
                raise RuntimeError("access_token missing")
            expires_raw = data.get("expires_in", ttl)
            expires_in = int(expires_raw)
            if expires_in < 0:
                raise RuntimeError(f"expires_in invalid: {expires_raw}")
            return token, expires_in
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"{username}: {last_error}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch login-cycle user tokens into a JSONL file.")
    parser.add_argument("--user-start-index", type=int, default=1)
    parser.add_argument("--account-count", type=int, default=100000)
    parser.add_argument("--user-prefix", type=str, default="")
    parser.add_argument("--user-pad", type=int, default=-1)
    parser.add_argument("--password", type=str, default="")
    parser.add_argument("--ttl", type=int, default=36000000)
    parser.add_argument("--output", type=str, default="out/login_cycle_tokens.jsonl")
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--timeout", type=float, default=10.0)
    parser.add_argument(
        "--min-remaining-s",
        type=float,
        default=0.0,
        help="skip accounts whose saved token still has more than this many seconds left",
    )
    args = parser.parse_args()

    if args.ttl < 0:
        raise SystemExit("--ttl must be >= 0")
    if args.concurrency < 1:
        raise SystemExit("--concurrency must be >= 1")

    cfg = load_yaml_config()
    rest = rest_ctx(cfg)
    seed = cfg.get("data_seed") if isinstance(cfg, dict) else {}
    if not isinstance(seed, dict):
        seed = {}
    prefix = args.user_prefix or str(seed.get("user_prefix") or "yc")
    pad = args.user_pad if args.user_pad >= 0 else int(seed.get("user_pad") or 0)
    password = args.password or str(seed.get("user_password") or "")
    if not password:
        raise SystemExit("user password is empty; set data_seed.user_password or --password")

    names = account_names(prefix, args.user_start_index, args.account_count, pad)
    output = Path(args.output)
    if not output.is_absolute():
        output = ROOT / output
    output.parent.mkdir(parents=True, exist_ok=True)

    existing = {}
    if output.is_file() and output.stat().st_size > 0:
        existing = load_token_file(output)
    now = time.time()
    pending = []
    for username in names:
        record = existing.get(username)
        if record is None:
            pending.append(username)
            continue
        remaining = record.remaining_s(now)
        if remaining is None or remaining > args.min_remaining_s:
            continue
        pending.append(username)

    url = rest.token_url()
    print(
        f"[login-cycle-token] POST {url} grant_type=password ttl={args.ttl} "
        f"users={names[0]}..{names[-1]} count={len(names)} pending={len(pending)} output={output}",
        flush=True,
    )
    if not pending:
        print("[login-cycle-token] all tokens are present and unexpired", flush=True)
        return 0

    failures: list[str] = []
    done = 0
    with output.open("a", encoding="utf-8") as handle:
        with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures = {
                pool.submit(_fetch_token, url, username, password, args.ttl, args.timeout): username
                for username in pending
            }
            for future in as_completed(futures):
                username = futures[future]
                try:
                    token, expires_in = future.result()
                except Exception as exc:
                    failures.append(f"{username}: {exc}")
                    continue
                line = json.dumps(
                    {
                        "username": username,
                        "access_token": token,
                        "expires_in": expires_in,
                        "fetched_at": int(time.time()),
                    },
                    ensure_ascii=False,
                )
                with _WRITE_LOCK:
                    handle.write(line + "\n")
                    handle.flush()
                done += 1
                if done % 1000 == 0 or done == len(pending):
                    print(f"[login-cycle-token] fetched {done}/{len(pending)}", flush=True)

    if failures:
        print(f"[login-cycle-token] failed {len(failures)} first={failures[0]}", file=sys.stderr, flush=True)
        return 1
    print(f"[login-cycle-token] wrote {done} tokens to {output}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
