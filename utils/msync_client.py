import logging
import socket
import ssl
import struct
import zlib
import threading
import time
from typing import Optional, Callable, Dict
from types import SimpleNamespace
from pathlib import Path

# NOTE: pb imports: try relative (package mode) then top-level (script mode)
try:  # package-style
    from ...pb.msync import jid_pb2, keyvalue_pb2, messagebody_pb2, msync_pb2, mucbody_pb2  # type: ignore
except Exception:
    try:  # repo-root script-style (ensure src/ on path)
        import sys
        root = Path(__file__).resolve().parents[1]
        for p in (root / "src", root):
            sp = str(p)
            if sp not in sys.path:
                sys.path.insert(0, sp)
        from pb.msync import jid_pb2, keyvalue_pb2, messagebody_pb2, msync_pb2, mucbody_pb2  # type: ignore
    except Exception as _e:
        raise

try:
    from websocket import WebSocketConnectionClosedException, WebSocketTimeoutException, create_connection
    HAS_WEBSOCKET = True
except Exception:
    WebSocketConnectionClosedException = ()  # type: ignore
    WebSocketTimeoutException = ()  # type: ignore
    HAS_WEBSOCKET = False

try:
    from .im_proto.lz4_codec import Lz4FrameError, Lz4TransportCodec
except Exception:
    from utils.im_proto.lz4_codec import Lz4FrameError, Lz4TransportCodec


