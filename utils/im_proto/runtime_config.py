from __future__ import annotations

from typing import Any


def parse_bool(value: Any, default: bool = False) -> bool:
    if value in (None, ""):
        return bool(default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def parse_int(value: Any, default: int = 0) -> int:
    if value in (None, ""):
        return int(default)
    return int(value)


def parse_str(value: Any, default: str = "") -> str:
    if value in (None, ""):
        return str(default)
    return str(value)
