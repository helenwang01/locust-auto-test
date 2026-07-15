#!/usr/bin/env bash
set -euo pipefail

LOCUSTFILE="${LOCUSTFILE:-loadtests/longconn/locustfile_singlechat_updated.py}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec env LOCUSTFILE="${LOCUSTFILE}" "${SCRIPT_DIR}/stop_singlechat_pressure.sh" "$@"
