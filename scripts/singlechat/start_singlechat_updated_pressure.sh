#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
KUBE_CONTEXT="${KUBE_CONTEXT:-tke-sdb}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_POD_PREFIX="${WORKER_POD_PREFIX:-shijian-jmeter-qa-sdb-64c-worker}"
WORKER_POD_COUNT="${WORKER_POD_COUNT:-6}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_singlechat_updated.py}"
MASTER_CMD="${MASTER_CMD:-locust -f ${LOCUSTFILE} --master --headless}"
WORKER_CMD="${WORKER_CMD:-locust -f ${LOCUSTFILE} --worker --master-host=shijian-jmeter-qa-sdb-64c-master.shijiange-jmeter-qa.svc.cluster.local --master-port=5557}"
WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD:-4}"
CSV_PREFIX="${CSV_PREFIX:-/tmp/logs/singlechat_updated}"
CSV_FULL_HISTORY="${CSV_FULL_HISTORY:-true}"
LOCUST_SINGLECHAT_SCENE="${LOCUST_SINGLECHAT_SCENE:-singlechat-online-small}"
USER_START_INDEX="${USER_START_INDEX:-1}"
SINGLECHAT_SEND_SCHEDULE="${SINGLECHAT_SEND_SCHEDULE:-}"
SINGLECHAT_SEND_START_DELAY_S="${SINGLECHAT_SEND_START_DELAY_S:-0}"
SINGLECHAT_SEND_STEP_USERS="${SINGLECHAT_SEND_STEP_USERS:-100}"
SINGLECHAT_SEND_STEP_INTERVAL_S="${SINGLECHAT_SEND_STEP_INTERVAL_S:-300}"
SINGLECHAT_MESSAGE_INTERVAL_S="${SINGLECHAT_MESSAGE_INTERVAL_S:-}"
SINGLECHAT_MESSAGE_MULTIPLIER="${SINGLECHAT_MESSAGE_MULTIPLIER:-1}"
SINGLECHAT_MESSAGE_BYTES="${SINGLECHAT_MESSAGE_BYTES:-0}"
SINGLECHAT_MESSAGE_PATTERN="${SINGLECHAT_MESSAGE_PATTERN:-repeat}"
ENABLE_ACK_METRICS="${ENABLE_ACK_METRICS:-}"
ENABLE_RECEIVE_METRICS="${ENABLE_RECEIVE_METRICS:-}"
SINGLECHAT_ENABLE_LZ4="${SINGLECHAT_ENABLE_LZ4:-}"
SINGLECHAT_DISABLE_LZ4="${SINGLECHAT_DISABLE_LZ4:-}"
LONGCONN_MODE="${LONGCONN_MODE:-}"
LONGCONN_HOST="${LONGCONN_HOST:-}"
LONGCONN_PORT="${LONGCONN_PORT:-}"
LONGCONN_PATH="${LONGCONN_PATH:-}"
LONGCONN_USE_SSL="${LONGCONN_USE_SSL:-}"
LONGCONN_NO_SSL="${LONGCONN_NO_SSL:-}"

