#!/usr/bin/env bash
set -euo pipefail

SRC="${SRC:-/Users/easemob/Desktop/shijiange-jmeter-qa-app-backup-current}"
NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_PODS=(${WORKER_PODS:-shijian-jmeter-qa-sdb-64c-worker-0 shijian-jmeter-qa-sdb-64c-worker-1 shijian-jmeter-qa-sdb-64c-worker-2 shijian-jmeter-qa-sdb-64c-worker-3 shijian-jmeter-qa-sdb-64c-worker-4 shijian-jmeter-qa-sdb-64c-worker-5 shijian-jmeter-qa-sdb-64c-worker-6 shijian-jmeter-qa-sdb-64c-worker-7 shijian-jmeter-qa-sdb-64c-worker-8 shijian-jmeter-qa-sdb-64c-worker-9 shijian-jmeter-qa-sdb-64c-worker-10 shijian-jmeter-qa-sdb-64c-worker-11})
TARGET_DIR="${TARGET_DIR:-/app}"

usage() {
  cat <<EOF
Usage:
  $0

Environment:
  SRC=${SRC}
  NS=${NS}
  MASTER_POD=${MASTER_POD}
  WORKER_PODS=${WORKER_PODS[*]}
  TARGET_DIR=${TARGET_DIR}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

if [[ ! -d "$SRC" ]]; then
  echo "[sync] source directory not found: $SRC" >&2
  exit 1
fi

sync_to_pod() {
  local pod="$1"
  echo "[sync] copying to ${pod}"
  tar --exclude='.DS_Store' -C "$SRC" -cf - . \
    | kubectl exec -i -n "$NS" "$pod" -- sh -lc "mkdir -p '$TARGET_DIR' && find '$TARGET_DIR' -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar -C '$TARGET_DIR' -xf -"
}

sync_to_pod "$MASTER_POD"
for pod in "${WORKER_PODS[@]}"; do
  sync_to_pod "$pod"
done

echo "[sync] done"
