#!/usr/bin/env bash
set -euo pipefail

# Same mix as start_mix_pressure.sh, on the other three locust pods, with active_env=imqalite.
# Pair A (start_mix_pressure.sh): master-0 / worker-0 / worker-2
# Pair B (this script):          worker-1 / worker-3 / worker-4
# worker-5 login-only: scripts/tools/start_login_online_worker5.sh

NS="${NS:-shijiange-jmeter-qa}"
KUBE_CONTEXT="${KUBE_CONTEXT:-tke-sdb}"
CHATROOM_POD="${CHATROOM_POD:-shijian-jmeter-qa-sdb-64c-worker-1}"
SINGLECHAT_POD="${SINGLECHAT_POD:-shijian-jmeter-qa-sdb-64c-worker-3}"
GROUPCHAT_POD="${GROUPCHAT_POD:-shijian-jmeter-qa-sdb-64c-worker-4}"
ACTIVE_ENV="${ACTIVE_ENV:-imqalite}"

CHATROOM_USERS="${CHATROOM_USERS:-250}"
CHATROOM_SPAWN_RATE="${CHATROOM_SPAWN_RATE:-10}"
CHATROOM_RUN_TIME="${CHATROOM_RUN_TIME:-30m}"
CHATROOM_ROOM_COUNT="${CHATROOM_ROOM_COUNT:-50}"
CHATROOM_USERS_PER_ROOM="${CHATROOM_USERS_PER_ROOM:-5}"
CHATROOM_SENDER_PER_ROOM="${CHATROOM_SENDER_PER_ROOM:-4}"
CHATROOM_ROOM_MSG_RPS="${CHATROOM_ROOM_MSG_RPS:-2}"
CHATROOM_USER_START_INDEX="${CHATROOM_USER_START_INDEX:-3000}"
CHATROOM_MESSAGE_BYTES="${CHATROOM_MESSAGE_BYTES:-80}"
CHATROOM_MESSAGE_PATTERN="${CHATROOM_MESSAGE_PATTERN:-repeat}"
CHATROOM_MESSAGE_TYPE="${CHATROOM_MESSAGE_TYPE:-text}"
CHATROOM_SEND_SCHEDULE="${CHATROOM_SEND_SCHEDULE:-0:1,180:2,360:3,540:4}"
CHATROOM_CSV_PREFIX="${CHATROOM_CSV_PREFIX:-/tmp/logs/mix_imqalite_chatroom}"

SINGLECHAT_USERS="${SINGLECHAT_USERS:-400}"
SINGLECHAT_SPAWN_RATE="${SINGLECHAT_SPAWN_RATE:-50}"
SINGLECHAT_RUN_TIME="${SINGLECHAT_RUN_TIME:-30m}"
SINGLECHAT_USER_START_INDEX="${SINGLECHAT_USER_START_INDEX:-4000}"
SINGLECHAT_SEND_STEP_USERS="${SINGLECHAT_SEND_STEP_USERS:-200}"
SINGLECHAT_SEND_STEP_INTERVAL_S="${SINGLECHAT_SEND_STEP_INTERVAL_S:-60}"
SINGLECHAT_MESSAGE_BYTES="${SINGLECHAT_MESSAGE_BYTES:-80}"
SINGLECHAT_MESSAGE_PATTERN="${SINGLECHAT_MESSAGE_PATTERN:-repeat}"
SINGLECHAT_CSV_PREFIX="${SINGLECHAT_CSV_PREFIX:-/tmp/logs/mix_imqalite_singlechat}"

GROUPCHAT_GROUP_COUNT="${GROUPCHAT_GROUP_COUNT:-40}"
GROUPCHAT_MEMBERS_PER_GROUP="${GROUPCHAT_MEMBERS_PER_GROUP:-5}"
GROUPCHAT_USERS="$((GROUPCHAT_GROUP_COUNT * GROUPCHAT_MEMBERS_PER_GROUP))"
GROUPCHAT_SPAWN_RATE="${GROUPCHAT_SPAWN_RATE:-200}"
GROUPCHAT_RUN_TIME="${GROUPCHAT_RUN_TIME:-30m}"
GROUPCHAT_SENDER_PER_GROUP="${GROUPCHAT_SENDER_PER_GROUP:-1}"
GROUPCHAT_SENDER_RPS_MAX="${GROUPCHAT_SENDER_RPS_MAX:-2}"
GROUPCHAT_SENDER_RPS_START="${GROUPCHAT_SENDER_RPS_START:-1}"
GROUPCHAT_SENDER_RPS_STEP="${GROUPCHAT_SENDER_RPS_STEP:-1}"
GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S="${GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S:-240}"
GROUPCHAT_SENDER_RPS_SCHEDULE="${GROUPCHAT_SENDER_RPS_SCHEDULE:-}"
GROUPCHAT_MESSAGE_BYTES="${GROUPCHAT_MESSAGE_BYTES:-80}"
GROUPCHAT_MESSAGE_PATTERN="${GROUPCHAT_MESSAGE_PATTERN:-repeat}"
GROUPCHAT_GROUP_ID_SEED="${GROUPCHAT_GROUP_ID_SEED:-5_group_1}"
GROUPCHAT_USER_START_INDEX="${GROUPCHAT_USER_START_INDEX:-1}"
GROUPCHAT_CSV_PREFIX="${GROUPCHAT_CSV_PREFIX:-/tmp/logs/mix_imqalite_groupchat}"