usage() {
  cat <<EOF
Usage:
  $0 [USERS] [SPAWN_RATE] [RUN_TIME] [EXPECT_WORKERS] [EXTRA_ARGS...]

Examples:
  $0
  $0 2000 50 120m
  WORKER_PROCESSES_PER_POD=1 WORKER_PODS='locust-worker' $0 300 50 10m 1
  SINGLECHAT_SEND_STEP_USERS=100 SINGLECHAT_SEND_STEP_INTERVAL_S=300 $0 2000 50 120m
  SINGLECHAT_SEND_SCHEDULE='0:100,300:200,600:300' $0 2000 50 30m
  SINGLECHAT_SEND_START_DELAY_S=600 $0 3000 50 30m

Environment:
  NS=${NS}
  KUBE_CONTEXT=${KUBE_CONTEXT}
  MASTER_POD=${MASTER_POD}
  WORKER_PODS=${WORKER_PODS:-<auto: ${WORKER_POD_PREFIX}-0..N>}
  WORKER_POD_COUNT=${WORKER_POD_COUNT}
  WORKER_POD_PREFIX=${WORKER_POD_PREFIX}
  LOCUSTFILE=${LOCUSTFILE}
  MASTER_CMD=${MASTER_CMD}
  WORKER_CMD=${WORKER_CMD}
  WORKER_PROCESSES_PER_POD=${WORKER_PROCESSES_PER_POD}
  CSV_PREFIX=${CSV_PREFIX}
  CSV_FULL_HISTORY=${CSV_FULL_HISTORY}
  LOCUST_SINGLECHAT_SCENE=${LOCUST_SINGLECHAT_SCENE}
  USER_START_INDEX=${USER_START_INDEX}
  SINGLECHAT_SEND_SCHEDULE=${SINGLECHAT_SEND_SCHEDULE:-<auto: step users every interval after all users online>}
  SINGLECHAT_SEND_START_DELAY_S=${SINGLECHAT_SEND_START_DELAY_S}
  SINGLECHAT_SEND_STEP_USERS=${SINGLECHAT_SEND_STEP_USERS}
  SINGLECHAT_SEND_STEP_INTERVAL_S=${SINGLECHAT_SEND_STEP_INTERVAL_S}
  SINGLECHAT_MESSAGE_INTERVAL_S=${SINGLECHAT_MESSAGE_INTERVAL_S:-<config>}
  SINGLECHAT_MESSAGE_MULTIPLIER=${SINGLECHAT_MESSAGE_MULTIPLIER}
  SINGLECHAT_MESSAGE_BYTES=${SINGLECHAT_MESSAGE_BYTES}
  SINGLECHAT_MESSAGE_PATTERN=${SINGLECHAT_MESSAGE_PATTERN}
  ENABLE_ACK_METRICS=${ENABLE_ACK_METRICS:-<config>}
  ENABLE_RECEIVE_METRICS=${ENABLE_RECEIVE_METRICS:-<config>}
  SINGLECHAT_ENABLE_LZ4=${SINGLECHAT_ENABLE_LZ4:-<config>}
  SINGLECHAT_DISABLE_LZ4=${SINGLECHAT_DISABLE_LZ4:-false}
  LONGCONN_MODE=${LONGCONN_MODE:-<config>}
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

USERS="${1:-30000}"
SPAWN_RATE="${2:-100}"
RUN_TIME="${3:-20m}"
EXPECT_WORKERS="${4:-}"
if [[ $# -ge 4 ]]; then
  shift 4 || true
else
  shift "$#" || true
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
  kubectl --context "$KUBE_CONTEXT" exec -n "$NS" "$pod" -- sh -lc "$*"
}

assert_no_existing_locust() {
  local pod="$1"
  local existing
  existing="$(kubectl --context "$KUBE_CONTEXT" exec -n "$NS" "$pod" -- sh -lc "
    for f in /proc/[0-9]*/cmdline; do
      cmd=\$(tr '\000' ' ' < \"\$f\" 2>/dev/null || true)
      case \"\$cmd\" in
        /usr/local/bin/python*' /usr/local/bin/locust '*'${LOCUSTFILE}'*) echo \"\$cmd\" ;;
      esac
    done
  ")"
  if [[ -n "$existing" ]]; then
    echo "[singlechat-run] existing locust process found in ${pod}; stop it before starting a new run" >&2
    echo "$existing" >&2
    exit 1
  fi
}

if [[ "${WORKER_PROCESSES_PER_POD}" -lt 1 ]]; then
  echo "[singlechat-run] worker_processes_per_pod must be >= 1" >&2
  exit 1
fi
if ! [[ "${WORKER_POD_COUNT}" =~ ^[0-9]+$ ]] || [[ "${WORKER_POD_COUNT}" -lt 1 ]]; then
  echo "[singlechat-run] worker_pod_count must be an integer >= 1" >&2
  exit 1
fi
if ! [[ "${USER_START_INDEX}" =~ ^[0-9]+$ ]] || [[ "${USER_START_INDEX}" -lt 1 ]]; then
  echo "[singlechat-run] user_start_index must be an integer >= 1" >&2
  exit 1
fi
if ! [[ "${SINGLECHAT_MESSAGE_MULTIPLIER}" =~ ^[0-9]+$ ]] || [[ "${SINGLECHAT_MESSAGE_MULTIPLIER}" -lt 1 ]]; then
  echo "[singlechat-run] singlechat_message_multiplier must be an integer >= 1" >&2
  exit 1
fi
if ! [[ "${SINGLECHAT_SEND_STEP_USERS}" =~ ^[0-9]+$ ]] || [[ "${SINGLECHAT_SEND_STEP_USERS}" -lt 1 ]]; then
  echo "[singlechat-run] singlechat_send_step_users must be an integer >= 1" >&2
  exit 1
fi
if ! python3 - "$SINGLECHAT_SEND_STEP_INTERVAL_S" <<'PY'
import sys
try:
    value = float(sys.argv[1])
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if value > 0 else 1)
PY
then
  echo "[singlechat-run] singlechat_send_step_interval_s must be a number > 0" >&2
  exit 1
fi
if ! python3 - "$SINGLECHAT_SEND_START_DELAY_S" <<'PY'
import sys
try:
    value = float(sys.argv[1])
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if value >= 0 else 1)
PY
then
  echo "[singlechat-run] singlechat_send_start_delay_s must be a number >= 0" >&2
  exit 1
