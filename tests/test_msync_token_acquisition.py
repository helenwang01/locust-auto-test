from unittest.mock import Mock

import pytest

from utils.msync_client import MsyncClient


def test_password_login_fetches_token_and_uses_token_login(monkeypatch):
    client = MsyncClient({"app_key": "org#app", "device_uuid": "device"})
    get_token = Mock(return_value="test-token")
    login_with_token = Mock(return_value=True)
    monkeypatch.setattr("apis.token_api.get_token", get_token)
    monkeypatch.setattr(client, "login_with_token", login_with_token)

    assert client.login("user", "secret", timeout=3) is True
    get_token.assert_called_once_with("user", "secret")
    login_with_token.assert_called_once_with("user", "test-token", timeout=3)


def test_password_login_does_not_send_when_token_fetch_fails(monkeypatch):
    client = MsyncClient({"app_key": "org#app", "device_uuid": "device"})
    monkeypatch.setattr("apis.token_api.get_token", Mock(side_effect=RuntimeError("token unavailable")))
    send_packet = Mock()
    monkeypatch.setattr(client, "_send_packet", send_packet)

    with pytest.raises(RuntimeError, match="token unavailable"):
        client.login("user", "secret")
    send_packet.assert_not_called()


def test_token_provision_is_encoded_by_native_codec(monkeypatch):
    from easemob_sdk import native_protocol
    from pb.msync.msync_pb2 import Provision

    native_encode = Mock(wraps=native_protocol.encode_provision_request)
    monkeypatch.setattr(native_protocol, "encode_provision_request", native_encode)
    client = MsyncClient({"app_key": "org#app", "device_uuid": "device", "ntp_key": "clock"})

    message = client._build_token_login_msg("user", "token")

    native_encode.assert_called_once()
    provision = Provision.FromString(message.payload)
    assert provision.auth_token == b"token"
    assert provision.ntp_key == b"clock"
    assert provision.device_uuid == "device"


def test_native_token_provision_preserves_legacy_wire_fields():
    from pb.msync import msync_pb2

    client = MsyncClient({
        "app_key": "org#app", "device_uuid": "device", "client_resource": "locust",
        "ntp_key": "clock", "enable_lz4_compression": True,
    })
    actual = msync_pb2.Provision.FromString(client._build_token_login_msg("user", "token").payload)
    expected = msync_pb2.Provision(
        os_type=1, version="python", network_type=msync_pb2.Provision.NETWORK_WIRE,
        device_uuid="device", auth_token=b"token", resource="locust",
        is_manual_login=True, ntp_key=b"clock",
    )
    expected.compress_type.append(msync_pb2.Provision.COMPRESS_NONE)
    expected.encrypt_type.append(msync_pb2.ENCRYPT_NONE)
    expected.protocol_compress_type.append(msync_pb2.Provision.COMPRESS_LZ4)
    assert actual == expected
