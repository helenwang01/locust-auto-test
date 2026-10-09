#!/usr/bin/env bash
set -euo pipefail

# One-click speech transcription pressure test.
# Usage:
#   scripts/speech/run_speech_pressure.sh [USERS] [SPAWN_RATE] [DURATION]
# Example:
#   scripts/speech/run_speech_pressure.sh 20 5 5m

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT_DIR"

USERS="${1:-20}"
SPAWN_RATE="${2:-5}"
DURATION="${3:-5m}"
OUT_PREFIX="out/speech_transcriptions"

mkdir -p out

echo "[speech-pressure] start: users=${USERS}, spawn_rate=${SPAWN_RATE}, duration=${DURATION}"
echo "[speech-pressure] locustfile=loadtests/http/locustfile_speech_transcriptions.py"
echo "[speech-pressure] csv=${OUT_PREFIX}_*.csv"

locust \
  -f loadtests/http/locustfile_speech_transcriptions.py \
  --headless \
  -u "${USERS}" \
  -r "${SPAWN_RATE}" \
  -t "${DURATION}" \
  --csv "${OUT_PREFIX}" \
  --loglevel INFO
