#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_POD_PREFIX="${WORKER_POD_PREFIX:-shijian-jmeter-qa-sdb-64c-worker}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_chatroom_online.py}"

MAIN_WORKER_PODS="${MAIN_WORKER_PODS:-${WORKER_POD_PREFIX}-0 ${WORKER_POD_PREFIX}-1 ${WORKER_POD_PREFIX}-2 ${WORKER_POD_PREFIX}-3 ${WORKER_POD_PREFIX}-4}"
MAIN_WORKER_PROCESSES_PER_POD="${MAIN_WORKER_PROCESSES_PER_POD:-${WORKER_PROCESSES_PER_POD:-4}}"
MAIN_EXPECT_WORKERS="${MAIN_EXPECT_WORKERS:-20}"
MAIN_USERS="${MAIN_USERS:-76000}"
MAIN_SPAWN_RATE="${MAIN_SPAWN_RATE:-100}"
MAIN_RUN_TIME="${MAIN_RUN_TIME:-${RUN_TIME:-72h}}"
MAIN_ROOM_COUNT="${MAIN_ROOM_COUNT:-2}"
MAIN_USERS_PER_ROOM="${MAIN_USERS_PER_ROOM:-38000}"
MAIN_SENDER_PER_ROOM="${MAIN_SENDER_PER_ROOM:-10}"
MAIN_ROOM_MSG_RPS="${MAIN_ROOM_MSG_RPS:-2}"
MAIN_CSV_PREFIX="${MAIN_CSV_PREFIX:-/tmp/logs/chatroom_mixed_main}"

SIDE_POD="${SIDE_POD:-${WORKER_POD_PREFIX}-5}"
SIDE_APP_KEY="${SIDE_APP_KEY:-easemob-demo#sttestggggg12}"
SIDE_USERS="${SIDE_USERS:-306}"
SIDE_SPAWN_RATE="${SIDE_SPAWN_RATE:-100}"
SIDE_RUN_TIME="${SIDE_RUN_TIME:-${RUN_TIME:-72h}}"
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
CHATROOM_MESSAGE_MULTIPLIER="${CHATROOM_MESSAGE_MULTIPLIER:-20}"
CSV_FULL_HISTORY="${CSV_FULL_HISTORY:-true}"

