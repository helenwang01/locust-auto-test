#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
KUBE_CONTEXT="${KUBE_CONTEXT:-tke-sdb}"
CHATROOM_POD="${CHATROOM_POD:-shijian-jmeter-qa-sdb-64c-worker-1}"
SINGLECHAT_POD="${SINGLECHAT_POD:-shijian-jmeter-qa-sdb-64c-worker-3}"
GROUPCHAT_POD="${GROUPCHAT_POD:-shijian-jmeter-qa-sdb-64c-worker-4}"

usage() {
  cat <<EOF
Usage:
  $0

Stop mixed Locust started by scripts/tools/start_mix_pressure_imqalite.sh.
Does not touch start_mix_pressure.sh pods (master-0 / worker-0 / worker-2).

Environment:
  NS=${NS}
  KUBE_CONTEXT=${KUBE_CONTEXT:-<current>}
  CHATROOM_POD=${CHATROOM_POD}
  SINGLECHAT_POD=${SINGLECHAT_POD}
  GROUPCHAT_POD=${GROUPCHAT_POD}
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

stop_locustfile() {
  local pod="$1"
  local locustfile="$2"
  local label="$3"
  echo "[mix-imqalite-stop] ${label} pod=${pod} locustfile=${locustfile}"
  if [[ "${#KUBECTL_ARGS[@]}" -gt 0 ]]; then
    kubectl "${KUBECTL_ARGS[@]}" exec -n "${NS}" "${pod}" -- sh -lc "
      pkill -9 -f '[l]ocust.*${locustfile}' || true
    " || true
  else
    kubectl exec -n "${NS}" "${pod}" -- sh -lc "
      pkill -9 -f '[l]ocust.*${locustfile}' || true
    " || true
  fi
}

stop_locustfile "${CHATROOM_POD}" "loadtests/longconn/locustfile_chatroom_online.py" "chatroom"
stop_locustfile "${SINGLECHAT_POD}" "loadtests/longconn/locustfile_singlechat_updated.py" "singlechat"
stop_locustfile "${GROUPCHAT_POD}" "loadtests/longconn/locustfile_groupchat_online_all.py" "groupchat"

echo "[mix-imqalite-stop] done"
