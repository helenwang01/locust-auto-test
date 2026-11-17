import importlib

import pytest
from types import SimpleNamespace


@pytest.mark.parametrize("text,received,expected", [
    ("hello seq=12 local_seq=3 sender_rank=2 ts_ms=1000", 1250, 250),
    ("hello seq=12 local_seq=3 sender_rank=2 ts_ms=1000", 999, None),
    ("unrelated message", 1250, None),
    ("hello seq=12 local_seq=3 sender_rank=2 ts_ms=1000 trailing", 1250, None),
])
def test_receive_latency_requires_complete_metadata_and_valid_clock(text, received, expected):
    module = importlib.import_module("loadtests.longconn.chatroom_delivery")
    assert module.receive_latency_ms(text, received_ms=received) == expected


def test_delivery_tracker_freezes_membership_and_deduplicates():
    module = importlib.import_module("loadtests.longconn.chatroom_delivery")
    tracker_type = getattr(module, "DeliveryTracker", None)
    assert tracker_type is not None
    tracker = tracker_type({1, 2, 3}, sent_ms=1000, deadline_ms=2000)
    assert tracker.receive(1, 1100) is True
    assert tracker.receive(1, 1150) is False
    assert tracker.receive(4, 1200) is False
    result = tracker.snapshot(now_ms=1300)
    assert result.expected == 3
    assert result.received == 1
    assert result.duplicates == 1
    assert result.unexpected == 1
    assert result.status == "pending"


def test_delivery_tracker_completes_only_for_all_expected_users():
    module = importlib.import_module("loadtests.longconn.chatroom_delivery")
    tracker_type = getattr(module, "DeliveryTracker", None)
    assert tracker_type is not None
    members = {1, 2}
    tracker = tracker_type(members, sent_ms=1000, deadline_ms=2000)
    members.clear()
    tracker.receive(1, 1100)
    tracker.receive(2, 1250)
    result = tracker.snapshot(now_ms=1300)
    assert result.status == "complete"
    assert result.completion_ms == 250


def test_missing_users_and_invalid_clock_never_report_completion():
    module = importlib.import_module("loadtests.longconn.chatroom_delivery")
    tracker_type = getattr(module, "DeliveryTracker", None)
    assert tracker_type is not None
    timeout = tracker_type({1, 2}, sent_ms=1000, deadline_ms=2000)
    timeout.receive(1, 1200)
    assert timeout.snapshot(now_ms=2000).status == "timeout"
    invalid = tracker_type({1}, sent_ms=1000, deadline_ms=2000)
    invalid.receive(1, 999)
    result = invalid.snapshot(now_ms=1100)
    assert result.status == "incomplete"
    assert result.completion_ms is None


def test_late_delivery_does_not_turn_timeout_into_success():
    module = importlib.import_module("loadtests.longconn.chatroom_delivery")
    tracker = module.DeliveryTracker({1}, sent_ms=1000, deadline_ms=2000)
    tracker.receive(1, 2001)
    result = tracker.snapshot(now_ms=2002)
    assert result.status == "timeout"
    assert result.completion_ms is None


def test_chatroom_received_message_records_sampled_latency(monkeypatch):
    scenario = importlib.import_module("loadtests.longconn.locustfile_chatroom_updated")
    user = object.__new__(scenario.ChatroomOnlineUser)
    user.cfg = SimpleNamespace(enable_receive_metrics=False, enable_delivery_latency=True,
                               delivery_latency_sample_every=2)
    user.user_idx = 2
    user.room_id = "room"
    captured = []
    user._enqueue_metric = lambda name, **kwargs: captured.append((name, kwargs))
    monkeypatch.setattr(scenario.time, "time", lambda: 1.25)
    user._record_received_message("sender", "receiver", "hello seq=1 local_seq=1 sender_rank=1 ts_ms=1000", 42)
    assert captured[0][0] == "chatroom_delivery_latency"
    assert captured[0][1]["response_time"] == 250


def test_chatroom_received_message_skips_unsampled_users(monkeypatch):
    scenario = importlib.import_module("loadtests.longconn.locustfile_chatroom_updated")
    user = object.__new__(scenario.ChatroomOnlineUser)
    user.cfg = SimpleNamespace(enable_receive_metrics=False, enable_delivery_latency=True,
                               delivery_latency_sample_every=2)
    user.user_idx = 1
    user.room_id = "room"
    captured = []
    user._enqueue_metric = lambda name, **kwargs: captured.append((name, kwargs))
    user._record_received_message("sender", "receiver", "hello seq=1 local_seq=1 sender_rank=1 ts_ms=1000", 42)
    assert captured == []
