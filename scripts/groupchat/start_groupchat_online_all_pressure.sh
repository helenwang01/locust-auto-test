#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

WORKER_POD_COUNT="${WORKER_POD_COUNT:-6}"
WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD:-4}"
GROUPCHAT_EXPECT_WORKERS="${GROUPCHAT_EXPECT_WORKERS:-$((WORKER_POD_COUNT * WORKER_PROCESSES_PER_POD))}"

GROUPCHAT_GROUP_COUNT="${1:-${GROUPCHAT_GROUP_COUNT:-10}}"
GROUPCHAT_MEMBERS_PER_GROUP="${2:-${GROUPCHAT_MEMBERS_PER_GROUP:-100}}"
GROUPCHAT_RUN_TIME="${3:-${GROUPCHAT_RUN_TIME:-30m}}"
GROUPCHAT_SENDER_PER_GROUP="${4:-${GROUPCHAT_SENDER_PER_GROUP:-1}}"
GROUPCHAT_SENDER_RPS_MAX="${5:-${GROUPCHAT_SENDER_RPS_MAX:-4}}"
GROUPCHAT_SPAWN_RATE="${6:-${GROUPCHAT_SPAWN_RATE:-100}}"

GROUPCHAT_SENDER_RPS_START="${GROUPCHAT_SENDER_RPS_START:-1}"
GROUPCHAT_SENDER_RPS_STEP="${GROUPCHAT_SENDER_RPS_STEP:-1}"
GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S="${GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S:-300}"
GROUPCHAT_SENDER_RPS_SCHEDULE="${GROUPCHAT_SENDER_RPS_SCHEDULE:-}"
GROUPCHAT_SEND_SCHEDULE="${GROUPCHAT_SEND_SCHEDULE:-}"
GROUPCHAT_SEND_STEP_GROUPS="${GROUPCHAT_SEND_STEP_GROUPS:-0}"
GROUPCHAT_SEND_STEP_INTERVAL_S="${GROUPCHAT_SEND_STEP_INTERVAL_S:-300}"
GROUPCHAT_MESSAGE_BYTES="${GROUPCHAT_MESSAGE_BYTES:-80}"
GROUPCHAT_MESSAGE_PATTERN="${GROUPCHAT_MESSAGE_PATTERN:-random}"
GROUPCHAT_MESSAGE="${GROUPCHAT_MESSAGE:-}"
GROUPCHAT_ENABLE_LZ4="${GROUPCHAT_ENABLE_LZ4:-true}"
GROUPCHAT_DISABLE_LZ4="${GROUPCHAT_DISABLE_LZ4:-false}"
GROUPCHAT_GROUP_ID_SEED="${GROUPCHAT_GROUP_ID_SEED:-}"
GROUPCHAT_USER_START_INDEX="${GROUPCHAT_USER_START_INDEX:-}"
GROUPCHAT_CSV_PREFIX="${GROUPCHAT_CSV_PREFIX:-/tmp/logs/groupchat_online_all}"

LONGCONN_MODE="${LONGCONN_MODE:-}"
LONGCONN_HOST="${LONGCONN_HOST:-}"
LONGCONN_PORT="${LONGCONN_PORT:-}"
LONGCONN_PATH="${LONGCONN_PATH:-}"
LONGCONN_USE_SSL="${LONGCONN_USE_SSL:-}"
LONGCONN_NO_SSL="${LONGCONN_NO_SSL:-}"

