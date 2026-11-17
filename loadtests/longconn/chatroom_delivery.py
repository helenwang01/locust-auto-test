"""Local bookkeeping for chatroom delivery tracking."""

from dataclasses import dataclass
import re
from threading import Lock


_MESSAGE_METADATA = re.compile(r"(?:^| )seq=\d+ local_seq=\d+ sender_rank=\d+ ts_ms=(\d+)$")


def receive_latency_ms(text: str, *, received_ms: int) -> int | None:
    """Return wall-clock delivery latency when metadata and clocks are valid."""
    match = _MESSAGE_METADATA.search(text or "")
    if not match:
        return None
    latency = received_ms - int(match.group(1))
    return latency if latency >= 0 else None


@dataclass(frozen=True)
class DeliverySnapshot:
    expected: int
    received: int
    duplicates: int
    unexpected: int
    status: str
    completion_ms: int | None


class DeliveryTracker:
    """Track one message against a fixed local recipient set.

    This is a local building block, not a distributed completeness guarantee.
    """

    def __init__(self, members: set[int], *, sent_ms: int, deadline_ms: int):
        if deadline_ms < sent_ms:
            raise ValueError("deadline must not precede send time")
        self._members = frozenset(members)
        self._received: set[int] = set()
        self._sent_ms = sent_ms
        self._deadline_ms = deadline_ms
        self._latest_ms: int | None = None
        self._invalid_clock = False
        self._duplicates = 0
        self._unexpected = 0
        self._lock = Lock()

    def receive(self, member: int, received_ms: int) -> bool:
        with self._lock:
            if member not in self._members:
                self._unexpected += 1
                return False
            if member in self._received:
                self._duplicates += 1
                return False
            self._received.add(member)
            if received_ms < self._sent_ms:
                self._invalid_clock = True
            self._latest_ms = max(self._latest_ms or received_ms, received_ms)
            return True

    def snapshot(self, *, now_ms: int) -> DeliverySnapshot:
        with self._lock:
            complete = bool(self._members) and self._received == self._members
            if self._invalid_clock:
                status = "incomplete"
            elif complete and self._latest_ms <= self._deadline_ms:
                status = "complete"
            elif now_ms >= self._deadline_ms:
                status = "timeout"
            else:
                status = "pending"
            completion = self._latest_ms - self._sent_ms if status == "complete" else None
            return DeliverySnapshot(len(self._members), len(self._received), self._duplicates,
                                    self._unexpected, status, completion)
