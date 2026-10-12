from __future__ import annotations

from typing import Any


def add_longconn_transport_args(parser) -> None:
    parser.add_argument("--longconn-mode", choices=("tcp", "websocket", "ws", "wss"), default=None)
    parser.add_argument("--longconn-host", type=str, default="")
    parser.add_argument("--longconn-port", type=int, default=None)
    parser.add_argument("--longconn-path", type=str, default="")
    parser.add_argument("--longconn-use-ssl", action="store_true")
    parser.add_argument("--longconn-no-ssl", action="store_true")


def require_configured_endpoint(host: str, port: int) -> None:
    """Fail when a script has no transport CLI and the config omitted host or port."""
    if not str(host or "").strip():
        raise RuntimeError("locust.host 缺失，且没有 CLI 覆盖")
    if int(port) < 1:
        raise RuntimeError("locust.port 缺失或非法，且没有 CLI 覆盖")


def resolve_longconn_transport(parsed: Any, lc: Any) -> tuple[str, str, int, bool, str]:
    mode_raw = str(getattr(parsed, "longconn_mode", "") or "").strip().lower()
    host_raw = str(getattr(parsed, "longconn_host", "") or "").strip()
    port_raw = getattr(parsed, "longconn_port", None)
    path_raw = str(getattr(parsed, "longconn_path", "") or "").strip()
    use_ssl_cli = bool(getattr(parsed, "longconn_use_ssl", False))
    no_ssl_cli = bool(getattr(parsed, "longconn_no_ssl", False))

    mode = mode_raw or str(lc.mode).strip().lower()
    if mode == "ws":
        mode = "websocket"
    elif mode == "wss":
        mode = "websocket"
        use_ssl_cli = True

    if mode not in ("tcp", "websocket"):
        raise RuntimeError("--longconn-mode must be tcp, websocket, ws, or wss")

    host = host_raw or str(lc.host).strip()
    if not host:
        raise RuntimeError("longconn host is empty")

    port = int(port_raw if port_raw is not None else lc.port)
    if port < 1:
        raise RuntimeError("--longconn-port must be >= 1")

    use_ssl = bool(lc.use_ssl)
    if use_ssl_cli:
        use_ssl = True
    if no_ssl_cli:
        use_ssl = False

    path = path_raw or str(lc.path or "")
    if mode == "websocket" and not path:
        path = "/websocket"

    return host, port, mode, use_ssl, path
