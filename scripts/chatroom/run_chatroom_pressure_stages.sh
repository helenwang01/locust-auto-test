#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKER_PROCESSES_PER_POD="${WORKER_PROCESSES_PER_POD:-3}"
EXPECT_WORKERS="${EXPECT_WORKERS:-18}"
SPAWN_RATE="${SPAWN_RATE:-100}"
RUN_TIME="${RUN_TIME:-30m}"
ROOM_COUNT="${ROOM_COUNT:-1}"
SENDER_PER_ROOM="${SENDER_PER_ROOM:-3}"
ROOM_MSG_RPS="${ROOM_MSG_RPS:-1}"
STAGE_USERS="${STAGE_USERS:-3000 5000 7000 10000}"
STAGE_GAP_SECONDS="${STAGE_GAP_SECONDS:-300}"
POLL_SECONDS="${POLL_SECONDS:-10}"

usage() {
  cat <<EOF
Usage:
  $0

Environment:
  WORKER_PROCESSES_PER_POD=${WORKER_PROCESSES_PER_POD}
  EXPECT_WORKERS=${EXPECT_WORKERS}
  SPAWN_RATE=${SPAWN_RATE}
  RUN_TIME=${RUN_TIME}
  ROOM_COUNT=${ROOM_COUNT}
  SENDER_PER_ROOM=${SENDER_PER_ROOM}
  ROOM_MSG_RPS=${ROOM_MSG_RPS}
  STAGE_USERS="${STAGE_USERS}"
  STAGE_GAP_SECONDS=${STAGE_GAP_SECONDS}
  POLL_SECONDS=${POLL_SECONDS}
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

master_running() {
  kubectl exec -n "$NS" "$MASTER_POD" -- sh -lc \
    "ps -ef | grep 'locust.*loadtests/longconn/locustfile_chatroom_online.py' | grep -v grep >/dev/null"
}

wait_for_master_exit() {
  local users="$1"
  while master_running; do
    echo "[chatroom-stages] users=${users} still running; sleep ${POLL_SECONDS}s"
    sleep "$POLL_SECONDS"
  done
}

stage_count=$(wc -w <<<"$STAGE_USERS" | tr -d ' ')
stage_no=0

for users in $STAGE_USERS; do
  stage_no=$((stage_no + 1))
  echo "[chatroom-stages] stage ${stage_no}/${stage_count}: users=${users}, one room, users_per_room=${users}"

  WORKER_PROCESSES_PER_POD="$WORKER_PROCESSES_PER_POD" \
    bash "${SCRIPT_DIR}/stop_chatroom_pressure.sh" "$EXPECT_WORKERS"

  WORKER_PROCESSES_PER_POD="$WORKER_PROCESSES_PER_POD" \
    bash "${SCRIPT_DIR}/start_chatroom_pressure.sh" \
      "$users" "$SPAWN_RATE" "$RUN_TIME" "$ROOM_COUNT" "$users" \
      "$SENDER_PER_ROOM" "$ROOM_MSG_RPS" "$EXPECT_WORKERS"

  wait_for_master_exit "$users"
  echo "[chatroom-stages] stage ${stage_no}/${stage_count} finished: users=${users}"

  WORKER_PROCESSES_PER_POD="$WORKER_PROCESSES_PER_POD" \
    bash "${SCRIPT_DIR}/stop_chatroom_pressure.sh" "$EXPECT_WORKERS"

  if [[ "$stage_no" -lt "$stage_count" ]]; then
    echo "[chatroom-stages] wait ${STAGE_GAP_SECONDS}s before next stage"
    sleep "$STAGE_GAP_SECONDS"
  fi
done

echo "[chatroom-stages] all stages finished"
