#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_POD_PREFIX="${WORKER_POD_PREFIX:-shijian-jmeter-qa-sdb-64c-worker}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_chatroom_online.py}"
MASTER_CMD="${MASTER_CMD:-locust -f ${LOCUSTFILE} --master --headless}"
WORKER_CMD="${WORKER_CMD:-locust -f ${LOCUSTFILE} --worker --master-host=shijian-jmeter-qa-sdb-64c-master.shijiange-jmeter-qa.svc.cluster.local --master-port=5557}"
WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD:-4}"
CSV_PREFIX="${CSV_PREFIX:-/tmp/logs/chatroom}"
CSV_FULL_HISTORY="${CSV_FULL_HISTORY:-true}"
CHATROOM_MESSAGE_TYPE="${CHATROOM_MESSAGE_TYPE:-custom}"
CHATROOM_SEND_START_USERS_PER_ROOM="${CHATROOM_SEND_START_USERS_PER_ROOM:-}"
CHATROOM_SEND_STEP_USERS_PER_ROOM="${CHATROOM_SEND_STEP_USERS_PER_ROOM:-}"
CHATROOM_SEND_STEP_INTERVAL_S="${CHATROOM_SEND_STEP_INTERVAL_S:-}"

usage() {
  cat <<EOF
Usage:
  $0 [USERS] [SPAWN_RATE] [RUN_TIME] [ROOM_COUNT] [USERS_PER_ROOM] [SENDER_PER_ROOM] [ROOM_MSG_RPS] [EXPECT_WORKERS] [MESSAGE_MULTIPLIER] [EXTRA_ARGS]

Examples:
  $0
  $0 10000 200 10m 20 500 2 5 4 1
  CHATROOM_MESSAGE_TYPE=text $0 3000 100 1h 600 5 5 1 24
  $0 3000 100 1h 600 5 5 1 24 --chatroom-message-type text
  $0 100000 100 40m 1 100000 10 2 24 --chatroom-message-bytes 1024 --chatroom-message-pattern formal --enable-lz4-compression

Environment:
  NS=${NS}
  MASTER_POD=${MASTER_POD}
  WORKER_PODS=${WORKER_PODS:-<auto: ${WORKER_POD_PREFIX}-0..N>}
  WORKER_POD_PREFIX=${WORKER_POD_PREFIX}
  LOCUSTFILE=${LOCUSTFILE}
  MASTER_CMD=${MASTER_CMD}
  WORKER_CMD=${WORKER_CMD}
  WORKER_PROCESSES_PER_POD=${WORKER_PROCESSES_PER_POD}
  CSV_PREFIX=${CSV_PREFIX}
  CSV_FULL_HISTORY=${CSV_FULL_HISTORY}
  CHATROOM_MESSAGE_MULTIPLIER=${CHATROOM_MESSAGE_MULTIPLIER:-1}
  CHATROOM_MESSAGE_TYPE=${CHATROOM_MESSAGE_TYPE}
  CHATROOM_SEND_START_USERS_PER_ROOM=${CHATROOM_SEND_START_USERS_PER_ROOM:-<default: SENDER_PER_ROOM, no ramp>}
  CHATROOM_SEND_STEP_USERS_PER_ROOM=${CHATROOM_SEND_STEP_USERS_PER_ROOM:-<unset>}
  CHATROOM_SEND_STEP_INTERVAL_S=${CHATROOM_SEND_STEP_INTERVAL_S:-<unset>}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

USERS="${1:-30000}"
SPAWN_RATE="${2:-100}"
RUN_TIME="${3:-20m}"
ROOM_COUNT="${4:-60}"
USERS_PER_ROOM="${5:-500}"
SENDER_PER_ROOM="${6:-2}"
ROOM_MSG_RPS="${7:-5}"
EXPECT_WORKERS="${8:-}"
MESSAGE_MULTIPLIER="${CHATROOM_MESSAGE_MULTIPLIER:-1}"
if [[ $# -ge 9 && "${9:-}" != --* ]]; then
  MESSAGE_MULTIPLIER="${9}"
  shift 9 || true
else
  shift $(( $# >= 8 ? 8 : $# )) || true
fi
EXTRA_ARGS=("$@")

for ((idx = 0; idx < ${#EXTRA_ARGS[@]}; idx++)); do
  case "${EXTRA_ARGS[$idx]}" in
    --chatroom-message-type)
      next_idx=$((idx + 1))
      if [[ "$next_idx" -ge "${#EXTRA_ARGS[@]}" ]]; then
        echo "[chatroom-run] --chatroom-message-type requires text or custom" >&2
        exit 1
      fi
      CHATROOM_MESSAGE_TYPE="${EXTRA_ARGS[$next_idx]}"
      ;;
    --chatroom-message-type=*)
      CHATROOM_MESSAGE_TYPE="${EXTRA_ARGS[$idx]#--chatroom-message-type=}"
      ;;
    --chatroom-send-start-users-per-room)
      next_idx=$((idx + 1))
      if [[ "$next_idx" -ge "${#EXTRA_ARGS[@]}" ]]; then
        echo "[chatroom-run] --chatroom-send-start-users-per-room requires an integer" >&2
        exit 1
      fi
      CHATROOM_SEND_START_USERS_PER_ROOM="${EXTRA_ARGS[$next_idx]}"
      ;;
    --chatroom-send-start-users-per-room=*)
      CHATROOM_SEND_START_USERS_PER_ROOM="${EXTRA_ARGS[$idx]#--chatroom-send-start-users-per-room=}"
      ;;
    --chatroom-send-step-users-per-room)
      next_idx=$((idx + 1))
      if [[ "$next_idx" -ge "${#EXTRA_ARGS[@]}" ]]; then
        echo "[chatroom-run] --chatroom-send-step-users-per-room requires an integer" >&2
        exit 1
      fi
      CHATROOM_SEND_STEP_USERS_PER_ROOM="${EXTRA_ARGS[$next_idx]}"
      ;;
    --chatroom-send-step-users-per-room=*)
      CHATROOM_SEND_STEP_USERS_PER_ROOM="${EXTRA_ARGS[$idx]#--chatroom-send-step-users-per-room=}"
      ;;
    --chatroom-send-step-interval-s)
      next_idx=$((idx + 1))
      if [[ "$next_idx" -ge "${#EXTRA_ARGS[@]}" ]]; then
        echo "[chatroom-run] --chatroom-send-step-interval-s requires seconds" >&2
        exit 1
      fi
      CHATROOM_SEND_STEP_INTERVAL_S="${EXTRA_ARGS[$next_idx]}"
      ;;
    --chatroom-send-step-interval-s=*)
      CHATROOM_SEND_STEP_INTERVAL_S="${EXTRA_ARGS[$idx]#--chatroom-send-step-interval-s=}"
      ;;
  esac
