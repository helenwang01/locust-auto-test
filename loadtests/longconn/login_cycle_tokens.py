"""Login-cycle token file.

One JSON line per account:

{"username":"yc1","access_token":"...","expires_in":36000000,"fetched_at":1710000000}

expires_in is seconds from the token response. 0 means the token does not expire.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class TokenRecord:
    username: str
    access_token: str
    expires_in: int
    fetched_at: int

    def remaining_s(self, now: float) -> float | None:
        if self.expires_in == 0:
            return None
        return self.fetched_at + self.expires_in - now


def format_user(prefix: str, idx: int, pad: int) -> str:
    if pad > 0:
        return f"{prefix}{idx:0{pad}d}"
    return f"{prefix}{idx}"


def account_names(prefix: str, start_index: int, count: int, pad: int) -> tuple[str, ...]:
    if start_index < 1:
        raise RuntimeError(f"user start index must be >= 1, current={start_index}")
    if count < 1:
        raise RuntimeError(f"account count must be >= 1, current={count}")
    return tuple(format_user(prefix, start_index + offset, pad) for offset in range(count))


def load_token_file(path: Path) -> dict[str, TokenRecord]:
    if not path.is_file():
        raise RuntimeError(f"token file not found: {path}")

    records: dict[str, TokenRecord] = {}
    with path.open(encoding="utf-8") as handle:
        for line_no, raw in enumerate(handle, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"token file line {line_no} is not json: {path}") from exc
            if not isinstance(item, dict):
                raise RuntimeError(f"token file line {line_no} must be an object: {path}")
            username = str(item.get("username") or "").strip()
            access_token = str(item.get("access_token") or "").strip()
            if not username or not access_token:
                raise RuntimeError(f"token file line {line_no} missing username or access_token: {path}")
            try:
                expires_in = int(item.get("expires_in"))
                fetched_at = int(item.get("fetched_at"))
            except (TypeError, ValueError) as exc:
                raise RuntimeError(f"token file line {line_no} missing expires_in or fetched_at: {path}") from exc
            if expires_in < 0 or fetched_at <= 0:
                raise RuntimeError(f"token file line {line_no} has invalid expiry: {path}")
            records[username] = TokenRecord(
                username=username,
                access_token=access_token,
                expires_in=expires_in,
                fetched_at=fetched_at,
            )
    if not records:
        raise RuntimeError(f"token file is empty: {path}")
    return records


def require_account_tokens(
    records: dict[str, TokenRecord],
    usernames: tuple[str, ...],
    *,
    now: float,
    min_remaining_s: float,
) -> dict[str, str]:
    if min_remaining_s < 0:
        raise RuntimeError(f"token min remaining seconds must be >= 0, current={min_remaining_s}")

    missing: list[str] = []
    expired: list[str] = []
    tokens: dict[str, str] = {}
    for username in usernames:
        record = records.get(username)
        if record is None:
            missing.append(username)
            continue
        remaining = record.remaining_s(now)
        if remaining is not None and remaining <= min_remaining_s:
            expired.append(username)
            continue
        tokens[username] = record.access_token

    if missing or expired:
        parts: list[str] = []
        if missing:
            parts.append(f"missing={len(missing)} first={missing[0]}")
        if expired:
            parts.append(f"expired={len(expired)} first={expired[0]}")
        raise RuntimeError("token file is not ready: " + ", ".join(parts))
    return tokens


def earliest_remaining_s(records: dict[str, TokenRecord], usernames: tuple[str, ...], now: float) -> float | None:
    remaining_values = []
    for username in usernames:
        remaining = records[username].remaining_s(now)
        if remaining is not None:
            remaining_values.append(remaining)
    if not remaining_values:
        return None
    return min(remaining_values)