if [[ -z "${GROUPCHAT_SENDER_RPS_SCHEDULE}" ]]; then
  groupchat_second_rps=$((GROUPCHAT_SENDER_RPS_START + GROUPCHAT_SENDER_RPS_STEP))
  if [[ "${groupchat_second_rps}" -gt "${GROUPCHAT_SENDER_RPS_MAX}" ]]; then
    groupchat_second_rps="${GROUPCHAT_SENDER_RPS_MAX}"
  fi
  groupchat_second_offset="${GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S}"
  if [[ "${groupchat_second_rps}" -ge "${GROUPCHAT_SENDER_RPS_MAX}" ]]; then
    GROUPCHAT_SENDER_RPS_SCHEDULE="0:${GROUPCHAT_SENDER_RPS_START},${groupchat_second_offset}:${GROUPCHAT_SENDER_RPS_MAX}"
  else
    groupchat_third_offset=$((GROUPCHAT_SENDER_RPS_STEP_INTERVAL_S * 2))
    GROUPCHAT_SENDER_RPS_SCHEDULE="0:${GROUPCHAT_SENDER_RPS_START},${groupchat_second_offset}:${groupchat_second_rps},${groupchat_third_offset}:${GROUPCHAT_SENDER_RPS_MAX}"
  fi
fi

