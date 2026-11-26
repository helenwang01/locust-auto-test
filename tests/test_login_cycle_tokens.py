import json
from pathlib import Path

import pytest

from loadtests.longconn.login_cycle_tokens import (
    account_names,
    load_token_file,
    require_account_tokens,
)
from pb.msync import msync_pb2
from utils.msync_client import MsyncClient


def _write_tokens(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _row(username: str, *, expires_in: int, fetched_at: int, token: str = "tok") -> dict:
    return {
        "username": username,
        "access_token": token,
        "expires_in": expires_in,
        "fetched_at": fetched_at,
    }


def test_require_tokens_rejects_missing_file(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="token file not found"):
        load_token_file(tmp_path / "missing.jsonl")


def test_require_tokens_rejects_expired_and_missing_accounts(tmp_path: Path) -> None:
    path = tmp_path / "tokens.jsonl"
    now = 1_700_000_000
    _write_tokens(
        path,
        [
            _row("yc1", expires_in=10, fetched_at=now - 10, token="old"),
            _row("yc2", expires_in=3600, fetched_at=now, token="fresh"),
        ],
    )
    records = load_token_file(path)
    with pytest.raises(RuntimeError, match="expired=1 first=yc1"):
        require_account_tokens(records, ("yc1", "yc2"), now=now, min_remaining_s=0)
    with pytest.raises(RuntimeError, match="missing=1 first=yc3"):
        require_account_tokens(records, ("yc2", "yc3"), now=now, min_remaining_s=0)

    tokens = require_account_tokens(records, account_names("yc", 2, 1, 0), now=now, min_remaining_s=0)
    assert tokens == {"yc2": "fresh"}


def test_zero_expires_in_does_not_expire(tmp_path: Path) -> None:
    path = tmp_path / "tokens.jsonl"
    _write_tokens(path, [_row("yc1", expires_in=0, fetched_at=1, token="forever")])
    records = load_token_file(path)
    tokens = require_account_tokens(records, ("yc1",), now=10**12, min_remaining_s=0)
    assert tokens == {"yc1": "forever"}


def test_token_login_puts_access_token_in_auth_token() -> None:
    client = MsyncClient(
        {
            "app_key": "org#app",
            "device_uuid": "locust-test",
            "client_resource": "locust",
        }
    )
    message = client._build_token_login_msg("yc1", "access-token-1")
    provision = msync_pb2.Provision()
    provision.ParseFromString(message.payload)
    assert provision.auth_token == b"access-token-1"
    assert provision.password == ""
    assert message.guid.name == "yc1"

    password_message = client._build_login_msg("yc1", "1")
    password_provision = msync_pb2.Provision()
    password_provision.ParseFromString(password_message.payload)
    assert password_provision.password == "1"
    assert password_provision.auth_token == b""
