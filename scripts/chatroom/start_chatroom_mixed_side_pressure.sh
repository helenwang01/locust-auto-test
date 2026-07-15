#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
WORKER_POD_PREFIX="${WORKER_POD_PREFIX:-shijian-jmeter-qa-sdb-64c-worker}"
SIDE_POD="${SIDE_POD:-${WORKER_POD_PREFIX}-5}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_chatroom_online.py}"

SIDE_APP_KEY="${SIDE_APP_KEY:-easemob-demo#sttestggggg12}"
SIDE_USERS="${SIDE_USERS:-306}"
SIDE_SPAWN_RATE="${SIDE_SPAWN_RATE:-100}"
SIDE_RUN_TIME="${SIDE_RUN_TIME:-10m}"
SIDE_ROOM_COUNT="${SIDE_ROOM_COUNT:-3}"
SIDE_USERS_PER_ROOM="${SIDE_USERS_PER_ROOM:-102}"
SIDE_SENDER_PER_ROOM="${SIDE_SENDER_PER_ROOM:-1}"
SIDE_ROOM_MSG_RPS="${SIDE_ROOM_MSG_RPS:-1}"
SIDE_CSV_PREFIX="${SIDE_CSV_PREFIX:-/tmp/logs/chatroom_mixed_side}"
SIDE_ROOM_SEED="${SIDE_ROOM_SEED:-}"
SIDE_USER_START_INDEX="${SIDE_USER_START_INDEX:-}"
SIDE_MODE="${SIDE_MODE:-websocket}"
SIDE_PORT="${SIDE_PORT:-4200}"
SIDE_PATH="${SIDE_PATH:-/websocket}"
SIDE_USE_SSL="${SIDE_USE_SSL:-false}"

CHATROOM_MESSAGE_TYPE="${CHATROOM_MESSAGE_TYPE:-text}"
CHATROOM_MESSAGE_MULTIPLIER="${CHATROOM_MESSAGE_MULTIPLIER:-200}"
CSV_FULL_HISTORY="${CSV_FULL_HISTORY:-true}"

