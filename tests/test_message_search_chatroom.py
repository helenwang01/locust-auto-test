import random

from loadtests.http.locustfile_message_search_chatroom import (
    build_room_body,
    choose_query,
    choose_room_indexes,
    member_username,
    room_id,
)


def test_member_and_room_id():
    assert room_id(1) == "sr_0001"
    assert room_id(20) == "sr_0020"
    assert member_username(1, 0) == "sr1"
    assert member_username(1, 499) == "sr500"
    assert member_username(5, 0) == "sr2001"
    assert member_username(6, 0) == "sr2501"


def test_five_ids_stay_in_one_pool():
    indexes = choose_room_indexes(random.Random(1))
    assert len(indexes) in (1, 5)
    assert len(set(indexes)) == len(indexes)
    assert all(1 <= index <= 5 for index in indexes) or all(6 <= index <= 20 for index in indexes)


def test_highlight_body_uses_size_50():
    path, body = build_room_body([1], ("项目",), "default", True, 50, 0)
    data = body["data"]
    assert path.endswith("/users/sr1/messages/search/get")
    assert data["chatroomIds"] == ["sr_0001"]
    assert data["conversationType"] == "chatroom"
    assert data["sort"] == "relevance:desc"
    assert data["highlightEnable"] is True
    assert data["size"] == 50
    _, phrase = build_room_body([2, 3, 4, 5, 6], ("项目 会议",), "phrase", False, 20, 1)
    assert phrase["data"]["searchMode"] == "phrase"
    assert phrase["data"]["size"] == 20
    assert phrase["data"]["chatroomIds"][0] == "sr_0002"
    name, keywords, mode, highlight, size = choose_query(random.Random(3))
    assert name.startswith("search_room_")
    assert keywords
    assert mode in {"default", "phrase", "fuzzy"}
    assert highlight in (True, False)
    assert size in (20, 50)