usage() {
  cat <<EOF
Usage:
  $0

Same mix scenario as start_mix_pressure.sh, on the unused locust pods, active_env=${ACTIVE_ENV}:
  chatroom   pod=${CHATROOM_POD} users=${CHATROOM_USERS} user_start_index=${CHATROOM_USER_START_INDEX}
  singlechat pod=${SINGLECHAT_POD} users=${SINGLECHAT_USERS} user_start_index=${SINGLECHAT_USER_START_INDEX}
  groupchat  pod=${GROUPCHAT_POD} users=${GROUPCHAT_USERS} user_start_index=${GROUPCHAT_USER_START_INDEX}

Main environment overrides:
  NS=${NS}
  KUBE_CONTEXT=${KUBE_CONTEXT:-<current>}
  CHATROOM_POD=${CHATROOM_POD}
  SINGLECHAT_POD=${SINGLECHAT_POD}
  GROUPCHAT_POD=${GROUPCHAT_POD}
  ACTIVE_ENV=${ACTIVE_ENV}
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

run_exec() {
  local pod="$1"
  shift
  if [[ "${#KUBECTL_ARGS[@]}" -gt 0 ]]; then
    kubectl "${KUBECTL_ARGS[@]}" exec -n "${NS}" "${pod}" -- sh -lc "$*"
  else
    kubectl exec -n "${NS}" "${pod}" -- sh -lc "$*"
  fi
}

assert_no_existing_locustfile() {
  local pod="$1"
  local locustfile="$2"
  local existing
  existing="$(run_exec "${pod}" "
    ps -eo args= | grep -E '[l]ocust .*${locustfile}' || true
  ")"
  if [[ -n "${existing}" ]]; then
    echo "[mix-imqalite] existing ${locustfile} process found in ${pod}; stop it first" >&2
    echo "${existing}" >&2
    exit 1
  fi
}

ensure_imqalite_env() {
  local pod="$1"
  echo "[mix-imqalite] set active_env=${ACTIVE_ENV} on ${pod}"
  run_exec "${pod}" "python3 -c '
from pathlib import Path
import re, yaml
p = Path(\"/app/config/config.yaml\")
text = p.read_text()
if \"  imqalite:\" not in text:
    raise SystemExit(\"config.yaml missing imqalite block\")
new, n = re.subn(r\"^active_env:\\s*\\S+\", \"active_env: ${ACTIVE_ENV}\", text, count=1, flags=re.M)
if n != 1:
    raise SystemExit(\"active_env replace failed\")
p.write_text(new)
cfg = yaml.safe_load(new)
env = cfg.get(\"active_env\")
if env != \"${ACTIVE_ENV}\":
    raise SystemExit(\"active_env=%s\" % env)
rest = cfg[\"rest\"][env]
locust = cfg[\"locust\"][env]
print(\"active_env\", env)
print(\"rest_url\", rest.get(\"rest_url\"), \"app_key\", rest.get(\"app_key\"))
print(\"locust\", locust.get(\"mode\"), locust.get(\"host\"), locust.get(\"port\"))
'"
}

assert_no_existing_locustfile "${CHATROOM_POD}" "loadtests/longconn/locustfile_chatroom_online.py"
assert_no_existing_locustfile "${SINGLECHAT_POD}" "loadtests/longconn/locustfile_singlechat_updated.py"
assert_no_existing_locustfile "${GROUPCHAT_POD}" "loadtests/longconn/locustfile_groupchat_online_all.py"

ensure_imqalite_env "${CHATROOM_POD}"
ensure_imqalite_env "${SINGLECHAT_POD}"
ensure_imqalite_env "${GROUPCHAT_POD}"

echo "[mix-imqalite] chatroom pod=${CHATROOM_POD} users=${CHATROOM_USERS} yc${CHATROOM_USER_START_INDEX}.."
run_exec "${CHATROOM_POD}" "
  mkdir -p /tmp/logs
  nohup locust -f loadtests/longconn/locustfile_chatroom_online.py \
    --headless -u ${CHATROOM_USERS} -r ${CHATROOM_SPAWN_RATE} -t ${CHATROOM_RUN_TIME} \
    --worker-count 1 \
    --room-count ${CHATROOM_ROOM_COUNT} \
    --users-per-room ${CHATROOM_USERS_PER_ROOM} \
    --sender-per-room ${CHATROOM_SENDER_PER_ROOM} \
    --room-msg-rps ${CHATROOM_ROOM_MSG_RPS} \
    --user-start-index ${CHATROOM_USER_START_INDEX} \
    --chatroom-message-type ${CHATROOM_MESSAGE_TYPE} \
    --chatroom-message-bytes ${CHATROOM_MESSAGE_BYTES} \
    --chatroom-message-pattern ${CHATROOM_MESSAGE_PATTERN} \
    --chatroom-send-schedule ${CHATROOM_SEND_SCHEDULE} \
    --csv ${CHATROOM_CSV_PREFIX} --csv-full-history \
    > /tmp/mix-imqalite-chatroom.log 2>&1 < /dev/null &
  echo \$!
"

echo "[mix-imqalite] singlechat pod=${SINGLECHAT_POD} users=${SINGLECHAT_USERS} yc${SINGLECHAT_USER_START_INDEX}.."
run_exec "${SINGLECHAT_POD}" "
  mkdir -p /tmp/logs
  nohup locust -f loadtests/longconn/locustfile_singlechat_updated.py \
    --headless -u ${SINGLECHAT_USERS} -r ${SINGLECHAT_SPAWN_RATE} -t ${SINGLECHAT_RUN_TIME} \
    --worker-count 1 \
    --singlechat-user-count ${SINGLECHAT_USERS} \
    --user-start-index ${SINGLECHAT_USER_START_INDEX} \
    --singlechat-message-bytes ${SINGLECHAT_MESSAGE_BYTES} \
    --singlechat-message-pattern ${SINGLECHAT_MESSAGE_PATTERN} \
    --singlechat-send-step-users ${SINGLECHAT_SEND_STEP_USERS} \
    --singlechat-send-step-interval-s ${SINGLECHAT_SEND_STEP_INTERVAL_S} \
    --csv ${SINGLECHAT_CSV_PREFIX} --csv-full-history \
    > /tmp/mix-imqalite-singlechat.log 2>&1 < /dev/null &
  echo \$!
"

echo "[mix-imqalite] groupchat pod=${GROUPCHAT_POD} groups=${GROUPCHAT_GROUP_COUNT} members=${GROUPCHAT_MEMBERS_PER_GROUP} users=${GROUPCHAT_USERS} yc1..yc1000"
run_exec "${GROUPCHAT_POD}" "
  mkdir -p /tmp/logs
  nohup locust -f loadtests/longconn/locustfile_groupchat_online_all.py \
    --headless -u ${GROUPCHAT_USERS} -r ${GROUPCHAT_SPAWN_RATE} -t ${GROUPCHAT_RUN_TIME} \
    --worker-count 1 \
    --group-count ${GROUPCHAT_GROUP_COUNT} \
    --members-per-group ${GROUPCHAT_MEMBERS_PER_GROUP} \
    --online-ratio 1 \
    --sender-per-group ${GROUPCHAT_SENDER_PER_GROUP} \
    --group-msg-rps ${GROUPCHAT_SENDER_RPS_MAX} \
    --group-send-start-online-users ${GROUPCHAT_USERS} \
    --group-sender-rps-schedule ${GROUPCHAT_SENDER_RPS_SCHEDULE} \
    --group-message-bytes ${GROUPCHAT_MESSAGE_BYTES} \
    --group-message-pattern ${GROUPCHAT_MESSAGE_PATTERN} \
    --group-id-seed ${GROUPCHAT_GROUP_ID_SEED} \
    --user-start-index ${GROUPCHAT_USER_START_INDEX} \
    --csv ${GROUPCHAT_CSV_PREFIX} --csv-full-history \
    > /tmp/mix-imqalite-groupchat.log 2>&1 < /dev/null &
  echo \$!
"

echo "[mix-imqalite] started active_env=${ACTIVE_ENV}. Logs:"
echo "  ${CHATROOM_POD}:/tmp/mix-imqalite-chatroom.log"
echo "  ${SINGLECHAT_POD}:/tmp/mix-imqalite-singlechat.log"
echo "  ${GROUPCHAT_POD}:/tmp/mix-imqalite-groupchat.log"
