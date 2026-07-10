import pytest

from loadtests.common.locust_runtime import global_user_index_for_worker


def test_global_user_index_for_worker_maps_unique_indexes_without_wrap():
    assert global_user_index_for_worker(1, ring_total=3000, worker_index=0, worker_count=18) == 1
    assert global_user_index_for_worker(1, ring_total=3000, worker_index=17, worker_count=18) == 18
    assert global_user_index_for_worker(166, ring_total=3000, worker_index=17, worker_count=18) == 2988
    assert global_user_index_for_worker(167, ring_total=3000, worker_index=11, worker_count=18) == 3000


def test_global_user_index_for_worker_rejects_wraparound_reuse():
    with pytest.raises(ValueError, match="exceeds configured user pool"):
        global_user_index_for_worker(167, ring_total=3000, worker_index=12, worker_count=18)


def test_global_user_index_for_worker_can_ignore_surplus_users():
    assert (
        global_user_index_for_worker(
            4167,
            ring_total=100000,
            worker_index=15,
            worker_count=24,
            allow_surplus=True,
        )
        == 100000
    )
    assert (
        global_user_index_for_worker(
            4167,
            ring_total=100000,
            worker_index=16,
            worker_count=24,
            allow_surplus=True,
        )
        is None
    )


def test_global_user_index_for_worker_exact_effective_users_when_rounded_up():
    ring_total = 100000
    worker_count = 24
    local_users = 4167
    indexes = []
    surplus = 0

    for worker_index in range(worker_count):
        for raw_idx in range(1, local_users + 1):
            user_idx = global_user_index_for_worker(
                raw_idx,
                ring_total=ring_total,
                worker_index=worker_index,
                worker_count=worker_count,
                allow_surplus=True,
            )
            if user_idx is None:
                surplus += 1
            else:
                indexes.append(user_idx)

    assert surplus == 8
    assert len(indexes) == ring_total
    assert sorted(indexes) == list(range(1, ring_total + 1))
