"""Compatibility bridge to the SDK's high-level client."""


class SdkClientAdapter:
    def __init__(self, sdk_client, token_fetcher):
        self._sdk = sdk_client
        self._token_fetcher = token_fetcher
        self.last_muc_reason = None

    def login(self, username, password, timeout=10.0):
        token = self._token_fetcher(username, password)
        return self.login_with_token(username, token, timeout=timeout)

    def login_with_token(self, username, token, timeout=10.0):
        success, _provision = self._sdk.login(username, token, timeout=timeout)
        return bool(success)

    def send_message(self, target, text):
        return self._sdk.send_message(target, {"type": "text", "text": text}, chat_type="chat")

    def send_group_message(self, target, text):
        return self._sdk.send_message(target, {"type": "text", "text": text}, chat_type="groupchat")

    def send_chatroom_message(self, target, text):
        return self._sdk.send_message(target, {"type": "text", "text": text}, chat_type="chatroom")

    def send_chatroom_custom_message(self, room_id, custom_event, custom_exts):
        return self._sdk.send_message(
            room_id,
            {"type": "custom", "custom_event": custom_event, "custom_exts": custom_exts},
            chat_type="chatroom",
        )

    def join_chatroom(self, room_id, timeout=10.0):
        success, reason = self._sdk.join_chatroom(room_id, timeout=timeout)
        self.last_muc_reason = reason
        return bool(success)
