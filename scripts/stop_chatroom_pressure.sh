#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_PODS=(${WORKER_PODS:-shijian-jmeter-qa-sdb-64c-worker-0 shijian-jmeter-qa-sdb-64c-worker-1 shijian-jmeter-qa-sdb-64c-worker-2 shijian-jmeter-qa-sdb-64c-worker-3})
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_chatroom_online.py}"

usage() {
  cat <<EOF
Usage:
  $0

Environment:
  NS=${NS}
  MASTER_POD=${MASTER_POD}
  WORKER_PODS=${WORKER_PODS[*]}
  LOCUSTFILE=${LOCUSTFILE}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

stop_pod() {
  local pod="$1"
  echo "[chatroom-stop] killing locust in ${pod}"
  kubectl exec -n "$NS" "$pod" -- sh -lc "pkill -9 -f 'locust.*${LOCUSTFILE}' || pkill -9 -f 'locust.*locustfile_chatroom_online.py' || pkill -9 -f '^locust$' || true"
}

stop_pod "$MASTER_POD"
for pod in "${WORKER_PODS[@]}"; do
  stop_pod "$pod"
done
