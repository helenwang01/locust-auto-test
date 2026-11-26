from unittest.mock import Mock

from utils.sdk_client_adapter import SdkClientAdapter


def test_login_fetches_token_then_calls_sdk():
    sdk = Mock()
    sdk.login.return_value = (True, object())
    fetch = Mock(return_value="token")
    client = SdkClientAdapter(sdk, fetch)

    assert client.login("alice", "secret", timeout=4) is True
    fetch.assert_called_once_with("alice", "secret")
    sdk.login.assert_called_once_with("alice", "token", timeout=4)


def test_login_rejects_failed_sdk_result_tuple():
    sdk = Mock()
    sdk.login.return_value = (False, None)
    client = SdkClientAdapter(sdk, Mock())

    assert client.login_with_token("alice", "token") is False


def test_send_routes_chat_types_to_sdk():
    sdk = Mock()
    sdk.send_message.return_value = 123
    client = SdkClientAdapter(sdk, Mock())

    assert client.send_message("bob", "hello") == 123
    assert client.send_group_message("group", "hello") == 123
    assert client.send_chatroom_message("room", "hello") == 123
    assert [call.kwargs["chat_type"] for call in sdk.send_message.call_args_list] == ["chat", "groupchat", "chatroom"]
    assert [call.args[1] for call in sdk.send_message.call_args_list] == [{"type": "text", "text": "hello"}] * 3


def test_send_chatroom_custom_message_uses_sdk_custom_body():
    sdk = Mock()
    sdk.send_message.return_value = 321
    client = SdkClientAdapter(sdk, Mock())

    assert client.send_chatroom_custom_message("room", "event", {"key": "value"}) == 321
    sdk.send_message.assert_called_once_with(
        "room", {"type": "custom", "custom_event": "event", "custom_exts": {"key": "value"}},
        chat_type="chatroom",
    )


def test_join_chatroom_unpacks_sdk_failure_tuple():
    sdk = Mock()
    sdk.join_chatroom.return_value = (False, "rejected")
    client = SdkClientAdapter(sdk, Mock())

    assert client.join_chatroom("room", timeout=2) is False
    assert client.last_muc_reason == "rejected"
    sdk.join_chatroom.assert_called_once_with("room", timeout=2)