usage() {
  cat <<EOF
Usage:
  $0 [GROUP_COUNT] [MEMBERS_PER_GROUP] [RUN_TIME] [SENDER_PER_GROUP] [SENDER_RPS_MAX] [SPAWN_RATE]

Examples:
  $0
  $0 10 100 30m 1 4
  GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S=60 $0 10 100 30m 1 4
  GROUPCHAT_SENDER_RPS_SCHEDULE=0:1,300:2,600:3,900:4 $0 10 100 30m 1 4
  GROUPCHAT_SEND_SCHEDULE=0:2 $0 10 100 30m 1 4
  GROUPCHAT_MESSAGE_BYTES=1024 GROUPCHAT_MESSAGE_PATTERN=random $0 10 100 30m 2 4
  LONGCONN_MODE=websocket LONGCONN_PATH=/im LONGCONN_NO_SSL=true $0 10 100 30m 1 4

Arguments:
  GROUP_COUNT        群数量
  MEMBERS_PER_GROUP  每群在线人数；本脚本固定全员在线
  RUN_TIME           压测时长，例如 30m、1h
  SENDER_PER_GROUP   每群发消息人数，必须 <= MEMBERS_PER_GROUP
  SENDER_RPS_MAX     每个发送者每秒发送条数上限；默认从 GROUPCHAT_SENDER_RPS_START 递增到该值
  SPAWN_RATE         Locust 拉起用户速率

Environment:
  WORKER_POD_COUNT=${WORKER_POD_COUNT}
  WORKER_PROCESSES_PER_POD=${WORKER_PROCESSES_PER_POD}
  GROUPCHAT_EXPECT_WORKERS=${GROUPCHAT_EXPECT_WORKERS}
  GROUPCHAT_SENDER_RPS_START=${GROUPCHAT_SENDER_RPS_START}
  GROUPCHAT_SENDER_RPS_STEP=${GROUPCHAT_SENDER_RPS_STEP}
  GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S=${GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S}
  GROUPCHAT_SENDER_RPS_SCHEDULE=${GROUPCHAT_SENDER_RPS_SCHEDULE:-<auto>}
  GROUPCHAT_SEND_SCHEDULE=${GROUPCHAT_SEND_SCHEDULE:-<all-groups>}
  GROUPCHAT_SEND_STEP_GROUPS=${GROUPCHAT_SEND_STEP_GROUPS}
  GROUPCHAT_SEND_STEP_INTERVAL_S=${GROUPCHAT_SEND_STEP_INTERVAL_S}
  GROUPCHAT_MESSAGE_BYTES=${GROUPCHAT_MESSAGE_BYTES}
  GROUPCHAT_MESSAGE_PATTERN=${GROUPCHAT_MESSAGE_PATTERN}
  GROUPCHAT_ENABLE_LZ4=${GROUPCHAT_ENABLE_LZ4}
  GROUPCHAT_DISABLE_LZ4=${GROUPCHAT_DISABLE_LZ4}
  LONGCONN_MODE=${LONGCONN_MODE:-<config>}  # tcp | websocket | ws | wss
  LONGCONN_HOST=${LONGCONN_HOST:-<config>}
  LONGCONN_PORT=${LONGCONN_PORT:-<config>}
  LONGCONN_PATH=${LONGCONN_PATH:-<config>}
  LONGCONN_USE_SSL=${LONGCONN_USE_SSL:-<config>}
  LONGCONN_NO_SSL=${LONGCONN_NO_SSL:-false}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

is_enabled() {
  case "${1:-}" in
    1|true|TRUE|yes|YES|on|ON) return 0 ;;
    *) return 1 ;;
  esac
}

assert_uint_ge() {
  local name="$1"
  local value="$2"
  local min="$3"
  if ! [[ "$value" =~ ^[0-9]+$ ]] || [[ "$value" -lt "$min" ]]; then
    echo "[groupchat-online-all-run] ${name} must be an integer >= ${min}, current=${value}" >&2
    exit 1
  fi
}

