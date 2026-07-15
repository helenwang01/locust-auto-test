#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_POD_PREFIX="${WORKER_POD_PREFIX:-shijian-jmeter-qa-sdb-64c-worker}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_chatroom_updated.py}"
MASTER_HOST="${MASTER_HOST:-shijian-jmeter-qa-sdb-64c-master.shijiange-jmeter-qa.svc.cluster.local}"
MASTER_PORT="${MASTER_PORT:-5557}"
MASTER_CMD="${MASTER_CMD:-locust -f ${LOCUSTFILE} --master --headless}"
WORKER_CMD="${WORKER_CMD:-locust -f ${LOCUSTFILE} --worker --master-host=${MASTER_HOST} --master-port=${MASTER_PORT}}"
WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD:-2}"
CSV_PREFIX="${CSV_PREFIX:-/tmp/logs/chatroom_updated}"
CSV_FULL_HISTORY="${CSV_FULL_HISTORY:-true}"
ENABLE_ACK_METRICS="${ENABLE_ACK_METRICS:-false}"
ENABLE_RECEIVE_METRICS="${ENABLE_RECEIVE_METRICS:-false}"
CHATROOM_SEND_SCHEDULE="${CHATROOM_SEND_SCHEDULE:-0:10,600:15,1200:20}"
SENDER_MESSAGE_INTERVAL_S="${SENDER_MESSAGE_INTERVAL_S:-1.0}"
CHATROOM_MESSAGE_KB="${CHATROOM_MESSAGE_KB:-0}"

