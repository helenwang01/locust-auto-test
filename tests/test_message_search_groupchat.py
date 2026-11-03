import random

from loadtests.http.locustfile_message_search_groupchat import (
    HIGH_FREQ,
    build_group_body,
    choose_group_indexes,
    choose_query,
    group_id,
    member_username,
)


def test_member_belongs_to_the_group():
    assert group_id(1) == "sg_0001"
    assert group_id(200) == "sg_0200"
    assert member_username(1, 0) == "sg1"
    assert member_username(1, 99) == "sg100"
    assert member_username(20, 0) == "sg1901"
    assert member_username(21, 0) == "sg2001"


def test_hot_groups_and_five_ids_stay_in_one_pool():
    hot = choose_group_indexes(random.Random(1))
    assert hot
    assert len(hot) in (1, 5)
    assert len(set(hot)) == len(hot)
    assert all(1 <= index <= 20 for index in hot) or all(21 <= index <= 200 for index in hot)


def test_query_mix_and_body():
    name, keywords, highlight = choose_query(random.Random(2))
    assert name in {"search_group_one", "search_group_multi", "search_group_highlight"}
    path, body = build_group_body([1, 2, 3, 4, 5], HIGH_FREQ, True, 3)
    data = body["data"]
    assert path.endswith("/users/sg4/messages/search/get")
    assert data["groupIds"] == ["sg_0001", "sg_0002", "sg_0003", "sg_0004", "sg_0005"]
    assert data["conversationType"] == "groupchat"
    assert data["sort"] == "relevance:desc"
    assert data["highlightEnable"] is True
    assert data["keywordMatch"] == "all"
    assert data["size"] == 20
    _, one_body = build_group_body([8], ("项目",), False, 0)
    assert "keywordMatch" not in one_body["data"]
    assert one_body["data"]["highlightEnable"] is False
    assert keywords
    assert highlight in (True, False)
