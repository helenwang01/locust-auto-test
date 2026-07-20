from __future__ import annotations
"""
Pytest: create one group with 200 members via REST (real HTTP).
- Members and group count are read from config.data_seed.
"""

import time
from typing import Any, Dict, List, Optional

import pytest
import requests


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


@pytest.mark.create_group
class TestCreateGroup:
    def test_create_one_group_with_200_members(self, data_seed_config, rest_client):
        group_count = data_seed_config.group_count
        members_per_group = data_seed_config.group_members_per_group
        assert group_count >= 1
        assert members_per_group >= 1
        timeout = data_seed_config.user_timeout_s
        created_group_ids: List[str] = []

        for group_idx in range(1, group_count + 1):
            start_idx = ((group_idx - 1) * members_per_group) + 1
            end_idx = start_idx + members_per_group
            members: List[str] = [f"{data_seed_config.user_prefix}{i}" for i in range(start_idx, end_idx)]
            owner = members[0]
            admins = members[1:2]
            assert len(members) == members_per_group
            assert owner in members

            title = f"测试test{int(time.time())}-{group_idx}"
            payload: Dict[str, Any] = {
                "members": members,
                "mute": False,
                "scale": "large",
                "allowinvites": True,
                "max_users": 10000,
                "public": True,
                "invite_need_confirm": False,
                "mute_duration": 0,
                "debut_msg_num": 0,
                "custom": "string",
                "members_only": False,
                "owner": owner,
                "description": "RST created group",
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
                snippet = (resp.text or "")[:300]
                pytest.fail(f"HTTP {resp.status_code} create group {group_idx}/{group_count} failed: {snippet}")

            group_id = _extract_group_id(body)
            assert group_id, f"group id missing in response: {body}"
            created_group_ids.append(group_id)
            print(
                "[create-group] "
                f"{group_idx}/{group_count} group_id={group_id}, owner={owner}, "
                f"members={len(members)}, member_range={members[0]}..{members[-1]}"
            )

        print(f"[create-group] created_groups={created_group_ids}")