fi
if [[ -n "${SINGLECHAT_MESSAGE_INTERVAL_S}" ]]; then
  if ! python3 - "$SINGLECHAT_MESSAGE_INTERVAL_S" <<'PY'
import sys
try:
    value = float(sys.argv[1])
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if value > 0 else 1)
PY
  then
    echo "[singlechat-run] singlechat_message_interval_s must be a number > 0" >&2
    exit 1
  fi
fi
if ! [[ "${SINGLECHAT_MESSAGE_BYTES}" =~ ^[0-9]+$ ]]; then
  echo "[singlechat-run] singlechat_message_bytes must be an integer >= 0" >&2
  exit 1
fi
if [[ "${SINGLECHAT_MESSAGE_PATTERN}" != "repeat" && "${SINGLECHAT_MESSAGE_PATTERN}" != "random" ]]; then
  echo "[singlechat-run] singlechat_message_pattern must be repeat or random" >&2
  exit 1
fi
if [[ -n "${LONGCONN_MODE}" && "${LONGCONN_MODE}" != "tcp" && "${LONGCONN_MODE}" != "websocket" && "${LONGCONN_MODE}" != "ws" && "${LONGCONN_MODE}" != "wss" ]]; then
  echo "[singlechat-run] longconn_mode must be tcp, websocket, ws, or wss" >&2
  exit 1
fi
if [[ -n "${LONGCONN_PORT}" ]] && ! [[ "${LONGCONN_PORT}" =~ ^[0-9]+$ ]]; then
  echo "[singlechat-run] longconn_port must be an integer" >&2
  exit 1
fi

