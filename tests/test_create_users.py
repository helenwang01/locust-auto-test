from __future__ import annotations
"""
Pytest: batch-create users via REST (real HTTP).
- 从 data_seed + rest 读取配置，真实调用接口按批创建用户。

运行：
  pytest -q -s tests/test_create_users.py
关键配置：
  data_seed.create_users_start / create_users_end / create_users_batch
  data_seed.user_prefix / user_password / user_timeout_s
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import time
from typing import Dict, Iterable, List, Any

import pytest
import requests


CREATE_USERS_RETRY_ATTEMPTS = 5
CREATE_USERS_RETRY_BACKOFF_S = 1.0
CREATE_USERS_RETRY_STATUS_CODES = {408, 429, 500, 502, 503, 504}


@dataclass(frozen=True)
class CreateUsersBatchResult:
    idx: int
    group: List[Dict[str, str]]
    resp: requests.Response | None
    req_err: Exception | None
    attempts: int


def _chunk(lst: List[Dict[str, str]], size: int) -> Iterable[List[Dict[str, str]]]:
    for i in range(0, len(lst), size):
        yield lst[i : i + size]


def _post_create_users_batch(
    *,
    idx: int,
    group: List[Dict[str, str]],
    rest_client,
    users_path: str,
    timeout: float,
) -> CreateUsersBatchResult:
    resp: requests.Response | None = None
    req_err: Exception | None = None
    attempts = 0
    for attempt in range(1, CREATE_USERS_RETRY_ATTEMPTS + 1):
        attempts = attempt
        resp = None
        req_err = None
        try:
            resp = rest_client.post(users_path, json=list(group), timeout=timeout)
        except requests.RequestException as e:
            req_err = e
        except Exception as e:
            req_err = e
            break

        if req_err is None and (resp is None or resp.status_code not in CREATE_USERS_RETRY_STATUS_CODES):
            break

        if attempt < CREATE_USERS_RETRY_ATTEMPTS:
            time.sleep(CREATE_USERS_RETRY_BACKOFF_S * attempt)

    return CreateUsersBatchResult(idx=idx, group=group, resp=resp, req_err=req_err, attempts=attempts)


def _is_create_users_success(resp: requests.Response | None) -> tuple[bool, Any, str, str]:
    body: Any = None
    text = ""
    if resp is not None:
        try:
            body = resp.json()
        except Exception:
            body = None
        text = resp.text or ""

    success = resp is not None and (200 <= resp.status_code < 300)
    msg = ""

    if not success and isinstance(body, dict):
        code = body.get("code")
        message = body.get("message") or body.get("error") or body.get("desc")
        msg = f"code={code}, message={message}"
        if code in (0, 200):
            success = True

    if not success and resp is not None and resp.status_code in (400, 409):
        low = text.lower()
        if "exist" in low or "duplicate" in low:
            success = True

    return success, body, text, msg


@pytest.mark.create_users
def test_create_users_batches(config_center, data_seed_config, rest_client):
    """遵循主规范：仅读 config/.env，真实 HTTP，批量 ≤50，脱敏输出。"""
    del config_center

    prefix = data_seed_config.user_prefix
    start = data_seed_config.create_users_start
    end = data_seed_config.create_users_end
    if end < start:
        pytest.fail(f"配置错误：user_end({end}) 不能小于 user_start({start})")
    count = end - start + 1
    password = data_seed_config.user_password
    batch = data_seed_config.create_users_batch
    concurrency = data_seed_config.create_users_concurrency
    timeout = data_seed_config.user_timeout_s

    # 目标 URL 与 Token（非敏感来自 config.yaml，敏感 Authorization 来自 .env）
    users_path = rest_client.users_path
    assert 1 <= batch <= 50, "CREATE_USERS_BATCH 必须在 1..50 之间"
    assert concurrency >= 1, "data_seed.create_users_concurrency 必须 >= 1"

    users: List[Dict[str, str]] = [
        {"username": f"{prefix}{i}", "password": password}
        for i in range(start, start + count)
    ]

    batches = list(enumerate(_chunk(users, batch), 1))
    total_batches = len(batches)
    workers = min(concurrency, total_batches)
    print(
        f"[create-users] range={prefix}{start}..{prefix}{end}, count={count}, "
        f"batch={batch}, total_batches={total_batches}, concurrency={workers}"
    )

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [
            executor.submit(
                _post_create_users_batch,
                idx=idx,
                group=list(group),
                rest_client=rest_client,
                users_path=users_path,
                timeout=timeout,
            )
            for idx, group in batches
        ]

        for future in as_completed(futures):
            result = future.result()
            idx = result.idx
            group = result.group
            print(f"[create-users] batch {idx}/{total_batches}, size={len(group)}, attempts={result.attempts}")

            success, _body, text, msg = _is_create_users_success(result.resp)
            if not success:
                status = result.resp.status_code if result.resp is not None else "NO_RESPONSE"
                body_text = text[:1000] if text else ""
                req_sample = [u.get("username") for u in group[:3]]
                req_err_text = f"{type(result.req_err).__name__}: {result.req_err}" if result.req_err is not None else "-"
                pytest.fail(
                    "create_users failed "
                    f"(batch={idx}/{total_batches}, size={len(group)}, sample_users={req_sample}, "
                    f"url={rest_client.build_url(users_path)}, status={status}, attempts={result.attempts}, "
                    f"err={req_err_text}, detail={msg or body_text})"
                )

            done += len(group)

    assert done == count, f"Expected to create {count}, actually {done}"