usage() {
  cat <<EOF
Usage:
  $0

Default mixed scenario:
  main: 100260423254379#wang, master + worker-0..4, 2 rooms * 38000 users,
        10 senders/room * 2 msg/s = 20 qps/room, 40 qps total
  side: ${SIDE_APP_KEY}, worker-5 standalone, websocket port 4200 path /websocket,
        3 rooms * 102 users,
        1 sender/room * 1 msg/s = 1 qps/room, 3 qps total
  message: text, hello * 20 = 100 chars

Common overrides:
  RUN_TIME=45m $0
  MAIN_WORKER_PODS="...-0 ...-1" MAIN_EXPECT_WORKERS=8 $0
  SIDE_POD=${WORKER_POD_PREFIX}-5 SIDE_APP_KEY=easemob-demo#sttestggggg12 $0

Environment:
  NS=${NS}
  MASTER_POD=${MASTER_POD}
  LOCUSTFILE=${LOCUSTFILE}
  MAIN_WORKER_PODS=${MAIN_WORKER_PODS}
  MAIN_WORKER_PROCESSES_PER_POD=${MAIN_WORKER_PROCESSES_PER_POD}
  MAIN_EXPECT_WORKERS=${MAIN_EXPECT_WORKERS}
  MAIN_USERS=${MAIN_USERS}
  MAIN_SPAWN_RATE=${MAIN_SPAWN_RATE}
  MAIN_RUN_TIME=${MAIN_RUN_TIME}
  MAIN_ROOM_COUNT=${MAIN_ROOM_COUNT}
  MAIN_USERS_PER_ROOM=${MAIN_USERS_PER_ROOM}
  MAIN_SENDER_PER_ROOM=${MAIN_SENDER_PER_ROOM}
  MAIN_ROOM_MSG_RPS=${MAIN_ROOM_MSG_RPS}
  SIDE_POD=${SIDE_POD}
  SIDE_APP_KEY=${SIDE_APP_KEY}
  SIDE_USERS=${SIDE_USERS}
  SIDE_SPAWN_RATE=${SIDE_SPAWN_RATE}
  SIDE_RUN_TIME=${SIDE_RUN_TIME}
  SIDE_ROOM_COUNT=${SIDE_ROOM_COUNT}
  SIDE_USERS_PER_ROOM=${SIDE_USERS_PER_ROOM}
  SIDE_SENDER_PER_ROOM=${SIDE_SENDER_PER_ROOM}
  SIDE_ROOM_MSG_RPS=${SIDE_ROOM_MSG_RPS}
  SIDE_ROOM_SEED=${SIDE_ROOM_SEED:-<config data_seed.room_id>}
  SIDE_USER_START_INDEX=${SIDE_USER_START_INDEX:-1}
  SIDE_MODE=${SIDE_MODE}
  SIDE_PORT=${SIDE_PORT}
  SIDE_PATH=${SIDE_PATH}
  SIDE_USE_SSL=${SIDE_USE_SSL}
  CHATROOM_MESSAGE_TYPE=${CHATROOM_MESSAGE_TYPE}
  CHATROOM_MESSAGE_MULTIPLIER=${CHATROOM_MESSAGE_MULTIPLIER}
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

assert_pod_exists() {
  local pod="$1"
  kubectl get pod -n "$NS" "$pod" >/dev/null
}

assert_no_existing_locust() {
  local pod="$1"
  local count
  count="$(kubectl exec -n "$NS" "$pod" -- sh -lc "pgrep -af '^/usr/local/bin/python[0-9.]* /usr/local/bin/locust' | wc -l")"
  if [[ "$count" -gt 0 ]]; then
    echo "[chatroom-mixed-run] existing locust process found in ${pod}; stop it before starting a new run" >&2
    kubectl exec -n "$NS" "$pod" -- sh -lc "pgrep -af '^/usr/local/bin/python[0-9.]* /usr/local/bin/locust'" >&2 || true
    exit 1
  fi
}

set_tke_app_key() {
  local pod="$1"
  local app_key="$2"
  run_exec "$pod" "python3 -c 'from pathlib import Path
import sys
p = Path(\"/app/config/config.yaml\")
target = sys.argv[1]
lines = p.read_text().splitlines()
out = []
in_rest = False
in_tke = False
done = False
for line in lines:
    stripped = line.strip()
    if line.startswith(\"rest:\"):
        in_rest = True
        in_tke = False
    elif line and not line.startswith(\" \") and not line.startswith(\"#\"):
        in_rest = False
        in_tke = False
    elif in_rest and line.startswith(\"  tke:\"):
        in_tke = True
    elif in_rest and in_tke and line.startswith(\"  \") and not line.startswith(\"    \") and stripped.endswith(\":\"):
        in_tke = False
    if in_rest and in_tke and line.lstrip().startswith(\"app_key:\"):
        prefix = line[:len(line) - len(line.lstrip())]
        comment = \"  # 应用密钥\" if \"#\" in line else \"\"
        line = f\"{prefix}app_key: {target}{comment}\"
        done = True
    out.append(line)
if not done:
    raise SystemExit(\"rest.tke.app_key not found\")
p.write_text(\"\\n\".join(out) + \"\\n\")' '${app_key}'"
}

set_side_tke_locust() {
  local pod="$1"
  local mode="$2"
  local port="$3"
  local path="$4"
  local use_ssl="$5"
  run_exec "$pod" "python3 -c 'from pathlib import Path
import sys
p = Path(\"/app/config/config.yaml\")
mode, port, path, use_ssl = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
lines = p.read_text().splitlines()
out = []
in_locust = False
in_tke = False
seen = {\"mode\": False, \"port\": False, \"path\": False, \"use_ssl\": False}
for line in lines:
    stripped = line.strip()
    if line.startswith(\"locust:\"):
        in_locust = True
        in_tke = False
    elif line and not line.startswith(\" \") and not line.startswith(\"#\"):
        in_locust = False
        in_tke = False
    elif in_locust and line.startswith(\"  tke:\"):
        in_tke = True
    elif in_locust and in_tke and line.startswith(\"  \") and not line.startswith(\"    \") and stripped.endswith(\":\"):
        in_tke = False

    if in_locust and in_tke:
        key = stripped.split(\":\", 1)[0]
        prefix = line[:len(line) - len(line.lstrip())]
        comment = \"\"
        if \"#\" in line:
            comment = \"  #\" + line.split(\"#\", 1)[1]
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
    raise SystemExit(\"locust.tke fields not found: \" + \",\".join(missing))
p.write_text(\"\\n\".join(out) + \"\\n\")' '${mode}' '${port}' '${path}' '${use_ssl}'"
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

main_worker_pods=()
# shellcheck disable=SC2206
main_worker_pods=(${MAIN_WORKER_PODS})

if [[ "${#main_worker_pods[@]}" -lt 1 ]]; then
  echo "[chatroom-mixed-run] MAIN_WORKER_PODS is empty" >&2
  exit 1
fi
if (( ${#main_worker_pods[@]} * MAIN_WORKER_PROCESSES_PER_POD != MAIN_EXPECT_WORKERS )); then
  echo "[chatroom-mixed-run] MAIN_WORKER_PODS count (${#main_worker_pods[@]}) * MAIN_WORKER_PROCESSES_PER_POD (${MAIN_WORKER_PROCESSES_PER_POD}) must equal MAIN_EXPECT_WORKERS (${MAIN_EXPECT_WORKERS})" >&2
  exit 1
fi
if [[ "${CHATROOM_MESSAGE_TYPE}" != "text" && "${CHATROOM_MESSAGE_TYPE}" != "custom" ]]; then
  echo "[chatroom-mixed-run] CHATROOM_MESSAGE_TYPE must be text or custom" >&2
  exit 1
fi

assert_pod_exists "$MASTER_POD"
for pod in "${main_worker_pods[@]}"; do
  assert_pod_exists "$pod"
done
assert_pod_exists "$SIDE_POD"

assert_no_existing_locust "$MASTER_POD"
for pod in "${main_worker_pods[@]}"; do
  assert_no_existing_locust "$pod"
done
assert_no_existing_locust "$SIDE_POD"

echo "[chatroom-mixed-run] set side rest.tke.app_key in ${SIDE_POD}: ${SIDE_APP_KEY}"
set_tke_app_key "$SIDE_POD" "$SIDE_APP_KEY"
echo "[chatroom-mixed-run] set side locust.tke transport in ${SIDE_POD}: mode=${SIDE_MODE} port=${SIDE_PORT} path=${SIDE_PATH} use_ssl=${SIDE_USE_SSL}"
set_side_tke_locust "$SIDE_POD" "$SIDE_MODE" "$SIDE_PORT" "$SIDE_PATH" "$SIDE_USE_SSL"

echo "[chatroom-mixed-run] start main distributed scenario"
echo "[chatroom-mixed-run] main workers=${MAIN_WORKER_PODS}"
echo "[chatroom-mixed-run] main rooms=${MAIN_ROOM_COUNT} users_per_room=${MAIN_USERS_PER_ROOM} sender_per_room=${MAIN_SENDER_PER_ROOM} per_sender_msg_rps=${MAIN_ROOM_MSG_RPS} expected_qps_per_room=$((MAIN_SENDER_PER_ROOM * MAIN_ROOM_MSG_RPS))"
WORKER_PODS="${MAIN_WORKER_PODS}" \
WORKER_PROCESSES_PER_POD="${MAIN_WORKER_PROCESSES_PER_POD}" \
CSV_PREFIX="${MAIN_CSV_PREFIX}" \
CSV_FULL_HISTORY="${CSV_FULL_HISTORY}" \
CHATROOM_MESSAGE_MULTIPLIER="${CHATROOM_MESSAGE_MULTIPLIER}" \
CHATROOM_MESSAGE_TYPE="${CHATROOM_MESSAGE_TYPE}" \
"${SCRIPT_DIR}/start_chatroom_pressure.sh" \
  "${MAIN_USERS}" \
  "${MAIN_SPAWN_RATE}" \
  "${MAIN_RUN_TIME}" \
  "${MAIN_ROOM_COUNT}" \
  "${MAIN_USERS_PER_ROOM}" \
  "${MAIN_SENDER_PER_ROOM}" \
  "${MAIN_ROOM_MSG_RPS}" \
  "${MAIN_EXPECT_WORKERS}"

echo "[chatroom-mixed-run] start side standalone scenario on ${SIDE_POD}"
echo "[chatroom-mixed-run] side transport mode=${SIDE_MODE} port=${SIDE_PORT} path=${SIDE_PATH} use_ssl=${SIDE_USE_SSL}"
echo "[chatroom-mixed-run] side rooms=${SIDE_ROOM_COUNT} users_per_room=${SIDE_USERS_PER_ROOM} sender_per_room=${SIDE_SENDER_PER_ROOM} per_sender_msg_rps=${SIDE_ROOM_MSG_RPS} room_seed=${SIDE_ROOM_SEED:-<config>} user_start_index=${SIDE_USER_START_INDEX:-1} expected_qps_per_room=$((SIDE_SENDER_PER_ROOM * SIDE_ROOM_MSG_RPS))"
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
