#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
KUBE_CONTEXT="${KUBE_CONTEXT:-tke-sdb}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_POD_PREFIX="${WORKER_POD_PREFIX:-shijian-jmeter-qa-sdb-64c-worker}"
WORKER_POD_COUNT="${WORKER_POD_COUNT:-6}"
WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD:-4}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_singlechat_updated.py}"
START_SCRIPT="${START_SCRIPT:-scripts/singlechat/start_singlechat_updated_pressure.sh}"
SPAWN_RATE="${SPAWN_RATE:-50}"
COOLDOWN_AFTER_SCENARIO="${COOLDOWN_AFTER_SCENARIO:-10m}"
CSV_BASE="${CSV_BASE:-/tmp/logs/singlechat_updated}"
MESSAGE_PATTERN="${SINGLECHAT_MESSAGE_PATTERN:-random}"

usage() {
  cat <<EOF
Usage:
  $0 [RUN_TIME]

Runs four singlechat updated scenarios serially:
  1. 500 users, 1 msg/s per sender, 500 bytes, add 100 senders every 120s
  2. 500 users, 1 msg/s per sender, 1024 bytes, add 100 senders every 120s
  3. 100 users, 5 msg/s per sender, 80 bytes, add 100 senders every 120s
  4. 500 users, default message config, 10h, add 100 senders every 120s

The script waits for each scenario to finish, saves logs with scenario names,
then sleeps COOLDOWN_AFTER_SCENARIO before the next scenario.

Environment:
  KUBE_CONTEXT=${KUBE_CONTEXT}
  NS=${NS}
  MASTER_POD=${MASTER_POD}
  WORKER_POD_PREFIX=${WORKER_POD_PREFIX}
  WORKER_POD_COUNT=${WORKER_POD_COUNT}
  WORKER_PROCESSES_PER_POD=${WORKER_PROCESSES_PER_POD}
  RUN_TIME=${RUN_TIME:-60m}
  SPAWN_RATE=${SPAWN_RATE}
  COOLDOWN_AFTER_SCENARIO=${COOLDOWN_AFTER_SCENARIO}
  CSV_BASE=${CSV_BASE}
  SINGLECHAT_MESSAGE_PATTERN=${MESSAGE_PATTERN}
  START_SCRIPT=${START_SCRIPT}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

RUN_TIME="${1:-${RUN_TIME:-60m}}"

worker_pods=()
if [[ -n "${WORKER_PODS:-}" ]]; then
  # shellcheck disable=SC2206
  worker_pods=(${WORKER_PODS})
else
  i=0
  while [[ "$i" -lt "$WORKER_POD_COUNT" ]]; do
    worker_pods+=("${WORKER_POD_PREFIX}-${i}")
    i=$((i + 1))
  done
fi

expect_workers=$(( ${#worker_pods[@]} * WORKER_PROCESSES_PER_POD ))

duration_to_seconds() {
  python3 - "$1" <<'PY'
import sys
raw = str(sys.argv[1]).strip().lower()
if raw.endswith("ms"):
    value = float(raw[:-2]) / 1000.0
elif raw.endswith("s"):
    value = float(raw[:-1])
elif raw.endswith("m"):
    value = float(raw[:-1]) * 60.0
elif raw.endswith("h"):
    value = float(raw[:-1]) * 3600.0
else:
    value = float(raw)
print(max(0, int(value)))
PY
}

locust_cmdline() {
  local pod="$1"
  kubectl --context "$KUBE_CONTEXT" exec -n "$NS" "$pod" -- sh -lc "
    for f in /proc/[0-9]*/cmdline; do
      cmd=\$(tr '\000' ' ' < \"\$f\" 2>/dev/null || true)
      case \"\$cmd\" in
        /usr/local/bin/python*' /usr/local/bin/locust '*'${LOCUSTFILE}'*) echo \"\$cmd\" ;;
      esac
    done
  "
}

wait_master_started() {
  local scenario="$1"
  local deadline=$((SECONDS + 120))
  while (( SECONDS < deadline )); do
    if [[ -n "$(locust_cmdline "$MASTER_POD")" ]]; then
      return 0
    fi
    sleep 2
  done
  echo "[singlechat-scenarios] ${scenario}: master process did not start within 120s" >&2
  return 1
}

wait_master_finished() {
  local scenario="$1"
  while true; do
    if [[ -z "$(locust_cmdline "$MASTER_POD")" ]]; then
      return 0
    fi
    sleep 30
    echo "[singlechat-scenarios] ${scenario}: still running"
  done
}

archive_logs() {
  local scenario="$1"
  kubectl --context "$KUBE_CONTEXT" exec -n "$NS" "$MASTER_POD" -- sh -lc "
    mkdir -p /tmp/logs
    cp /tmp/singlechat-master.log /tmp/logs/${scenario}_master.log 2>/dev/null || true
  " || true
  for pod in "${worker_pods[@]}"; do
    kubectl --context "$KUBE_CONTEXT" exec -n "$NS" "$pod" -- sh -lc "
      mkdir -p /tmp/logs
      for f in /tmp/singlechat-worker-*.log; do
        [ -f \"\$f\" ] || continue
        cp \"\$f\" \"/tmp/logs/${scenario}_\$(basename \"\$f\")\" 2>/dev/null || true
      done
    " || true
  done
}

run_scenario() {
  local name="$1"
  local users="$2"
  local interval_s="$3"
  local bytes="$4"
  local step_users="$5"
  local run_time="$6"
  local step_interval_s="$7"
  local description="$8"
  local csv_prefix="${CSV_BASE}_${name}"

  echo "[singlechat-scenarios] start ${name}: ${description}"
  echo "[singlechat-scenarios] users=${users} interval_s=${interval_s} bytes=${bytes} run_time=${run_time} step_users=${step_users} step_interval_s=${step_interval_s} expect_workers=${expect_workers}"

  SINGLECHAT_SEND_STEP_USERS="${step_users}" \
  SINGLECHAT_SEND_STEP_INTERVAL_S="${step_interval_s}" \
  SINGLECHAT_MESSAGE_INTERVAL_S="${interval_s}" \
  SINGLECHAT_MESSAGE_BYTES="${bytes}" \
  SINGLECHAT_MESSAGE_PATTERN="${MESSAGE_PATTERN}" \
  CSV_PREFIX="${csv_prefix}" \
  WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD}" \
  "${START_SCRIPT}" "${users}" "${SPAWN_RATE}" "${run_time}" "${expect_workers}"

  wait_master_started "$name"
  wait_master_finished "$name"
  archive_logs "$name"
  echo "[singlechat-scenarios] finished ${name}; csv_prefix=${csv_prefix}"
}

cooldown_seconds="$(duration_to_seconds "$COOLDOWN_AFTER_SCENARIO")"

run_scenario "s01_500u_1rps_500b" 500 1.0 500 100 "${RUN_TIME}" 120 "500 users, 1 msg/s, 500 bytes, add 100 senders every 120s"
echo "[singlechat-scenarios] cooldown ${COOLDOWN_AFTER_SCENARIO}"
sleep "$cooldown_seconds"

run_scenario "s02_500u_1rps_1kb" 500 1.0 1024 100 "${RUN_TIME}" 120 "500 users, 1 msg/s, 1KB, add 100 senders every 120s"
echo "[singlechat-scenarios] cooldown ${COOLDOWN_AFTER_SCENARIO}"
sleep "$cooldown_seconds"

run_scenario "s03_100u_5rps_80b" 100 0.2 80 100 "${RUN_TIME}" 120 "100 users, 5 msg/s, 80 bytes, add 100 senders every 120s"
echo "[singlechat-scenarios] cooldown ${COOLDOWN_AFTER_SCENARIO}"
sleep "$cooldown_seconds"

run_scenario "s04_500u_step100_120s_10h" 500 1.0 0 100 "10h" 120 "500 users, add 100 senders every 120s, 10h"
echo "[singlechat-scenarios] all scenarios finished"
