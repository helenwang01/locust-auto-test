"""Chatroom send-target rates.

`room_msg_rps` is the rate of one active sender. The room total is that rate
times how many senders are active. A stepped schedule has a current total and
a peak total; they are not the same number.
"""

from __future__ import annotations


def target_send_rps(active_senders: int, per_sender_rps: float) -> float:
    return float(active_senders) * float(per_sender_rps)
