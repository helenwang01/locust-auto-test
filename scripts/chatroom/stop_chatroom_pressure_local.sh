#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_chatroom_online.py}"
LOCUSTFILE_BASENAME="$(basename "${LOCUSTFILE}")"
LOG_DIR="${LOG_DIR:-/tmp/logs/chatroom_local}"

usage() {
  cat <<EOF
Usage:
  $0

Stop local chatroom Locust master/worker processes for:
  ${LOCUSTFILE}

Environment:
  LOCUSTFILE=${LOCUSTFILE}
  LOG_DIR=${LOG_DIR}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

echo "[chatroom-local-stop] root=${ROOT}"
echo "[chatroom-local-stop] locustfile=${LOCUSTFILE}"
echo "[chatroom-local-stop] log_dir=${LOG_DIR}"

stopped=0
if [[ -d "${LOG_DIR}" ]]; then
  for pid_file in "${LOG_DIR}"/*.pid; do
    [[ -e "${pid_file}" ]] || continue
    pid="$(cat "${pid_file}" 2>/dev/null || true)"
    if [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null; then
      echo "[chatroom-local-stop] kill pid=${pid} from ${pid_file}"
      kill "${pid}" 2>/dev/null || true
      stopped=1
    fi
  done
fi

# 兜底：按 locustfile 名杀（进程常显示为 python -m locust ...）
matching="$(ps -eo pid=,args= | awk -v needle="${LOCUSTFILE_BASENAME}" 'index($0, "locust") && index($0, needle) { print $1 }' || true)"
if [[ -n "${matching}" ]]; then
  echo "[chatroom-local-stop] matching pids:"
  echo "${matching}"
  # shellcheck disable=SC2086
  kill ${matching} 2>/dev/null || true
  sleep 1
  matching_left="$(ps -eo pid=,args= | awk -v needle="${LOCUSTFILE_BASENAME}" 'index($0, "locust") && index($0, needle) { print $1 }' || true)"
  if [[ -n "${matching_left}" ]]; then
    echo "[chatroom-local-stop] force kill remaining:"
    echo "${matching_left}"
    # shellcheck disable=SC2086
    kill -9 ${matching_left} 2>/dev/null || true
  fi
  stopped=1
fi

rm -f "${LOG_DIR}"/*.pid 2>/dev/null || true

if [[ "${stopped}" -eq 1 ]]; then
  echo "[chatroom-local-stop] stopped"
else
  echo "[chatroom-local-stop] no matching locust process"
fi
