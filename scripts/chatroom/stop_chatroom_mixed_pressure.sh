#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_POD_PREFIX="${WORKER_POD_PREFIX:-shijian-jmeter-qa-sdb-64c-worker}"
MAIN_WORKER_PODS="${MAIN_WORKER_PODS:-${WORKER_POD_PREFIX}-0 ${WORKER_POD_PREFIX}-1 ${WORKER_POD_PREFIX}-2 ${WORKER_POD_PREFIX}-3 ${WORKER_POD_PREFIX}-4}"
SIDE_POD="${SIDE_POD:-${WORKER_POD_PREFIX}-5}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_chatroom_online.py}"

usage() {
  cat <<EOF
Usage:
  $0

Environment:
  NS=${NS}
  MASTER_POD=${MASTER_POD}
  MAIN_WORKER_PODS=${MAIN_WORKER_PODS}
  SIDE_POD=${SIDE_POD}
  LOCUSTFILE=${LOCUSTFILE}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

stop_pod() {
  local pod="$1"
  echo "[chatroom-mixed-stop] killing locust in ${pod}"
  kubectl exec -n "$NS" "$pod" -- sh -lc "
    pkill -9 -f '[l]ocust.*${LOCUSTFILE}' || true
    pkill -9 -f '[l]ocust.*locustfile_chatroom_online.py' || true
    pkill -9 -f '[l]ocust.*--worker' || true
    pkill -9 -f '[l]ocust.*--master' || true
  " || true
}

main_worker_pods=()
# shellcheck disable=SC2206
main_worker_pods=(${MAIN_WORKER_PODS})

echo "[chatroom-mixed-stop] master=${MASTER_POD}"
echo "[chatroom-mixed-stop] main_workers=${MAIN_WORKER_PODS}"
echo "[chatroom-mixed-stop] side_pod=${SIDE_POD}"

stop_pod "$MASTER_POD"
for pod in "${main_worker_pods[@]}"; do
  stop_pod "$pod"
done
stop_pod "$SIDE_POD"