if [[ -z "${EXPECT_WORKERS}" ]]; then
  if [[ -z "${WORKER_PODS:-}" ]]; then
    worker_pod_count="${WORKER_POD_COUNT}"
    EXPECT_WORKERS=$((worker_pod_count * WORKER_PROCESSES_PER_POD))
  else
    # shellcheck disable=SC2206
    worker_pods_from_env=(${WORKER_PODS})
    worker_pod_count=${#worker_pods_from_env[@]}
    EXPECT_WORKERS=$((worker_pod_count * WORKER_PROCESSES_PER_POD))
  fi
else
  if (( EXPECT_WORKERS % WORKER_PROCESSES_PER_POD != 0 )); then
    echo "[singlechat-run] expect_workers (${EXPECT_WORKERS}) must be divisible by worker_processes_per_pod (${WORKER_PROCESSES_PER_POD}) when auto-building worker pods" >&2
    exit 1
  fi
  worker_pod_count=$((EXPECT_WORKERS / WORKER_PROCESSES_PER_POD))
fi
if [[ "${EXPECT_WORKERS}" -lt 1 ]]; then
  echo "[singlechat-run] expect_workers must be >= 1" >&2
  exit 1
fi

WORKER_POD_LIST=()
while IFS= read -r pod; do
  WORKER_POD_LIST+=("$pod")
done < <(build_worker_pods "$worker_pod_count")
if [[ "${#WORKER_POD_LIST[@]}" -lt 1 ]]; then
  echo "[singlechat-run] worker pod list is empty" >&2
  exit 1
fi
if (( ${#WORKER_POD_LIST[@]} * WORKER_PROCESSES_PER_POD != EXPECT_WORKERS )); then
  echo "[singlechat-run] worker pod count (${#WORKER_POD_LIST[@]}) * worker_processes_per_pod (${WORKER_PROCESSES_PER_POD}) must equal expect_workers (${EXPECT_WORKERS})" >&2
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
LOCUST_RUN_TIME="$(python3 - "$RUN_TIME" "$SINGLECHAT_SEND_START_DELAY_S" <<'PY'
import sys

def parse_duration(raw: str) -> float:
    text = str(raw or "").strip().lower()
    if not text:
        raise ValueError("empty")
    if text.endswith("ms"):
        return float(text[:-2]) / 1000.0
    if text.endswith("s"):
        return float(text[:-1])
    if text.endswith("m"):
        return float(text[:-1]) * 60.0
    if text.endswith("h"):
        return float(text[:-1]) * 3600.0
    return float(text)

try:
    total_s = parse_duration(sys.argv[1]) + float(sys.argv[2])
except Exception as exc:
    raise SystemExit(f"invalid run_time or singlechat_send_start_delay_s: {exc}")
if total_s <= 0:
    raise SystemExit("total run time must be > 0")
if abs(total_s - round(total_s)) < 1e-9:
    total_i = int(round(total_s))
    if total_i % 3600 == 0:
        print(f"{total_i // 3600}h")
    elif total_i % 60 == 0:
        print(f"{total_i // 60}m")
    else:
        print(f"{total_i}s")
else:
    print(f"{total_s}s")
PY
)"

SCENE_ARGS=(
  "--worker-count" "${EXPECT_WORKERS}"
  "--singlechat-user-count" "${USERS}"
  "--user-start-index" "${USER_START_INDEX}"
  "--singlechat-send-start-delay-s" "${SINGLECHAT_SEND_START_DELAY_S}"
  "--singlechat-send-step-users" "${SINGLECHAT_SEND_STEP_USERS}"
  "--singlechat-send-step-interval-s" "${SINGLECHAT_SEND_STEP_INTERVAL_S}"
  "--singlechat-message-bytes" "${SINGLECHAT_MESSAGE_BYTES}"
  "--singlechat-message-pattern" "${SINGLECHAT_MESSAGE_PATTERN}"
)
if [[ -n "${SINGLECHAT_SEND_SCHEDULE}" ]]; then
  SCENE_ARGS+=("--singlechat-send-schedule" "${SINGLECHAT_SEND_SCHEDULE}")
fi
if [[ -n "${SINGLECHAT_MESSAGE_INTERVAL_S}" ]]; then
  SCENE_ARGS+=("--singlechat-message-interval-s" "${SINGLECHAT_MESSAGE_INTERVAL_S}")
fi
SCENE_ARGS+=("--singlechat-message-multiplier" "${SINGLECHAT_MESSAGE_MULTIPLIER}")

if [[ -n "${LONGCONN_MODE}" ]]; then
  SCENE_ARGS+=("--longconn-mode" "${LONGCONN_MODE}")
fi
if [[ -n "${LONGCONN_HOST}" ]]; then
  SCENE_ARGS+=("--longconn-host" "${LONGCONN_HOST}")
fi
if [[ -n "${LONGCONN_PORT}" ]]; then
  SCENE_ARGS+=("--longconn-port" "${LONGCONN_PORT}")
fi
if [[ -n "${LONGCONN_PATH}" ]]; then
  SCENE_ARGS+=("--longconn-path" "${LONGCONN_PATH}")
fi
if is_enabled "${LONGCONN_USE_SSL}"; then
  SCENE_ARGS+=("--longconn-use-ssl")
fi
if is_enabled "${LONGCONN_NO_SSL}"; then
  SCENE_ARGS+=("--longconn-no-ssl")
fi
if is_enabled "${SINGLECHAT_ENABLE_LZ4}"; then
  SCENE_ARGS+=("--enable-lz4-compression")
fi
if is_enabled "${SINGLECHAT_DISABLE_LZ4}"; then
  SCENE_ARGS+=("--disable-lz4-compression")
fi
if is_enabled "${ENABLE_ACK_METRICS}"; then
  SCENE_ARGS+=("--enable-ack-metrics")
fi
if is_enabled "${ENABLE_RECEIVE_METRICS}"; then
  SCENE_ARGS+=("--enable-receive-metrics")
fi

echo "[singlechat-run] context=${KUBE_CONTEXT} namespace=${NS}"
echo "[singlechat-run] master=${MASTER_POD}"
echo "[singlechat-run] workers=${WORKER_POD_LIST[*]}"
echo "[singlechat-run] users=${USERS} spawn_rate=${SPAWN_RATE} run_time=${RUN_TIME} locust_run_time=${LOCUST_RUN_TIME} send_start_delay_s=${SINGLECHAT_SEND_START_DELAY_S} user_start_index=${USER_START_INDEX} send_schedule=${SINGLECHAT_SEND_SCHEDULE:-<auto>} send_step_users=${SINGLECHAT_SEND_STEP_USERS} send_step_interval_s=${SINGLECHAT_SEND_STEP_INTERVAL_S} message_interval_s=${SINGLECHAT_MESSAGE_INTERVAL_S:-<config>} message_multiplier=${SINGLECHAT_MESSAGE_MULTIPLIER} message_bytes=${SINGLECHAT_MESSAGE_BYTES} message_pattern=${SINGLECHAT_MESSAGE_PATTERN} expect_workers=${EXPECT_WORKERS} worker_processes_per_pod=${WORKER_PROCESSES_PER_POD} worker_pods=${#WORKER_POD_LIST[@]}"
if [[ "${LOCUST_USERS}" != "${USERS}" ]]; then
  echo "[singlechat-run] locust_users=${LOCUST_USERS} effective_users=${USERS} surplus_users=$((LOCUST_USERS - USERS))"
fi
echo "[singlechat-run] locustfile=${LOCUSTFILE} csv_prefix=${CSV_PREFIX} csv_full_history=${CSV_FULL_HISTORY}"
echo "[singlechat-run] singlechat_scene=${LOCUST_SINGLECHAT_SCENE}"
echo "[singlechat-run] longconn mode=${LONGCONN_MODE:-<config>} host=${LONGCONN_HOST:-<config>} port=${LONGCONN_PORT:-<config>} path=${LONGCONN_PATH:-<config>} use_ssl=${LONGCONN_USE_SSL:-<config>} no_ssl=${LONGCONN_NO_SSL:-false} lz4_enable=${SINGLECHAT_ENABLE_LZ4:-<config>} lz4_disable=${SINGLECHAT_DISABLE_LZ4:-false}"
echo "[singlechat-run] metrics ack=${ENABLE_ACK_METRICS:-<config>} receive=${ENABLE_RECEIVE_METRICS:-<config>}"

assert_no_existing_locust "$MASTER_POD"
for pod in "${WORKER_POD_LIST[@]}"; do
  assert_no_existing_locust "$pod"
done

worker_pids=()
for pod in "${WORKER_POD_LIST[@]}"; do
  run_exec "$pod" "
    mkdir -p /tmp/logs
    i=1
    while [ \"\$i\" -le \"${WORKER_PROCESSES_PER_POD}\" ]; do
      LOCUST_SINGLECHAT_SCENE=${LOCUST_SINGLECHAT_SCENE} nohup ${WORKER_CMD} \
        ${SCENE_ARGS[*]} \
        ${EXTRA_ARGS[*]:-} \
        > /tmp/singlechat-worker-\$(hostname)-\${i}.log 2>&1 < /dev/null &
      i=\$((i + 1))
    done
  " &
  worker_pids+=($!)
done

wait "${worker_pids[@]}"

run_exec "$MASTER_POD" "
  mkdir -p ${CSV_DIR}
  LOCUST_SINGLECHAT_SCENE=${LOCUST_SINGLECHAT_SCENE} nohup ${MASTER_CMD} \
    --expect-workers ${EXPECT_WORKERS} \
    ${SCENE_ARGS[*]} \
    -u ${LOCUST_USERS} \
    -r ${SPAWN_RATE} \
    -t ${LOCUST_RUN_TIME} \
    ${CSV_ARGS[*]} \
    ${EXTRA_ARGS[*]:-} \
    > /tmp/singlechat-master.log 2>&1 < /dev/null &
  echo \$!
"
