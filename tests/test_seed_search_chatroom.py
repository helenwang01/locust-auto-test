import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts/tools/seed_search_chatroom.py"
_SPEC = importlib.util.spec_from_file_location("seed_search_chatroom", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)

HIGH_FREQ = _MODULE.HIGH_FREQ
custom_room_id = _MODULE.custom_room_id
extract_room_id = _MODULE.extract_room_id
message_sender = _MODULE.message_sender
message_text = _MODULE.message_text
outsider_users = _MODULE.outsider_users
room_members = _MODULE.room_members
unique_keyword = _MODULE.unique_keyword


def test_members_are_disjoint():
    first = room_members(1)
    second = room_members(2)
    last = room_members(20)
    assert first[0] == "sr1"
    assert first[-1] == "sr500"
    assert second[0] == "sr501"
    assert last[-1] == "sr10000"
    assert len(first) == 500
    assert set(first).isdisjoint(second)
    assert set(outsider_users()).isdisjoint(first)
    assert outsider_users()[0] == "sro1"


def test_room_id_and_unique_keyword():
    assert custom_room_id(1) == "sr_0001"
    assert custom_room_id(20) == "sr_0020"
    assert unique_keyword(1) == "search-room-000001"
    assert extract_room_id({"data": {"id": "sr_0001"}}) == "sr_0001"


def test_message_mix_and_sender():
    texts = [message_text(1, seq) for seq in range(1000)]
    assert texts[0] == "search-room-000001"
    assert texts.count("search-room-000001") == 1
    assert len([text for text in texts[1:151] if text.count(" ") == 1]) == 150
    assert set(texts[151:]) <= set(HIGH_FREQ)
    assert message_sender(1, 0) == "sr1"
    assert message_sender(1, 500) == "sr1"
