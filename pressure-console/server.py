#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]
APP_DIR = Path(__file__).resolve().parent
LOG_DIR = APP_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)

RUNS: dict[str, dict[str, Any]] = {}
RUNS_LOCK = threading.Lock()

SAFE_TOKEN = re.compile(r"^[A-Za-z0-9_./:#,@+=-]+$")
RUN_TIME_RE = re.compile(r"^[0-9]+(?:[smh])?$")


def _bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _int(data: dict[str, Any], key: str, default: int, *, min_value: int = 0, max_value: int = 1_000_000) -> int:
    raw = data.get(key, default)
    try:
        value = int(raw)
    except Exception as exc:
        raise ValueError(f"{key} must be an integer") from exc
    if value < min_value or value > max_value:
        raise ValueError(f"{key} must be between {min_value} and {max_value}")
    return value


def _float(data: dict[str, Any], key: str, default: float, *, min_value: float = 0.0, max_value: float = 1_000_000.0) -> float:
    raw = data.get(key, default)
    try:
        value = float(raw)
    except Exception as exc:
        raise ValueError(f"{key} must be a number") from exc
    if value < min_value or value > max_value:
        raise ValueError(f"{key} must be between {min_value} and {max_value}")
    return value


def _text(data: dict[str, Any], key: str, default: str = "", *, pattern: re.Pattern[str] | None = SAFE_TOKEN) -> str:
    value = str(data.get(key, default) or "").strip()
    if pattern is not None and value and not pattern.match(value):
        raise ValueError(f"{key} contains unsupported characters")
    return value


def _run_time(data: dict[str, Any], key: str, default: str) -> str:
    value = _text(data, key, default, pattern=RUN_TIME_RE)
    if not value:
        raise ValueError(f"{key} is required")
    return value


def _fmt_rps(value: float) -> str:
    if abs(value - round(value)) < 0.000001:
        return str(int(round(value)))
    return str(round(value, 2))


def _common_env(data: dict[str, Any]) -> dict[str, str]:
    env = os.environ.copy()
    env["WORKER_PROCESSES_PER_POD"] = str(_int(data, "workerProcessesPerPod", 4, min_value=1, max_value=64))
    if _text(data, "namespace", ""):
        env["NS"] = _text(data, "namespace")
    if _text(data, "masterPod", ""):
        env["MASTER_POD"] = _text(data, "masterPod")
    if _text(data, "workerPodPrefix", ""):
        env["WORKER_POD_PREFIX"] = _text(data, "workerPodPrefix")
    if _text(data, "workerPods", "", pattern=re.compile(r"^[A-Za-z0-9_. -]+$")):
        env["WORKER_PODS"] = _text(data, "workerPods", pattern=re.compile(r"^[A-Za-z0-9_. -]+$"))
    return env


def _chatroom_command(data: dict[str, Any]) -> tuple[list[str], dict[str, str], str]:
    env = _common_env(data)
    env["CHATROOM_SEND_STEP_USERS"] = str(_int(data, "chatroomSendStepUsers", 100, min_value=1))
    env["CHATROOM_SEND_STEP_INTERVAL_S"] = str(_float(data, "chatroomSendStepIntervalS", 30.0, min_value=0.001))
    env["SENDER_MESSAGE_INTERVAL_S"] = str(_float(data, "senderMessageIntervalS", 1.0, min_value=0.001))
    env["CHATROOM_MESSAGE_BYTES"] = str(_int(data, "chatroomMessageBytes", 80, min_value=0))
    env["CHATROOM_ENABLE_LZ4"] = "true" if _bool(data.get("chatroomEnableLz4"), True) else "false"
    env["CHATROOM_DISABLE_LZ4"] = "true" if _bool(data.get("chatroomDisableLz4"), False) else "false"
    if _int(data, "chatroomFinalSenders", 0, min_value=0) > 0:
        env["CHATROOM_FINAL_SENDERS"] = str(_int(data, "chatroomFinalSenders", 0, min_value=1))
    if _text(data, "chatroomSendSchedule", "", pattern=re.compile(r"^[0-9smh:.,]+$")):
        env["CHATROOM_SEND_SCHEDULE"] = _text(data, "chatroomSendSchedule", pattern=re.compile(r"^[0-9smh:.,]+$"))
    env["ENABLE_ACK_METRICS"] = "true" if _bool(data.get("enableAckMetrics")) else "false"
    env["ENABLE_RECEIVE_METRICS"] = "true" if _bool(data.get("enableReceiveMetrics")) else "false"

    users = _int(data, "users", 3000, min_value=1)
    spawn_rate = _int(data, "spawnRate", 100, min_value=1)
    run_time = _run_time(data, "runTime", "30m")
    room_count = _int(data, "roomCount", 600, min_value=1)
    users_per_room = _int(data, "usersPerRoom", 5, min_value=1)
    sender_per_room = _int(data, "senderPerRoom", 2, min_value=1)
    room_msg_rps = _float(data, "roomMsgRps", 1.0, min_value=0.001)
    expect_workers = _int(data, "expectWorkers", 24, min_value=1)
    command = [
        "scripts/chatroom/start_chatroom_updated_pressure.sh",
        str(users),
        str(spawn_rate),
        run_time,
        str(room_count),
        str(users_per_room),
        str(sender_per_room),
        str(room_msg_rps),
        str(expect_workers),
    ]
    sender_interval_s = float(env["SENDER_MESSAGE_INTERVAL_S"])
    if "CHATROOM_SEND_SCHEDULE" in env:
        counts = [int(part.split(":", 1)[1]) for part in env["CHATROOM_SEND_SCHEDULE"].split(",") if ":" in part]
        start_senders = min(counts) if counts else int(env["CHATROOM_SEND_STEP_USERS"])
        final_senders = max(counts) if counts else users
    else:
        final_senders = int(env.get("CHATROOM_FINAL_SENDERS", users))
        start_senders = min(int(env["CHATROOM_SEND_STEP_USERS"]), final_senders)
    summary = (
        f"聊天室 {room_count} + {users} VU + {env['CHATROOM_MESSAGE_BYTES']} Bytes + "
        f"RPS {_fmt_rps(start_senders / sender_interval_s)}-{_fmt_rps(final_senders / sender_interval_s)} + {run_time}"
    )
    return command, env, summary


