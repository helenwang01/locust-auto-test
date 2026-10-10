#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
KUBE_CONTEXT="${KUBE_CONTEXT:-tke-sdb}"
LOGIN_POD="${LOGIN_POD:-shijian-jmeter-qa-sdb-64c-worker-5}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_login_cycle.py}"

usage() {
  cat <<EOF
Usage:
  $0

Stop login-cycle Locust started by scripts/tools/start_login_cycle_worker5.sh.
Does not touch mix A/B or locustfile_ntp_online.py.

Environment:
  NS=${NS}
  KUBE_CONTEXT=${KUBE_CONTEXT:-<current>}
  LOGIN_POD=${LOGIN_POD}
  LOCUSTFILE=${LOCUSTFILE}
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

echo "[login-cycle-stop] pod=${LOGIN_POD} locustfile=${LOCUSTFILE}"
if [[ "${#KUBECTL_ARGS[@]}" -gt 0 ]]; then
  kubectl "${KUBECTL_ARGS[@]}" exec -n "${NS}" "${LOGIN_POD}" -- sh -lc "
    pkill -9 -f '[l]ocust.*${LOCUSTFILE}' || true
  " || true
else
  kubectl exec -n "${NS}" "${LOGIN_POD}" -- sh -lc "
    pkill -9 -f '[l]ocust.*${LOCUSTFILE}' || true
  " || true
fi

echo "[login-cycle-stop] done"
