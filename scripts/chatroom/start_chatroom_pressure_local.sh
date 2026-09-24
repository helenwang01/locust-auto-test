#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_chatroom_online.py}"
LOCUSTFILE_BASENAME="$(basename "${LOCUSTFILE}")"
MASTER_HOST="${MASTER_HOST:-127.0.0.1}"
MASTER_PORT="${MASTER_PORT:-5557}"
WORKER_COUNT="${WORKER_COUNT:-8}"
CSV_PREFIX="${CSV_PREFIX:-${ROOT}/out/chatroom_local}"
CSV_FULL_HISTORY="${CSV_FULL_HISTORY:-true}"
LOG_DIR="${LOG_DIR:-/tmp/logs/chatroom_local}"
CHATROOM_MESSAGE_TYPE="${CHATROOM_MESSAGE_TYPE:-custom}"
PYTHON_BIN="${PYTHON_BIN:-}"

usage() {
  cat <<EOF
Usage:
  $0 [USERS] [SPAWN_RATE] [RUN_TIME] [ROOM_COUNT] [USERS_PER_ROOM] [SENDER_PER_ROOM] [ROOM_MSG_RPS] [WORKER_COUNT] [MESSAGE_MULTIPLIER] [EXTRA_ARGS]

Examples:
  $0
  $0 100 10 30m 10 10 3 1 8 --chatroom-message-bytes 1024 --disable-lz4-compression
  CHATROOM_MESSAGE_TYPE=text $0 100 10 30m 10 10 3 1 8

Environment:
  LOCUSTFILE=${LOCUSTFILE}
  MASTER_HOST=${MASTER_HOST}
  MASTER_PORT=${MASTER_PORT}
  WORKER_COUNT=${WORKER_COUNT}
  CSV_PREFIX=${CSV_PREFIX}
  CSV_FULL_HISTORY=${CSV_FULL_HISTORY}
  LOG_DIR=${LOG_DIR}
  CHATROOM_MESSAGE_MULTIPLIER=${CHATROOM_MESSAGE_MULTIPLIER:-1}
  CHATROOM_MESSAGE_TYPE=${CHATROOM_MESSAGE_TYPE}
  PYTHON_BIN=${PYTHON_BIN:-<auto: .venv/bin/python or python3>}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

USERS="${1:-100}"
SPAWN_RATE="${2:-10}"
RUN_TIME="${3:-30m}"
ROOM_COUNT="${4:-10}"
USERS_PER_ROOM="${5:-10}"
SENDER_PER_ROOM="${6:-3}"
ROOM_MSG_RPS="${7:-1}"
if [[ $# -ge 8 && "${8:-}" != --* ]]; then
  WORKER_COUNT="${8}"
fi
MESSAGE_MULTIPLIER="${CHATROOM_MESSAGE_MULTIPLIER:-1}"
if [[ $# -ge 9 && "${9:-}" != --* ]]; then
  MESSAGE_MULTIPLIER="${9}"
  shift 9 || true
elif [[ $# -ge 8 && "${8:-}" != --* ]]; then
  shift 8 || true
else
  shift $(( $# >= 7 ? 7 : $# )) || true
fi
EXTRA_ARGS=("$@")

for ((idx = 0; idx < ${#EXTRA_ARGS[@]}; idx++)); do
  case "${EXTRA_ARGS[$idx]}" in
    --chatroom-message-type)
      next_idx=$((idx + 1))
      if [[ "$next_idx" -ge "${#EXTRA_ARGS[@]}" ]]; then
        echo "[chatroom-local] --chatroom-message-type requires text or custom" >&2
        exit 1
      fi
      CHATROOM_MESSAGE_TYPE="${EXTRA_ARGS[$next_idx]}"
      ;;
    --chatroom-message-type=*)
      CHATROOM_MESSAGE_TYPE="${EXTRA_ARGS[$idx]#--chatroom-message-type=}"
      ;;
  esac
done

is_enabled() {
  case "${1:-}" in
    1|true|TRUE|yes|YES|on|ON) return 0 ;;
    *) return 1 ;;
  esac
}

resolve_python_bin() {
  if [[ -n "${PYTHON_BIN}" ]]; then
    printf '%s\n' "${PYTHON_BIN}"
    return
  fi
  if [[ -x "${ROOT}/.venv/bin/python" ]]; then
    printf '%s\n' "${ROOT}/.venv/bin/python"
    return
  fi
  if command -v python3 >/dev/null 2>&1; then
    command -v python3
    return
  fi
  echo "[chatroom-local] python not found; create .venv and pip install -r requirements.txt" >&2
  exit 1
}

list_matching_procs() {
  ps -eo pid=,args= | awk -v needle="${LOCUSTFILE_BASENAME}" 'index($0, "locust") && index($0, needle) { print }'
}

assert_no_existing_locust() {
  local existing
  existing="$(list_matching_procs || true)"
  if [[ -n "${existing}" ]]; then
    echo "[chatroom-local] existing locust process found; stop it before starting a new run" >&2
    echo "${existing}" >&2
    exit 1
  fi
}

dump_logs() {
  echo "[chatroom-local] ---- master.log (tail) ----" >&2
  tail -n 80 "${LOG_DIR}/master.log" 2>/dev/null || true
  local i
  for i in $(seq 1 "${WORKER_COUNT}"); do
    echo "[chatroom-local] ---- worker-${i}.log (tail) ----" >&2
    tail -n 40 "${LOG_DIR}/worker-${i}.log" 2>/dev/null || true
  done
}

if ! [[ "${WORKER_COUNT}" =~ ^[0-9]+$ ]] || [[ "${WORKER_COUNT}" -lt 1 ]]; then
  echo "[chatroom-local] worker_count must be an integer >= 1" >&2
  exit 1
fi
if ! [[ "${MESSAGE_MULTIPLIER}" =~ ^[0-9]+$ ]] || [[ "${MESSAGE_MULTIPLIER}" -lt 1 ]]; then
  echo "[chatroom-local] message_multiplier must be an integer >= 1" >&2
  exit 1
fi
if [[ "${CHATROOM_MESSAGE_TYPE}" != "text" && "${CHATROOM_MESSAGE_TYPE}" != "custom" ]]; then
  echo "[chatroom-local] chatroom_message_type must be text or custom" >&2
  exit 1
fi
if [[ ! -f "${ROOT}/${LOCUSTFILE}" ]]; then
  echo "[chatroom-local] locustfile not found: ${ROOT}/${LOCUSTFILE}" >&2
  exit 1
fi

PYTHON_BIN="$(resolve_python_bin)"
if ! "${PYTHON_BIN}" -c "import locust" >/dev/null 2>&1; then
  echo "[chatroom-local] locust not installed in ${PYTHON_BIN}; run: ${PYTHON_BIN} -m pip install -r requirements.txt" >&2
  exit 1
fi

LOCUST_USERS="${USERS}"
if (( USERS % WORKER_COUNT != 0 )); then
  LOCUST_USERS=$(( ((USERS + WORKER_COUNT - 1) / WORKER_COUNT) * WORKER_COUNT ))
fi

CSV_ARGS=("--csv" "$CSV_PREFIX")
if is_enabled "$CSV_FULL_HISTORY"; then
  CSV_ARGS+=("--csv-full-history")
fi
CSV_DIR="$(dirname "$CSV_PREFIX")"

SCENE_ARGS=(
  "--room-count" "${ROOM_COUNT}"
  "--users-per-room" "${USERS_PER_ROOM}"
  "--sender-per-room" "${SENDER_PER_ROOM}"
  "--room-msg-rps" "${ROOM_MSG_RPS}"
  "--worker-count" "${WORKER_COUNT}"
  "--chatroom-message-multiplier" "${MESSAGE_MULTIPLIER}"
  "--chatroom-message-type" "${CHATROOM_MESSAGE_TYPE}"
)

mkdir -p "${LOG_DIR}" "${CSV_DIR}"
rm -f "${LOG_DIR}"/*.pid "${LOG_DIR}/master.log" "${LOG_DIR}"/worker-*.log
assert_no_existing_locust

echo "[chatroom-local] root=${ROOT}"
echo "[chatroom-local] python=${PYTHON_BIN}"
echo "[chatroom-local] master=${MASTER_HOST}:${MASTER_PORT} workers=${WORKER_COUNT}"
echo "[chatroom-local] users=${USERS} spawn_rate=${SPAWN_RATE} run_time=${RUN_TIME} rooms=${ROOM_COUNT} users_per_room=${USERS_PER_ROOM} sender_per_room=${SENDER_PER_ROOM} room_msg_rps=${ROOM_MSG_RPS} message_multiplier=${MESSAGE_MULTIPLIER} message_type=${CHATROOM_MESSAGE_TYPE}"
if [[ "${LOCUST_USERS}" != "${USERS}" ]]; then
  echo "[chatroom-local] locust_users=${LOCUST_USERS} effective_users=${USERS} surplus_users=$((LOCUST_USERS - USERS))"
fi
echo "[chatroom-local] locustfile=${LOCUSTFILE} csv_prefix=${CSV_PREFIX} log_dir=${LOG_DIR}"
if [[ ${#EXTRA_ARGS[@]} -gt 0 ]]; then
  echo "[chatroom-local] extra_args=${EXTRA_ARGS[*]}"
fi

start_detached() {
  local log_file="$1"
  local pid_file="$2"
  shift 2
  # setsid + nohup: 脱离终端，避免脚本退出后进程被带走
  setsid nohup "$@" >"${log_file}" 2>&1 < /dev/null &
  local pid=$!
  echo "${pid}" >"${pid_file}"
  echo "${pid}"
}

PIDS=()
for i in $(seq 1 "${WORKER_COUNT}"); do
  pid="$(start_detached \
    "${LOG_DIR}/worker-${i}.log" \
    "${LOG_DIR}/worker-${i}.pid" \
    "${PYTHON_BIN}" -m locust -f "${LOCUSTFILE}" \
      --worker \
      --master-host="${MASTER_HOST}" \
      --master-port="${MASTER_PORT}" \
      "${SCENE_ARGS[@]}" \
      ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}
  )"
  PIDS+=("${pid}")
  echo "[chatroom-local] started worker-${i} pid=${pid}"
done

sleep 1

master_pid="$(start_detached \
  "${LOG_DIR}/master.log" \
  "${LOG_DIR}/master.pid" \
  "${PYTHON_BIN}" -m locust -f "${LOCUSTFILE}" \
    --master \
    --headless \
    --expect-workers "${WORKER_COUNT}" \
    --worker-count "${WORKER_COUNT}" \
    -u "${LOCUST_USERS}" \
    -r "${SPAWN_RATE}" \
    -t "${RUN_TIME}" \
    "${SCENE_ARGS[@]}" \
    "${CSV_ARGS[@]}" \
    ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}
)"
PIDS+=("${master_pid}")
echo "[chatroom-local] started master pid=${master_pid}"

sleep 2

alive=0
dead=0
for pid in "${PIDS[@]}"; do
  if kill -0 "${pid}" 2>/dev/null; then
    alive=$((alive + 1))
  else
    dead=$((dead + 1))
  fi
done

echo "[chatroom-local] process check: alive=${alive} dead=${dead} expected=$((WORKER_COUNT + 1))"
echo "[chatroom-local] matching processes:"
list_matching_procs || true
echo "[chatroom-local] also try: ps -ef | grep ${LOCUSTFILE_BASENAME} | grep -v grep"
echo "[chatroom-local] logs: tail -f ${LOG_DIR}/master.log"

if [[ "${alive}" -lt 1 ]]; then
  echo "[chatroom-local] all processes exited immediately; see logs below" >&2
  dump_logs
  exit 1
fi

if [[ "${dead}" -gt 0 ]]; then
  echo "[chatroom-local] some processes exited early; see logs below" >&2
  dump_logs
  exit 1
fi