done

has_extra_arg() {
  local name="$1"
  local arg
  if [[ "${#EXTRA_ARGS[@]}" -eq 0 ]]; then
    return 1
  fi
  for arg in "${EXTRA_ARGS[@]}"; do
    if [[ "$arg" == "$name" || "$arg" == "$name="* ]]; then
      return 0
    fi
  done
  return 1
}

build_worker_pods() {
  local worker_pod_count="$1"
  local pods=()

  if [[ -n "${WORKER_PODS:-}" ]]; then
    # shellcheck disable=SC2206
    pods=(${WORKER_PODS})
  else
    local i=0
    while [[ "$i" -lt "$worker_pod_count" ]]; do
      pods+=("${WORKER_POD_PREFIX}-${i}")
      i=$((i + 1))
    done
  fi

  printf '%s\n' "${pods[@]}"
}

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
    echo "[chatroom-run] existing locust process found in ${pod}; stop it before starting a new run" >&2
    kubectl exec -n "$NS" "$pod" -- sh -lc "pgrep -af '^/usr/local/bin/python[0-9.]* /usr/local/bin/locust'" >&2 || true
    exit 1
  fi
}

if [[ "${WORKER_PROCESSES_PER_POD}" -lt 1 ]]; then
  echo "[chatroom-run] worker_processes_per_pod must be >= 1" >&2
  exit 1
fi
if ! [[ "${MESSAGE_MULTIPLIER}" =~ ^[0-9]+$ ]] || [[ "${MESSAGE_MULTIPLIER}" -lt 1 ]]; then
  echo "[chatroom-run] message_multiplier must be an integer >= 1" >&2
  exit 1
fi
if [[ "${CHATROOM_MESSAGE_TYPE}" != "text" && "${CHATROOM_MESSAGE_TYPE}" != "custom" ]]; then
  echo "[chatroom-run] chatroom_message_type must be text or custom" >&2
  exit 1
