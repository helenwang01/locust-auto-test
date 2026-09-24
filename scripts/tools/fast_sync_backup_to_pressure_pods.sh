#!/usr/bin/env bash
set -euo pipefail

SRC="${SRC:-/Users/easemob/Desktop/pressure-pod-code-backup-20260731-224346}"
NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_PODS=(${WORKER_PODS:-shijian-jmeter-qa-sdb-64c-worker-0 shijian-jmeter-qa-sdb-64c-worker-1 shijian-jmeter-qa-sdb-64c-worker-2 shijian-jmeter-qa-sdb-64c-worker-3 shijian-jmeter-qa-sdb-64c-worker-4 shijian-jmeter-qa-sdb-64c-worker-5})
TARGET_DIR="${TARGET_DIR:-/app}"
REMOTE_TAR="${REMOTE_TAR:-/tmp/app.clean.tar}"
LOCAL_TAR="${LOCAL_TAR:-/private/tmp/pressure-pod-code-backup.clean.tar}"
SYNC_JOBS="${SYNC_JOBS:-4}"
VERIFY_FILES=(${VERIFY_FILES:-loadtests/longconn/locustfile_groupchat_online.py loadtests/common/config_center.py config/config.yaml})
KUBE_CONTEXT="${KUBE_CONTEXT:-}"

usage() {
  cat <<EOF
Usage:
  $0

Fast sync a local pressure-pod code backup to master and worker pods.
It creates one clean tarball locally, copies it to pods in parallel, then
extracts it into TARGET_DIR in parallel.

Environment:
  SRC=${SRC}
  NS=${NS}
  MASTER_POD=${MASTER_POD}
  WORKER_PODS=${WORKER_PODS[*]}
  TARGET_DIR=${TARGET_DIR}
  REMOTE_TAR=${REMOTE_TAR}
  LOCAL_TAR=${LOCAL_TAR}
  SYNC_JOBS=${SYNC_JOBS}
  VERIFY_FILES=${VERIFY_FILES[*]}
  KUBE_CONTEXT=${KUBE_CONTEXT:-<current-context>}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

if [[ ! -d "$SRC" ]]; then
  echo "[fast-sync] source directory not found: $SRC" >&2
  exit 1
fi
if ! [[ "$SYNC_JOBS" =~ ^[0-9]+$ ]] || [[ "$SYNC_JOBS" -lt 1 ]]; then
  echo "[fast-sync] SYNC_JOBS must be an integer >= 1, current=${SYNC_JOBS}" >&2
  exit 1
fi

PODS=("$MASTER_POD" "${WORKER_PODS[@]}")
KUBECTL_ARGS=()
if [[ -n "$KUBE_CONTEXT" ]]; then
  KUBECTL_ARGS+=(--context "$KUBE_CONTEXT")
fi

run_parallel() {
  local status=0
  local batch=()
  for pod in "${PODS[@]}"; do
    "$@" "$pod" &
    batch+=("$!")
    if [[ "${#batch[@]}" -ge "$SYNC_JOBS" ]]; then
      for pid in "${batch[@]}"; do
        if ! wait "$pid"; then
          status=1
        fi
      done
      batch=()
    fi
  done
  if [[ "${#batch[@]}" -gt 0 ]]; then
    for pid in "${batch[@]}"; do
      if ! wait "$pid"; then
        status=1
      fi
    done
  fi
  return "$status"
}

copy_to_pod() {
  local pod="$1"
  echo "[fast-sync] copy tar to ${pod}"
  kubectl "${KUBECTL_ARGS[@]}" cp "$LOCAL_TAR" "${NS}/${pod}:${REMOTE_TAR}"
}

extract_on_pod() {
  local pod="$1"
  echo "[fast-sync] extract on ${pod}"
  kubectl "${KUBECTL_ARGS[@]}" exec -n "$NS" "$pod" -- sh -lc \
    "mkdir -p '$TARGET_DIR' && find '$TARGET_DIR' -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar -C '$TARGET_DIR' -xf '$REMOTE_TAR' && rm -f '$REMOTE_TAR'"
}

verify_pod() {
  local pod="$1"
  echo "[fast-sync] verify ${pod}"
  kubectl "${KUBECTL_ARGS[@]}" exec -n "$NS" "$pod" -- sh -lc \
    "cd '$TARGET_DIR' && sha256sum ${VERIFY_FILES[*]}"
}

echo "[fast-sync] source=${SRC}"
echo "[fast-sync] target=${NS}:${TARGET_DIR}"
echo "[fast-sync] context=${KUBE_CONTEXT:-<current-context>}"
echo "[fast-sync] pods=${PODS[*]}"
echo "[fast-sync] create clean tar: ${LOCAL_TAR}"

rm -f "$LOCAL_TAR"
COPYFILE_DISABLE=1 tar \
  --exclude='.git' \
  --exclude='._*' \
  --exclude='.DS_Store' \
  -C "$SRC" \
  -cf "$LOCAL_TAR" \
  .
ls -lh "$LOCAL_TAR"

run_parallel copy_to_pod
run_parallel extract_on_pod

echo "[fast-sync] local hashes"
(
  cd "$SRC"
  shasum -a 256 "${VERIFY_FILES[@]}"
)

run_parallel verify_pod

echo "[fast-sync] done"
