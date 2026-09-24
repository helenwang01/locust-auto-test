"""Locust 命令行运行时参数（与 config.yaml 解耦）。"""

from __future__ import annotations

import os
from typing import Any


def env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def cli_num_users(environment: Any) -> int | None:
    """读取本次运行的 ``-u`` / ``--users``（Locust 2.x 为 parsed_options.num_users）。"""
    parsed = getattr(environment, "parsed_options", None)
    if parsed is None:
        v = None
    else:
        v = getattr(parsed, "num_users", None)
    if isinstance(v, (int, float)) and int(v) >= 1:
        return int(v)

    # Web UI 场景：未在命令行传 -u 时，优先从 runner 读取当前目标并发。
    runner = getattr(environment, "runner", None)
    target = getattr(runner, "target_user_count", None) if runner is not None else None
    if isinstance(target, (int, float)) and int(target) >= 1:
        return int(target)

    # 次级兜底：当前在线用户数（通常在运行中可用）
    current = getattr(runner, "user_count", None) if runner is not None else None
    if isinstance(current, (int, float)) and int(current) >= 1:
        return int(current)
    return None


def require_cli_num_users(environment: Any, *, hint: str = "") -> int:
    n = cli_num_users(environment)
    if n is None:
        msg = "请在命令行指定并发用户数，例如：locust --headless -u 20 ..."
        if hint:
            msg += f" {hint}"
        raise RuntimeError(msg)
    return n


def local_worker_count(environment: Any) -> int:
    """Return the number of local/distributed worker processes participating in this run."""
    parsed = getattr(environment, "parsed_options", None)
    explicit_worker_count = getattr(parsed, "worker_count", None) if parsed is not None else None
    if isinstance(explicit_worker_count, (int, float)) and int(explicit_worker_count) >= 1:
        return int(explicit_worker_count)

    expected_workers = getattr(parsed, "expect_workers", None) if parsed is not None else None
    if isinstance(expected_workers, (int, float)) and int(expected_workers) >= 1:
        return int(expected_workers)

    processes = getattr(parsed, "processes", None) if parsed is not None else None
    if isinstance(processes, (int, float)) and int(processes) >= 1:
        return int(processes)

    return 1


def local_worker_index(environment: Any) -> int:
    """Return this worker's zero-based index, or 0 for single-process local runs."""
    runner = getattr(environment, "runner", None)
    worker_index = getattr(runner, "worker_index", 0) if runner is not None else 0
    if isinstance(worker_index, (int, float)) and int(worker_index) >= 0:
        resolved = int(worker_index)
        remap = _worker_index_remap()
        return remap.get(resolved, resolved)
    if local_worker_count(environment) > 1:
        raise RuntimeError("Locust worker index is not assigned yet; cannot split users across worker processes")
    return 0


def _worker_index_remap() -> dict[int, int]:
    """Parse LOCUST_WORKER_INDEX_REMAP like '36:9,37:17' for live worker replacement."""
    raw = os.environ.get("LOCUST_WORKER_INDEX_REMAP", "").strip()
    if not raw:
        return {}

    remap: dict[int, int] = {}
    for pair in raw.split(","):
        if not pair.strip():
            continue
        src, sep, dst = pair.partition(":")
        if not sep:
            continue
        try:
            remap[int(src.strip())] = int(dst.strip())
        except ValueError:
            continue
    return remap


def global_user_index_for_worker(
    raw_idx: int,
    *,
    ring_total: int,
    worker_index: int,
    worker_count: int,
    allow_surplus: bool = False,
) -> int | None:
    """Map a per-worker Locust user counter to a unique 1-based global user index.

    When Locust distributes a target count that is not divisible by worker_count,
    some workers may receive one surplus local user. Returning None lets load
    scripts keep that Locust user idle instead of creating user_idx > ring_total.
    """
    if raw_idx < 1:
        raise ValueError("raw_idx must be >= 1")
    if ring_total < 1:
        raise ValueError("ring_total must be >= 1")
    if worker_count < 1:
        raise ValueError("worker_count must be >= 1")
    normalized_worker_index = worker_index % worker_count
    user_idx = ((raw_idx - 1) * worker_count + normalized_worker_index) + 1
    if user_idx > ring_total:
        if allow_surplus:
            return None
        raise ValueError(
            "distributed user index exceeds configured user pool: "
            f"user_idx={user_idx}, ring_total={ring_total}, raw_idx={raw_idx}, "
            f"worker_index={worker_index}, worker_count={worker_count}"
        )
    return user_idx
