from __future__ import annotations
"""
Pytest: create groups and batch-add members via REST (real HTTP).
- Members and group count are read from config.data_seed.
"""

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional

import pytest
import requests


GROUP_MEMBER_BATCH_SIZE = 100
GROUP_MEMBER_ADD_CONCURRENCY = 8


def _extract_group_id(resp_json: Any) -> Optional[str]:
    if not isinstance(resp_json, dict):
        return None

    if isinstance(resp_json.get("data"), dict):
        data = resp_json["data"]
        gid = data.get("groupid") or data.get("id")
        if gid is not None:
            return str(gid)

    if isinstance(resp_json.get("data"), list) and resp_json["data"]:
        first = resp_json["data"][0]
        if isinstance(first, dict):
            gid = first.get("groupid") or first.get("id")
            if gid is not None:
                return str(gid)

    gid = resp_json.get("groupid") or resp_json.get("id")
    return str(gid) if gid is not None else None


def _chunks(items: List[str], size: int) -> List[List[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _build_group_ids(seed_group_id: str, group_count: int) -> List[str]:
    seed = str(seed_group_id or "").strip() or "group_1"
    if seed.endswith("_1"):
        prefix = seed[:-1]
        return [f"{prefix}{i}" for i in range(1, group_count + 1)]
    return [f"group_{i}" for i in range(1, group_count + 1)]


def _is_idempotent_group_exists(status_code: int, body: Any, text: str) -> bool:
    if status_code not in (400, 409):
        return False

    low = (text or "").lower()
    if all(k in low for k in ("group", "exist")):
        return True

    if isinstance(body, dict):
        fields = (
            body.get("error"),
            body.get("error_description"),
            body.get("exception"),
            body.get("message"),
            body.get("desc"),
        )
        msg = " ".join(str(v) for v in fields if v is not None).lower()
        if all(k in msg for k in ("group", "exist")):
            return True

    return False


@pytest.mark.create_group
class TestCreateGroup:
    def test_create_one_group_with_200_members(self, data_seed_config, rest_client):
        group_count = data_seed_config.group_count
        members_per_group = data_seed_config.group_members_per_group
        assert group_count >= 1
        assert members_per_group >= 1
        timeout = data_seed_config.user_timeout_s
        created_group_ids: List[str] = []
        created_count = 0
        existed_count = 0

        for group_idx in range(1, group_count + 1):
            group_custom_id = f"5_group_{group_idx}"
            start_idx = ((group_idx - 1) * members_per_group) + 1
            owner = f"{data_seed_config.user_prefix}{start_idx}"
            member_start_idx = start_idx + 1
            member_end_idx = member_start_idx + members_per_group - 1
            members: List[str] = [
                f"{data_seed_config.user_prefix}{i}" for i in range(member_start_idx, member_end_idx)
            ]
            admins: List[str] = []
            members_to_add = members
            assert len(members) == members_per_group - 1
            assert owner not in members

            title = f"测试test{int(time.time())}-{group_idx}"
            payload: Dict[str, Any] = {
                "groupid": group_custom_id,
                "members": [],
                "mute": False,
                "scale": "normal",
                "allowinvites": True,
                "max_users": 200,
                "public": True,
                "invite_need_confirm": False,
                "mute_duration": 0,
                "debut_msg_num": 0,
                "custom": "string",
                "members_only": False,
                "owner": owner,
                "description": "yc group",
                "title": title,
                "roles": {
                    "admin": admins,
                },
            }

            try:
                resp = rest_client.post("/chatgroups", json=payload, timeout=timeout)
            except requests.RequestException as e:
                pytest.fail(f"Request error while creating group {group_idx}/{group_count}: {e}")

            assert resp is not None, "response is None"
            ok = 200 <= resp.status_code < 300

            body: Any = None
            try:
                body = resp.json()
            except Exception:
                body = None

            if not ok:
                text = resp.text or ""
                if _is_idempotent_group_exists(resp.status_code, body, text):
                    existed_count += 1
                    created_group_ids.append(group_custom_id)
                    print(
                        "[create-group] "
                        f"{group_idx}/{group_count} groupid={group_custom_id} already exists; "
                        "skip member add and continue"
                    )
                    continue

                snippet = text[:300]
                pytest.fail(f"HTTP {resp.status_code} create group {group_idx}/{group_count} failed: {snippet}")

            group_id = _extract_group_id(body)
            assert group_id, f"group id missing in response: {body}"
            created_group_ids.append(group_id)
            created_count += 1
            added_count = 0
            batches = _chunks(members_to_add, GROUP_MEMBER_BATCH_SIZE)

            def add_members_batch(batch_idx: int, batch_members: List[str]) -> int:
                add_payload = {"usernames": batch_members}
                add_path = f"/chatgroups/{group_id}/users/"
                try:
                    add_resp = rest_client.post(
                        add_path,
                        params={"need_notify": "false"},
                        json=add_payload,
                        timeout=timeout,
                    )
                except requests.RequestException as e:
                    raise AssertionError(
                        "Request error while adding group members "
                        f"{group_idx}/{group_count} batch {batch_idx}/{len(batches)}: {e}"
                    ) from e

                add_ok = 200 <= add_resp.status_code < 300
                if not add_ok:
                    snippet = (add_resp.text or "")[:300]
                    raise AssertionError(
                        f"HTTP {add_resp.status_code} add members to group {group_id} "
                        f"batch {batch_idx}/{len(batches)} failed: {snippet}"
                    )
                return len(batch_members)

            max_workers = min(GROUP_MEMBER_ADD_CONCURRENCY, len(batches)) or 1
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = {
                    executor.submit(add_members_batch, batch_idx, batch_members): (batch_idx, batch_members)
                    for batch_idx, batch_members in enumerate(batches, start=1)
                }
                for future in as_completed(futures):
                    batch_idx, batch_members = futures[future]
                    try:
                        batch_added = future.result()
                    except AssertionError as e:
                        pytest.fail(str(e))
                    added_count += batch_added
                print(
                    "[add-group-members] "
                    f"{group_idx}/{group_count} group_id={group_id}, "
                    f"batch={batch_idx}/{len(batches)}, size={len(batch_members)}"
                )

            print(
                "[create-group] "
                f"{group_idx}/{group_count} groupid={group_custom_id}, group_id={group_id}, owner={owner}, "
                f"admin={admins}, expected_total_users={members_per_group}, "
                f"batch_added={added_count}, member_range={members[0] if members else '-'}..{members[-1] if members else '-'}"
            )

        print(
            f"[create-group] created_groups={created_group_ids}, "
            f"created={created_count}, existed={existed_count}"
        )

    def test_delete_groups_by_group_count(self, data_seed_config, rest_client):
        group_count = data_seed_config.group_count
        assert group_count >= 1
        timeout = data_seed_config.user_timeout_s
        group_ids = _build_group_ids(data_seed_config.group_id, group_count)

        deleted_group_ids: List[str] = []
        for idx, group_id in enumerate(group_ids, start=1):
            path = f"/chatgroups/{group_id}"
            try:
                resp = rest_client.request("DELETE", path, data="", timeout=timeout)
            except requests.RequestException as e:
                pytest.fail(f"Request error while deleting group {idx}/{group_count} {group_id}: {e}")

            ok = 200 <= resp.status_code < 300
            if not ok:
                snippet = (resp.text or "")[:300]
                pytest.fail(
                    f"HTTP {resp.status_code} delete group {idx}/{group_count} "
                    f"{group_id} failed: {snippet}"
                )

            deleted_group_ids.append(group_id)
            print(f"[delete-group] {idx}/{group_count} group_id={group_id}")

        print(f"[delete-group] deleted_groups={deleted_group_ids}")