fi
if [[ -n "${CHATROOM_SEND_START_USERS_PER_ROOM}" ]]; then
  if ! [[ "${CHATROOM_SEND_START_USERS_PER_ROOM}" =~ ^[0-9]+$ ]] || [[ "${CHATROOM_SEND_START_USERS_PER_ROOM}" -lt 1 ]]; then
    echo "[chatroom-run] chatroom_send_start_users_per_room must be an integer >= 1" >&2
    exit 1
  fi
fi
if [[ -n "${CHATROOM_SEND_STEP_USERS_PER_ROOM}" ]]; then
  if ! [[ "${CHATROOM_SEND_STEP_USERS_PER_ROOM}" =~ ^[0-9]+$ ]] || [[ "${CHATROOM_SEND_STEP_USERS_PER_ROOM}" -lt 1 ]]; then
    echo "[chatroom-run] chatroom_send_step_users_per_room must be an integer >= 1" >&2
    exit 1
  fi
fi
if [[ -n "${CHATROOM_SEND_STEP_INTERVAL_S}" ]]; then
  if ! python3 - "${CHATROOM_SEND_STEP_INTERVAL_S}" <<'PY'
import sys
try:
    value = float(sys.argv[1])
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if value > 0 else 1)
PY
  then
    echo "[chatroom-run] chatroom_send_step_interval_s must be a number > 0" >&2
    exit 1
  fi
fi

build_send_schedule() {
  python3 - "$SENDER_PER_ROOM" "${CHATROOM_SEND_START_USERS_PER_ROOM:-$SENDER_PER_ROOM}" "${CHATROOM_SEND_STEP_USERS_PER_ROOM:-}" "${CHATROOM_SEND_STEP_INTERVAL_S:-}" <<'PY'
import sys

sender_per_room = int(sys.argv[1])
start_users = int(sys.argv[2])
step_users_raw = str(sys.argv[3] or "").strip()
step_interval_raw = str(sys.argv[4] or "").strip()

if start_users > sender_per_room:
    raise SystemExit("CHATROOM_SEND_START_USERS_PER_ROOM cannot exceed SENDER_PER_ROOM")
if not step_users_raw and not step_interval_raw:
    print(f"0:{sender_per_room}")
    raise SystemExit(0)
if not step_users_raw or not step_interval_raw:
    raise SystemExit("CHATROOM_SEND_STEP_USERS_PER_ROOM and CHATROOM_SEND_STEP_INTERVAL_S must be set together")

step_users = int(step_users_raw)
step_interval_s = float(step_interval_raw)
if step_users < 1:
    raise SystemExit("CHATROOM_SEND_STEP_USERS_PER_ROOM must be >= 1")
if step_interval_s <= 0:
    raise SystemExit("CHATROOM_SEND_STEP_INTERVAL_S must be > 0")

points = []
current = start_users
offset = 0.0
while current < sender_per_room:
    points.append((offset, current))
    current += step_users
    offset += step_interval_s
points.append((offset, sender_per_room))

def fmt(value: float) -> str:
    return str(int(value)) if value.is_integer() else str(value)

print(",".join(f"{fmt(offset)}:{count}" for offset, count in points))
PY
}

