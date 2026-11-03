import pytest

from loadtests.http.locustfile_message_search import (
    build_participant_pairs,
    build_search_body,
    build_search_calls,
    build_sequential_ids,
    parse_keywords,
)


def test_each_request_fills_its_own_filter_to_20_with_keyword_and() -> None:
    keywords = parse_keywords("hello,会议,预算,项目,搜索")
    calls = build_search_calls(
        org="org",
        app="app",
        keywords=keywords,
        filter_count=20,
        user_prefix="yc",
        user_pad=0,
        chat_user_start_index=4000,
        group_user_start_index=1,
        group_id_seed="5_group_1",
        chatroom_user_start_index=3000,
        chatroom_id_seed="room_1",
    )
    chat, groupchat, chatroom = calls

    assert chat.path == "/org/app/users/yc4000/messages/search/get"
    chat_data = chat.body["data"]
    assert chat_data["keywords"] == ["hello", "会议", "预算", "项目", "搜索"]
    assert chat_data["keywordMatch"] == "all"
    assert len(chat_data["participantPairs"]) == 20
    assert chat_data["participantPairs"][0] == {"userId1": "yc4000", "userId2": "yc4001"}
    assert chat_data["participantPairs"][-1] == {"userId1": "yc4000", "userId2": "yc4020"}
    assert "groupIds" not in chat_data
    assert "chatroomIds" not in chat_data

    group_data = groupchat.body["data"]
    assert groupchat.path.endswith("/users/yc1/messages/search/get")
    assert group_data["groupIds"] == [f"5_group_{i}" for i in range(1, 21)]
    assert group_data["keywordMatch"] == "all"

    room_data = chatroom.body["data"]
    assert chatroom.path.endswith("/users/yc3000/messages/search/get")
    assert room_data["chatroomIds"] == [f"room_{i}" for i in range(1, 21)]
    assert room_data["keywordMatch"] == "all"


def test_one_request_cannot_carry_more_than_20_sessions() -> None:
    keywords = parse_keywords("hello,会议")
    with pytest.raises(RuntimeError, match="单次请求会话数"):
        build_search_body(
            keywords=keywords,
            conversation_type="chat,groupchat,chatroom",
            participant_pairs=build_participant_pairs("yc4000", 4001, 20, prefix="yc", pad=0),
            group_ids=build_sequential_ids("5_group_1", 20),
            chatroom_ids=build_sequential_ids("room_1", 20),
        )


def test_keywords_reject_more_than_five_or_overlong_total() -> None:
    with pytest.raises(RuntimeError, match="最多 5"):
        parse_keywords("a,b,c,d,e,f")
    with pytest.raises(RuntimeError, match="合计长度"):
        parse_keywords("a" * 60 + "," + "b" * 61)
