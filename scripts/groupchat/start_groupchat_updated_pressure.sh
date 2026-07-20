#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

export LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_groupchat_online.py}"
export CSV_PREFIX="${CSV_PREFIX:-/tmp/logs/groupchat_updated}"
export GROUPCHAT_SEND_STEP_GROUPS="${GROUPCHAT_SEND_STEP_GROUPS:-100}"
export GROUPCHAT_SEND_STEP_INTERVAL_S="${GROUPCHAT_SEND_STEP_INTERVAL_S:-300}"

EXTRA_ARGS=(
  "--group-send-step-groups" "${GROUPCHAT_SEND_STEP_GROUPS}"
  "--group-send-step-interval-s" "${GROUPCHAT_SEND_STEP_INTERVAL_S}"
)

if [[ -n "${GROUPCHAT_SEND_SCHEDULE:-}" ]]; then
  EXTRA_ARGS+=("--group-send-schedule" "${GROUPCHAT_SEND_SCHEDULE}")
fi

exec "${SCRIPT_DIR}/start_groupchat_pressure.sh" "$@" "${EXTRA_ARGS[@]}"
