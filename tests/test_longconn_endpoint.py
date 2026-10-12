from __future__ import annotations

from types import SimpleNamespace

import pytest

from loadtests.common.config_center import LoadtestConfigCenter
from loadtests.common.longconn_cli import require_configured_endpoint, resolve_longconn_transport


def _rest() -> SimpleNamespace:
    return SimpleNamespace(
        app_key="org#app",
        base="http://example",
        org="org",
        app="app",
        users_path_default="/users",
        token_url=lambda: "http://example/token",
        headers=lambda authorization=None: {"Authorization": authorization or ""},
    )


def _seed() -> dict:
    return {
        "user_prefix": "yc",
        "user_password": "pw",
        "user_pad": 0,
        "user_timeout_s": 1,
        "create_users_start": 1,
        "create_users_end": 2,
        "create_users_batch": 1,
        "friends_count": 1,
        "friends_owner": "yc1",
        "metadata_org": "org",
        "metadata_app": "app",
        "metadata_role": "user",
        "room_id": "room_1",
    }


def _center(*, scene_host: str = "", env_host: str = "", env_port: int | None = None) -> LoadtestConfigCenter:
    scene: dict = {"name": "singlechat-online-small", "type": "singlechat"}
    if scene_host:
        scene["host"] = scene_host
        scene["port"] = 4301
    loc_env = {
        "mode": "tcp",
        "use_ssl": False,
        "path": "/im",
    }
    if env_host:
        loc_env["host"] = env_host
    if env_port is not None:
        loc_env["port"] = env_port
    center = LoadtestConfigCenter.__new__(LoadtestConfigCenter)
    center.loc = {
        "scenes": [scene],
        "client_resource": "locust",
        "debug": False,
        "console_log": False,
        "enable_lz4_compression": False,
        "msync_compress_algorimth": 0,
    }
    center.loc_env = loc_env
    center.seed = _seed()
    center.rest = _rest()
    center.authorization = "Bearer test"
    center.cfg = {}
    return center


def test_scene_host_does_not_require_env_host() -> None:
    cfg = _center(scene_host="scene.example").singlechat()
    assert cfg.host == "scene.example"
    assert cfg.port == 4301


def test_missing_host_waits_for_cli_merge() -> None:
    cfg = _center().singlechat()
    assert cfg.host == ""
    assert cfg.port == 0

    host, port, mode, use_ssl, path = resolve_longconn_transport(
        SimpleNamespace(longconn_host="cli.example", longconn_port=4400, longconn_mode="tcp"),
        cfg,
    )
    assert (host, port, mode, use_ssl, path) == ("cli.example", 4400, "tcp", False, "/im")


def test_missing_host_without_cli_still_fails() -> None:
    cfg = _center().longconn()
    assert cfg.host == ""
    with pytest.raises(RuntimeError, match="longconn host is empty"):
        resolve_longconn_transport(SimpleNamespace(), cfg)
    with pytest.raises(RuntimeError, match="locust.host 缺失"):
        require_configured_endpoint(cfg.host, cfg.port)