assert_uint_ge "group_count" "$GROUPCHAT_GROUP_COUNT" 1
assert_uint_ge "members_per_group" "$GROUPCHAT_MEMBERS_PER_GROUP" 1
assert_uint_ge "sender_per_group" "$GROUPCHAT_SENDER_PER_GROUP" 1
assert_uint_ge "spawn_rate" "$GROUPCHAT_SPAWN_RATE" 1
assert_uint_ge "worker_pod_count" "$WORKER_POD_COUNT" 1
assert_uint_ge "worker_processes_per_pod" "$WORKER_PROCESSES_PER_POD" 1
assert_uint_ge "groupchat_expect_workers" "$GROUPCHAT_EXPECT_WORKERS" 1
if [[ "$GROUPCHAT_SENDER_PER_GROUP" -gt "$GROUPCHAT_MEMBERS_PER_GROUP" ]]; then
  echo "[groupchat-online-all-run] sender_per_group (${GROUPCHAT_SENDER_PER_GROUP}) must be <= members_per_group (${GROUPCHAT_MEMBERS_PER_GROUP})" >&2
  exit 1
fi
if ! awk -v v="$GROUPCHAT_SENDER_RPS_MAX" 'BEGIN { exit !(v > 0) }'; then
  echo "[groupchat-online-all-run] groupchat_sender_rps_max must be > 0, current=${GROUPCHAT_SENDER_RPS_MAX}" >&2
  exit 1
fi
if ! awk -v v="$GROUPCHAT_SENDER_RPS_START" 'BEGIN { exit !(v > 0) }'; then
  echo "[groupchat-online-all-run] groupchat_sender_rps_start must be > 0, current=${GROUPCHAT_SENDER_RPS_START}" >&2
  exit 1
fi
if ! awk -v v="$GROUPCHAT_SENDER_RPS_STEP" 'BEGIN { exit !(v > 0) }'; then
  echo "[groupchat-online-all-run] groupchat_sender_rps_step must be > 0, current=${GROUPCHAT_SENDER_RPS_STEP}" >&2
  exit 1
fi
if ! awk -v v="$GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S" 'BEGIN { exit !(v > 0) }'; then
  echo "[groupchat-online-all-run] groupchat_sender_rps_step_interval_s must be > 0, current=${GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S}" >&2
  exit 1
fi
if ! [[ "$GROUPCHAT_SEND_STEP_GROUPS" =~ ^[0-9]+$ ]]; then
  echo "[groupchat-online-all-run] groupchat_send_step_groups must be an integer >= 0, current=${GROUPCHAT_SEND_STEP_GROUPS}" >&2
  exit 1
fi
if ! awk -v v="$GROUPCHAT_SEND_STEP_INTERVAL_S" 'BEGIN { exit !(v > 0) }'; then
  echo "[groupchat-online-all-run] groupchat_send_step_interval_s must be > 0, current=${GROUPCHAT_SEND_STEP_INTERVAL_S}" >&2
  exit 1
fi
if ! [[ "${GROUPCHAT_MESSAGE_BYTES}" =~ ^[0-9]+$ ]]; then
  echo "[groupchat-online-all-run] groupchat_message_bytes must be an integer >= 0" >&2
  exit 1
fi
if [[ -n "${LONGCONN_MODE}" && "${LONGCONN_MODE}" != "tcp" && "${LONGCONN_MODE}" != "websocket" && "${LONGCONN_MODE}" != "ws" && "${LONGCONN_MODE}" != "wss" ]]; then
  echo "[groupchat-online-all-run] longconn_mode must be tcp, websocket, ws, or wss" >&2
  exit 1
fi
if [[ -n "${LONGCONN_PORT}" ]] && ! [[ "${LONGCONN_PORT}" =~ ^[0-9]+$ ]]; then
  echo "[groupchat-online-all-run] longconn_port must be an integer" >&2
  exit 1
fi

GROUPCHAT_USERS=$((GROUPCHAT_GROUP_COUNT * GROUPCHAT_MEMBERS_PER_GROUP))
GROUPCHAT_MSG_RPS="${GROUPCHAT_SENDER_RPS_MAX}"
USER_EXTRA_ARGS=()
if [[ "$#" -gt 6 ]]; then
  USER_EXTRA_ARGS=("${@:7}")
fi