class MsyncClient:
    """
    Minimal msync client for single-chat load testing.
    - Transport: TCP (fixed32 length-prefix) or WebSocket (binary)
    - Auth: PROVISION with password, or with auth_token for token login
    - Chat: one-to-one, groupchat, and chatroom messages
    - Metrics: server ACK and delivery latency callbacks
    """

    def __init__(self, options):
        # Accept either an object with attributes or a plain dict
        if isinstance(options, dict):
            options = SimpleNamespace(**options)
        self.options = options
        self.appkey = options.app_key
        self.device_uuid = options.device_uuid
        self.client_resource = getattr(options, "client_resource", "python")

        self.socket: Optional[socket.socket] = None
        self.ws = None
        self.transport_type: Optional[str] = None  # "tcp" | "websocket"

        self.is_connected = False
        self.is_logged_in = False

        # receiving
        self._rx_thread: Optional[threading.Thread] = None
        self._rx_running = False
        self._on_packet: Optional[Callable[[msync_pb2.MSync], None]] = None

        # callbacks for metrics
        # on_server_ack(meta_id: int, server_id: int, rt_ms: float)
        self.on_server_ack: Optional[Callable[[int, int, float], None]] = None
        # on_delivery(meta_id: int, from_user: str, to_user: str, rt_ms: float)
        self.on_delivery: Optional[Callable[[int, str, str, float], None]] = None
        # on_message_received(from_user: str, to_user: str, text: str, meta_id: int)
        self.on_message_received: Optional[Callable[[str, str, str, int], None]] = None
        # on_content_received(from_user, to_user, content_info, meta_id)
        # content_info is utils.media_message.MediaContentInfo
        self.on_content_received: Optional[Callable[[str, str, object, int], None]] = None
        # on_message_sent(meta_id: int, target: str, kind: str)
        self.on_message_sent: Optional[Callable[[int, str, str], None]] = None
        # on_sync_ql_sent(queue: str, key: int)
        self.on_sync_ql_sent: Optional[Callable[[str, int], None]] = None
        # on_sync_ql_received(queue: str, meta_count: int, next_key: int, is_last: bool)
        self.on_sync_ql_received: Optional[Callable[[str, int, int, bool], None]] = None
        # on_sync_ql_meta(queue: str, meta_id: int, ns: int)
        self.on_sync_ql_meta: Optional[Callable[[str, int, int], None]] = None
        # on_disconnect(reason: str)
        self.on_disconnect: Optional[Callable[[str], None]] = None

        # pending send tracking: meta_id -> t_send_ms
        self._pending: Dict[int, float] = {}
        self._syncing_notice_queues: set[str] = set()
        self._syncing_notice_queues_lock = threading.Lock()

        # last login diagnostics
        self.last_login_error_code: Optional[int] = None
        self.last_login_error_name: Optional[str] = None
        self.last_login_reason: Optional[str] = None
        self.last_muc_error_code: Optional[int] = None
        self.last_muc_error_name: Optional[str] = None
        self.last_muc_reason: Optional[str] = None
        self.last_login_ntp_key: Optional[str] = getattr(options, "ntp_key", None)
        self._muc_wait_event = threading.Event()
        self._muc_wait_operation: Optional[str] = None
        self._muc_wait_room_id: Optional[str] = None
        self._muc_wait_meta_id: Optional[int] = None
        self._muc_wait_result: Optional[bool] = None
        self._muc_wait_error: Optional[str] = None
        self._muc_wait_lock = threading.Lock()

        self._lz4_encode_enabled = False
        self._lz4_decode_enabled = False
        self._lz4_negotiated = False
        self._lz4_encoder = Lz4TransportCodec()
        self._lz4_decoder = Lz4TransportCodec()

        # logger
        self.logger = logging.getLogger(f"MsyncClient_{id(self)}")
        self.logger.setLevel(logging.DEBUG if getattr(options, "debug_mode", False) else logging.INFO)
        if getattr(options, "enable_console_log", True) and not any(isinstance(h, logging.StreamHandler) for h in self.logger.handlers):
            self.logger.addHandler(logging.StreamHandler())

    def _queue_key(self, queue_jid: jid_pb2.JID) -> str:
        return "|".join(
            [
                str(getattr(queue_jid, "app_key", "")),
                str(getattr(queue_jid, "domain", "")),
                str(getattr(queue_jid, "name", "")),
            ]
        )

    def _mark_notice_queue_syncing(self, queue_jid: jid_pb2.JID) -> bool:
        key = self._queue_key(queue_jid)
        with self._syncing_notice_queues_lock:
            if key in self._syncing_notice_queues:
                return False
            self._syncing_notice_queues.add(key)
            return True

    def _clear_notice_queue_syncing(self, queue_jid: jid_pb2.JID) -> None:
        key = self._queue_key(queue_jid)
        with self._syncing_notice_queues_lock:
            self._syncing_notice_queues.discard(key)

    # --------------- transport ---------------
    def connect(self, ip: Optional[str] = None, port: Optional[int] = None,
                transport: Optional[str] = None, use_ssl: Optional[bool] = None,
                timeout: float = 30.0):
        transport_raw = (transport or "tcp").lower()
        use_ssl_flag = bool(use_ssl if use_ssl is not None else getattr(self.options, "using_https", False))
        # Strict config contract: transport only accepts tcp/websocket.
        if transport_raw == "websocket":
            self.transport_type = "websocket"
        elif transport_raw == "tcp":
            self.transport_type = "tcp"
        else:
            raise ValueError(f"unsupported transport: {transport_raw}; expected tcp|websocket")

        if self.transport_type == "tcp":
            host = ip or getattr(self.options, "im_server", None)
            prt = int(port or getattr(self.options, "im_port", 0))
            if not host or not prt:
                raise ValueError("tcp requires ip and port (or options.im_server/im_port)")
            s = socket.create_connection((host, prt), timeout=timeout)
            if use_ssl_flag:
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                s = ctx.wrap_socket(s, server_hostname=host)
            s.settimeout(timeout)
            self.socket = s
            self.is_connected = True
            self.logger.debug(f"TCP connected {host}:{prt} ssl={use_ssl_flag}")
        elif self.transport_type == "websocket":
            if not HAS_WEBSOCKET:
                raise ImportError("websocket-client is required for websocket transport")
            host = ip or getattr(self.options, "websocket_server", None)
            prt = int(port or getattr(self.options, "websocket_port", 0))
            path = getattr(self.options, "websocket_path", None) or "/websocket"
            if not host or not prt:
                raise ValueError("websocket requires ip and port (or options.websocket_server/websocket_port)")
            scheme = "wss" if use_ssl_flag else "ws"
            if not path.startswith("/"):
                path = "/" + path
            url = f"{scheme}://{host}:{prt}{path}"
            sslopt = {"cert_reqs": ssl.CERT_NONE} if use_ssl_flag else None
            self.ws = create_connection(url, timeout=timeout, sslopt=sslopt)
            self.is_connected = True
            self.logger.debug(f"WS connected {url}")

    def disconnect(self):
        self.stop_receiving()
        with self._syncing_notice_queues_lock:
            self._syncing_notice_queues.clear()
        if self.socket:
            try:
                self.socket.close()
            finally:
                self.socket = None
        if self.ws:
            try:
                self.ws.close()
            finally:
                self.ws = None
        self.is_connected = False
        self.is_logged_in = False

    # --------------- io helpers ---------------
    def _send_packet(self, msync_msg: msync_pb2.MSync):
        wire_msg = msync_pb2.MSync()
        wire_msg.CopyFrom(msync_msg)
        compress_algorimth = int(getattr(self.options, "msync_compress_algorimth", 0) or 0)
        if wire_msg.HasField("compress_algorimth"):
            wire_msg.ClearField("compress_algorimth")
        if compress_algorimth > 0:
            wire_msg.compress_algorimth = compress_algorimth
            compressed = zlib.compress(wire_msg.payload)
            if len(compressed) > len(wire_msg.payload):
                wire_msg.ClearField("compress_algorimth")
            else:
                wire_msg.payload = compressed
        data = wire_msg.SerializeToString()
        if self._lz4_encode_enabled:
            original_length = len(data)
            dictionary_size = self._lz4_encoder.dictionary_size
            try:
                data = self._lz4_encoder.compress(data)
            except Lz4FrameError as exc:
                self.logger.warning("LZ4 compress failed user=%s err=%s", getattr(self, "current_username", ""), exc)
                raise
            self.logger.debug(
                "LZ4 compress transport payload user=%s original_length=%s compressed_length=%s dictionary_size_before=%s",
                getattr(self, "current_username", ""),
                original_length,
                len(data),
                dictionary_size,
            )
        if self.transport_type == "tcp":
            header = struct.pack(">I", len(data))
            assert self.socket is not None
            # 收包线程会动态调整 socket timeout；发送时临时放宽，避免误触发 send timed out。
            prev_timeout = self.socket.gettimeout()
            try:
                if prev_timeout is not None and prev_timeout < 5.0:
                    self.socket.settimeout(5.0)
                self.socket.sendall(header + data)
            finally:
                self.socket.settimeout(prev_timeout)
        else:
            assert self.ws is not None
            # websocket recv 会设置较短超时，发送时临时放宽。
            prev_timeout = None
            try:
                if hasattr(self.ws, "gettimeout"):
                    prev_timeout = self.ws.gettimeout()
                if hasattr(self.ws, "settimeout") and prev_timeout is not None and prev_timeout < 5.0:
                    self.ws.settimeout(5.0)
                self.ws.send_binary(data)
            finally:
                if prev_timeout is not None and hasattr(self.ws, "settimeout"):
                    self.ws.settimeout(prev_timeout)

    def _recv_packet(self, timeout: Optional[float] = None) -> Optional[msync_pb2.MSync]:
        end = time.time() + (timeout or 0) if timeout else None
        try:
            if self.transport_type == "tcp":
                assert self.socket is not None
                self.socket.settimeout((end - time.time()) if end else None)
                hdr = self._read_exact(4)
                if not hdr:
                    self._mark_disconnected("tcp peer closed while reading frame header")
                    return None
                length = struct.unpack(">I", hdr)[0]
                payload = self._read_exact(length)
                if len(payload) != length:
                    self._mark_disconnected(
                        f"tcp peer closed while reading frame payload: expected={length}, got={len(payload)}"
                    )
                    return None
                payload = self._decode_transport_payload(payload)
                if payload is None:
                    return None
                msg = msync_pb2.MSync()
                msg.ParseFromString(payload)
                return msg
            else:
                assert self.ws is not None
                if timeout:
                    self.ws.settimeout(max(0.001, end - time.time()))
                data = self.ws.recv()
                if not data:
                    self._mark_disconnected("websocket peer closed")
                    return None
                payload = self._decode_transport_payload(data if isinstance(data, bytes) else data.encode("utf-8"))
                if payload is None:
                    return None
                msg = msync_pb2.MSync()
                msg.ParseFromString(payload)
                return msg
        except (socket.timeout, TimeoutError, WebSocketTimeoutException):
            return None
        except WebSocketConnectionClosedException as exc:
            self._mark_disconnected(f"websocket closed: {exc}")
            return None
        except Exception as exc:
            self._mark_disconnected(f"recv failed: {type(exc).__name__}: {exc}")
            return None

    def _read_exact(self, n: int) -> bytes:
        buf = bytearray()
        assert self.socket is not None
        while len(buf) < n:
            chunk = self.socket.recv(n - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
        return bytes(buf)

    def _decode_transport_payload(self, payload: bytes) -> Optional[bytes]:
        if not self._lz4_decode_enabled:
            return payload
        compressed_length = len(payload)
        dictionary_size = self._lz4_decoder.dictionary_size
        try:
            decoded = self._lz4_decoder.decompress(payload)
        except Lz4FrameError as exc:
            self._mark_disconnected(f"lz4 decompress failed: {exc}")
            return None
        self.logger.debug(
            "LZ4 decompress transport payload user=%s original_transport=%s compressed_length=%s decompressed_length=%s dictionary_size_before=%s",
            getattr(self, "current_username", ""),
            self.transport_type or "",
            compressed_length,
            len(decoded),
            dictionary_size,
        )
        return decoded

    def _send_sync_ul(self, queue_jid: jid_pb2.JID, key: int = 0):
        from easemob_sdk import native_protocol

        queue = native_protocol.Jid(
            app_key=queue_jid.app_key, name=queue_jid.name,
            domain=queue_jid.domain, client_resource=queue_jid.client_resource,
        )
        payload = native_protocol.encode_sync_up(queue=queue, key=key if key != 0 else None)

        ms = msync_pb2.MSync()
        ms.version = msync_pb2.MSync.MSYNC_V1
        ms.command = msync_pb2.MSync.SYNC
        ms.guid.CopyFrom(self._current_jid())
        ms.payload = payload
        self._send_packet(ms)
        if self.on_sync_ql_sent:
            try:
                self.on_sync_ql_sent(self._queue_key(queue_jid), int(key))
            except Exception:
                pass

    def _emit_message_sent(self, meta_id: int, target: str, kind: str) -> None:
        if self.on_message_sent:
            try:
                self.on_message_sent(int(meta_id), str(target or ""), str(kind or ""))
            except Exception:
                pass

    def _build_ping_msg(self) -> msync_pb2.MSync:
        from easemob_sdk import native_protocol

        ms = msync_pb2.MSync()
        ms.version = msync_pb2.MSync.MSYNC_V1
        ms.command = msync_pb2.MSync.UNREAD
        ms.guid.CopyFrom(self._current_jid())
        ms.payload = native_protocol.encode_unread()
        return ms

    def send_ping(self) -> bool:
        if not self.is_connected:
            return False
        self._send_packet(self._build_ping_msg())
        return True

    def _handle_unread_dl(self, payload: bytes) -> None:
        from easemob_sdk import native_protocol

        unread = native_protocol.decode_unread(payload)

        try:
            if unread.status is not None and unread.status.error_code != msync_pb2.Status.OK:
                self.logger.warning("UNREAD returned non-OK status=%s", unread.status.error_code)
                return
        except Exception:
            pass

        for meta_queue in unread.entries:
            try:
                if meta_queue.count > 0:
                    self.logger.debug(
                        "Triggering sync from UNREAD queue=%s unread=%s",
                        getattr(meta_queue.queue, "name", ""),
                        meta_queue.count,
                    )
                    self._send_sync_ul(meta_queue.queue, 0)
            except Exception:
                continue

    def _handle_muc_wait_ack(self, ms: msync_pb2.MSync, dl: msync_pb2.CommSyncDL) -> None:
        del ms
        if not (hasattr(dl, "meta_id") and dl.HasField("meta_id") and hasattr(dl, "status") and dl.HasField("status")):
            return

        ack_meta_id = int(dl.meta_id)
        code = int(getattr(dl.status, "error_code", 0))
        reason = str(getattr(dl.status, "reason", "") or "")
        try:
            code_name = msync_pb2.Status.ErrorCode.Name(code)
        except Exception:
            code_name = f"UNKNOWN_{code}"

        with self._muc_wait_lock:
            if self._muc_wait_operation != "JOIN" or self._muc_wait_meta_id != ack_meta_id:
                return
            self.last_muc_error_code = code
            self.last_muc_error_name = code_name
            self.last_muc_reason = reason
            self._muc_wait_result = code == 0
            self._muc_wait_error = None if code == 0 else f"{code_name}: {reason}"
            self._muc_wait_event.set()

    def _clear_muc_wait_state(self) -> None:
        with self._muc_wait_lock:
            self._muc_wait_operation = None
            self._muc_wait_room_id = None
            self._muc_wait_meta_id = None

    # --------------- auth ---------------
    def _build_login_msg(self, username: str, password: str) -> msync_pb2.MSync:
        if not password:
            raise ValueError("password is required for password login")
        provision = msync_pb2.Provision()
        provision.os_type = getattr(self.options, "os_type", 1)
        provision.version = getattr(self.options, "sdk_version", "python")
        provision.network_type = msync_pb2.Provision.NETWORK_WIRE
        provision.compress_type.append(msync_pb2.Provision.COMPRESS_NONE)
        provision.encrypt_type.append(msync_pb2.ENCRYPT_NONE)
        provision.device_uuid = self.device_uuid
        provision.password = password
        provision.resource = self.client_resource
        provision.is_manual_login = True
        ntp_key = getattr(self.options, "ntp_key", None)
        if ntp_key not in (None, ""):
            provision.ntp_key = str(ntp_key).encode("utf-8")
        if getattr(self.options, "enable_lz4_compression", False):
            provision.protocol_compress_type.append(msync_pb2.Provision.COMPRESS_LZ4)

        jid = jid_pb2.JID()
        jid.app_key = self.appkey
        jid.name = username
        jid.domain = "easemob.com"
        jid.client_resource = self.client_resource

        ms = msync_pb2.MSync()
        ms.version = msync_pb2.MSync.MSYNC_V1
        ms.command = msync_pb2.MSync.PROVISION
        ms.encrypt_type.append(msync_pb2.ENCRYPT_NONE)
        ms.guid.CopyFrom(jid)
        ms.payload = provision.SerializeToString()
        return ms

    def _build_token_login_msg(self, username: str, token: str) -> msync_pb2.MSync:
        if not token:
            raise ValueError("token is required for token login")
        from easemob_sdk import native_protocol

        payload = native_protocol.encode_provision_request(
            app_id=None,
            auth_token=token.encode("utf-8"),
            device_uuid=self.device_uuid,
            resource=self.client_resource,
            manual_login=True,
            compress_types=(),
            os_type=getattr(self.options, "os_type", 1),
            version=getattr(self.options, "sdk_version", "python"),
        )
        # Preserve legacy fields not exposed by the native provision encoder.
        provision = msync_pb2.Provision.FromString(payload)
        provision.network_type = msync_pb2.Provision.NETWORK_WIRE
        provision.compress_type.append(msync_pb2.Provision.COMPRESS_NONE)
        provision.encrypt_type.append(msync_pb2.ENCRYPT_NONE)
        ntp_key = getattr(self.options, "ntp_key", None)
        if ntp_key not in (None, ""):
            provision.ntp_key = str(ntp_key).encode("utf-8")
        if getattr(self.options, "enable_lz4_compression", False):
            provision.protocol_compress_type.append(msync_pb2.Provision.COMPRESS_LZ4)

        jid = jid_pb2.JID()
        jid.app_key = self.appkey
        jid.name = username
        jid.domain = "easemob.com"
        jid.client_resource = self.client_resource

        ms = msync_pb2.MSync()
        ms.version = msync_pb2.MSync.MSYNC_V1
        ms.command = msync_pb2.MSync.PROVISION
        ms.encrypt_type.append(msync_pb2.ENCRYPT_NONE)
        ms.guid.CopyFrom(jid)
        ms.payload = provision.SerializeToString()
        return ms

    def _apply_lz4_negotiation(self, provision) -> None:
        self._lz4_encode_enabled = False
        self._lz4_decode_enabled = False
        self._lz4_negotiated = False
        self._lz4_encoder.reset()
        self._lz4_decoder.reset()

        option_enabled = bool(getattr(self.options, "enable_lz4_compression", False))
        types = list(provision.compress_types)
        selected_type = types[0] if types else None
        has_lz4 = selected_type == msync_pb2.Provision.COMPRESS_LZ4
        if not option_enabled or not has_lz4:
            self.logger.debug(
                "LZ4 negotiation disabled option_enabled=%s selected_type=%s",
                option_enabled,
                selected_type,
            )
            return

        direction = provision.compress_direction if provision.compress_direction is not None else msync_pb2.Provision.ONLY_DOWN

        if direction == msync_pb2.Provision.ONLY_UP:
            self._lz4_encode_enabled = True
        elif direction == msync_pb2.Provision.ONLY_DOWN:
            self._lz4_decode_enabled = True
        elif direction == msync_pb2.Provision.BI:
            self._lz4_encode_enabled = True
            self._lz4_decode_enabled = True
        else:
            self.logger.warning("LZ4 negotiation ignored unknown direction=%s", direction)
            return

        self._lz4_negotiated = True
        self.logger.debug(
            "LZ4 negotiation applied direction=%s encode=%s decode=%s",
            msync_pb2.Provision.CompressDirection.Name(direction),
            self._lz4_encode_enabled,
            self._lz4_decode_enabled,
        )

    def _clear_login_status(self) -> None:
        self.last_login_error_code = None
        self.last_login_error_name = None
        self.last_login_reason = None

    def login(self, username: str, password: str, timeout: float = 10.0) -> bool:
        from apis.token_api import get_token

        token = get_token(username, password)
        return self.login_with_token(username, token, timeout=timeout)

    def login_with_token(self, username: str, token: str, timeout: float = 10.0) -> bool:
        self.current_username = username
        self._clear_login_status()
        self._send_packet(self._build_token_login_msg(username, token))
        return self._wait_login_result(username, timeout)

    def _wait_login_result(self, username: str, timeout: float) -> bool:
        from easemob_sdk import native_protocol

        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = self._recv_packet(timeout=max(0.001, deadline - time.time()))
            if not msg:
                continue
            if msg.command != msync_pb2.MSync.PROVISION:
                continue

            provision = native_protocol.decode_provision(msg.payload)
            code = int(provision.status.error_code) if provision.status is not None else 0
            reason = str(provision.status.reason or "") if provision.status is not None else ""
            try:
                code_name = msync_pb2.Status.ErrorCode.Name(code)
            except Exception:
                code_name = f"UNKNOWN_{code}"

            self.last_login_error_code = code
            self.last_login_error_name = code_name
            self.last_login_reason = reason

            ok = code == 0
            self.is_logged_in = ok
            if ok:
                with self._syncing_notice_queues_lock:
                    self._syncing_notice_queues.clear()
                self.last_login_ntp_key = (
                    provision.ntp_key.decode("utf-8", errors="ignore")
                    if provision.ntp_key
                    else None
                )
                self._apply_lz4_negotiation(provision)
                self.send_ping()
                self.logger.debug(
                    "LOGIN OK user=%s enable_lz4=%s ntp_key=%s",
                    username,
                    bool(getattr(self.options, "enable_lz4_compression", False)),
                    self.last_login_ntp_key or "",
                )
            else:
                self.logger.warning(
                    "LOGIN FAIL user=%s code=%s(%s) reason=%s",
                    username,
                    code,
                    code_name,
                    reason,
                )
            return ok
        self.is_logged_in = False
        self.last_login_error_code = -1
        self.last_login_error_name = "TIMEOUT"
        self.last_login_reason = f"no PROVISION response within {timeout}s"
        self.logger.warning("LOGIN TIMEOUT user=%s timeout=%ss", username, timeout)
        return False

    # --------------- chat ---------------
    def send_message(self, to_username: str, content_text: str) -> int:
        if not self.is_logged_in:
            raise RuntimeError("not logged in")
        msg_id = int(time.time() * 1000)

        body = messagebody_pb2.MessageBody()
        body.type = messagebody_pb2.MessageBody.Type.CHAT

        j_from = jid_pb2.JID()
        j_from.app_key = self.appkey
        j_from.name = self.current_username
        j_from.domain = "easemob.com"
        j_from.client_resource = self.client_resource
        getattr(body, "from").CopyFrom(j_from)

        j_to = jid_pb2.JID()
        j_to.app_key = self.appkey
        j_to.name = to_username
        j_to.domain = "easemob.com"
        body.to.CopyFrom(j_to)

        ct = body.contents.add()
        ct.type = messagebody_pb2.MessageBody.Content.Type.TEXT
        ct.text = content_text

        meta = msync_pb2.Meta()
        meta.ns = msync_pb2.Meta.NameSpace.CHAT
        meta.to.CopyFrom(j_to)
        meta.payload = body.SerializeToString()
        meta.id = msg_id

        ul = msync_pb2.CommSyncUL()
        ul.meta.CopyFrom(meta)

        ms = msync_pb2.MSync()
        ms.version = msync_pb2.MSync.MSYNC_V1
        ms.command = msync_pb2.MSync.SYNC
        ms.guid.CopyFrom(j_from)
        ms.payload = ul.SerializeToString()

        # record send timestamp for ack/delivery latency
        self._pending[msg_id] = time.time() * 1000.0
        self._send_packet(ms)
        self._emit_message_sent(msg_id, to_username, "chat")
        return msg_id

    def _chatroom_jid(self, room_id: str) -> jid_pb2.JID:
        rid = str(room_id or "").strip()
        if not rid:
            raise RuntimeError("room_id is empty")
        if "@" in rid:
            raise RuntimeError(f"room_id must not contain domain suffix: {rid}")
        room = jid_pb2.JID()
        room.app_key = self.appkey
        room.name = rid
        room.domain = "conference.easemob.com"
        return room

    def _group_jid(self, group_id: str) -> jid_pb2.JID:
        gid = str(group_id or "").strip()
        if not gid:
            raise RuntimeError("group_id is empty")
        if "@" in gid:
            raise RuntimeError(f"group_id must not contain domain suffix: {gid}")
        group = jid_pb2.JID()
        group.app_key = self.appkey
        group.name = gid
        group.domain = "conference.easemob.com"
        return group

    def _chat_from_jid(self) -> jid_pb2.JID:
        """对齐参考实现：消息体 from 不带 client_resource。"""
        j = jid_pb2.JID()
        j.app_key = self.appkey
        j.name = self.current_username
        j.domain = "easemob.com"
        return j

    def join_chatroom(self, room_id: str, timeout: float = 10.0, strict_response: bool = False) -> bool:
        if not self.is_logged_in:
            raise RuntimeError("not logged in")
        self.last_muc_error_code = None
        self.last_muc_error_name = None
        self.last_muc_reason = None

        room_jid = self._chatroom_jid(room_id)
        muc = mucbody_pb2.MUCBody()
        muc.muc_id.CopyFrom(room_jid)
        muc.operation = mucbody_pb2.MUCBody.Operation.JOIN
        muc.is_chatroom = True
        # 对齐参考实现：MUCBody.from 仅带 name。
        muc_from = getattr(muc, "from")
        muc_from.name = self.current_username

        meta_id = int(time.time() * 1000)
        meta = msync_pb2.Meta()
        meta.id = meta_id
        meta.timestamp = meta_id
        meta.ns = msync_pb2.Meta.NameSpace.MUC
        # 对齐参考实现：Meta.from 带 app_key/name/domain（不带 client_resource）。
        meta_from = getattr(meta, "from")
        meta_from.app_key = self.appkey
        meta_from.name = self.current_username
        meta_from.domain = "easemob.com"
        # 对齐参考实现：MUC JOIN 的外层 Meta.to 仅带 MUC 服务域名，聊天室 ID 在 MUCBody.muc_id。
        meta_to = getattr(meta, "to")
        meta_to.domain = "conference.easemob.com"
        meta.payload = muc.SerializeToString()

        ul = msync_pb2.CommSyncUL()
        ul.meta.CopyFrom(meta)

        if strict_response:
            with self._muc_wait_lock:
                self._muc_wait_event.clear()
                self._muc_wait_operation = "JOIN"
                self._muc_wait_room_id = room_jid.name
                self._muc_wait_meta_id = meta_id
                self._muc_wait_result = None
                self._muc_wait_error = None

        ms = msync_pb2.MSync()
        ms.version = msync_pb2.MSync.MSYNC_V1
        ms.command = msync_pb2.MSync.SYNC
        ms.guid.CopyFrom(self._current_jid())
        ms.payload = ul.SerializeToString()
        self._send_packet(ms)

        # 与 msync-auto-test 的实现保持一致：JOIN 默认异步发送即视为成功。
        # 若调用方需要严格校验服务端状态，可传 strict_response=True。
        if not strict_response:
            self.last_muc_error_code = 0
            self.last_muc_error_name = "OK_ASYNC"
            self.last_muc_reason = "join request sent"
            return True

        if self._rx_thread and self._rx_thread.is_alive():
            if self._muc_wait_event.wait(timeout=timeout):
                with self._muc_wait_lock:
                    result = bool(self._muc_wait_result)
                self._clear_muc_wait_state()
                return result
            self._clear_muc_wait_state()
            self.last_muc_error_code = -1
            self.last_muc_error_name = "TIMEOUT"
            self.last_muc_reason = f"no JOIN response within {timeout}s"
            return False

        deadline = time.time() + timeout
        while time.time() < deadline:
            packet = self._recv_packet(timeout=max(0.001, deadline - time.time()))
            if packet is None:
                continue
            if packet.command != msync_pb2.MSync.SYNC:
                continue
            try:
                dl = msync_pb2.CommSyncDL()
                dl.ParseFromString(packet.payload)
            except Exception:
                continue

            # 优先使用 meta_id 对应的状态作为 JOIN 结果。
            if hasattr(dl, "meta_id") and dl.HasField("meta_id") and int(dl.meta_id) == meta_id:
                self._handle_muc_wait_ack(packet, dl)
                with self._muc_wait_lock:
                    result = bool(self._muc_wait_result)
                self._clear_muc_wait_state()
                return result

        self._clear_muc_wait_state()
        self.last_muc_error_code = -1
        self.last_muc_error_name = "TIMEOUT"
        self.last_muc_reason = f"no JOIN response within {timeout}s"
        return False

    def send_chatroom_message(self, room_id: str, content_text: str) -> int:
        if not self.is_logged_in:
            raise RuntimeError("not logged in")
        msg_id = int(time.time() * 1000)

        room_jid = self._chatroom_jid(room_id)

        body = messagebody_pb2.MessageBody()
        body.type = messagebody_pb2.MessageBody.Type.CHATROOM

        j_from = self._chat_from_jid()
        getattr(body, "from").CopyFrom(j_from)
        body.to.CopyFrom(room_jid)

        ct = body.contents.add()
        ct.type = messagebody_pb2.MessageBody.Content.Type.TEXT
        ct.text = content_text

        meta = msync_pb2.Meta()
        meta.id = msg_id
        meta.timestamp = msg_id
        meta.ns = msync_pb2.Meta.NameSpace.CHAT
        getattr(meta, "from").CopyFrom(j_from)
        meta.to.CopyFrom(room_jid)
        meta.payload = body.SerializeToString()

        ul = msync_pb2.CommSyncUL()
        ul.meta.CopyFrom(meta)

        ms = msync_pb2.MSync()
        ms.version = msync_pb2.MSync.MSYNC_V1
        ms.command = msync_pb2.MSync.SYNC
        ms.guid.CopyFrom(self._current_jid())
        ms.payload = ul.SerializeToString()

        self._pending[msg_id] = time.time() * 1000.0
        self._send_packet(ms)
        self._emit_message_sent(msg_id, room_id, "chatroom")
        return msg_id

    def send_group_message(self, group_id: str, content_text: str) -> int:
        if not self.is_logged_in:
            raise RuntimeError("not logged in")
        msg_id = int(time.time() * 1000)

        group_jid = self._group_jid(group_id)

        body = messagebody_pb2.MessageBody()
        body.type = messagebody_pb2.MessageBody.Type.GROUPCHAT

        j_from = self._chat_from_jid()
        getattr(body, "from").CopyFrom(j_from)
        body.to.CopyFrom(group_jid)

        ct = body.contents.add()
        ct.type = messagebody_pb2.MessageBody.Content.Type.TEXT
        ct.text = content_text

        meta = msync_pb2.Meta()
        meta.id = msg_id
        meta.timestamp = msg_id
        meta.ns = msync_pb2.Meta.NameSpace.CHAT
        getattr(meta, "from").CopyFrom(j_from)
        meta.to.CopyFrom(group_jid)
        meta.payload = body.SerializeToString()

        ul = msync_pb2.CommSyncUL()
        ul.meta.CopyFrom(meta)

        ms = msync_pb2.MSync()
        ms.version = msync_pb2.MSync.MSYNC_V1
        ms.command = msync_pb2.MSync.SYNC
        ms.guid.CopyFrom(self._current_jid())
        ms.payload = ul.SerializeToString()

        self._pending[msg_id] = time.time() * 1000.0
        self._send_packet(ms)
        self._emit_message_sent(msg_id, group_id, "groupchat")
        return msg_id

    def send_chatroom_custom_message(
        self,
        room_id: str,
        custom_event: str,
        custom_exts: dict[str, str] | None = None,
    ) -> int:
        """发送聊天室自定义消息（CHATROOM + Content.CUSTOM）。"""
        if not self.is_logged_in:
            raise RuntimeError("not logged in")
        msg_id = int(time.time() * 1000)

        room_jid = self._chatroom_jid(room_id)
        body = messagebody_pb2.MessageBody()
        body.type = messagebody_pb2.MessageBody.Type.CHATROOM

        j_from = self._chat_from_jid()
        getattr(body, "from").CopyFrom(j_from)
        body.to.CopyFrom(room_jid)

        ct = body.contents.add()
        ct.type = messagebody_pb2.MessageBody.Content.Type.CUSTOM
        ct.customEvent = str(custom_event or "")

        if custom_exts:
            for k, v in custom_exts.items():
                kv = keyvalue_pb2.KeyValue()
                kv.key = str(k)
                kv.type = keyvalue_pb2.KeyValue.ValueType.STRING
                kv.string_value = str(v)
                ct.customExts.append(kv)

        meta = msync_pb2.Meta()
        meta.id = msg_id
        meta.timestamp = msg_id
        meta.ns = msync_pb2.Meta.NameSpace.CHAT
        getattr(meta, "from").CopyFrom(j_from)
        meta.to.CopyFrom(room_jid)
        meta.payload = body.SerializeToString()

        ul = msync_pb2.CommSyncUL()
        ul.meta.CopyFrom(meta)

        ms = msync_pb2.MSync()
        ms.version = msync_pb2.MSync.MSYNC_V1
        ms.command = msync_pb2.MSync.SYNC
        ms.guid.CopyFrom(self._current_jid())
        ms.payload = ul.SerializeToString()

        self._pending[msg_id] = time.time() * 1000.0
        self._send_packet(ms)
        self._emit_message_sent(msg_id, room_id, "chatroom_custom")
        return msg_id

    # --------------- media (IMAGE / VOICE) ---------------
    @staticmethod
    def _fill_image_content(
        ct,
        *,
        remote_path: str,
        secret_key: str,
        file_length: int,
        display_name: str = "",
        width: int = 0,
        height: int = 0,
        thumbnail_remote_path: str = "",
        thumbnail_secret_key: str = "",
        thumbnail_display_name: str = "",
        thumbnail_file_length: int = 0,
        thumbnail_width: int = 0,
        thumbnail_height: int = 0,
    ) -> None:
        ct.type = messagebody_pb2.MessageBody.Content.Type.IMAGE
        ct.remotePath = str(remote_path or "")
        ct.secretKey = str(secret_key or "")
        ct.fileLength = int(file_length or 0)
        if display_name:
            ct.displayName = str(display_name)
        if width > 0 or height > 0:
            ct.size.width = int(width or 0)
            ct.size.height = int(height or 0)
        thumb_path = thumbnail_remote_path or remote_path
        thumb_secret = thumbnail_secret_key or secret_key
        if thumb_path:
            ct.thumbnailRemotePath = str(thumb_path)
        if thumb_secret:
            ct.thumbnailSecretKey = str(thumb_secret)
        if thumbnail_display_name or display_name:
            ct.thumbnailDisplayName = str(thumbnail_display_name or display_name)
        if thumbnail_file_length or file_length:
            ct.thumbnailFileLength = int(thumbnail_file_length or file_length or 0)
        tw = thumbnail_width or width
        th = thumbnail_height or height
        if tw > 0 or th > 0:
            ct.thumbnailSize.width = int(tw or 0)
            ct.thumbnailSize.height = int(th or 0)

    @staticmethod
    def _fill_voice_content(
        ct,
        *,
        remote_path: str,
        secret_key: str,
        file_length: int,
        display_name: str = "",
        duration: int = 0,
    ) -> None:
        ct.type = messagebody_pb2.MessageBody.Content.Type.VOICE
        ct.remotePath = str(remote_path or "")
        ct.secretKey = str(secret_key or "")
        ct.fileLength = int(file_length or 0)
        if display_name:
            ct.displayName = str(display_name)
        if duration:
            ct.duration = int(duration)

    def _send_body_meta(
        self,
        *,
        body: messagebody_pb2.MessageBody,
        to_jid: jid_pb2.JID,
        kind: str,
        target: str,
        single_chat: bool = False,
    ) -> int:
        if not self.is_logged_in:
            raise RuntimeError("not logged in")
        msg_id = int(time.time() * 1000)

        if single_chat:
            j_from = jid_pb2.JID()
            j_from.app_key = self.appkey
            j_from.name = self.current_username
            j_from.domain = "easemob.com"
            j_from.client_resource = self.client_resource
        else:
            j_from = self._chat_from_jid()
        getattr(body, "from").CopyFrom(j_from)
        body.to.CopyFrom(to_jid)

        meta = msync_pb2.Meta()
        meta.id = msg_id
        meta.timestamp = msg_id
        meta.ns = msync_pb2.Meta.NameSpace.CHAT
        if not single_chat:
            getattr(meta, "from").CopyFrom(j_from)
        meta.to.CopyFrom(to_jid)
        meta.payload = body.SerializeToString()

        ul = msync_pb2.CommSyncUL()
        ul.meta.CopyFrom(meta)

        ms = msync_pb2.MSync()
        ms.version = msync_pb2.MSync.MSYNC_V1
        ms.command = msync_pb2.MSync.SYNC
        if single_chat:
            ms.guid.CopyFrom(j_from)
        else:
            ms.guid.CopyFrom(self._current_jid())
        ms.payload = ul.SerializeToString()

        self._pending[msg_id] = time.time() * 1000.0
        self._send_packet(ms)
        self._emit_message_sent(msg_id, target, kind)
        return msg_id

    def send_image_message(
        self,
        to_username: str,
        *,
        remote_path: str,
        secret_key: str,
        file_length: int,
        display_name: str = "",
        width: int = 0,
        height: int = 0,
        thumbnail_remote_path: str = "",
        thumbnail_secret_key: str = "",
        thumbnail_display_name: str = "",
        thumbnail_file_length: int = 0,
        thumbnail_width: int = 0,
        thumbnail_height: int = 0,
    ) -> int:
        body = messagebody_pb2.MessageBody()
        body.type = messagebody_pb2.MessageBody.Type.CHAT
        j_to = jid_pb2.JID()
        j_to.app_key = self.appkey
        j_to.name = to_username
        j_to.domain = "easemob.com"
        ct = body.contents.add()
        self._fill_image_content(
            ct,
            remote_path=remote_path,
            secret_key=secret_key,
            file_length=file_length,
            display_name=display_name,
            width=width,
            height=height,
            thumbnail_remote_path=thumbnail_remote_path,
            thumbnail_secret_key=thumbnail_secret_key,
            thumbnail_display_name=thumbnail_display_name,
            thumbnail_file_length=thumbnail_file_length,
            thumbnail_width=thumbnail_width,
            thumbnail_height=thumbnail_height,
        )
        return self._send_body_meta(
            body=body, to_jid=j_to, kind="chat_image", target=to_username, single_chat=True
        )

    def send_voice_message(
        self,
        to_username: str,
        *,
        remote_path: str,
        secret_key: str,
        file_length: int,
        display_name: str = "",
        duration: int = 0,
    ) -> int:
        body = messagebody_pb2.MessageBody()
        body.type = messagebody_pb2.MessageBody.Type.CHAT
        j_to = jid_pb2.JID()
        j_to.app_key = self.appkey
        j_to.name = to_username
        j_to.domain = "easemob.com"
        ct = body.contents.add()
        self._fill_voice_content(
            ct,
            remote_path=remote_path,
            secret_key=secret_key,
            file_length=file_length,
            display_name=display_name,
            duration=duration,
        )
        return self._send_body_meta(
            body=body, to_jid=j_to, kind="chat_voice", target=to_username, single_chat=True
        )

    def send_group_image_message(
        self,
        group_id: str,
        *,
        remote_path: str,
        secret_key: str,
        file_length: int,
        display_name: str = "",
        width: int = 0,
        height: int = 0,
        thumbnail_remote_path: str = "",
        thumbnail_secret_key: str = "",
        thumbnail_display_name: str = "",
        thumbnail_file_length: int = 0,
        thumbnail_width: int = 0,
        thumbnail_height: int = 0,
    ) -> int:
        group_jid = self._group_jid(group_id)
        body = messagebody_pb2.MessageBody()
        body.type = messagebody_pb2.MessageBody.Type.GROUPCHAT
        ct = body.contents.add()
        self._fill_image_content(
            ct,
            remote_path=remote_path,
            secret_key=secret_key,
            file_length=file_length,
            display_name=display_name,
            width=width,
            height=height,
            thumbnail_remote_path=thumbnail_remote_path,
            thumbnail_secret_key=thumbnail_secret_key,
            thumbnail_display_name=thumbnail_display_name,
            thumbnail_file_length=thumbnail_file_length,
            thumbnail_width=thumbnail_width,
            thumbnail_height=thumbnail_height,
        )
        return self._send_body_meta(
            body=body, to_jid=group_jid, kind="groupchat_image", target=group_id
        )

    def send_group_voice_message(
        self,
        group_id: str,
        *,
        remote_path: str,
        secret_key: str,
        file_length: int,
        display_name: str = "",
        duration: int = 0,
    ) -> int:
        group_jid = self._group_jid(group_id)
        body = messagebody_pb2.MessageBody()
        body.type = messagebody_pb2.MessageBody.Type.GROUPCHAT
        ct = body.contents.add()
        self._fill_voice_content(
            ct,
            remote_path=remote_path,
            secret_key=secret_key,
            file_length=file_length,
            display_name=display_name,
            duration=duration,
        )
        return self._send_body_meta(
            body=body, to_jid=group_jid, kind="groupchat_voice", target=group_id
        )

    def send_chatroom_image_message(
        self,
        room_id: str,
        *,
        remote_path: str,
        secret_key: str,
        file_length: int,
        display_name: str = "",
        width: int = 0,
        height: int = 0,
        thumbnail_remote_path: str = "",
        thumbnail_secret_key: str = "",
        thumbnail_display_name: str = "",
        thumbnail_file_length: int = 0,
        thumbnail_width: int = 0,
        thumbnail_height: int = 0,
    ) -> int:
        room_jid = self._chatroom_jid(room_id)
        body = messagebody_pb2.MessageBody()
        body.type = messagebody_pb2.MessageBody.Type.CHATROOM
        ct = body.contents.add()
        self._fill_image_content(
            ct,
            remote_path=remote_path,
            secret_key=secret_key,
            file_length=file_length,
            display_name=display_name,
            width=width,
            height=height,
            thumbnail_remote_path=thumbnail_remote_path,
            thumbnail_secret_key=thumbnail_secret_key,
            thumbnail_display_name=thumbnail_display_name,
            thumbnail_file_length=thumbnail_file_length,
            thumbnail_width=thumbnail_width,
            thumbnail_height=thumbnail_height,
        )
        return self._send_body_meta(
            body=body, to_jid=room_jid, kind="chatroom_image", target=room_id
        )

    def send_chatroom_voice_message(
        self,
        room_id: str,
        *,
        remote_path: str,
        secret_key: str,
        file_length: int,
        display_name: str = "",
        duration: int = 0,
    ) -> int:
        room_jid = self._chatroom_jid(room_id)
        body = messagebody_pb2.MessageBody()
        body.type = messagebody_pb2.MessageBody.Type.CHATROOM
        ct = body.contents.add()
        self._fill_voice_content(
            ct,
            remote_path=remote_path,
            secret_key=secret_key,
            file_length=file_length,
            display_name=display_name,
            duration=duration,
        )
        return self._send_body_meta(
            body=body, to_jid=room_jid, kind="chatroom_voice", target=room_id
        )

    # --------------- receive loop ---------------
    def start_receiving(
        self,
        on_packet: Callable[[msync_pb2.MSync], None],
        emit_metrics: Optional[bool] = None,
        *,
        auto_sync_next_key: bool = True,
        emit_ack_metrics: Optional[bool] = None,
        emit_receive_metrics: Optional[bool] = None,
    ):
        """Start background loop and invoke callback for each parsed MSync packet.

        ``auto_sync_next_key`` is protocol behavior and should normally stay enabled.
        Metric switches only control local Locust callbacks and must not change ACK/SYNC flow.
        ``emit_metrics`` is kept for older callers and maps to both metric switches.
        """
        if self._rx_thread and self._rx_thread.is_alive():
            return
        if emit_metrics is not None:
            if emit_ack_metrics is None:
                emit_ack_metrics = bool(emit_metrics)
            if emit_receive_metrics is None:
                emit_receive_metrics = bool(emit_metrics)
        else:
            if emit_ack_metrics is None:
                emit_ack_metrics = True
            if emit_receive_metrics is None:
                emit_receive_metrics = True
        emit_ack_metrics = bool(emit_ack_metrics)
        emit_receive_metrics = bool(emit_receive_metrics)
        self._on_packet = on_packet
        self._rx_running = True

        def _loop():
            while self._rx_running and self.is_connected:
                msg = self._recv_packet(timeout=1.0)
                if msg is None:
                    if not self.is_connected:
                        break
                    continue
                try:
                    if self._on_packet:
                        self._on_packet(msg)
                    self._parse_and_emit(
                        msg,
                        auto_sync_next_key=auto_sync_next_key,
                        emit_ack_metrics=emit_ack_metrics,
                        emit_receive_metrics=emit_receive_metrics,
                    )
                except Exception:
                    pass
                if msg.command == msync_pb2.MSync.UNREAD:
                    try:
                        self._handle_unread_dl(msg.payload)
                    except Exception:
                        pass
                    continue
                if msg.command == msync_pb2.MSync.NOTICE:
                    try:
                        notice = msync_pb2.CommNotice()
                        notice.ParseFromString(msg.payload)
                        if not self._mark_notice_queue_syncing(notice.queue):
                            continue
                        self._send_sync_ul(notice.queue, 0)
                    except Exception:
                        try:
                            self._clear_notice_queue_syncing(notice.queue)
                        except Exception:
                            pass
                        pass
        self._rx_thread = threading.Thread(target=_loop, name="msync-recv", daemon=True)
        self._rx_thread.start()

    def stop_receiving(self):
        self._rx_running = False
        t = self._rx_thread
        if t and t.is_alive():
            t.join(timeout=1.0)
        self._rx_thread = None

    def _mark_disconnected(self, reason: str):
        if not self.is_connected and not self.is_logged_in:
            return
        self._rx_running = False
        self.is_connected = False
        self.is_logged_in = False
        self.logger.warning("DISCONNECTED user=%s reason=%s", getattr(self, "current_username", ""), reason)

        sock = self.socket
        self.socket = None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

        ws = self.ws
        self.ws = None
        if ws is not None:
            try:
                ws.close()
            except Exception:
                pass

        if self.on_disconnect:
            try:
                self.on_disconnect(reason)
            except Exception:
                pass

    # --------------- helpers ---------------
    def _current_jid(self) -> jid_pb2.JID:
        j = jid_pb2.JID()
        j.app_key = self.appkey
        j.name = getattr(self, "current_username", "")
        j.domain = "easemob.com"
        j.client_resource = self.client_resource
        return j

    def _emit_server_ack(self, meta_id: int, server_id: int):
        # 不在 ACK 阶段 pop，避免 end_to_end 取不到发送时间
        t0 = self._pending.get(meta_id, None)
        rt = (time.time() * 1000.0 - t0) if t0 else -1.0
        if self.on_server_ack:
            try:
                self.on_server_ack(meta_id, server_id, rt)
            except Exception:
                pass

    def _emit_delivery(self, meta_id: int, from_user: str, to_user: str, msg_ts_ms: Optional[int] = None):
        # delivery 仅用于事件计数，这里不再计算耗时；仍清理 pending 避免增长
        del msg_ts_ms
        self._pending.pop(meta_id, None)
        rt = 0.0
        if self.on_delivery:
            try:
                self.on_delivery(meta_id, from_user, to_user, rt)
            except Exception:
                pass

    def _parse_and_emit(
        self,
        ms: msync_pb2.MSync,
        *,
        auto_sync_next_key: bool = True,
        emit_ack_metrics: bool = True,
        emit_receive_metrics: bool = True,
    ):
        if ms.command != msync_pb2.MSync.SYNC:
            return
        # Parse DL payload
        try:
            dl = msync_pb2.CommSyncDL()
            dl.ParseFromString(ms.payload)
        except Exception:
            return

        try:
            if dl.HasField("queue") and getattr(dl, "is_last", False):
                self._clear_notice_queue_syncing(dl.queue)
        except Exception:
            pass

        metas = []
        try:
            if hasattr(dl, "metas"):
                metas = list(dl.metas)
            elif hasattr(dl, "meta") and dl.HasField("meta"):
                metas = [dl.meta]
        except Exception:
            metas = []

        queue_key = ""
        try:
            if dl.HasField("queue"):
                queue_key = self._queue_key(dl.queue)
        except Exception:
            queue_key = ""

        try:
            if self.on_sync_ql_received:
                next_key = int(dl.next_key) if dl.HasField("next_key") else 0
                self.on_sync_ql_received(queue_key, len(metas), next_key, bool(getattr(dl, "is_last", False)))
        except Exception:
            pass

        try:
            self._handle_muc_wait_ack(ms, dl)
        except Exception:
            pass

        if self.on_sync_ql_meta:
            for m in metas:
                try:
                    self.on_sync_ql_meta(queue_key, int(getattr(m, "id", 0) or 0), int(getattr(m, "ns", 0) or 0))
                except Exception:
                    continue

        try:
            if auto_sync_next_key and dl.HasField("next_key") and dl.next_key != 0 and dl.HasField("queue"):
                self._send_sync_ul(dl.queue, int(dl.next_key))
        except Exception:
            pass

        # Server ACK path (dl.meta_id + dl.server_id)
        try:
            if (
                emit_ack_metrics
                and hasattr(dl, "server_id")
                and hasattr(dl, "meta_id")
                and dl.HasField("server_id")
                and dl.HasField("meta_id")
            ):
                self._emit_server_ack(int(dl.meta_id), int(dl.server_id))
        except Exception:
            pass

        if not emit_receive_metrics:
            return

        for m in metas:
            try:
                if m.ns != msync_pb2.Meta.NameSpace.CHAT:
                    continue
                body = messagebody_pb2.MessageBody()
                body.ParseFromString(m.payload)
                # Extract basic fields
                from_user = getattr(body, "from").name if hasattr(body, "from") else ""
                to_user = body.to.name if hasattr(body, "to") else ""
                text = ""
                content_info = None
                try:
                    if body.contents:
                        c0 = body.contents[0]
                        if hasattr(c0, "text") and c0.HasField("text"):
                            text = c0.text
                        try:
                            from utils.media_message import content_info_from_proto

                            content_info = content_info_from_proto(c0)
                            if content_info and content_info.text:
                                text = content_info.text
                        except Exception:
                            content_info = None
                except Exception:
                    pass
                # message received callback (text-compatible)
                if self.on_message_received:
                    try:
                        self.on_message_received(from_user, to_user, text, int(m.id))
                    except Exception:
                        pass
                if self.on_content_received and content_info is not None:
                    try:
                        self.on_content_received(from_user, to_user, content_info, int(m.id))
                    except Exception:
                        pass
                # delivery latency metric
                ts = int(m.timestamp) if hasattr(m, "timestamp") else 0
                self._emit_delivery(int(m.id), from_user, to_user, ts)
            except Exception:
                continue
