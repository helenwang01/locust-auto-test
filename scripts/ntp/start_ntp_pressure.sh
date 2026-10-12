#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_PODS=(${WORKER_PODS:-shijian-jmeter-qa-sdb-64c-worker-0 shijian-jmeter-qa-sdb-64c-worker-1})
LOCUSTFILE="${LOCUSTFILE:-loadtests/ntp/locustfile_ntp_pressure.py}"
MASTER_CMD="${MASTER_CMD:-locust -f ${LOCUSTFILE} --master --headless}"
WORKER_CMD="${WORKER_CMD:-locust -f ${LOCUSTFILE} --worker --master-host=shijian-jmeter-qa-sdb-64c-master.shijiange-jmeter-qa.svc.cluster.local --master-port=5557}"
WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD:-2}"
TOTAL_WORKER_PROCESSES=$(( ${#WORKER_PODS[@]} * WORKER_PROCESSES_PER_POD ))

USERS="${1:-${NTP_USERS:-30000}}"
SPAWN_RATE="${2:-${NTP_SPAWN_RATE:-100}}"
RUN_TIME="${3:-${NTP_RUN_TIME:-20m}}"
HOST="${4:-${NTP_HOST:-}}"
PORT="${5:-${NTP_PORT:-4123}}"
KEY="${6:-${NTP_KEY:-}}"
EXPECT_WORKERS="${7:-${NTP_EXPECT_WORKERS:-}}"
EXTRA_ARGS=()
if [[ $# -ge 8 ]]; then
  EXTRA_ARGS=("${@:8}")
fi

usage() {
  cat <<EOF
Usage:
  $0 [USERS] [SPAWN_RATE] [RUN_TIME] [HOST] [PORT] [KEY] [EXPECT_WORKERS] [EXTRA_ARGS...]

Examples:
  $0 30000 100 20m msync-gateway.easemob-sandbox.svc.cluster.local 4123 'test-ntp-secret-key-32-bytes!!!!' 2
  NTP_HOST=msync-gateway.easemob-sandbox.svc.cluster.local NTP_KEY='test-ntp-secret-key-32-bytes!!!!' $0

Environment:
  NTP_USERS=${NTP_USERS:-30000}
  NTP_SPAWN_RATE=${NTP_SPAWN_RATE:-100}
  NTP_RUN_TIME=${NTP_RUN_TIME:-20m}
  NTP_HOST=${NTP_HOST:-<unset; locustfile falls back to msync-gateway.easemob-sandbox.svc.cluster.local>}
  NTP_PORT=${NTP_PORT:-4123}
  NTP_KEY=<hidden>
  NTP_EXPECT_WORKERS=${NTP_EXPECT_WORKERS:-<auto>}
  NTP_TARGET_QPS=${NTP_TARGET_QPS:-0}
  NTP_STOP_ON_PARSE_FAILURE=${NTP_STOP_ON_PARSE_FAILURE:-false}

NTP_TARGET_QPS 是全部 worker 进程的合计。每个 worker 进程实际拿到 合计/进程数。
host、port、key 和 QPS 通过进程环境传给 master 与 worker，日志不输出 key。

K8s:
  NS=${NS}
  MASTER_POD=${MASTER_POD}
  WORKER_PODS=${WORKER_PODS[*]}
  WORKER_PROCESSES_PER_POD=${WORKER_PROCESSES_PER_POD}
  LOCUSTFILE=${LOCUSTFILE}
  MASTER_CMD=${MASTER_CMD}
  WORKER_CMD=${WORKER_CMD}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

run_locust() {
  local pod="$1"
  local qps="$2"
  local script="$3"
  local -a env_args=(
    "NTP_PORT=${PORT}"
    "NTP_TARGET_QPS=${qps}"
  )
  if [[ -n "${HOST}" ]]; then
    env_args+=("NTP_HOST=${HOST}")
  fi
  if [[ -n "${KEY}" ]]; then
    env_args+=("NTP_KEY=${KEY}")
  fi
  kubectl exec -n "$NS" "$pod" -- env "${env_args[@]}" sh -lc "$script"
}

worker_pod_count=${#WORKER_PODS[@]}
if [[ -z "${EXPECT_WORKERS}" ]]; then
  EXPECT_WORKERS=$((worker_pod_count * WORKER_PROCESSES_PER_POD))
fi
if [[ "${EXPECT_WORKERS}" -lt 1 ]]; then
  echo "[ntp-run] expect_workers must be >= 1" >&2
  exit 1
fi
if [[ "${WORKER_PROCESSES_PER_POD}" -lt 1 ]]; then
  echo "[ntp-run] worker_processes_per_pod must be >= 1" >&2
  exit 1
fi

CLI_ARGS=()
if [[ "${NTP_STOP_ON_PARSE_FAILURE:-false}" == "true" ]]; then
  CLI_ARGS+=(--stop-on-parse-failure)
fi
if ((${#EXTRA_ARGS[@]})); then
  CLI_ARGS+=("${EXTRA_ARGS[@]}")
fi
CLI_ARGS_STR=""
if ((${#CLI_ARGS[@]})); then
  CLI_ARGS_STR=$(printf '%q ' "${CLI_ARGS[@]}")
fi

TOTAL_QPS="${NTP_TARGET_QPS:-0}"
PER_PROCESS_QPS="${TOTAL_QPS}"
if [[ -n "${TOTAL_QPS}" && "${TOTAL_QPS}" != "0" ]]; then
  PER_PROCESS_QPS=$(python3 - <<PY
total_qps = float("${TOTAL_QPS}")
total_processes = float("${TOTAL_WORKER_PROCESSES}")
print(total_qps / total_processes if total_processes > 0 else total_qps)
PY
  )
fi
if [[ -n "${HOST}" ]]; then
  HOST_DISPLAY="${HOST}"
else
  HOST_DISPLAY="<pod NTP_HOST or locustfile default>"
fi
if [[ -n "${KEY}" ]]; then
  KEY_DISPLAY="<hidden>"
else
  KEY_DISPLAY="<pod NTP_KEY>"
fi

echo "[ntp-run] master=${MASTER_POD}"
echo "[ntp-run] workers=${WORKER_PODS[*]}"
echo "[ntp-run] users=${USERS} spawn_rate=${SPAWN_RATE} run_time=${RUN_TIME} expect_workers=${EXPECT_WORKERS} worker_processes_per_pod=${WORKER_PROCESSES_PER_POD} total_worker_processes=${TOTAL_WORKER_PROCESSES} host=${HOST_DISPLAY} port=${PORT} key=${KEY_DISPLAY} total_qps=${TOTAL_QPS} per_process_qps=${PER_PROCESS_QPS} stop_on_parse_failure=${NTP_STOP_ON_PARSE_FAILURE:-false}"

worker_script="
  i=1
  while [ \"\$i\" -le \"${WORKER_PROCESSES_PER_POD}\" ]; do
    nohup ${WORKER_CMD} ${CLI_ARGS_STR} \\
      > /tmp/ntp-worker-\$(hostname)-\${i}.log 2>&1 < /dev/null &
    i=\$((i + 1))
  done
"
worker_pids=()
for pod in "${WORKER_PODS[@]}"; do
  run_locust "$pod" "${PER_PROCESS_QPS}" "$worker_script" &
  worker_pids+=($!)
done

wait "${worker_pids[@]}"

master_script="
  nohup ${MASTER_CMD} \\
    -u ${USERS} \\
    -r ${SPAWN_RATE} \\
    -t ${RUN_TIME} \\
    ${CLI_ARGS_STR} \\
    > /tmp/ntp-master.log 2>&1 < /dev/null &
  echo \$!
"
run_locust "$MASTER_POD" "0" "$master_script"
