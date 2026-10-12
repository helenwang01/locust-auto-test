from loadtests.longconn.chatroom_target import target_send_rps


def test_two_active_senders_are_not_one_room_rate() -> None:
    # 1 room, 2 active senders, 5 messages/s each.
    assert target_send_rps(1 * 2, 5) == 10


def test_current_step_and_peak_use_different_sender_counts() -> None:
    per_sender_rps = 5
    assert target_send_rps(1 * 1, per_sender_rps) == 5
    assert target_send_rps(1 * 2, per_sender_rps) == 10
