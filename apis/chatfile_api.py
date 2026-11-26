from __future__ import annotations

"""Chatfile REST helpers: upload media, download thumbnail / original file."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

import requests

from utils.config import rest_ctx


@dataclass(frozen=True)
class ChatfileUploadResult:
    uuid: str
    share_secret: str
    remote_url: str
    filename: str
    size: int
    raw: dict[str, Any]


def chatfiles_url(*, file_id: str = "") -> str:
    ctx = rest_ctx()
    base = f"{ctx.base}/{ctx.org}/{ctx.app}/chatfiles"
    fid = str(file_id or "").strip().strip("/")
    return f"{base}/{fid}" if fid else base


def _auth_headers(
    authorization: Optional[str] = None,
    *,
    extra: Optional[dict[str, str]] = None,
) -> dict[str, str]:
    ctx = rest_ctx()
    hdrs: dict[str, str] = {"Accept": "application/json"}
    auth = authorization if authorization is not None else ctx.authorization
    if auth:
        hdrs["Authorization"] = str(auth)
    if extra:
        hdrs.update(extra)
    return hdrs


def _extract_uuid(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if "://" in text or "/" in text:
        path = urlparse(text).path if "://" in text else text
        return path.rstrip("/").split("/")[-1]
    return text


def upload_chatfile(
    file_path: str | Path,
    *,
    authorization: Optional[str] = None,
    skip_thumbnail: bool = False,
    timeout: float = 60.0,
    session: Any = None,
) -> ChatfileUploadResult:
    """Upload a local file to ``POST /{org}/{app}/chatfiles``."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"chatfile not found: {path}")

    url = chatfiles_url()
    headers = _auth_headers(
        authorization,
        extra={"skip-thumbnail": "true" if skip_thumbnail else "false"},
    )
    # requests sets multipart Content-Type; do not force application/json
    headers.pop("Content-Type", None)

    mime = "application/octet-stream"
    suffix = path.suffix.lower()
    if suffix in {".jpg", ".jpeg"}:
        mime = "image/jpeg"
    elif suffix == ".png":
        mime = "image/png"
    elif suffix == ".webp":
        mime = "image/webp"
    elif suffix == ".gif":
        mime = "image/gif"
    elif suffix == ".amr":
        mime = "audio/amr"
    elif suffix == ".mp3":
        mime = "audio/mpeg"
    elif suffix in {".wav"}:
        mime = "audio/wav"
    elif suffix == ".m4a":
        mime = "audio/mp4"

    with path.open("rb") as fh:
        files = {
            "file": (path.name, fh, mime),
        }
        data = {"skip-thumbnail": "true" if skip_thumbnail else "false"}
        http = session or requests
        resp = http.post(url, headers=headers, files=files, data=data, timeout=timeout)
    resp.raise_for_status()
    payload = resp.json() if resp.content else {}
    if not isinstance(payload, dict):
        raise RuntimeError(f"unexpected chatfile upload response: {payload!r}")

    entities = payload.get("entities")
    entity: dict[str, Any] = {}
    if isinstance(entities, list) and entities:
        first = entities[0]
        if isinstance(first, dict):
            entity = first

    uuid = str(entity.get("uuid") or entity.get("file_id") or "").strip()
    if not uuid:
        # fallback: last path segment of uri
        uuid = _extract_uuid(str(payload.get("uri") or ""))
    if not uuid:
        raise RuntimeError(f"chatfile upload missing uuid: {payload}")

    share_secret = str(
        entity.get("share-secret")
        or entity.get("share_secret")
        or entity.get("secret")
        or ""
    ).strip()
    remote_url = str(payload.get("uri") or chatfiles_url(file_id=uuid)).rstrip("/")
    filename = str(entity.get("filename") or entity.get("name") or path.name)
    size_raw = entity.get("file-length") or entity.get("file_length") or entity.get("length") or entity.get("size")
    try:
        size = int(size_raw) if size_raw is not None else path.stat().st_size
    except Exception:
        size = path.stat().st_size

    return ChatfileUploadResult(
        uuid=uuid,
        share_secret=share_secret,
        remote_url=remote_url,
        filename=filename,
        size=size,
        raw=payload,
    )


def download_thumbnail(
    file_id: str,
    *,
    authorization: Optional[str] = None,
    timeout: float = 30.0,
    session: Any = None,
) -> bytes:
    """Download image thumbnail: ``GET /chatfiles/{uuid}?vframe=true&frame_number=1`` + ``thumbnail: true``."""
    uuid = _extract_uuid(file_id)
    if not uuid:
        raise ValueError("empty chatfile id for thumbnail download")
    url = f"{chatfiles_url(file_id=uuid)}?vframe=true&frame_number=1"
    headers = _auth_headers(authorization, extra={"thumbnail": "true"})
    headers.pop("Content-Type", None)
    http = session or requests
    resp = http.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.content


def download_chatfile(
    file_id: str,
    *,
    authorization: Optional[str] = None,
    timeout: float = 60.0,
    session: Any = None,
) -> bytes:
    """Download original chatfile (audio/file): ``GET /chatfiles/{uuid}``."""
    uuid = _extract_uuid(file_id)
    if not uuid:
        raise ValueError("empty chatfile id for file download")
    url = chatfiles_url(file_id=uuid)
    headers = _auth_headers(
        authorization,
        extra={"Accept": "application/octet-stream"},
    )
    headers.pop("Content-Type", None)
    http = session or requests
    resp = http.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    return resp.content
