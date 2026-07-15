from __future__ import annotations

"""
Pytest: add users to block lists via REST (real HTTP).
- Owner users come from data_seed.user_prefix + data_seed.create_users_start..create_users_end.
- Blocked users come from data_seed.block_user_prefix + data_seed.block_user_count.
- Sends blocked usernames in batches of 50 for each owner.

Run:
  pytest -q -s -m add_blocks tests/test_add_blocks.py
"""

from typing import Any, Iterable

import pytest
import requests


def _chunk(items: list[str], size: int) -> Iterable[list[str]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _is_add_blocks_success(resp: requests.Response) -> tuple[bool, Any, str]:
    body: Any = None
    try:
        body = resp.json()
    except Exception:
        body = None

    text = resp.text or ""
    success = 200 <= resp.status_code < 300

    if not success and isinstance(body, dict):
        code = body.get("code")
        if code in (0, 200):
            success = True

    if not success and resp.status_code in (400, 409):
        low = text.lower()
        if any(k in low for k in ("exist", "duplicate", "already", "block")):
            success = True

    return success, body, text


@pytest.mark.add_blocks
class TestAddUserBlocks:
    def test_add_user_blocks_in_batches(self, data_seed_config, rest_client):
        owner_prefix = data_seed_config.user_prefix
        owner_start = data_seed_config.create_users_start
        owner_end = data_seed_config.create_users_end
        block_prefix = data_seed_config.block_user_prefix
        block_count = data_seed_config.block_user_count
        timeout = data_seed_config.user_timeout_s
        batch_size = 50

        if not owner_prefix:
            pytest.fail("配置错误：data_seed.user_prefix 不能为空")
        if owner_end < owner_start:
            pytest.fail(f"配置错误：data_seed.create_users_end({owner_end}) 不能小于 create_users_start({owner_start})")
        if not block_prefix:
            pytest.fail("配置错误：data_seed.block_user_prefix 不能为空")
        if block_count <= 0:
            pytest.fail(f"配置错误：data_seed.block_user_count 必须 > 0，当前 {block_count}")

        owners = [f"{owner_prefix}{i}" for i in range(owner_start, owner_end + 1)]
        usernames = [f"{block_prefix}{i}" for i in range(1, block_count + 1)]
        batches = list(_chunk(usernames, batch_size))

        print(
            f"[add-blocks] app={rest_client.org_name}#{rest_client.app_name}, "
            f"owners={owner_prefix}{owner_start}..{owner_prefix}{owner_end}, owner_count={len(owners)}, "
            f"block_range={block_prefix}1..{block_prefix}{block_count}, "
            f"batch_size={batch_size}, batches_per_owner={len(batches)}"
        )

        done = 0
        expected = len(owners) * block_count
        for owner_idx, owner in enumerate(owners, 1):
            url = f"{rest_client.users_path}/{owner}/blocks/users"
            for batch_idx, group in enumerate(batches, 1):
                payload = {"usernames": group}
                try:
                    resp = rest_client.post(url, json=payload, timeout=timeout)
                except requests.RequestException as e:
                    pytest.fail(
                        f"Request error add blocks "
                        f"(owner={owner_idx}/{len(owners)}:{owner}, batch={batch_idx}/{len(batches)}, "
                        f"sample={group[:3]}, url={rest_client.build_url(url)}): {e}"
                    )

                success, body, text = _is_add_blocks_success(resp)
                if not success:
                    message = ""
                    if isinstance(body, dict):
                        message = str(body.get("message") or body.get("error") or body.get("desc") or "")
                    snippet = (message or text or "")[:500]
                    pytest.fail(
                        f"HTTP {resp.status_code} add blocks failed "
                        f"(owner={owner_idx}/{len(owners)}:{owner}, batch={batch_idx}/{len(batches)}, "
                        f"sample={group[:3]}, url={rest_client.build_url(url)}, body={snippet})"
                    )

                done += len(group)

            if owner_idx % 10 == 0 or owner_idx == len(owners):
                print(f"[add-blocks] owners_done={owner_idx}/{len(owners)}, entries_done={done}/{expected}")

        assert done == expected, f"Expected to add {expected} block entries, actually {done}"