USERS="${1:-30000}"
SPAWN_RATE="${2:-100}"
RUN_TIME="${3:-20m}"
ROOM_COUNT="${4:-60}"
USERS_PER_ROOM="${5:-500}"
SENDER_PER_ROOM="${6:-2}"
ROOM_MSG_RPS="${7:-5}"
EXPECT_WORKERS="${8:-}"
shift $(( $# >= 8 ? 8 : $# )) || true
EXTRA_ARGS=("$@")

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

usage() {
  cat <<EOF
Usage:
  $0 [USERS] [SPAWN_RATE] [RUN_TIME] [ROOM_COUNT] [USERS_PER_ROOM] [SENDER_PER_ROOM] [ROOM_MSG_RPS] [EXPECT_WORKERS] [EXTRA_ARGS]

Examples:
  $0
  $0 10000 200 10m 20 500 2 5 4
  CSV_PREFIX=out/chatroom_text ENABLE_ACK_METRICS=true $0 30000 100 20m 60 500 2 5 12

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
  ENABLE_ACK_METRICS=${ENABLE_ACK_METRICS}
  ENABLE_RECEIVE_METRICS=${ENABLE_RECEIVE_METRICS}
  CHATROOM_SEND_SCHEDULE=${CHATROOM_SEND_SCHEDULE}
  SENDER_MESSAGE_INTERVAL_S=${SENDER_MESSAGE_INTERVAL_S}
  CHATROOM_MESSAGE_KB=${CHATROOM_MESSAGE_KB}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

run_exec() {
  local pod="$1"
  shift
  kubectl exec -n "$NS" "$pod" -- sh -lc "$*"
}

if [[ "${WORKER_PROCESSES_PER_POD}" -lt 1 ]]; then
  echo "[chatroom-updated-run] worker_processes_per_pod must be >= 1" >&2
  exit 1
fi

if [[ -z "${EXPECT_WORKERS}" ]]; then
  if [[ -z "${WORKER_PODS:-}" ]]; then
    echo "[chatroom-updated-run] expect_workers is required when WORKER_PODS is not set" >&2
    exit 1
  fi
  # shellcheck disable=SC2206
  worker_pods_from_env=(${WORKER_PODS})
  worker_pod_count=${#worker_pods_from_env[@]}
  EXPECT_WORKERS=$((worker_pod_count * WORKER_PROCESSES_PER_POD))
else
  if (( EXPECT_WORKERS % WORKER_PROCESSES_PER_POD != 0 )); then
    echo "[chatroom-updated-run] expect_workers (${EXPECT_WORKERS}) must be divisible by worker_processes_per_pod (${WORKER_PROCESSES_PER_POD}) when auto-building worker pods" >&2
    exit 1
  fi
  worker_pod_count=$((EXPECT_WORKERS / WORKER_PROCESSES_PER_POD))
fi
if [[ "${EXPECT_WORKERS}" -lt 1 ]]; then
  echo "[chatroom-updated-run] expect_workers must be >= 1" >&2
  exit 1
fi

WORKER_POD_LIST=()
while IFS= read -r pod; do
  WORKER_POD_LIST+=("$pod")
done < <(build_worker_pods "$worker_pod_count")
if [[ "${#WORKER_POD_LIST[@]}" -lt 1 ]]; then
  echo "[chatroom-updated-run] worker pod list is empty" >&2
  exit 1
fi
if (( ${#WORKER_POD_LIST[@]} * WORKER_PROCESSES_PER_POD != EXPECT_WORKERS )); then
  echo "[chatroom-updated-run] worker pod count (${#WORKER_POD_LIST[@]}) * worker_processes_per_pod (${WORKER_PROCESSES_PER_POD}) must equal expect_workers (${EXPECT_WORKERS})" >&2
  exit 1
fi

LOCUST_USERS="${USERS}"
if (( USERS % EXPECT_WORKERS != 0 )); then
  LOCUST_USERS=$(( ((USERS + EXPECT_WORKERS - 1) / EXPECT_WORKERS) * EXPECT_WORKERS ))
fi

RUNTIME_ARGS=()
if is_enabled "$ENABLE_ACK_METRICS"; then
  RUNTIME_ARGS+=("--enable-ack-metrics")
fi
if is_enabled "$ENABLE_RECEIVE_METRICS"; then
  RUNTIME_ARGS+=("--enable-receive-metrics")
fi
RUNTIME_ARGS+=("--chatroom-send-schedule" "${CHATROOM_SEND_SCHEDULE}")
RUNTIME_ARGS+=("--sender-message-interval-s" "${SENDER_MESSAGE_INTERVAL_S}")
RUNTIME_ARGS+=("--chatroom-message-kb" "${CHATROOM_MESSAGE_KB}")

SCENE_ARGS=(
  "--room-count" "${ROOM_COUNT}"
  "--users-per-room" "${USERS_PER_ROOM}"
  "--sender-per-room" "${SENDER_PER_ROOM}"
  "--room-msg-rps" "${ROOM_MSG_RPS}"
)

CSV_ARGS=("--csv" "$CSV_PREFIX")
if is_enabled "$CSV_FULL_HISTORY"; then
  CSV_ARGS+=("--csv-full-history")
fi
CSV_DIR="$(dirname "$CSV_PREFIX")"

echo "[chatroom-updated-run] master=${MASTER_POD}"
echo "[chatroom-updated-run] workers=${WORKER_POD_LIST[*]}"
echo "[chatroom-updated-run] users=${USERS} spawn_rate=${SPAWN_RATE} run_time=${RUN_TIME} rooms=${ROOM_COUNT} users_per_room=${USERS_PER_ROOM} sender_per_room=${SENDER_PER_ROOM} room_msg_rps=${ROOM_MSG_RPS} expect_workers=${EXPECT_WORKERS} worker_processes_per_pod=${WORKER_PROCESSES_PER_POD} worker_pods=${#WORKER_POD_LIST[@]}"
if [[ "${LOCUST_USERS}" != "${USERS}" ]]; then
  echo "[chatroom-updated-run] locust_users=${LOCUST_USERS} effective_users=${USERS} surplus_users=$((LOCUST_USERS - USERS))"
fi
echo "[chatroom-updated-run] locustfile=${LOCUSTFILE} csv_prefix=${CSV_PREFIX} ack_metrics=${ENABLE_ACK_METRICS} receive_metrics=${ENABLE_RECEIVE_METRICS} send_schedule=${CHATROOM_SEND_SCHEDULE} sender_interval_s=${SENDER_MESSAGE_INTERVAL_S} message_kb=${CHATROOM_MESSAGE_KB}"

worker_pids=()
for pod in "${WORKER_POD_LIST[@]}"; do
  run_exec "$pod" "
    i=1
    while [ \"\$i\" -le \"${WORKER_PROCESSES_PER_POD}\" ]; do
      nohup ${WORKER_CMD} \
        --worker-count ${EXPECT_WORKERS} \
        ${SCENE_ARGS[*]} \
        ${RUNTIME_ARGS[*]:-} \
        > /tmp/chatroom-updated-worker-\$(hostname)-\${i}.log 2>&1 < /dev/null &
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
    ${RUNTIME_ARGS[*]:-} \
    ${CSV_ARGS[*]} \
    ${EXTRA_ARGS[*]:-} \
    > /tmp/chatroom-updated-master.log 2>&1 < /dev/null &
  echo \$!
"