def _singlechat_command(data: dict[str, Any]) -> tuple[list[str], dict[str, str], str]:
    env = _common_env(data)
    env["SINGLECHAT_SEND_STEP_USERS"] = str(_int(data, "singlechatSendStepUsers", 100, min_value=1))
    env["SINGLECHAT_SEND_STEP_INTERVAL_S"] = str(_float(data, "singlechatSendStepIntervalS", 120.0, min_value=0.001))
    env["SINGLECHAT_MESSAGE_BYTES"] = str(_int(data, "singlechatMessageBytes", 80, min_value=0))
    env["SINGLECHAT_MESSAGE_PATTERN"] = _text(data, "singlechatMessagePattern", "random", pattern=re.compile(r"^(repeat|random)$"))
    env["SINGLECHAT_ENABLE_LZ4"] = "true" if _bool(data.get("singlechatEnableLz4"), True) else "false"
    env["SINGLECHAT_DISABLE_LZ4"] = "true" if _bool(data.get("singlechatDisableLz4"), False) else "false"
    env["ENABLE_ACK_METRICS"] = "true" if _bool(data.get("enableAckMetrics")) else "false"
    env["ENABLE_RECEIVE_METRICS"] = "true" if _bool(data.get("enableReceiveMetrics")) else "false"
    if _text(data, "longconnMode", "", pattern=re.compile(r"^(tcp|websocket|ws|wss)$")):
        env["LONGCONN_MODE"] = _text(data, "longconnMode", pattern=re.compile(r"^(tcp|websocket|ws|wss)$"))
    if _text(data, "longconnHost", ""):
        env["LONGCONN_HOST"] = _text(data, "longconnHost")
    if _int(data, "longconnPort", 0, min_value=0, max_value=65535) > 0:
        env["LONGCONN_PORT"] = str(_int(data, "longconnPort", 0, min_value=1, max_value=65535))

    users = _int(data, "users", 1000, min_value=1)
    spawn_rate = _int(data, "spawnRate", 50, min_value=1)
    run_time = _run_time(data, "runTime", "30m")
    expect_workers = _int(data, "expectWorkers", 24, min_value=1)
    message_interval_s = _float(data, "singlechatMessageIntervalS", 1.0, min_value=0.001)
    env["SINGLECHAT_MESSAGE_INTERVAL_S"] = str(message_interval_s)
    command = [
        "scripts/singlechat/start_singlechat_updated_pressure.sh",
        str(users),
        str(spawn_rate),
        run_time,
        str(expect_workers),
    ]
    start_senders = min(int(env["SINGLECHAT_SEND_STEP_USERS"]), users)
    summary = (
        f"单聊 + {users} VU + {env['SINGLECHAT_MESSAGE_BYTES']} Bytes + "
        f"RPS {_fmt_rps(start_senders / message_interval_s)}-{_fmt_rps(users / message_interval_s)} + {run_time}"
    )
    return command, env, summary


