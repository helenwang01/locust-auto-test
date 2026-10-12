#!/usr/bin/env bash
set -euo pipefail

# Login cycle on worker-1 / worker-3 / worker-4 / worker-5.
# Each pod runs its own Locust process: connect, login, disconnect, next account.
# LOGIN_QPS_SCHEDULE is the cluster total. It is split evenly across the pods.
# Accounts yc1..yc100000 are split into four disjoint ranges.
# These pods overlap mix B (worker-1 / worker-3 / worker-4). Do not run both together.
# Does not use locustfile_ntp_online.py and does not touch mix A (master-0 / worker-0 / worker-2).

NS="${NS:-shijiange-jmeter-qa}"
KUBE_CONTEXT="${KUBE_CONTEXT:-tke-sdb}"
LOGIN_PODS="${LOGIN_PODS:-shijian-jmeter-qa-sdb-64c-worker-1 shijian-jmeter-qa-sdb-64c-worker-3 shijian-jmeter-qa-sdb-64c-worker-4 shijian-jmeter-qa-sdb-64c-worker-5}"
ACTIVE_ENV="${ACTIVE_ENV:-imqalite}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_login_cycle.py}"

LOGIN_USERS_PER_POD="${LOGIN_USERS_PER_POD:-100}"
LOGIN_SPAWN_RATE="${LOGIN_SPAWN_RATE:-50}"
LOGIN_RUN_TIME="${LOGIN_RUN_TIME:-50m}"
LOGIN_USER_START_INDEX="${LOGIN_USER_START_INDEX:-1}"
LOGIN_ACCOUNT_COUNT="${LOGIN_ACCOUNT_COUNT:-100000}"
LOGIN_QPS_SCHEDULE="${LOGIN_QPS_SCHEDULE:-0:200,300:400,600:600,900:800,1200:1000,1500:1200,1800:1400,2100:1600,2400:1800,2700:2000}"
LOGIN_CSV_PREFIX="${LOGIN_CSV_PREFIX:-/tmp/logs/login_cycle}"
LOGIN_LOG_PREFIX="${LOGIN_LOG_PREFIX:-/tmp/login-cycle}"

