#!/usr/bin/env bash
set -euo pipefail

# One msync-gateway login scenario.
# Scenarios 1-4 ramp to 2000: +200 through 1000, then +500 to 2000.
# Scenario 5 warms at 200 for 60s, then requests 2000 directly.
# Gateway replica changes are done outside this script.
#
# Usage:
#   scripts/tools/run_msync_gateway_login_scenario.sh gw1-password
#   scripts/tools/run_msync_gateway_login_scenario.sh gw1-token
#   scripts/tools/run_msync_gateway_login_scenario.sh gw2-password
#   scripts/tools/run_msync_gateway_login_scenario.sh gw2-token
#   scripts/tools/run_msync_gateway_login_scenario.sh gw2-password-spike

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SCENARIO="${1:-}"

# 3 minutes per early step. 2000 is held for the last 3 minutes of a 21m run.
RAMP_SCHEDULE="${RAMP_SCHEDULE:-0:200,180:400,360:600,540:800,720:1000,900:1500,1080:2000}"
RAMP_RUN_TIME="${RAMP_RUN_TIME:-21m}"
# Short warmup, then the full 2000 target. Expected not to hold 2000.
SPIKE_SCHEDULE="${SPIKE_SCHEDULE:-0:200,60:2000}"
SPIKE_RUN_TIME="${SPIKE_RUN_TIME:-8m}"
# Five pods keep each process under the ephemeral-port ceiling (~470 new TCP/s).
# 2000/5=400 logins/s per pod. 400 users cover that target at 1s login latency.
LOGIN_PODS="${LOGIN_PODS:-shijian-jmeter-qa-sdb-64c-worker-0 shijian-jmeter-qa-sdb-64c-worker-1 shijian-jmeter-qa-sdb-64c-worker-2 shijian-jmeter-qa-sdb-64c-worker-3 shijian-jmeter-qa-sdb-64c-worker-4}"
LOGIN_USERS_PER_POD="${LOGIN_USERS_PER_POD:-400}"
LOGIN_SPAWN_RATE="${LOGIN_SPAWN_RATE:-50}"

case "${SCENARIO}" in
  gw1-password|gw2-password)
    export LOGIN_QPS_SCHEDULE="${RAMP_SCHEDULE}"
    export LOGIN_RUN_TIME="${RAMP_RUN_TIME}"
    export LOGIN_PODS LOGIN_USERS_PER_POD LOGIN_SPAWN_RATE
    exec "${ROOT}/scripts/tools/start_login_cycle_worker5.sh"
    ;;
  gw1-token|gw2-token)
    export LOGIN_QPS_SCHEDULE="${RAMP_SCHEDULE}"
    export LOGIN_RUN_TIME="${RAMP_RUN_TIME}"
    export LOGIN_PODS LOGIN_USERS_PER_POD LOGIN_SPAWN_RATE
    exec "${ROOT}/scripts/tools/start_login_cycle_token_worker5.sh"
    ;;
  gw2-password-spike)
    export LOGIN_QPS_SCHEDULE="${SPIKE_SCHEDULE}"
    export LOGIN_RUN_TIME="${SPIKE_RUN_TIME}"
    export LOGIN_PODS LOGIN_USERS_PER_POD LOGIN_SPAWN_RATE
    exec "${ROOT}/scripts/tools/start_login_cycle_worker5.sh"
    ;;
  *)
    echo "usage: $0 gw1-password|gw1-token|gw2-password|gw2-token|gw2-password-spike" >&2
    exit 1
    ;;
esac
