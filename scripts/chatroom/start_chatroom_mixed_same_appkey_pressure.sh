#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Same-appkey mixed scenario:
# - main scenario uses 100260423254379#wang from master/worker0-4 config
# - side scenario on worker5 is forced to the same appkey
export SIDE_APP_KEY="100260423254379#wang"
export SIDE_ROOM_SEED="${SIDE_ROOM_SEED:-room_10}"
export SIDE_USER_START_INDEX="${SIDE_USER_START_INDEX:-100000}"

exec "${SCRIPT_DIR}/start_chatroom_mixed_pressure.sh" "$@"
