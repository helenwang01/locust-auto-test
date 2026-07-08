#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_POD_PREFIX="${WORKER_POD_PREFIX:-shijian-jmeter-qa-sdb-64c-worker}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_chatroom_online.py}"
MASTER_CMD="${MASTER_CMD:-locust -f ${LOCUSTFILE} --master --headless}"
WORKER_CMD="${WORKER_CMD:-locust -f ${LOCUSTFILE} --worker --master-host=shijian-jmeter-qa-sdb-64c-master.shijiange-jmeter-qa.svc.cluster.local --master-port=5557}"
WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD:-4}"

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

usage() {
  cat <<EOF
Usage:
  $0 [USERS] [SPAWN_RATE] [RUN_TIME] [ROOM_COUNT] [USERS_PER_ROOM] [SENDER_PER_ROOM] [ROOM_MSG_RPS] [EXPECT_WORKERS] [EXTRA_ARGS]

Examples:
  $0
  $0 10000 200 10m 20 500 2 5 4

Environment:
  NS=${NS}
  MASTER_POD=${MASTER_POD}
  WORKER_PODS=${WORKER_PODS:-<auto: ${WORKER_POD_PREFIX}-0..N>}
  WORKER_POD_PREFIX=${WORKER_POD_PREFIX}
  LOCUSTFILE=${LOCUSTFILE}
  MASTER_CMD=${MASTER_CMD}
  WORKER_CMD=${WORKER_CMD}
  WORKER_PROCESSES_PER_POD=${WORKER_PROCESSES_PER_POD}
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

assert_no_existing_locust() {
  local pod="$1"
  local count
  count="$(kubectl exec -n "$NS" "$pod" -- sh -lc "ps -ef | grep '[l]ocust' | grep '/usr/local/bin/locust' | wc -l")"
  if [[ "$count" -gt 0 ]]; then
    echo "[chatroom-run] existing locust process found in ${pod}; stop it before starting a new run" >&2
    kubectl exec -n "$NS" "$pod" -- sh -lc "ps -ef | grep '[l]ocust' | grep '/usr/local/bin/locust'" >&2 || true
    exit 1
  fi
}

if [[ "${WORKER_PROCESSES_PER_POD}" -lt 1 ]]; then
  echo "[chatroom-run] worker_processes_per_pod must be >= 1" >&2
  exit 1
fi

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

echo "[chatroom-run] master=${MASTER_POD}"
echo "[chatroom-run] workers=${WORKER_POD_LIST[*]}"
echo "[chatroom-run] users=${USERS} spawn_rate=${SPAWN_RATE} run_time=${RUN_TIME} rooms=${ROOM_COUNT} users_per_room=${USERS_PER_ROOM} sender_per_room=${SENDER_PER_ROOM} room_msg_rps=${ROOM_MSG_RPS} expect_workers=${EXPECT_WORKERS} worker_processes_per_pod=${WORKER_PROCESSES_PER_POD} worker_pods=${#WORKER_POD_LIST[@]}"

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
        > /tmp/chatroom-worker-\$(hostname)-\${i}.log 2>&1 < /dev/null &
      i=\$((i + 1))
    done
  " &
  worker_pids+=($!)
done

wait "${worker_pids[@]}"

run_exec "$MASTER_POD" "
  nohup ${MASTER_CMD} \
    --expect-workers ${EXPECT_WORKERS} \
    --worker-count ${EXPECT_WORKERS} \
    -u ${USERS} \
    -r ${SPAWN_RATE} \
    -t ${RUN_TIME} \
    --room-count ${ROOM_COUNT} \
    --users-per-room ${USERS_PER_ROOM} \
    --sender-per-room ${SENDER_PER_ROOM} \
    --room-msg-rps ${ROOM_MSG_RPS} \
    ${EXTRA_ARGS[*]:-} \
    > /tmp/chatroom-master.log 2>&1 < /dev/null &
  echo \$!
"
