from __future__ import annotations

"""Shared media helpers: local file pool, upload-then-send, receive downloads."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Sequence
import time

from apis.chatfile_api import (
    ChatfileUploadResult,
    download_chatfile,
    download_thumbnail,
    upload_chatfile,
)
from utils.config import rest_ctx

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
AUDIO_SUFFIXES = {".amr", ".mp3", ".wav", ".m4a", ".aac"}

MetricCallback = Callable[[str, float, dict[str, Any], Optional[BaseException]], None]


@dataclass(frozen=True)
class MediaContentInfo:
    content_type: int
    content_type_name: str
    text: str
    remote_path: str
    secret_key: str
    file_length: int
    display_name: str
    duration: int
    thumbnail_remote_path: str
    thumbnail_secret_key: str


class MediaFilePool:
    """Sorted directory scan; pick by ``user_idx`` round-robin (1-based)."""

    def __init__(self, directory: str | Path, suffixes: set[str], *, kind: str = "media") -> None:
        root = Path(directory).expanduser()
        if not root.is_dir():
            raise FileNotFoundError(f"{kind} directory not found: {root}")
        files = sorted(
            p for p in root.iterdir() if p.is_file() and p.suffix.lower() in suffixes
        )
        if not files:
            raise RuntimeError(f"{kind} directory has no matching files: {root} suffixes={sorted(suffixes)}")
        self.root = root
        self.files: tuple[Path, ...] = tuple(files)
        self.kind = kind

    def __len__(self) -> int:
        return len(self.files)

    def pick(self, user_idx: int) -> Path:
        idx = int(user_idx or 1)
        if idx < 1:
            idx = 1
        return self.files[(idx - 1) % len(self.files)]


def normalize_message_type(raw: str, *, allowed: Sequence[str], default: str) -> str:
    value = str(raw or default or "").strip().lower()
    if not value:
        value = default
    if value not in allowed:
        raise RuntimeError(f"message_type must be one of {tuple(allowed)}, got {value!r}")
    return value


def resolve_media_dir(
    *,
    cli_value: str | None,
    scene_media: dict[str, Any] | None,
    key: str,
) -> str:
    cli = str(cli_value or "").strip()
    if cli:
        return cli
    media = scene_media if isinstance(scene_media, dict) else {}
    return str(media.get(key) or "").strip()


def scene_media_block(loc_cfg: dict[str, Any] | None, scene_name: str | None = None) -> dict[str, Any]:
    """Best-effort media block from locust config / named scene."""
    loc = loc_cfg if isinstance(loc_cfg, dict) else {}
    top = loc.get("media")
    if isinstance(top, dict) and top:
        return dict(top)
    scenes = loc.get("scenes")
    if not isinstance(scenes, list):
        return {}
    target = str(scene_name or "").strip()
    for item in scenes:
        if not isinstance(item, dict):
            continue
        if target and str(item.get("name") or "").strip() != target:
            continue
        media = item.get("media")
        if isinstance(media, dict):
            return dict(media)
        if not target:
            # first scene with media wins when name not specified
            continue
    return {}


def _fire_metric(
    on_metric: MetricCallback | None,
    name: str,
    *,
    response_time: float = 0.0,
    context: dict[str, Any] | None = None,
    exception: BaseException | None = None,
) -> None:
    if on_metric is None:
        return
    try:
        on_metric(name, float(response_time), context or {}, exception)
    except Exception:
        pass


def upload_media_file(
    file_path: str | Path,
    *,
    authorization: str | None = None,
    skip_thumbnail: bool = False,
    on_metric: MetricCallback | None = None,
    metric_context: dict[str, Any] | None = None,
) -> ChatfileUploadResult:
    path = Path(file_path)
    ctx = dict(metric_context or {})
    ctx.setdefault("file", path.name)
    t0 = time.perf_counter()
    try:
        result = upload_chatfile(
            path,
            authorization=authorization,
            skip_thumbnail=skip_thumbnail,
        )
    except Exception as exc:
        _fire_metric(
            on_metric,
            "upload_chatfile",
            response_time=(time.perf_counter() - t0) * 1000.0,
            context=ctx,
            exception=exc,
        )
        raise
    _fire_metric(
        on_metric,
        "upload_chatfile",
        response_time=(time.perf_counter() - t0) * 1000.0,
        context={**ctx, "uuid": result.uuid, "size": result.size},
    )
    return result


def send_uploaded_media(
    client: Any,
    *,
    chat_kind: str,
    target: str,
    message_type: str,
    upload: ChatfileUploadResult,
    duration: int = 0,
    on_metric: MetricCallback | None = None,
    metric_context: dict[str, Any] | None = None,
) -> int:
    """Send IMAGE/VOICE after a successful chatfile upload."""
    kind = str(chat_kind or "").strip().lower()
    mtype = str(message_type or "").strip().lower()
    ctx = dict(metric_context or {})
    ctx.update({"target": target, "uuid": upload.uuid, "chat_kind": kind, "message_type": mtype})

    remote_path = upload.remote_url
    secret = upload.share_secret
    file_length = int(upload.size)
    display_name = upload.filename

    t0 = time.perf_counter()
    metric_name = "send_image" if mtype == "image" else "send_voice"
    try:
        if mtype == "image":
            if kind == "chat":
                msg_id = client.send_image_message(
                    target,
                    remote_path=remote_path,
                    secret_key=secret,
                    file_length=file_length,
                    display_name=display_name,
                    thumbnail_remote_path=remote_path,
                    thumbnail_secret_key=secret,
                )
            elif kind == "groupchat":
                msg_id = client.send_group_image_message(
                    target,
                    remote_path=remote_path,
                    secret_key=secret,
                    file_length=file_length,
                    display_name=display_name,
                    thumbnail_remote_path=remote_path,
                    thumbnail_secret_key=secret,
                )
            elif kind == "chatroom":
                msg_id = client.send_chatroom_image_message(
                    target,
                    remote_path=remote_path,
                    secret_key=secret,
                    file_length=file_length,
                    display_name=display_name,
                    thumbnail_remote_path=remote_path,
                    thumbnail_secret_key=secret,
                )
            else:
                raise ValueError(f"unsupported chat_kind: {kind}")
        elif mtype == "audio":
            if kind == "chat":
                msg_id = client.send_voice_message(
                    target,
                    remote_path=remote_path,
                    secret_key=secret,
                    file_length=file_length,
                    display_name=display_name,
                    duration=int(duration or 0),
                )
            elif kind == "groupchat":
                msg_id = client.send_group_voice_message(
                    target,
                    remote_path=remote_path,
                    secret_key=secret,
                    file_length=file_length,
                    display_name=display_name,
                    duration=int(duration or 0),
                )
            elif kind == "chatroom":
                msg_id = client.send_chatroom_voice_message(
                    target,
                    remote_path=remote_path,
                    secret_key=secret,
                    file_length=file_length,
                    display_name=display_name,
                    duration=int(duration or 0),
                )
            else:
                raise ValueError(f"unsupported chat_kind: {kind}")
        else:
            raise ValueError(f"unsupported message_type for media send: {mtype}")
    except Exception as exc:
        _fire_metric(
            on_metric,
            metric_name,
            response_time=(time.perf_counter() - t0) * 1000.0,
            context=ctx,
            exception=exc,
        )
        raise
    _fire_metric(
        on_metric,
        metric_name,
        response_time=(time.perf_counter() - t0) * 1000.0,
        context={**ctx, "meta_id": msg_id},
    )
    return int(msg_id)


def upload_then_send(
    client: Any,
    *,
    chat_kind: str,
    target: str,
    message_type: str,
    file_path: str | Path,
    authorization: str | None = None,
    duration: int = 0,
    on_metric: MetricCallback | None = None,
    metric_context: dict[str, Any] | None = None,
) -> int:
    """Upload local file every send, then emit IMAGE/VOICE IM message."""
    mtype = str(message_type or "").strip().lower()
    skip_thumbnail = mtype != "image"
    upload = upload_media_file(
        file_path,
        authorization=authorization,
        skip_thumbnail=skip_thumbnail,
        on_metric=on_metric,
        metric_context=metric_context,
    )
    return send_uploaded_media(
        client,
        chat_kind=chat_kind,
        target=target,
        message_type=mtype,
        upload=upload,
        duration=duration,
        on_metric=on_metric,
        metric_context=metric_context,
    )


def default_authorization() -> Optional[str]:
    try:
        return rest_ctx().authorization
    except Exception:
        return None


def download_received_media(
    content: MediaContentInfo,
    *,
    authorization: str | None = None,
    on_metric: MetricCallback | None = None,
    metric_context: dict[str, Any] | None = None,
) -> bytes | None:
    """IMAGE → thumbnail download; VOICE → original file download."""
    name = str(content.content_type_name or "").upper()
    ctx = dict(metric_context or {})
    ctx.update(
        {
            "content_type": name,
            "remote_path": content.remote_path,
            "thumbnail_remote_path": content.thumbnail_remote_path,
        }
    )
    auth = authorization if authorization is not None else default_authorization()

    if name == "IMAGE":
        file_id = content.thumbnail_remote_path or content.remote_path
        if not file_id:
            return None
        t0 = time.perf_counter()
        try:
            data = download_thumbnail(file_id, authorization=auth)
        except Exception as exc:
            _fire_metric(
                on_metric,
                "download_thumbnail",
                response_time=(time.perf_counter() - t0) * 1000.0,
                context=ctx,
                exception=exc,
            )
            raise
        _fire_metric(
            on_metric,
            "download_thumbnail",
            response_time=(time.perf_counter() - t0) * 1000.0,
            context={**ctx, "bytes": len(data)},
        )
        return data

    if name == "VOICE":
        file_id = content.remote_path
        if not file_id:
            return None
        t0 = time.perf_counter()
        try:
            data = download_chatfile(file_id, authorization=auth)
        except Exception as exc:
            _fire_metric(
                on_metric,
                "download_audio",
                response_time=(time.perf_counter() - t0) * 1000.0,
                context=ctx,
                exception=exc,
            )
            raise
        _fire_metric(
            on_metric,
            "download_audio",
            response_time=(time.perf_counter() - t0) * 1000.0,
            context={**ctx, "bytes": len(data)},
        )
        return data

    return None


def content_info_from_proto(content: Any) -> MediaContentInfo:
    """Build MediaContentInfo from MessageBody.Content protobuf."""
    type_val = int(getattr(content, "type", 0) or 0)
    try:
        type_name = content.Type.Name(type_val)  # type: ignore[attr-defined]
    except Exception:
        type_name = str(type_val)

    def _s(field: str) -> str:
        try:
            if content.HasField(field):
                return str(getattr(content, field) or "")
        except Exception:
            pass
        return str(getattr(content, field, "") or "")

    def _i(field: str) -> int:
        try:
            if content.HasField(field):
                return int(getattr(content, field) or 0)
        except Exception:
            pass
        try:
            return int(getattr(content, field, 0) or 0)
        except Exception:
            return 0

    return MediaContentInfo(
        content_type=type_val,
        content_type_name=type_name,
        text=_s("text"),
        remote_path=_s("remotePath"),
        secret_key=_s("secretKey"),
        file_length=_i("fileLength"),
        display_name=_s("displayName"),
        duration=_i("duration"),
        thumbnail_remote_path=_s("thumbnailRemotePath"),
        thumbnail_secret_key=_s("thumbnailSecretKey"),
    )
