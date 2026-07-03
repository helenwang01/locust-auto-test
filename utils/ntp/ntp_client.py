from __future__ import annotations

import hashlib
import hmac
import socket
import struct
import time
from datetime import datetime, timezone

NTP_HEADER_SIZE = 48
KEY_ID_SIZE = 4
DIGEST_SIZE = 16
AUTH_PACKET_SIZE = NTP_HEADER_SIZE + KEY_ID_SIZE + DIGEST_SIZE
NTP_KEY_SIZE = 32
NTP_EPOCH_OFFSET = 2208988800
REFERENCE_ID_EMOB = b"EMOB"


def unix_to_ntp(unix_time: float) -> bytes:
    ntp_seconds = int(unix_time) + NTP_EPOCH_OFFSET
    fraction = int((unix_time % 1) * (2**32))
    return struct.pack("!II", ntp_seconds, fraction)


def ntp_to_unix(ntp_bytes: bytes) -> float:
    seconds, fraction = struct.unpack("!II", ntp_bytes)
    return (seconds - NTP_EPOCH_OFFSET) + fraction / (2**32)


def ntp_to_datetime(ntp_bytes: bytes) -> datetime:
    return datetime.fromtimestamp(ntp_to_unix(ntp_bytes), tz=timezone.utc)


def validate_key(ntp_key: bytes) -> bool:
    return isinstance(ntp_key, bytes) and len(ntp_key) == NTP_KEY_SIZE


def derive_key_id(ntp_key: bytes) -> bytes:
    return hashlib.sha256(ntp_key).digest()[:KEY_ID_SIZE]


def compute_digest(header: bytes, ntp_key: bytes) -> bytes:
    if len(header) != NTP_HEADER_SIZE:
        raise ValueError(f"header must be {NTP_HEADER_SIZE} bytes, got {len(header)}")
    return hmac.new(ntp_key, header, hashlib.sha256).digest()[:DIGEST_SIZE]


def append_auth(header: bytes, ntp_key: bytes) -> bytes:
    if len(header) != NTP_HEADER_SIZE:
        raise ValueError(f"header must be {NTP_HEADER_SIZE} bytes, got {len(header)}")
    return header + derive_key_id(ntp_key) + compute_digest(header, ntp_key)


def verify_auth(packet: bytes, ntp_key: bytes) -> tuple[bool, str | None]:
    if len(packet) != AUTH_PACKET_SIZE:
        return False, "invalid_packet_size"

    header = packet[:NTP_HEADER_SIZE]
    received_key_id = packet[NTP_HEADER_SIZE:NTP_HEADER_SIZE + KEY_ID_SIZE]
    received_digest = packet[NTP_HEADER_SIZE + KEY_ID_SIZE:]

    if not hmac.compare_digest(received_key_id, derive_key_id(ntp_key)):
        return False, "key_id_mismatch"
    if not hmac.compare_digest(received_digest, compute_digest(header, ntp_key)):
        return False, "digest_mismatch"
    return True, None


def build_client_request(ntp_key: bytes) -> bytes:
    first_byte = 0x23  # LI=0, VN=4, Mode=3
    transmit_ts = unix_to_ntp(time.time())
    header = struct.pack(
        "!BBBb ii I 8s 8s 8s 8s",
        first_byte,
        0,
        6,
        -20,
        0,
        0,
        0,
        b"\x00" * 8,
        b"\x00" * 8,
        b"\x00" * 8,
        transmit_ts,
    )
    return append_auth(header, ntp_key)


