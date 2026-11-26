from unittest.mock import Mock

import pytest

from easemob_sdk import native_protocol
from pb.msync import jid_pb2, msync_pb2
from utils.msync_client import MsyncClient


@pytest.mark.parametrize("key", [0, 123])
def test_sync_queue_uses_native_encoder_and_preserves_fields(monkeypatch, key):
    client = MsyncClient({"app_key": "org#app", "device_uuid": "device"})
    client.current_username = "user"
    client._send_packet = Mock()
    native_encode = Mock(wraps=native_protocol.encode_sync_up)
    monkeypatch.setattr(native_protocol, "encode_sync_up", native_encode)
    queue = jid_pb2.JID(app_key="org#app", name="user", domain="easemob.com")

    client._send_sync_ul(queue, key)

    native_encode.assert_called_once()
    payload = msync_pb2.CommSyncUL.FromString(client._send_packet.call_args.args[0].payload)
    assert payload.queue.app_key == queue.app_key
    assert payload.queue.name == queue.name
    assert payload.queue.domain == queue.domain
    assert payload.key == key
    assert payload.HasField("key") is (key != 0)


def test_ping_uses_native_unread_encoder(monkeypatch):
    client = MsyncClient({"app_key": "org#app", "device_uuid": "device"})
    client.current_username = "user"
    native_encode = Mock(wraps=native_protocol.encode_unread)
    monkeypatch.setattr(native_protocol, "encode_unread", native_encode)
    message = client._build_ping_msg()
    native_encode.assert_called_once_with()
    assert msync_pb2.CommUnreadUL.FromString(message.payload) == msync_pb2.CommUnreadUL()


def test_unread_response_uses_native_decoder_and_schedules_nonempty_queue(monkeypatch):
    client = MsyncClient({"app_key": "org#app", "device_uuid": "device"})
    client._send_sync_ul = Mock()
    native_decode = Mock(wraps=native_protocol.decode_unread)
    monkeypatch.setattr(native_protocol, "decode_unread", native_decode)
    response = msync_pb2.CommUnreadDL()
    entry = response.unread.add()
    entry.queue.app_key = "org#app"
    entry.queue.name = "user"
    entry.queue.domain = "easemob.com"
    entry.n = 2

    client._handle_unread_dl(response.SerializeToString())

    native_decode.assert_called_once()
    queue, key = client._send_sync_ul.call_args.args
    assert (queue.app_key, queue.name, queue.domain, key) == ("org#app", "user", "easemob.com", 0)


def test_login_response_uses_native_decoder_and_negotiates_lz4(monkeypatch):
    client = MsyncClient({"app_key": "org#app", "device_uuid": "device", "enable_lz4_compression": True})
    response = msync_pb2.Provision(ntp_key=b"clock")
    response.status.error_code = msync_pb2.Status.OK
    response.protocol_compress_type.append(msync_pb2.Provision.COMPRESS_LZ4)
    response.protocol_compress_direction = msync_pb2.Provision.BI
    packet = msync_pb2.MSync(command=msync_pb2.MSync.PROVISION, payload=response.SerializeToString())
    client._recv_packet = Mock(return_value=packet)
    client.send_ping = Mock()
    native_decode = Mock(wraps=native_protocol.decode_provision)
    monkeypatch.setattr(native_protocol, "decode_provision", native_decode)

    assert client._wait_login_result("user", 1)
    native_decode.assert_called_once_with(packet.payload)
    assert client.last_login_ntp_key == "clock"
    assert client._lz4_encode_enabled and client._lz4_decode_enabled
    client.send_ping.assert_called_once_with()
