#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

export KUBE_CONTEXT="${KUBE_CONTEXT:-tke-sdb}"
export NS="${NS:-shijiange-jmeter-qa}"
export MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
export WORKER_PODS="${WORKER_PODS:-shijian-jmeter-qa-sdb-64c-worker-5}"
export WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD:-4}"
export SINGLECHAT_SEND_STEP_USERS="${SINGLECHAT_SEND_STEP_USERS:-100}"
export SINGLECHAT_SEND_STEP_INTERVAL_S="${SINGLECHAT_SEND_STEP_INTERVAL_S:-60}"
export CSV_PREFIX="${CSV_PREFIX:-/tmp/logs/singlechat_updated_worker5}"

exec "${SCRIPT_DIR}/start_singlechat_updated_pressure.sh" "${1:-2000}" "${2:-50}" "${3:-60m}" "${4:-4}" "${@:5}"