if [[ -z "${EXPECT_WORKERS}" ]]; then
  if [[ -z "${WORKER_PODS:-}" ]]; then
    echo "[chatroom-run] expect_workers is required when WORKER_PODS is not set" >&2
    exit 1
  fi
  # shellcheck disable=SC2206
  worker_pods_from_env=(${WORKER_PODS})
  worker_pod_count=${#worker_pods_from_env[@]}
  EXPECT_WORKERS=$((worker_pod_count * WORKER_PROCESSES_PER_POD))
else
  if (( EXPECT_WORKERS % WORKER_PROCESSES_PER_POD != 0 )); then
    echo "[chatroom-run] expect_workers (${EXPECT_WORKERS}) must be divisible by worker_processes_per_pod (${WORKER_PROCESSES_PER_POD}) when auto-building worker pods" >&2
    exit 1
  fi
  worker_pod_count=$((EXPECT_WORKERS / WORKER_PROCESSES_PER_POD))
fi
if [[ "${EXPECT_WORKERS}" -lt 1 ]]; then
  echo "[chatroom-run] expect_workers must be >= 1" >&2
  exit 1
fi

WORKER_POD_LIST=()
while IFS= read -r pod; do
  WORKER_POD_LIST+=("$pod")
done < <(build_worker_pods "$worker_pod_count")
if [[ "${#WORKER_POD_LIST[@]}" -lt 1 ]]; then
  echo "[chatroom-run] worker pod list is empty" >&2
  exit 1
fi
if (( ${#WORKER_POD_LIST[@]} * WORKER_PROCESSES_PER_POD != EXPECT_WORKERS )); then
  echo "[chatroom-run] worker pod count (${#WORKER_POD_LIST[@]}) * worker_processes_per_pod (${WORKER_PROCESSES_PER_POD}) must equal expect_workers (${EXPECT_WORKERS})" >&2
  exit 1
fi

LOCUST_USERS="${USERS}"
if (( USERS % EXPECT_WORKERS != 0 )); then
  LOCUST_USERS=$(( ((USERS + EXPECT_WORKERS - 1) / EXPECT_WORKERS) * EXPECT_WORKERS ))
fi

CSV_ARGS=("--csv" "$CSV_PREFIX")
if is_enabled "$CSV_FULL_HISTORY"; then
  CSV_ARGS+=("--csv-full-history")
fi
CSV_DIR="$(dirname "$CSV_PREFIX")"
SEND_SCHEDULE_LOG="<extra-arg>"

SCENE_ARGS=(
  "--room-count" "${ROOM_COUNT}"
  "--users-per-room" "${USERS_PER_ROOM}"
  "--sender-per-room" "${SENDER_PER_ROOM}"
  "--room-msg-rps" "${ROOM_MSG_RPS}"
  "--chatroom-message-multiplier" "${MESSAGE_MULTIPLIER}"
  "--chatroom-message-type" "${CHATROOM_MESSAGE_TYPE}"
)
if ! has_extra_arg "--chatroom-send-schedule"; then
  SEND_SCHEDULE_LOG="$(build_send_schedule)"
  SCENE_ARGS+=("--chatroom-send-schedule" "${SEND_SCHEDULE_LOG}")
fi

echo "[chatroom-run] master=${MASTER_POD}"
echo "[chatroom-run] workers=${WORKER_POD_LIST[*]}"
echo "[chatroom-run] users=${USERS} spawn_rate=${SPAWN_RATE} run_time=${RUN_TIME} rooms=${ROOM_COUNT} users_per_room=${USERS_PER_ROOM} sender_per_room=${SENDER_PER_ROOM} room_msg_rps=${ROOM_MSG_RPS} message_multiplier=${MESSAGE_MULTIPLIER} message_type=${CHATROOM_MESSAGE_TYPE} expect_workers=${EXPECT_WORKERS} worker_processes_per_pod=${WORKER_PROCESSES_PER_POD} worker_pods=${#WORKER_POD_LIST[@]}"
echo "[chatroom-run] send_schedule=${SEND_SCHEDULE_LOG}"
if [[ "${LOCUST_USERS}" != "${USERS}" ]]; then
  echo "[chatroom-run] locust_users=${LOCUST_USERS} effective_users=${USERS} surplus_users=$((LOCUST_USERS - USERS))"
fi
echo "[chatroom-run] locustfile=${LOCUSTFILE} csv_prefix=${CSV_PREFIX} csv_full_history=${CSV_FULL_HISTORY}"

assert_no_existing_locust "$MASTER_POD"
for pod in "${WORKER_POD_LIST[@]}"; do
  assert_no_existing_locust "$pod"
done

worker_pids=()
for pod in "${WORKER_POD_LIST[@]}"; do
  run_exec "$pod" "
    i=1
    while [ \"\$i\" -le \"${WORKER_PROCESSES_PER_POD}\" ]; do
      nohup ${WORKER_CMD} \
        --worker-count ${EXPECT_WORKERS} \
        ${SCENE_ARGS[*]} \
        ${EXTRA_ARGS[*]:-} \
        > /tmp/chatroom-worker-\$(hostname)-\${i}.log 2>&1 < /dev/null &
      i=\$((i + 1))
    done
  " &
  worker_pids+=($!)
done

wait "${worker_pids[@]}"

run_exec "$MASTER_POD" "
  mkdir -p ${CSV_DIR}
  nohup ${MASTER_CMD} \
    --expect-workers ${EXPECT_WORKERS} \
    --worker-count ${EXPECT_WORKERS} \
    -u ${LOCUST_USERS} \
    -r ${SPAWN_RATE} \
    -t ${RUN_TIME} \
    ${SCENE_ARGS[*]} \
    ${CSV_ARGS[*]} \
    ${EXTRA_ARGS[*]:-} \
    > /tmp/chatroom-master.log 2>&1 < /dev/null &
  echo \$!
"