def parse_response(response: bytes) -> dict:
    if len(response) < NTP_HEADER_SIZE:
        return {"error": f"packet too short: {len(response)} bytes"}

    first_byte = response[0]
    li = (first_byte >> 6) & 0x03
    vn = (first_byte >> 3) & 0x07
    mode = first_byte & 0x07
    stratum = response[1]
    poll = response[2]
    precision = struct.unpack("!b", response[3:4])[0]
    root_delay = struct.unpack("!i", response[4:8])[0]
    root_dispersion = struct.unpack("!i", response[8:12])[0]
    reference_id = response[12:16]
    reference_ts = response[16:24]
    originate_ts = response[24:32]
    receive_ts = response[32:40]
    transmit_ts = response[40:48]

    result = {
        "li": li,
        "vn": vn,
        "mode": mode,
        "stratum": stratum,
        "poll": poll,
        "precision": precision,
        "root_delay": root_delay,
        "root_dispersion": root_dispersion,
        "reference_id": reference_id,
        "reference_id_text": reference_id.decode("ascii", errors="replace"),
        "reference_ts": reference_ts,
        "originate_ts": originate_ts,
        "receive_ts": receive_ts,
        "transmit_ts": transmit_ts,
        "reference_ts_unix": ntp_to_unix(reference_ts),
        "originate_ts_unix": ntp_to_unix(originate_ts),
        "t2_unix": ntp_to_unix(receive_ts),
        "t3_unix": ntp_to_unix(transmit_ts),
        "reference_ts_datetime_utc": ntp_to_datetime(reference_ts),
        "originate_ts_datetime_utc": ntp_to_datetime(originate_ts),
        "receive_ts_datetime_utc": ntp_to_datetime(receive_ts),
        "transmit_ts_datetime_utc": ntp_to_datetime(transmit_ts),
        "packet_size": len(response),
        "authenticated": len(response) == AUTH_PACKET_SIZE,
    }

    if len(response) == AUTH_PACKET_SIZE:
        result["key_id"] = response[NTP_HEADER_SIZE:NTP_HEADER_SIZE + KEY_ID_SIZE]
        result["digest"] = response[NTP_HEADER_SIZE + KEY_ID_SIZE:]

    return result


def ntp_exchange(host: str, port: int, ntp_key: bytes, timeout: float = 5.0) -> dict:
    request = build_client_request(ntp_key)
    t1 = time.time()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(request, (host, port))
        response_data, _ = sock.recvfrom(1024)
        t4 = time.time()
    except socket.timeout:
        return {"success": False, "error": "timeout", "host": host, "port": port}
    except Exception as exc:  # noqa: BLE001
        return {"success": False, "error": str(exc), "host": host, "port": port}
    finally:
        sock.close()

    ok, reason = verify_auth(response_data, ntp_key)
    if not ok:
        return {
            "success": False,
            "error": f"auth_verification_failed: {reason}",
            "packet_size": len(response_data),
            "host": host,
            "port": port,
        }

    parsed = parse_response(response_data)
    t2 = parsed["t2_unix"]
    t3 = parsed["t3_unix"]
    rtt = (t4 - t1) - (t3 - t2)
    offset = ((t2 - t1) + (t3 - t4)) / 2

    return {
        "success": True,
        "t1": t1,
        "t2": t2,
        "t3": t3,
        "t4": t4,
        "rtt_ms": rtt * 1000,
        "offset_ms": offset * 1000,
        "response": parsed,
        "host": host,
        "port": port,
    }


def ntp_check(host: str, port: int, ntp_key: bytes, timeout: float = 5.0) -> dict:
    if not validate_key(ntp_key):
        return {
            "success": False,
            "error": f"invalid key size: {len(ntp_key)} bytes, expected {NTP_KEY_SIZE}",
        }

    result = ntp_exchange(host, port, ntp_key, timeout)
    if result.get("success"):
        parsed = result["response"]
        result["checks"] = {
            "mode_is_server": parsed["mode"] == 4,
            "stratum_valid": parsed["stratum"] >= 1,
            "reference_id_emob": parsed["reference_id"] == REFERENCE_ID_EMOB,
            "packet_size_68": parsed["packet_size"] == AUTH_PACKET_SIZE,
            "authenticated": parsed["authenticated"],
            "timestamps_parsed": all(
                isinstance(parsed.get(name), float)
                for name in ("reference_ts_unix", "originate_ts_unix", "t2_unix", "t3_unix")
            ),
        }
    return result
