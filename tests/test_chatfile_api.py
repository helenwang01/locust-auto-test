from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apis import chatfile_api


@pytest.fixture()
def tiny_image(tmp_path: Path) -> Path:
    path = tmp_path / "sample.jpg"
    path.write_bytes(b"\xff\xd8\xff\xd9")
    return path


def test_upload_chatfile_parses_entities(monkeypatch, tiny_image: Path):
    fake_resp = MagicMock()
    fake_resp.content = b'{"uri":"http://example/chatfiles/abc-uuid","entities":[{"uuid":"abc-uuid","share-secret":"sec","filename":"sample.jpg","file-length":4}]}'
    fake_resp.json.return_value = {
        "uri": "http://example/chatfiles/abc-uuid",
        "entities": [
            {
                "uuid": "abc-uuid",
                "share-secret": "sec",
                "filename": "sample.jpg",
                "file-length": 4,
            }
        ],
    }
    fake_resp.raise_for_status = MagicMock()

    session = MagicMock()
    session.post.return_value = fake_resp

    monkeypatch.setattr(
        chatfile_api,
        "rest_ctx",
        lambda: MagicMock(
            base="http://example",
            org="org",
            app="app",
            authorization="Bearer tok",
        ),
    )

    result = chatfile_api.upload_chatfile(tiny_image, session=session)
    assert result.uuid == "abc-uuid"
    assert result.share_secret == "sec"
    assert result.filename == "sample.jpg"
    assert result.size == 4
    assert session.post.called
    kwargs = session.post.call_args.kwargs
    assert kwargs["headers"]["Authorization"] == "Bearer tok"
    assert kwargs["headers"]["skip-thumbnail"] == "false"


def test_download_thumbnail_and_audio(monkeypatch):
    monkeypatch.setattr(
        chatfile_api,
        "rest_ctx",
        lambda: MagicMock(
            base="http://example",
            org="org",
            app="app",
            authorization="Bearer tok",
        ),
    )

    thumb_resp = MagicMock()
    thumb_resp.content = b"thumb"
    thumb_resp.raise_for_status = MagicMock()

    audio_resp = MagicMock()
    audio_resp.content = b"audio-bytes"
    audio_resp.raise_for_status = MagicMock()

    session = MagicMock()
    session.get.side_effect = [thumb_resp, audio_resp]

    assert chatfile_api.download_thumbnail("abc-uuid", session=session) == b"thumb"
    assert chatfile_api.download_chatfile("abc-uuid", session=session) == b"audio-bytes"

    first_url = session.get.call_args_list[0].args[0]
    assert "vframe=true" in first_url
    assert session.get.call_args_list[0].kwargs["headers"]["thumbnail"] == "true"

    second_headers = session.get.call_args_list[1].kwargs["headers"]
    assert second_headers["Accept"] == "application/octet-stream"
    assert second_headers["Authorization"] == "Bearer tok"