usage() {
  cat <<EOF
Usage:
  $0

Side-only scenario:
  app_key: ${SIDE_APP_KEY}
  pod: ${SIDE_POD}
  transport: ${SIDE_MODE}://${SIDE_POD}:${SIDE_PORT}${SIDE_PATH} use_ssl=${SIDE_USE_SSL}
  rooms: ${SIDE_ROOM_COUNT}
  users_per_room: ${SIDE_USERS_PER_ROOM}
  qps: ${SIDE_SENDER_PER_ROOM} sender/room * ${SIDE_ROOM_MSG_RPS} msg/s
  room_seed: ${SIDE_ROOM_SEED:-<config data_seed.room_id>}
  user_start_index: ${SIDE_USER_START_INDEX:-1}

Environment overrides:
  SIDE_MODE=${SIDE_MODE}
  SIDE_PORT=${SIDE_PORT}
  SIDE_PATH=${SIDE_PATH}
  SIDE_USE_SSL=${SIDE_USE_SSL}
  SIDE_RUN_TIME=${SIDE_RUN_TIME}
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

run_exec() {
  local pod="$1"
  shift
  kubectl exec -n "$NS" "$pod" -- sh -lc "$*"
}

assert_no_existing_locust() {
  local pod="$1"
  local count
  count="$(kubectl exec -n "$NS" "$pod" -- sh -lc "pgrep -af '^/usr/local/bin/python[0-9.]* /usr/local/bin/locust' | wc -l")"
  if [[ "$count" -gt 0 ]]; then
    echo "[chatroom-mixed-side-run] existing locust process found in ${pod}; stop it before starting a new run" >&2
    kubectl exec -n "$NS" "$pod" -- sh -lc "pgrep -af '^/usr/local/bin/python[0-9.]* /usr/local/bin/locust'" >&2 || true
    exit 1
  fi
}

set_side_config() {
  local pod="$1"
  run_exec "$pod" "python3 -c 'from pathlib import Path
import sys
p = Path(\"/app/config/config.yaml\")
app_key, mode, port, path, use_ssl = sys.argv[1:6]
lines = p.read_text().splitlines()
out = []
in_rest = False
in_locust = False
in_tke = False
seen = {\"app_key\": False, \"mode\": False, \"port\": False, \"path\": False, \"use_ssl\": False}
for line in lines:
    stripped = line.strip()
    if line.startswith(\"rest:\"):
        in_rest = True
        in_locust = False
        in_tke = False
    elif line.startswith(\"locust:\"):
        in_locust = True
        in_rest = False
        in_tke = False
    elif line and not line.startswith(\" \") and not line.startswith(\"#\"):
        in_rest = False
        in_locust = False
        in_tke = False
    elif (in_rest or in_locust) and line.startswith(\"  tke:\"):
        in_tke = True
    elif (in_rest or in_locust) and in_tke and line.startswith(\"  \") and not line.startswith(\"    \") and stripped.endswith(\":\"):
        in_tke = False

    if in_rest and in_tke and line.lstrip().startswith(\"app_key:\"):
        prefix = line[:len(line) - len(line.lstrip())]
        comment = \"  #\" + line.split(\"#\", 1)[1] if \"#\" in line else \"\"
        line = f\"{prefix}app_key: {app_key}{comment}\"
        seen[\"app_key\"] = True
    elif in_locust and in_tke:
        key = stripped.split(\":\", 1)[0]
        prefix = line[:len(line) - len(line.lstrip())]
        comment = \"  #\" + line.split(\"#\", 1)[1] if \"#\" in line else \"\"
        if key == \"mode\":
            line = f\"{prefix}mode: {mode}{comment}\"
            seen[\"mode\"] = True
        elif key == \"port\":
            line = f\"{prefix}port: {port}{comment}\"
            seen[\"port\"] = True
        elif key == \"path\":
            line = f\"{prefix}path: {path}{comment}\"
            seen[\"path\"] = True
        elif key == \"use_ssl\":
            line = f\"{prefix}use_ssl: {use_ssl}{comment}\"
            seen[\"use_ssl\"] = True
    out.append(line)
missing = [k for k, v in seen.items() if not v]
if missing:
    raise SystemExit(\"config fields not found: \" + \",\".join(missing))
p.write_text(\"\\n\".join(out) + \"\\n\")' '${SIDE_APP_KEY}' '${SIDE_MODE}' '${SIDE_PORT}' '${SIDE_PATH}' '${SIDE_USE_SSL}'"
}

csv_args=("--csv" "$SIDE_CSV_PREFIX")
if is_enabled "$CSV_FULL_HISTORY"; then
  csv_args+=("--csv-full-history")
fi

side_scene_args=()
if [[ -n "${SIDE_ROOM_SEED}" ]]; then
  side_scene_args+=("--chatroom-room-seed" "${SIDE_ROOM_SEED}")
fi
if [[ -n "${SIDE_USER_START_INDEX}" ]]; then
  side_scene_args+=("--user-start-index" "${SIDE_USER_START_INDEX}")
fi

kubectl get pod -n "$NS" "$SIDE_POD" >/dev/null
assert_no_existing_locust "$SIDE_POD"

echo "[chatroom-mixed-side-run] set side config in ${SIDE_POD}: app_key=${SIDE_APP_KEY} mode=${SIDE_MODE} port=${SIDE_PORT} path=${SIDE_PATH} use_ssl=${SIDE_USE_SSL}"
set_side_config "$SIDE_POD"

echo "[chatroom-mixed-side-run] start side standalone scenario on ${SIDE_POD}"
run_exec "$SIDE_POD" "
  mkdir -p $(dirname "$SIDE_CSV_PREFIX")
  nohup locust -f ${LOCUSTFILE} \
    --headless \
    -u ${SIDE_USERS} \
    -r ${SIDE_SPAWN_RATE} \
    -t ${SIDE_RUN_TIME} \
    --worker-count 1 \
    --room-count ${SIDE_ROOM_COUNT} \
    --users-per-room ${SIDE_USERS_PER_ROOM} \
    --sender-per-room ${SIDE_SENDER_PER_ROOM} \
    --room-msg-rps ${SIDE_ROOM_MSG_RPS} \
    --chatroom-message-multiplier ${CHATROOM_MESSAGE_MULTIPLIER} \
    --chatroom-message-type ${CHATROOM_MESSAGE_TYPE} \
    ${side_scene_args[*]:-} \
    ${csv_args[*]} \
    > /tmp/chatroom-mixed-side.log 2>&1 < /dev/null &
  echo \$!
"