build_sender_rps_schedule() {
  local start_rps="$1"
  local step_rps="$2"
  local max_rps="$3"
  local interval_s="$4"
  python3 - "$start_rps" "$step_rps" "$max_rps" "$interval_s" <<'PY'
import sys

start = float(sys.argv[1])
step = float(sys.argv[2])
max_rps = float(sys.argv[3])
interval = float(sys.argv[4])

points = []
current = start
offset = 0.0
while current < max_rps:
    points.append((offset, current))
    current += step
    offset += interval
points.append((offset, max_rps))

def fmt(value: float) -> str:
    return str(int(value)) if value.is_integer() else f"{value:.12g}"

print(",".join(f"{fmt(offset)}:{fmt(rps)}" for offset, rps in points))
PY
}

if [[ -z "$GROUPCHAT_SENDER_RPS_SCHEDULE" ]]; then
  GROUPCHAT_SENDER_RPS_SCHEDULE="$(build_sender_rps_schedule "$GROUPCHAT_SENDER_RPS_START" "$GROUPCHAT_SENDER_RPS_STEP" "$GROUPCHAT_SENDER_RPS_MAX" "$GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S")"
fi

ACTIVE_GROUPS_MAX="$(python3 - "$GROUPCHAT_GROUP_COUNT" "$GROUPCHAT_SEND_SCHEDULE" "$GROUPCHAT_SEND_STEP_GROUPS" <<'PY'
import sys

group_count = int(sys.argv[1])
schedule = sys.argv[2].strip()
step_groups = int(sys.argv[3])

if schedule:
    max_active = 0
    for item in schedule.split(","):
        part = item.strip()
        if not part:
            continue
        _offset, sep, count_raw = part.partition(":")
        if not sep:
            raise SystemExit(f"GROUPCHAT_SEND_SCHEDULE format error: {part}, expected seconds:groups")
        count = int(count_raw.strip())
        if count < 0 or count > group_count:
            raise SystemExit(f"GROUPCHAT_SEND_SCHEDULE groups must be 0..{group_count}, current={part}")
        max_active = max(max_active, count)
elif step_groups > 0:
    max_active = group_count
else:
    max_active = group_count

print(max_active)
PY
)"
ACTIVE_SENDERS=$((ACTIVE_GROUPS_MAX * GROUPCHAT_SENDER_PER_GROUP))

EXTRA_ARGS=(
  "--group-send-start-online-users" "${GROUPCHAT_USERS}"
  "--group-sender-rps-schedule" "${GROUPCHAT_SENDER_RPS_SCHEDULE}"
  "--group-message-bytes" "${GROUPCHAT_MESSAGE_BYTES}"
  "--group-message-pattern" "${GROUPCHAT_MESSAGE_PATTERN}"
)

if [[ -n "${GROUPCHAT_SEND_SCHEDULE}" ]]; then
  EXTRA_ARGS+=("--group-send-schedule" "${GROUPCHAT_SEND_SCHEDULE}")
else
  EXTRA_ARGS+=("--group-send-step-groups" "${GROUPCHAT_SEND_STEP_GROUPS}")
  EXTRA_ARGS+=("--group-send-step-interval-s" "${GROUPCHAT_SEND_STEP_INTERVAL_S}")
fi

if [[ -n "${GROUPCHAT_MESSAGE}" ]]; then
  EXTRA_ARGS+=("--group-message" "${GROUPCHAT_MESSAGE}")
fi
if [[ -n "${GROUPCHAT_GROUP_ID_SEED}" ]]; then
  EXTRA_ARGS+=("--group-id-seed" "${GROUPCHAT_GROUP_ID_SEED}")
fi
if [[ -n "${GROUPCHAT_USER_START_INDEX}" ]]; then
  EXTRA_ARGS+=("--user-start-index" "${GROUPCHAT_USER_START_INDEX}")
fi
if [[ -n "${LONGCONN_MODE}" ]]; then
  EXTRA_ARGS+=("--longconn-mode" "${LONGCONN_MODE}")
