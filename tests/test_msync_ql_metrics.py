from types import SimpleNamespace

from pb.msync import jid_pb2, msync_pb2
from utils.msync_client import MsyncClient


class RecordingMsyncClient(MsyncClient):
    def __init__(self):
        super().__init__(
            SimpleNamespace(
                app_key="app",
                device_uuid="device",
                client_resource="python",
                enable_console_log=False,
            )
        )
        self.current_username = "u1"
        self.sent_packets = []

    def _send_packet(self, msync_msg):
        self.sent_packets.append(msync_msg)


def _queue(name: str) -> jid_pb2.JID:
    queue = jid_pb2.JID()
    queue.app_key = "app"
    queue.name = name
    queue.domain = "easemob.com"
    return queue


def test_send_sync_ql_emits_sent_metric():
    client = RecordingMsyncClient()
    sent = []
    client.on_sync_ql_sent = lambda queue_key, key: sent.append((queue_key, key))

    client._send_sync_ul(_queue("u1"), 123)

    assert len(client.sent_packets) == 1
    assert sent == [("app|easemob.com|u1", 123)]


def test_send_message_emits_sent_metric():
    client = RecordingMsyncClient()
    client.is_logged_in = True
    sent = []
    client.on_message_sent = lambda meta_id, target, kind: sent.append((meta_id, target, kind))

    msg_id = client.send_message("u2", "hello")

    assert len(client.sent_packets) == 1
    assert sent == [(msg_id, "u2", "chat")]


def test_parse_sync_dl_emits_received_meta_and_next_ql_metrics():
    client = RecordingMsyncClient()
    received = []
    metas = []
    sent = []
    client.on_sync_ql_received = lambda queue_key, meta_count, next_key, is_last: received.append(
        (queue_key, meta_count, next_key, is_last)
    )
    client.on_sync_ql_meta = lambda queue_key, meta_id, ns: metas.append((queue_key, meta_id, ns))
    client.on_sync_ql_sent = lambda queue_key, key: sent.append((queue_key, key))

    dl = msync_pb2.CommSyncDL()
    dl.queue.CopyFrom(_queue("u1"))
    dl.next_key = 456
    dl.is_last = False
    meta1 = dl.metas.add()
    meta1.id = 1001
    meta1.ns = msync_pb2.Meta.NameSpace.CHAT
    meta2 = dl.metas.add()
    meta2.id = 1002
    meta2.ns = msync_pb2.Meta.NameSpace.MUC

    ms = msync_pb2.MSync()
    ms.command = msync_pb2.MSync.SYNC
    ms.payload = dl.SerializeToString()

    client._parse_and_emit(ms, emit_ack_metrics=False, emit_receive_metrics=False)

    assert received == [("app|easemob.com|u1", 2, 456, False)]
    assert metas == [
        ("app|easemob.com|u1", 1001, msync_pb2.Meta.NameSpace.CHAT),
        ("app|easemob.com|u1", 1002, msync_pb2.Meta.NameSpace.MUC),
    ]
    assert sent == [("app|easemob.com|u1", 456)]
