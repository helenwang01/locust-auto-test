from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pb.msync import messagebody_pb2
from utils import media_message as mm
from utils.msync_client import MsyncClient


def test_media_file_pool_round_robin(tmp_path: Path):
    for name in ("b.jpg", "a.png", "c.txt", "d.webp"):
        (tmp_path / name).write_bytes(b"x")
    pool = mm.MediaFilePool(tmp_path, mm.IMAGE_SUFFIXES, kind="image")
    assert [p.name for p in pool.files] == ["a.png", "b.jpg", "d.webp"]
    assert pool.pick(1).name == "a.png"
    assert pool.pick(2).name == "b.jpg"
    assert pool.pick(3).name == "d.webp"
    assert pool.pick(4).name == "a.png"


def test_content_info_from_proto_image():
    ct = messagebody_pb2.MessageBody.Content()
    ct.type = messagebody_pb2.MessageBody.Content.Type.IMAGE
    ct.remotePath = "http://x/chatfiles/u1"
    ct.secretKey = "sec"
    ct.fileLength = 12
    ct.thumbnailRemotePath = "http://x/chatfiles/u1"
    info = mm.content_info_from_proto(ct)
    assert info.content_type_name == "IMAGE"
    assert info.remote_path.endswith("/u1")
    assert info.secret_key == "sec"
    assert info.file_length == 12


def test_upload_then_send_image(monkeypatch, tmp_path: Path):
    img = tmp_path / "a.jpg"
    img.write_bytes(b"img")

    from apis.chatfile_api import ChatfileUploadResult

    fake_upload = ChatfileUploadResult(
        uuid="uid-1",
        share_secret="sec",
        remote_url="http://example/org/app/chatfiles/uid-1",
        filename="a.jpg",
        size=3,
        raw={},
    )
    monkeypatch.setattr(mm, "upload_chatfile", lambda *a, **k: fake_upload)

    client = MagicMock()
    client.send_image_message.return_value = 42
    metrics: list[tuple] = []

    def on_metric(name, rt, ctx, exc):
        metrics.append((name, exc))

    msg_id = mm.upload_then_send(
        client,
        chat_kind="chat",
        target="peer1",
        message_type="image",
        file_path=img,
        on_metric=on_metric,
    )
    assert msg_id == 42
    client.send_image_message.assert_called_once()
    kwargs = client.send_image_message.call_args.kwargs
    assert kwargs["remote_path"].endswith("uid-1")
    assert kwargs["secret_key"] == "sec"
    assert [m[0] for m in metrics] == ["upload_chatfile", "send_image"]
    assert all(m[1] is None for m in metrics)


def test_msync_send_image_and_voice_payload():
    client = MsyncClient({"app_key": "org#app", "device_uuid": "d"})
    client.is_logged_in = True
    client.current_username = "u1"
    client.client_resource = "locust"
    sent = []
    client._send_packet = lambda ms: sent.append(ms)

    mid = client.send_image_message(
        "u2",
        remote_path="http://x/f1",
        secret_key="s",
        file_length=10,
        display_name="a.jpg",
    )
    assert mid > 0
    body = messagebody_pb2.MessageBody()
    # payload is inside CommSyncUL.meta
    from pb.msync import msync_pb2

    ul = msync_pb2.CommSyncUL()
    ul.ParseFromString(sent[0].payload)
    body.ParseFromString(ul.meta.payload)
    assert body.contents[0].type == messagebody_pb2.MessageBody.Content.Type.IMAGE
    assert body.contents[0].remotePath == "http://x/f1"

    sent.clear()
    client.send_voice_message(
        "u2",
        remote_path="http://x/a1",
        secret_key="s2",
        file_length=20,
        duration=3,
    )
    ul = msync_pb2.CommSyncUL()
    ul.ParseFromString(sent[0].payload)
    body = messagebody_pb2.MessageBody()
    body.ParseFromString(ul.meta.payload)
    assert body.contents[0].type == messagebody_pb2.MessageBody.Content.Type.VOICE
    assert body.contents[0].duration == 3


def test_download_received_media_routes(monkeypatch):
    calls = []

    monkeypatch.setattr(mm, "download_thumbnail", lambda *a, **k: calls.append("thumb") or b"t")
    monkeypatch.setattr(mm, "download_chatfile", lambda *a, **k: calls.append("audio") or b"a")
    monkeypatch.setattr(mm, "default_authorization", lambda: "tok")

    img = mm.MediaContentInfo(
        content_type=1,
        content_type_name="IMAGE",
        text="",
        remote_path="http://x/u1",
        secret_key="s",
        file_length=1,
        display_name="",
        duration=0,
        thumbnail_remote_path="http://x/u1",
        thumbnail_secret_key="s",
    )
    voice = mm.MediaContentInfo(
        content_type=4,
        content_type_name="VOICE",
        text="",
        remote_path="http://x/a1",
        secret_key="s",
        file_length=1,
        display_name="",
        duration=1,
        thumbnail_remote_path="",
        thumbnail_secret_key="",
    )
    assert mm.download_received_media(img) == b"t"
    assert mm.download_received_media(voice) == b"a"
    assert calls == ["thumb", "audio"]
