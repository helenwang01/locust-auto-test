#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_POD_PREFIX="${WORKER_POD_PREFIX:-shijian-jmeter-qa-sdb-64c-worker}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_groupchat_online.py}"
MASTER_CMD="${MASTER_CMD:-locust -f ${LOCUSTFILE} --master --headless}"
WORKER_CMD="${WORKER_CMD:-locust -f ${LOCUSTFILE} --worker --master-host=shijian-jmeter-qa-sdb-64c-master.shijiange-jmeter-qa.svc.cluster.local --master-port=5557}"
WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD:-4}"
CSV_PREFIX="${CSV_PREFIX:-/tmp/logs/groupchat}"
CSV_FULL_HISTORY="${CSV_FULL_HISTORY:-true}"
GROUPCHAT_INITIAL_USERS="${GROUPCHAT_INITIAL_USERS:-}"

usage() {
  cat <<EOF
Usage:
  $0 [USERS] [SPAWN_RATE] [RUN_TIME] [GROUP_COUNT] [MEMBERS_PER_GROUP] [ONLINE_RATIO] [SENDER_PER_GROUP] [GROUP_MSG_RPS] [EXPECT_WORKERS] [MESSAGE_MULTIPLIER] [EXTRA_ARGS]

Examples:
  $0
  $0 6000 100 30m 600 100 0.1 5 1 24 --group-message-bytes 80 --group-message-pattern random
  WORKER_PROCESSES_PER_POD=4 $0 6000 100 30m 600 100 0.1 5 1 24 --enable-lz4-compression
  $0 1000 50 1h 100 100 0.1 1 1 24 --group-id-seed 319415962894337

Arguments:
  USERS              在线长连接用户数，必须等于 GROUP_COUNT * floor(MEMBERS_PER_GROUP * ONLINE_RATIO)
  SPAWN_RATE         Locust 每秒启动用户数
  RUN_TIME           运行时长，例如 30m、1h
  GROUP_COUNT        群组数量
  MEMBERS_PER_GROUP  每个群完整成员数
  ONLINE_RATIO       每群上线比例，例如 0.1 表示 10%
  SENDER_PER_GROUP   每个群在线发送者人数，必须 <= floor(MEMBERS_PER_GROUP * ONLINE_RATIO)
  GROUP_MSG_RPS      每个发送者发送速率（条/秒）
  EXPECT_WORKERS     Locust worker 进程总数
  MESSAGE_MULTIPLIER 消息正文重复倍数；可被 --group-message-bytes 覆盖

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
  GROUP_MESSAGE_MULTIPLIER=${GROUP_MESSAGE_MULTIPLIER:-1}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

USERS="${1:-6000}"
SPAWN_RATE="${2:-100}"
RUN_TIME="${3:-30m}"
GROUP_COUNT="${4:-600}"
MEMBERS_PER_GROUP="${5:-100}"
ONLINE_RATIO="${6:-0.1}"
SENDER_PER_GROUP="${7:-5}"
GROUP_MSG_RPS="${8:-1}"
EXPECT_WORKERS="${9:-}"
MESSAGE_MULTIPLIER="${GROUP_MESSAGE_MULTIPLIER:-1}"
if [[ $# -ge 10 && "${10:-}" != --* ]]; then
  MESSAGE_MULTIPLIER="${10}"
  shift 10 || true
else
  shift $(( $# >= 9 ? 9 : $# )) || true
fi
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

run_exec() {
  local pod="$1"
  shift
  kubectl exec -n "$NS" "$pod" -- sh -lc "$*"
}

assert_uint_ge() {
  local name="$1"
  local value="$2"
  local min="$3"
  if ! [[ "$value" =~ ^[0-9]+$ ]] || [[ "$value" -lt "$min" ]]; then
    echo "[groupchat-run] ${name} must be an integer >= ${min}, current=${value}" >&2
    exit 1
  fi
}

assert_no_existing_locust() {
  local pod="$1"
  local count
  count="$(kubectl exec -n "$NS" "$pod" -- sh -lc "pgrep -af '^/usr/local/bin/python[0-9.]* /usr/local/bin/locust' | wc -l")"
  if [[ "$count" -gt 0 ]]; then
    echo "[groupchat-run] existing locust process found in ${pod}; stop it before starting a new run" >&2
    kubectl exec -n "$NS" "$pod" -- sh -lc "pgrep -af '^/usr/local/bin/python[0-9.]* /usr/local/bin/locust'" >&2 || true
    exit 1
  fi
}

assert_uint_ge "users" "$USERS" 1
assert_uint_ge "group_count" "$GROUP_COUNT" 1
assert_uint_ge "members_per_group" "$MEMBERS_PER_GROUP" 1
assert_uint_ge "sender_per_group" "$SENDER_PER_GROUP" 1
assert_uint_ge "worker_processes_per_pod" "$WORKER_PROCESSES_PER_POD" 1
if ! [[ "${MESSAGE_MULTIPLIER}" =~ ^[0-9]+$ ]] || [[ "${MESSAGE_MULTIPLIER}" -lt 1 ]]; then
  echo "[groupchat-run] message_multiplier must be an integer >= 1" >&2
  exit 1
fi
if ! awk -v v="$ONLINE_RATIO" 'BEGIN { exit !(v > 0 && v <= 1) }'; then
  echo "[groupchat-run] online_ratio must be > 0 and <= 1, current=${ONLINE_RATIO}" >&2
  exit 1
fi
if ! awk -v v="$GROUP_MSG_RPS" 'BEGIN { exit !(v > 0) }'; then
  echo "[groupchat-run] group_msg_rps must be > 0, current=${GROUP_MSG_RPS}" >&2
  exit 1
fi

ONLINE_MEMBERS_PER_GROUP="$(awk -v members="$MEMBERS_PER_GROUP" -v ratio="$ONLINE_RATIO" 'BEGIN { printf "%d", int(members * ratio) }')"
if [[ "$ONLINE_MEMBERS_PER_GROUP" -lt 1 ]]; then
  echo "[groupchat-run] floor(members_per_group * online_ratio) must be >= 1, current=${ONLINE_MEMBERS_PER_GROUP}" >&2
  exit 1
fi
if [[ "$SENDER_PER_GROUP" -gt "$ONLINE_MEMBERS_PER_GROUP" ]]; then
  echo "[groupchat-run] sender_per_group (${SENDER_PER_GROUP}) must be <= online_members_per_group (${ONLINE_MEMBERS_PER_GROUP})" >&2
  exit 1
fi
EXPECTED_USERS=$((GROUP_COUNT * ONLINE_MEMBERS_PER_GROUP))
if [[ "$USERS" -ne "$EXPECTED_USERS" ]]; then
  echo "[groupchat-run] users (${USERS}) must equal group_count (${GROUP_COUNT}) * online_members_per_group (${ONLINE_MEMBERS_PER_GROUP}) = ${EXPECTED_USERS}" >&2
  exit 1
fi

if [[ -z "${EXPECT_WORKERS}" ]]; then
  if [[ -z "${WORKER_PODS:-}" ]]; then
    echo "[groupchat-run] expect_workers is required when WORKER_PODS is not set" >&2
    exit 1
  fi
  # shellcheck disable=SC2206
  worker_pods_from_env=(${WORKER_PODS})
  worker_pod_count=${#worker_pods_from_env[@]}
  EXPECT_WORKERS=$((worker_pod_count * WORKER_PROCESSES_PER_POD))
else
  if (( EXPECT_WORKERS % WORKER_PROCESSES_PER_POD != 0 )); then
    echo "[groupchat-run] expect_workers (${EXPECT_WORKERS}) must be divisible by worker_processes_per_pod (${WORKER_PROCESSES_PER_POD}) when auto-building worker pods" >&2
    exit 1
  fi
  worker_pod_count=$((EXPECT_WORKERS / WORKER_PROCESSES_PER_POD))
fi
if [[ "${EXPECT_WORKERS}" -lt 1 ]]; then
  echo "[groupchat-run] expect_workers must be >= 1" >&2
  exit 1
fi

WORKER_POD_LIST=()
while IFS= read -r pod; do
  WORKER_POD_LIST+=("$pod")
done < <(build_worker_pods "$worker_pod_count")
if [[ "${#WORKER_POD_LIST[@]}" -lt 1 ]]; then
  echo "[groupchat-run] worker pod list is empty" >&2
  exit 1
fi
if (( ${#WORKER_POD_LIST[@]} * WORKER_PROCESSES_PER_POD != EXPECT_WORKERS )); then
  echo "[groupchat-run] worker pod count (${#WORKER_POD_LIST[@]}) * worker_processes_per_pod (${WORKER_PROCESSES_PER_POD}) must equal expect_workers (${EXPECT_WORKERS})" >&2
  exit 1
fi

LOCUST_TARGET_USERS="${USERS}"
LOCUST_INITIAL_USERS="${GROUPCHAT_INITIAL_USERS:-${USERS}}"
assert_uint_ge "groupchat_initial_users" "$LOCUST_INITIAL_USERS" 1
if [[ "$LOCUST_INITIAL_USERS" -gt "$USERS" ]]; then
  echo "[groupchat-run] groupchat_initial_users (${LOCUST_INITIAL_USERS}) must be <= users (${USERS})" >&2
  exit 1
fi

LOCUST_USERS="${LOCUST_INITIAL_USERS}"
if [[ "${LOCUST_INITIAL_USERS}" == "${USERS}" ]]; then
  LOCUST_USERS=$(( ((USERS + EXPECT_WORKERS - 1) / EXPECT_WORKERS) * EXPECT_WORKERS ))
fi

CSV_ARGS=("--csv" "$CSV_PREFIX")
if is_enabled "$CSV_FULL_HISTORY"; then
  CSV_ARGS+=("--csv-full-history")
fi
CSV_DIR="$(dirname "$CSV_PREFIX")"

SCENE_ARGS=(
  "--group-count" "${GROUP_COUNT}"
  "--members-per-group" "${MEMBERS_PER_GROUP}"
  "--online-ratio" "${ONLINE_RATIO}"
  "--sender-per-group" "${SENDER_PER_GROUP}"
  "--group-msg-rps" "${GROUP_MSG_RPS}"
  "--group-message-multiplier" "${MESSAGE_MULTIPLIER}"
  "--group-target-users" "${LOCUST_TARGET_USERS}"
)

TARGET_SEND_RPS="$(awk -v groups="$GROUP_COUNT" -v senders="$SENDER_PER_GROUP" -v rps="$GROUP_MSG_RPS" 'BEGIN { printf "%.6g", groups * senders * rps }')"
TARGET_ONLINE_PER_GROUP="$ONLINE_MEMBERS_PER_GROUP"

echo "[groupchat-run] master=${MASTER_POD}"
echo "[groupchat-run] workers=${WORKER_POD_LIST[*]}"
echo "[groupchat-run] users=${USERS} initial_users=${LOCUST_INITIAL_USERS} spawn_rate=${SPAWN_RATE} run_time=${RUN_TIME} groups=${GROUP_COUNT} members_per_group=${MEMBERS_PER_GROUP} online_ratio=${ONLINE_RATIO} online_members_per_group=${TARGET_ONLINE_PER_GROUP} sender_per_group=${SENDER_PER_GROUP} group_msg_rps=${GROUP_MSG_RPS} target_send_rps=${TARGET_SEND_RPS} message_multiplier=${MESSAGE_MULTIPLIER} expect_workers=${EXPECT_WORKERS} worker_processes_per_pod=${WORKER_PROCESSES_PER_POD} worker_pods=${#WORKER_POD_LIST[@]}"
echo "[groupchat-run] locust_users=${LOCUST_USERS} target_users=${LOCUST_TARGET_USERS}"
if [[ "${LOCUST_USERS}" != "${LOCUST_TARGET_USERS}" ]]; then
  echo "[groupchat-run] effective_users=${LOCUST_TARGET_USERS} surplus_users=$((LOCUST_USERS - LOCUST_TARGET_USERS))"
fi
echo "[groupchat-run] locustfile=${LOCUSTFILE} csv_prefix=${CSV_PREFIX} csv_full_history=${CSV_FULL_HISTORY}"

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
        > /tmp/groupchat-worker-\$(hostname)-\${i}.log 2>&1 < /dev/null &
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
    > /tmp/groupchat-master.log 2>&1 < /dev/null &
  echo \$!
"