fi
if [[ -n "${LONGCONN_HOST}" ]]; then
  EXTRA_ARGS+=("--longconn-host" "${LONGCONN_HOST}")
fi
if [[ -n "${LONGCONN_PORT}" ]]; then
  EXTRA_ARGS+=("--longconn-port" "${LONGCONN_PORT}")
fi
if [[ -n "${LONGCONN_PATH}" ]]; then
  EXTRA_ARGS+=("--longconn-path" "${LONGCONN_PATH}")
fi
if is_enabled "$LONGCONN_USE_SSL"; then
  EXTRA_ARGS+=("--longconn-use-ssl")
fi
if is_enabled "$LONGCONN_NO_SSL"; then
  EXTRA_ARGS+=("--longconn-no-ssl")
fi
if is_enabled "$GROUPCHAT_ENABLE_LZ4"; then
  EXTRA_ARGS+=("--enable-lz4-compression")
fi
if is_enabled "$GROUPCHAT_DISABLE_LZ4"; then
  EXTRA_ARGS+=("--disable-lz4-compression")
fi
if [[ "${#USER_EXTRA_ARGS[@]}" -gt 0 ]]; then
  EXTRA_ARGS+=("${USER_EXTRA_ARGS[@]}")
fi

TOTAL_RPS_SCHEDULE="$(python3 - "$GROUPCHAT_SENDER_RPS_SCHEDULE" "$ACTIVE_SENDERS" <<'PY'
import sys

schedule = sys.argv[1]
active_senders = int(sys.argv[2])
parts = []
for item in schedule.split(","):
    if not item.strip():
        continue
    offset, _, rps = item.partition(":")
    parts.append(f"{offset}:{float(rps) * active_senders:g}")
print(",".join(parts))
PY
)"

echo "[groupchat-online-all-run] scenario=群组 ${GROUPCHAT_GROUP_COUNT} + VU ${GROUPCHAT_USERS} + ${GROUPCHAT_MESSAGE_BYTES} Bytes + sender_rps ${GROUPCHAT_SENDER_RPS_SCHEDULE//,/-} total_rps ${TOTAL_RPS_SCHEDULE//,/-} + ${GROUPCHAT_RUN_TIME}"
echo "[groupchat-online-all-run] all-online-before-send=true members_per_group=${GROUPCHAT_MEMBERS_PER_GROUP} active_groups_max=${ACTIVE_GROUPS_MAX} sender_per_group=${GROUPCHAT_SENDER_PER_GROUP} active_senders_max=${ACTIVE_SENDERS} per_sender_rps_at_max=${GROUPCHAT_MSG_RPS}"
echo "[groupchat-online-all-run] longconn mode=${LONGCONN_MODE:-<config>} host=${LONGCONN_HOST:-<config>} port=${LONGCONN_PORT:-<config>} path=${LONGCONN_PATH:-<config>} use_ssl=${LONGCONN_USE_SSL:-<config>} no_ssl=${LONGCONN_NO_SSL:-false}"

exec env \
  LOCUSTFILE="loadtests/longconn/locustfile_groupchat_online_all.py" \
  CSV_PREFIX="${GROUPCHAT_CSV_PREFIX}" \
  WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD}" \
  GROUPCHAT_INITIAL_USERS="${GROUPCHAT_USERS}" \
  "${SCRIPT_DIR}/start_groupchat_pressure.sh" \
  "${GROUPCHAT_USERS}" \
  "${GROUPCHAT_SPAWN_RATE}" \
  "${GROUPCHAT_RUN_TIME}" \
  "${GROUPCHAT_GROUP_COUNT}" \
  "${GROUPCHAT_MEMBERS_PER_GROUP}" \
  "1" \
  "${GROUPCHAT_SENDER_PER_GROUP}" \
  "${GROUPCHAT_MSG_RPS}" \
  "${GROUPCHAT_EXPECT_WORKERS}" \
  "${EXTRA_ARGS[@]}"
