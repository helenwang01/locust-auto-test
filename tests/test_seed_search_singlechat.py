import importlib.util
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts/tools/seed_search_singlechat.py"
_SPEC = importlib.util.spec_from_file_location("seed_search_singlechat", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)

HIGH_FREQ = _MODULE.HIGH_FREQ
message_direction = _MODULE.message_direction
message_text = _MODULE.message_text
pair_users = _MODULE.pair_users
unique_keyword = _MODULE.unique_keyword


def test_pair_users_and_unique_keyword():
    assert pair_users(1) == ("sc1", "sc2")
    assert pair_users(2000) == ("sc3999", "sc4000")
    assert unique_keyword(1) == "search-chat-000001"
    assert unique_keyword(2000) == "search-chat-002000"


def test_message_mix_for_one_pair():
    texts = [message_text(1, seq) for seq in range(1000)]
    assert texts[0] == "search-chat-000001"
    assert texts.count("search-chat-000001") == 1
    two_word = [text for text in texts[1:151] if text.count(" ") == 1]
    assert len(two_word) == 150
    assert set(texts[151:]) <= set(HIGH_FREQ)
    assert set(HIGH_FREQ) <= set(texts[151:])


def test_direction_alternates_inside_the_pair():
    assert message_direction(3, 0) == ("sc5", "sc6")
    assert message_direction(3, 1) == ("sc6", "sc5")
