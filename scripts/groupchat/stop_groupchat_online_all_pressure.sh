#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKER_POD_COUNT="${WORKER_POD_COUNT:-6}"
WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD:-4}"
EXPECT_WORKERS="${1:-${EXPECT_WORKERS:-$((WORKER_POD_COUNT * WORKER_PROCESSES_PER_POD))}}"

exec env \
  LOCUSTFILE="loadtests/longconn/locustfile_groupchat_online_all.py" \
  WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD}" \
  "${SCRIPT_DIR}/stop_groupchat_pressure.sh" "${EXPECT_WORKERS}"