usage() {
  cat <<EOF
Usage:
  $0

Start login-cycle Locust on worker-1, worker-3, worker-4, and worker-5:
  pods=${LOGIN_PODS}
  loop_users_per_pod=${LOGIN_USERS_PER_POD} accounts=yc${LOGIN_USER_START_INDEX} pool=${LOGIN_ACCOUNT_COUNT}
  active_env=${ACTIVE_ENV} run_time=${LOGIN_RUN_TIME}
  total_qps_schedule=${LOGIN_QPS_SCHEDULE}

LOGIN_QPS_SCHEDULE is the total login rate. Each pod receives total/pod_count.
Account ranges do not overlap. -u is the looping users on one pod, not the account pool.

Does not start or stop mix A, mix B, or start_login_online_worker5.sh.
worker-1 / worker-3 / worker-4 are also used by start_mix_pressure_imqalite.sh.

Main environment overrides:
  NS=${NS}
  KUBE_CONTEXT=${KUBE_CONTEXT:-<current>}
  LOGIN_PODS=${LOGIN_PODS}
  ACTIVE_ENV=${ACTIVE_ENV}
  LOGIN_USERS_PER_POD=${LOGIN_USERS_PER_POD}
  LOGIN_SPAWN_RATE=${LOGIN_SPAWN_RATE}
  LOGIN_RUN_TIME=${LOGIN_RUN_TIME}
  LOGIN_USER_START_INDEX=${LOGIN_USER_START_INDEX}
  LOGIN_ACCOUNT_COUNT=${LOGIN_ACCOUNT_COUNT}
  LOGIN_QPS_SCHEDULE=${LOGIN_QPS_SCHEDULE}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

read -r -a POD_LIST <<< "${LOGIN_PODS}"
POD_COUNT="${#POD_LIST[@]}"
if [[ "${POD_COUNT}" -lt 1 ]]; then
  echo "[login-cycle] LOGIN_PODS is empty" >&2
  exit 1
fi
if (( LOGIN_ACCOUNT_COUNT % POD_COUNT != 0 )); then
  echo "[login-cycle] LOGIN_ACCOUNT_COUNT=${LOGIN_ACCOUNT_COUNT} is not divisible by ${POD_COUNT} pods" >&2
  exit 1
fi
ACCOUNTS_PER_POD="$((LOGIN_ACCOUNT_COUNT / POD_COUNT))"

PER_POD_QPS_SCHEDULE=""
IFS=',' read -r -a QPS_STEPS <<< "${LOGIN_QPS_SCHEDULE}"
for step in "${QPS_STEPS[@]}"; do
  offset="${step%%:*}"
  qps="${step##*:}"
  if [[ ! "${qps}" =~ ^[0-9]+$ ]] || (( qps % POD_COUNT != 0 )); then
    echo "[login-cycle] QPS step ${step} is not divisible by ${POD_COUNT} pods" >&2
    exit 1
  fi
  per_qps="$((qps / POD_COUNT))"
  if [[ -n "${PER_POD_QPS_SCHEDULE}" ]]; then
    PER_POD_QPS_SCHEDULE+=","
  fi
  PER_POD_QPS_SCHEDULE+="${offset}:${per_qps}"
done

KUBECTL_ARGS=()
if [[ -n "${KUBE_CONTEXT}" ]]; then
  KUBECTL_ARGS+=(--context "${KUBE_CONTEXT}")
fi

run_exec() {
  local pod="$1"
  shift
  if [[ "${#KUBECTL_ARGS[@]}" -gt 0 ]]; then
    kubectl "${KUBECTL_ARGS[@]}" exec -n "${NS}" "${pod}" -- sh -lc "$*"
  else
    kubectl exec -n "${NS}" "${pod}" -- sh -lc "$*"
  fi
}

assert_no_existing_locustfile() {
  local pod="$1"
  local locustfile="$2"
  local existing
  existing="$(run_exec "${pod}" "
    ps -eo args= | grep -E '[l]ocust .*${locustfile}' || true
  ")"
  if [[ -n "${existing}" ]]; then
    echo "[login-cycle] existing ${locustfile} process found in ${pod}; stop it first" >&2
    echo "${existing}" >&2
    exit 1
  fi
}

ensure_active_env() {
  local pod="$1"
  echo "[login-cycle] set active_env=${ACTIVE_ENV} on ${pod}"
  run_exec "${pod}" "python3 -c '
from pathlib import Path
import re, yaml
p = Path(\"/app/config/config.yaml\")
text = p.read_text()
if \"  ${ACTIVE_ENV}:\" not in text:
    raise SystemExit(\"config.yaml missing ${ACTIVE_ENV} block\")
new, n = re.subn(r\"^active_env:\\s*\\S+\", \"active_env: ${ACTIVE_ENV}\", text, count=1, flags=re.M)
if n != 1:
    raise SystemExit(\"active_env replace failed\")
p.write_text(new)
cfg = yaml.safe_load(new)
env = cfg.get(\"active_env\")
if env != \"${ACTIVE_ENV}\":
    raise SystemExit(\"active_env=%s\" % env)
rest = cfg[\"rest\"][env]
locust = cfg[\"locust\"][env]
print(\"active_env\", env)
print(\"rest_url\", rest.get(\"rest_url\"), \"app_key\", rest.get(\"app_key\"))
print(\"locust\", locust.get(\"mode\"), locust.get(\"host\"), locust.get(\"port\"))
'"
}

pod_suffix() {
  local pod="$1"
  echo "${pod##*-}"
}

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LOCAL_LOCUSTFILE="${REPO_ROOT}/${LOCUSTFILE}"
if [[ ! -f "${LOCAL_LOCUSTFILE}" ]]; then
  echo "[login-cycle] local locustfile not found: ${LOCAL_LOCUSTFILE}" >&2
  exit 1
fi

for pod in "${POD_LIST[@]}"; do
  assert_no_existing_locustfile "${pod}" "${LOCUSTFILE}"
done

echo "[login-cycle] pods=${POD_COUNT} total_schedule=${LOGIN_QPS_SCHEDULE}"
echo "[login-cycle] per_pod_schedule=${PER_POD_QPS_SCHEDULE} accounts_per_pod=${ACCOUNTS_PER_POD} run_time=${LOGIN_RUN_TIME}"

pod_index=0
for pod in "${POD_LIST[@]}"; do
  suffix="$(pod_suffix "${pod}")"
  start_index="$((LOGIN_USER_START_INDEX + pod_index * ACCOUNTS_PER_POD))"
  end_index="$((start_index + ACCOUNTS_PER_POD - 1))"
  csv_prefix="${LOGIN_CSV_PREFIX}-worker-${suffix}"
  log_path="${LOGIN_LOG_PREFIX}-worker-${suffix}.log"

  ensure_active_env "${pod}"

  echo "[login-cycle] sync ${LOCAL_LOCUSTFILE} -> ${pod}:/app/${LOCUSTFILE}"
  if [[ "${#KUBECTL_ARGS[@]}" -gt 0 ]]; then
    kubectl "${KUBECTL_ARGS[@]}" cp "${LOCAL_LOCUSTFILE}" "${NS}/${pod}:/app/${LOCUSTFILE}"
  else
    kubectl cp "${LOCAL_LOCUSTFILE}" "${NS}/${pod}:/app/${LOCUSTFILE}"
  fi

  echo "[login-cycle] pod=${pod} loop_users=${LOGIN_USERS_PER_POD} yc${start_index}..yc${end_index}"
  run_exec "${pod}" "
    mkdir -p /tmp/logs
    nohup locust -f ${LOCUSTFILE} \
      --headless -u ${LOGIN_USERS_PER_POD} -r ${LOGIN_SPAWN_RATE} -t ${LOGIN_RUN_TIME} \
      --user-start-index ${start_index} \
      --login-account-count ${ACCOUNTS_PER_POD} \
      --login-qps-schedule '${PER_POD_QPS_SCHEDULE}' \
      --csv ${csv_prefix} --csv-full-history \
      > ${log_path} 2>&1 < /dev/null &
    echo \$!
  "
  pod_index="$((pod_index + 1))"
done

echo "[login-cycle] started active_env=${ACTIVE_ENV}. Logs:"
for pod in "${POD_LIST[@]}"; do
  suffix="$(pod_suffix "${pod}")"
  echo "  ${pod}:${LOGIN_LOG_PREFIX}-worker-${suffix}.log"
done
echo "Stop with: scripts/tools/stop_login_cycle_worker5.sh"
