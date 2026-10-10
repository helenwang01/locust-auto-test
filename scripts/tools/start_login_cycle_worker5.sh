#!/usr/bin/env bash
set -euo pipefail

# Login cycle on worker-5: connect, login, disconnect, then the next account.
# Does not use locustfile_ntp_online.py and does not touch mix A/B pods.
# Accounts rotate through yc1..yc100000. Login QPS follows LOGIN_QPS_SCHEDULE.

NS="${NS:-shijiange-jmeter-qa}"
KUBE_CONTEXT="${KUBE_CONTEXT:-tke-sdb}"
LOGIN_POD="${LOGIN_POD:-shijian-jmeter-qa-sdb-64c-worker-5}"
ACTIVE_ENV="${ACTIVE_ENV:-imqalite}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_login_cycle.py}"

LOGIN_USERS="${LOGIN_USERS:-400}"
LOGIN_SPAWN_RATE="${LOGIN_SPAWN_RATE:-50}"
LOGIN_RUN_TIME="${LOGIN_RUN_TIME:-10m}"
LOGIN_USER_START_INDEX="${LOGIN_USER_START_INDEX:-1}"
LOGIN_ACCOUNT_COUNT="${LOGIN_ACCOUNT_COUNT:-100000}"
LOGIN_QPS_SCHEDULE="${LOGIN_QPS_SCHEDULE:-0:200,60:400,120:600,180:800,240:1000,300:1200,360:1400,420:1600,480:1800,540:2000}"
LOGIN_CSV_PREFIX="${LOGIN_CSV_PREFIX:-/tmp/logs/login_cycle_worker5}"
LOGIN_LOG="${LOGIN_LOG:-/tmp/login-cycle-worker5.log}"

usage() {
  cat <<EOF
Usage:
  $0

Start login-cycle Locust on worker-5 (connect + login + disconnect):
  pod=${LOGIN_POD} loop_users=${LOGIN_USERS} accounts=yc${LOGIN_USER_START_INDEX}.. pool=${LOGIN_ACCOUNT_COUNT}
  active_env=${ACTIVE_ENV} run_time=${LOGIN_RUN_TIME}
  qps_schedule=${LOGIN_QPS_SCHEDULE}

-u is the number of looping users, not the account pool.
Login QPS is limited by --login-qps-schedule inside this one Locust process.

Does not start or stop start_mix_pressure.sh / start_mix_pressure_imqalite.sh / start_login_online_worker5.sh.

Main environment overrides:
  NS=${NS}
  KUBE_CONTEXT=${KUBE_CONTEXT:-<current>}
  LOGIN_POD=${LOGIN_POD}
  ACTIVE_ENV=${ACTIVE_ENV}
  LOGIN_USERS=${LOGIN_USERS}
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

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LOCAL_LOCUSTFILE="${REPO_ROOT}/loadtests/longconn/locustfile_login_cycle.py"

assert_no_existing_locustfile "${LOGIN_POD}" "${LOCUSTFILE}"
ensure_active_env "${LOGIN_POD}"

echo "[login-cycle] sync ${LOCAL_LOCUSTFILE} -> ${LOGIN_POD}:/app/${LOCUSTFILE}"
if [[ "${#KUBECTL_ARGS[@]}" -gt 0 ]]; then
  kubectl "${KUBECTL_ARGS[@]}" cp "${LOCAL_LOCUSTFILE}" "${NS}/${LOGIN_POD}:/app/${LOCUSTFILE}"
else
  kubectl cp "${LOCAL_LOCUSTFILE}" "${NS}/${LOGIN_POD}:/app/${LOCUSTFILE}"
fi

echo "[login-cycle] pod=${LOGIN_POD} loop_users=${LOGIN_USERS} yc${LOGIN_USER_START_INDEX} pool=${LOGIN_ACCOUNT_COUNT} locustfile=${LOCUSTFILE}"
run_exec "${LOGIN_POD}" "
  mkdir -p /tmp/logs
  nohup locust -f ${LOCUSTFILE} \
    --headless -u ${LOGIN_USERS} -r ${LOGIN_SPAWN_RATE} -t ${LOGIN_RUN_TIME} \
    --user-start-index ${LOGIN_USER_START_INDEX} \
    --login-account-count ${LOGIN_ACCOUNT_COUNT} \
    --login-qps-schedule '${LOGIN_QPS_SCHEDULE}' \
    --csv ${LOGIN_CSV_PREFIX} --csv-full-history \
    > ${LOGIN_LOG} 2>&1 < /dev/null &
  echo \$!
"

echo "[login-cycle] started active_env=${ACTIVE_ENV}. Log:"
echo "  ${LOGIN_POD}:${LOGIN_LOG}"
echo "Stop with: scripts/tools/stop_login_cycle_worker5.sh"
