import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts/tools/seed_search_groupchat.py"
_SPEC = importlib.util.spec_from_file_location("seed_search_groupchat", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)

HIGH_FREQ = _MODULE.HIGH_FREQ
custom_group_id = _MODULE.custom_group_id
extract_group_id = _MODULE.extract_group_id
group_members = _MODULE.group_members
message_sender = _MODULE.message_sender
message_text = _MODULE.message_text
outsider_users = _MODULE.outsider_users
unique_keyword = _MODULE.unique_keyword


def test_members_are_disjoint_and_owner_is_first():
    first = group_members(1)
    second = group_members(2)
    last = group_members(200)
    assert first[0] == "sg1"
    assert first[-1] == "sg100"
    assert second[0] == "sg101"
    assert last[-1] == "sg20000"
    assert len(first) == 100
    assert set(first).isdisjoint(second)
    assert set(outsider_users()).isdisjoint(first)
    assert outsider_users()[0] == "sgo1"
    assert outsider_users()[-1] == "sgo20"


def test_custom_id_and_unique_keyword():
    assert custom_group_id(1) == "sg_0001"
    assert custom_group_id(200) == "sg_0200"
    assert unique_keyword(1) == "search-group-000001"
    assert unique_keyword(200) == "search-group-000200"
    assert extract_group_id({"data": {"groupid": "88"}}) == "88"


def test_message_mix_and_sender_rotation():
    texts = [message_text(1, seq) for seq in range(1000)]
    assert texts[0] == "search-group-000001"
    assert texts.count("search-group-000001") == 1
    two_word = [text for text in texts[1:151] if text.count(" ") == 1]
    assert len(two_word) == 150
    assert set(texts[151:]) <= set(HIGH_FREQ)
    assert set(HIGH_FREQ) <= set(texts[151:])
    assert message_sender(1, 0) == "sg1"
    assert message_sender(1, 1) == "sg2"
    assert message_sender(1, 100) == "sg1"