def _stop_command(kind: str, data: dict[str, Any]) -> tuple[list[str], dict[str, str]]:
    env = _common_env(data)
    expect_workers = str(_int(data, "expectWorkers", 24, min_value=1))
    if kind == "chatroom":
        return ["scripts/chatroom/stop_chatroom_updated_pressure.sh", expect_workers], env
    if kind == "singlechat":
        return ["scripts/singlechat/stop_singlechat_updated_pressure.sh", expect_workers], env
    raise ValueError("unsupported scenario")


def _spawn(kind: str, data: dict[str, Any]) -> dict[str, Any]:
    if kind == "chatroom":
        command, env, summary = _chatroom_command(data)
    elif kind == "singlechat":
        command, env, summary = _singlechat_command(data)
    else:
        raise ValueError("unsupported scenario")

    run_id = f"{kind}-{int(time.time())}"
    log_path = LOG_DIR / f"{run_id}.log"
    log_file = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        command,
        cwd=ROOT,
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    with RUNS_LOCK:
        RUNS[run_id] = {
            "id": run_id,
            "kind": kind,
            "pid": proc.pid,
            "startedAt": int(time.time()),
            "command": command,
            "summary": summary,
            "log": str(log_path),
            "process": proc,
        }
        run = RUNS[run_id]
    try:
        return_code = proc.wait(timeout=1.5)
    except subprocess.TimeoutExpired:
        return _public_run(run)
    log_file.close()
    log_tail = _tail(log_path)
    raise RuntimeError(f"启动失败，退出码 {return_code}\n{log_tail}")


def _public_run(run: dict[str, Any]) -> dict[str, Any]:
    proc = run.get("process")
    return {
        "id": run["id"],
        "kind": run["kind"],
        "pid": run["pid"],
        "startedAt": run["startedAt"],
        "running": proc.poll() is None if proc else False,
        "returnCode": proc.poll() if proc else None,
        "command": run["command"],
        "summary": run["summary"],
        "log": run["log"],
    }


def _list_runs() -> list[dict[str, Any]]:
    with RUNS_LOCK:
        return [_public_run(run) for run in sorted(RUNS.values(), key=lambda x: x["startedAt"], reverse=True)]


def _tail(path: Path, lines: int = 120) -> str:
    if not path.exists():
        return ""
    content = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(content[-lines:])


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, payload: Any, content_type: str = "application/json") -> None:
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        elif isinstance(payload, str):
            body = payload.encode("utf-8")
        else:
            body = bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/":
            self._send(200, (APP_DIR / "index.html").read_text(encoding="utf-8"), "text/html")
            return
        if parsed.path == "/app.js":
            self._send(200, (APP_DIR / "app.js").read_text(encoding="utf-8"), "application/javascript")
            return
        if parsed.path == "/styles.css":
            self._send(200, (APP_DIR / "styles.css").read_text(encoding="utf-8"), "text/css")
            return
        if parsed.path == "/api/runs":
            self._send(200, {"runs": _list_runs()})
            return
        if parsed.path.startswith("/api/runs/") and parsed.path.endswith("/log"):
            run_id = parsed.path.split("/")[3]
            with RUNS_LOCK:
                run = RUNS.get(run_id)
            if not run:
                self._send(404, {"error": "run not found"})
                return
            self._send(200, {"log": _tail(Path(run["log"]))})
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        try:
            parsed = urlparse(self.path)
            data = self._read_json()
            if parsed.path == "/api/start":
                kind = _text(data, "kind", "", pattern=re.compile(r"^(chatroom|singlechat)$"))
                self._send(200, {"run": _spawn(kind, data)})
                return
            if parsed.path == "/api/stop":
                kind = _text(data, "kind", "", pattern=re.compile(r"^(chatroom|singlechat)$"))
                command, env = _stop_command(kind, data)
                result = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True, timeout=120)
                self._send(200, {"returnCode": result.returncode, "stdout": result.stdout, "stderr": result.stderr})
                return
            if parsed.path.startswith("/api/runs/") and parsed.path.endswith("/terminate"):
                run_id = parsed.path.split("/")[3]
                with RUNS_LOCK:
                    run = RUNS.get(run_id)
                if not run:
                    self._send(404, {"error": "run not found"})
                    return
                proc = run["process"]
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGTERM)
                self._send(200, {"run": _public_run(run)})
                return
            self._send(404, {"error": "not found"})
        except Exception as exc:
            self._send(400, {"error": str(exc)})

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[pressure-console] {self.address_string()} {fmt % args}")


def main() -> None:
    host = os.environ.get("PRESSURE_CONSOLE_HOST", "127.0.0.1")
    port = int(os.environ.get("PRESSURE_CONSOLE_PORT", "8765"))
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"Pressure console: http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
