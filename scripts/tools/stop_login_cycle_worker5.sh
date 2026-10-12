#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
KUBE_CONTEXT="${KUBE_CONTEXT:-tke-sdb}"
LOGIN_PODS="${LOGIN_PODS:-shijian-jmeter-qa-sdb-64c-worker-1 shijian-jmeter-qa-sdb-64c-worker-3 shijian-jmeter-qa-sdb-64c-worker-4 shijian-jmeter-qa-sdb-64c-worker-5}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_login_cycle.py}"

usage() {
  cat <<EOF
Usage:
  $0

Stop login-cycle Locust started by scripts/tools/start_login_cycle_worker5.sh
on worker-1, worker-3, worker-4, and worker-5.
Does not touch mix A or locustfile_ntp_online.py.

Environment:
  NS=${NS}
  KUBE_CONTEXT=${KUBE_CONTEXT:-<current>}
  LOGIN_PODS=${LOGIN_PODS}
  LOCUSTFILE=${LOCUSTFILE}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

read -r -a POD_LIST <<< "${LOGIN_PODS}"

KUBECTL_ARGS=()
if [[ -n "${KUBE_CONTEXT}" ]]; then
  KUBECTL_ARGS+=(--context "${KUBE_CONTEXT}")
fi

failed=0
for pod in "${POD_LIST[@]}"; do
  echo "[login-cycle-stop] pod=${pod} locustfile=${LOCUSTFILE}"
  if [[ "${#KUBECTL_ARGS[@]}" -gt 0 ]]; then
    kubectl_status=0
    kubectl "${KUBECTL_ARGS[@]}" exec -n "${NS}" "${pod}" -- sh -lc "
      pkill -TERM -f '[l]ocust.*${LOCUSTFILE}' || true
      sleep 5
      pkill -9 -f '[l]ocust.*${LOCUSTFILE}' || true
    " || kubectl_status=$?
  else
    kubectl_status=0
    kubectl exec -n "${NS}" "${pod}" -- sh -lc "
      pkill -TERM -f '[l]ocust.*${LOCUSTFILE}' || true
      sleep 5
      pkill -9 -f '[l]ocust.*${LOCUSTFILE}' || true
    " || kubectl_status=$?
  fi
  if (( kubectl_status != 0 )); then
    echo "[login-cycle-stop] kubectl exec failed pod=${pod} status=${kubectl_status}" >&2
    failed=1
  fi
done

if (( failed != 0 )); then
  exit 1
fi

echo "[login-cycle-stop] done"
