#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_POD_PREFIX="${WORKER_POD_PREFIX:-shijian-jmeter-qa-sdb-64c-worker}"
WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD:-4}"
EXPECT_WORKERS="${1:-${EXPECT_WORKERS:-}}"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_singlechat_online.py}"

build_worker_pods() {
  local worker_pod_count="$1"
  local pods=()

  if [[ -n "${WORKER_PODS:-}" ]]; then
    # shellcheck disable=SC2206
    pods=(${WORKER_PODS})
  else
    local i=0
    while [[ "$i" -lt "$worker_pod_count" ]]; do
      pods+=("${WORKER_POD_PREFIX}-${i}")
      i=$((i + 1))
    done
  fi

  printf '%s\n' "${pods[@]}"
}

usage() {
  cat <<EOF
Usage:
  $0 [EXPECT_WORKERS]

Environment:
  NS=${NS}
  MASTER_POD=${MASTER_POD}
  WORKER_PODS=${WORKER_PODS:-<auto: ${WORKER_POD_PREFIX}-0..N>}
  WORKER_POD_PREFIX=${WORKER_POD_PREFIX}
  WORKER_PROCESSES_PER_POD=${WORKER_PROCESSES_PER_POD}
  EXPECT_WORKERS=${EXPECT_WORKERS:-<required unless WORKER_PODS is set>}
  LOCUSTFILE=${LOCUSTFILE}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

if [[ "${WORKER_PROCESSES_PER_POD}" -lt 1 ]]; then
  echo "[singlechat-stop] worker_processes_per_pod must be >= 1" >&2
  exit 1
fi

if [[ -z "${EXPECT_WORKERS}" ]]; then
  if [[ -z "${WORKER_PODS:-}" ]]; then
    echo "[singlechat-stop] expect_workers is required when WORKER_PODS is not set" >&2
    exit 1
  fi
  # shellcheck disable=SC2206
  worker_pods_from_env=(${WORKER_PODS})
  worker_pod_count=${#worker_pods_from_env[@]}
else
  if (( EXPECT_WORKERS % WORKER_PROCESSES_PER_POD != 0 )); then
    echo "[singlechat-stop] expect_workers (${EXPECT_WORKERS}) must be divisible by worker_processes_per_pod (${WORKER_PROCESSES_PER_POD}) when auto-building worker pods" >&2
    exit 1
  fi
  worker_pod_count=$((EXPECT_WORKERS / WORKER_PROCESSES_PER_POD))
fi

WORKER_POD_LIST=()
while IFS= read -r pod; do
  WORKER_POD_LIST+=("$pod")
done < <(build_worker_pods "$worker_pod_count")
if [[ "${#WORKER_POD_LIST[@]}" -lt 1 ]]; then
  echo "[singlechat-stop] worker pod list is empty" >&2
  exit 1
fi

stop_pod() {
  local pod="$1"
  echo "[singlechat-stop] killing locust in ${pod}"
  kubectl exec -n "$NS" "$pod" -- sh -lc "
    for f in /proc/[0-9]*/cmdline; do
      cmd=\$(tr '\000' ' ' < \"\$f\" 2>/dev/null || true)
      case \"\$cmd\" in
        /usr/local/bin/python*' /usr/local/bin/locust '*'${LOCUSTFILE}'*)
          pid=\${f#/proc/}
          pid=\${pid%/cmdline}
          kill -9 \"\$pid\" 2>/dev/null || true
          ;;
      esac
    done
  " || true
}

echo "[singlechat-stop] master=${MASTER_POD}"
echo "[singlechat-stop] workers=${WORKER_POD_LIST[*]}"
stop_pod "$MASTER_POD"
for pod in "${WORKER_POD_LIST[@]}"; do
  stop_pod "$pod"
done
