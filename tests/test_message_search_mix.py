import random

from loadtests.http.locustfile_message_search_mix import build_chatroom, build_mix_call


def test_chatroom_search_user_is_a_member_of_the_first_room():
    rng = random.Random(4)
    name, path, body = build_chatroom(rng)
    data = body["data"]
    room_ids = data["chatroomIds"]
    assert room_ids
    assert name.endswith(f"_r{len(room_ids)}")
    first = int(room_ids[0].split("_")[1])
    username = path.split("/users/")[1].split("/")[0]
    number = int(username.removeprefix("sr"))
    start = (first - 1) * 500 + 1
    assert start <= number <= start + 499
    assert data["conversationType"] == "chatroom"


def test_mix_weights_cover_three_kinds():
    rng = random.Random(1)
    names = [build_mix_call(rng)[0] for _ in range(300)]
    assert any(name.startswith("mix_chat_") for name in names)
    assert any(name.startswith("mix_group_") for name in names)
    assert any(name.startswith("mix_room_") for name in names)
