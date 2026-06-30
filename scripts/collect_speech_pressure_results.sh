#!/usr/bin/env bash
set -euo pipefail

NS="${NS:-shijiange-jmeter-qa}"
MASTER_POD="${MASTER_POD:-shijian-jmeter-qa-sdb-64c-master-0}"
WORKER_POD="${WORKER_POD:-shijian-jmeter-qa-sdb-64c-worker-0}"
LOAD_NS="${LOAD_NS:-easemob-sandbox}"
LOAD_PODS_REGEX="${LOAD_PODS_REGEX:-easemob-im-fusion-[0-2]}"
PROM_URL="${PROM_URL:-http://prometheus-server.monitoring.svc.cluster.local}"
OUT_DIR="${OUT_DIR:-out/speech_pressure_$(date +%Y%m%d_%H%M%S)}"

CSV_PREFIX="${CSV_PREFIX:-/tmp/speech-rerun}"
MASTER_LOG="${MASTER_LOG:-/tmp/locust-master-rerun.log}"
MASTER_OUT="${MASTER_OUT:-/tmp/locust-master-rerun.out}"
STEP="${STEP:-60s}"

usage() {
  cat <<EOF
Usage:
  $0 [START_TS] [END_TS]

Collect current pressure-test results and related monitoring data.

Arguments:
  START_TS  Unix timestamp for Prometheus query_range start. Optional.
  END_TS    Unix timestamp for Prometheus query_range end. Optional.

Environment:
  NS=${NS}
  MASTER_POD=${MASTER_POD}
  WORKER_POD=${WORKER_POD}
  LOAD_NS=${LOAD_NS}
  LOAD_PODS_REGEX=${LOAD_PODS_REGEX}
  PROM_URL=${PROM_URL}
  CSV_PREFIX=${CSV_PREFIX}
  MASTER_LOG=${MASTER_LOG}
  MASTER_OUT=${MASTER_OUT}
  OUT_DIR=${OUT_DIR}
  STEP=${STEP}

Examples:
  $0
  $0 1782213533 1782213594
  LOAD_PODS_REGEX='easemob-im-fusion-[0-2]|nginx-.*' $0 1782213533 1782213594
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

START_TS="${1:-}"
END_TS="${2:-}"

mkdir -p "$OUT_DIR"/{locust,k8s,prometheus}

run() {
  echo "[collect] $*"
  "$@"
}

save_cmd() {
  local file="$1"
  shift
  echo "[collect] write $file"
  "$@" >"$file" 2>&1 || true
}

save_pod_file() {
  local pod="$1"
  local remote="$2"
  local local_file="$3"
  echo "[collect] copy ${pod}:${remote} -> ${local_file}"
  kubectl exec -n "$NS" "$pod" -- sh -c "test -f '$remote' && cat '$remote'" >"$local_file" 2>/dev/null || true
}

query_prometheus_range() {
  local query="$1"
  local file="$2"
  if [[ -z "$START_TS" || -z "$END_TS" ]]; then
    echo "[collect] skip Prometheus query_range: START_TS/END_TS not provided ($file)"
    return 0
  fi

  echo "[collect] query Prometheus -> $file"
  kubectl exec -n "$NS" "$MASTER_POD" -- curl -sG "${PROM_URL}/api/v1/query_range" \
    --data-urlencode "query=${query}" \
    --data-urlencode "start=${START_TS}" \
    --data-urlencode "end=${END_TS}" \
    --data-urlencode "step=${STEP}" \
    >"$file" 2>"$file.stderr" || true
}

cat >"$OUT_DIR/README.txt" <<EOF
Collected at: $(date '+%Y-%m-%d %H:%M:%S %z')
Namespace: $NS
Master pod: $MASTER_POD
Worker pod: $WORKER_POD
Load namespace: $LOAD_NS
Load pods regex: $LOAD_PODS_REGEX
Prometheus: $PROM_URL
Prometheus window: ${START_TS:-N/A} - ${END_TS:-N/A}
Step: $STEP
EOF

save_pod_file "$MASTER_POD" "${CSV_PREFIX}_stats.csv" "$OUT_DIR/locust/stats.csv"
save_pod_file "$MASTER_POD" "${CSV_PREFIX}_stats_history.csv" "$OUT_DIR/locust/stats_history.csv"
save_pod_file "$MASTER_POD" "${CSV_PREFIX}_failures.csv" "$OUT_DIR/locust/failures.csv"
save_pod_file "$MASTER_POD" "$MASTER_LOG" "$OUT_DIR/locust/master.log"
save_pod_file "$MASTER_POD" "$MASTER_OUT" "$OUT_DIR/locust/master.out"

save_cmd "$OUT_DIR/k8s/pressure-pods-top.txt" kubectl top pod -n "$NS"
save_cmd "$OUT_DIR/k8s/load-pods-top.txt" kubectl top pod -n "$LOAD_NS"
save_cmd "$OUT_DIR/k8s/pressure-pods.txt" kubectl get pods -n "$NS" -o wide
save_cmd "$OUT_DIR/k8s/load-pods.txt" kubectl get pods -n "$LOAD_NS" -o wide

query_prometheus_range "kafka_consumergroup_lag_sum" "$OUT_DIR/prometheus/kafka-consumergroup-lag-sum.json"
query_prometheus_range "kafka_consumergroup_lag" "$OUT_DIR/prometheus/kafka-consumergroup-lag.json"
query_prometheus_range "kafka_server_brokertopicmetrics_messagesinpersec_oneminuterate" "$OUT_DIR/prometheus/kafka-topic-messages-in-rate.json"
query_prometheus_range "kafka_server_brokertopicmetrics_bytesinpersec_oneminuterate" "$OUT_DIR/prometheus/kafka-topic-bytes-in-rate.json"
query_prometheus_range "kafka_server_brokertopicmetrics_bytesoutpersec_oneminuterate" "$OUT_DIR/prometheus/kafka-topic-bytes-out-rate.json"
query_prometheus_range "flink_taskmanager_job_task_busyTimeMsPerSecond" "$OUT_DIR/prometheus/flink-busy-time.json"
query_prometheus_range "flink_taskmanager_job_task_backPressuredTimeMsPerSecond" "$OUT_DIR/prometheus/flink-backpressure-time.json"
query_prometheus_range "flink_taskmanager_job_task_idleTimeMsPerSecond" "$OUT_DIR/prometheus/flink-idle-time.json"
query_prometheus_range "flink_taskmanager_job_task_operator_pendingRecords" "$OUT_DIR/prometheus/flink-pending-records.json"
query_prometheus_range "{__name__=~\"gateway_.*|entity_manager_.*|erlang_.*|vm_.*\",kubernetes_namespace=\"${LOAD_NS}\"}" "$OUT_DIR/prometheus/msync-gateway-custom.json"

cat >"$OUT_DIR/summary.txt" <<EOF
Locust result files:
  locust/stats.csv
  locust/stats_history.csv
  locust/failures.csv
  locust/master.log
  locust/master.out

Kubernetes current resource snapshots:
  k8s/pressure-pods-top.txt
  k8s/load-pods-top.txt

Prometheus query_range outputs:
  prometheus/*.json

Notes:
  - Prometheus query_range files are only exported when START_TS and END_TS are provided.
  - This cluster Prometheus does not expose container_cpu_* / container_memory_*.
    Pod CPU/memory historical curves from the Grafana TKE dashboard require the tke-cluster datasource.
EOF

echo "[collect] done: $OUT_DIR"
