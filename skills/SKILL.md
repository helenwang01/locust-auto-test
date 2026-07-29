---
name: analyze-locust-pressure
description: Analyze Kubernetes distributed Locust pressure tests for chatroom/long-connection scenarios. Use when asked to analyze current or completed pressure-test process, worker health, user ramp-up, throughput, failure rate, online-user interpretation, resource usage, response-time percentiles including P90, or logs from master/worker pods.
---

# Analyze Locust Pressure

## Overview

Use this skill to analyze a Kubernetes distributed Locust run from master/worker pod logs and runtime state. Prefer direct `kubectl` checks over assumptions, and clearly distinguish real latency from synthetic/custom counter metrics.

## Default Context

Unless the user provides different values, use:

```bash
NS=shijiange-jmeter-qa
MASTER_POD=shijian-jmeter-qa-sdb-64c-master-0
WORKER_PREFIX=shijian-jmeter-qa-sdb-64c-worker
WORKER_COUNT=12
MASTER_LOG=/tmp/chatroom-master.log
WORKER_LOG_GLOB=/tmp/chatroom-worker-*.log
```

## Collection Workflow

1. Confirm master process and current run command.

```bash
kubectl exec -n "$NS" "$MASTER_POD" -- sh -lc 'ps -ef | grep locust | grep -v grep'
```

2. Confirm worker process count per pod.

```bash
for i in $(seq 0 11); do
  p="${WORKER_PREFIX}-${i}"
  c=$(kubectl exec -n "$NS" "$p" -- sh -lc "ps -ef | grep locust | grep -- --worker | grep -v grep | wc -l")
  echo "$p $c"
done
```

3. Check master milestones and latest stats.

```bash
kubectl exec -n "$NS" "$MASTER_POD" -- sh -lc \
  'grep -E "reported as ready|Run time limit|All users spawned|Spawning|Stopping|Aggregated|online_users|connect_error|send_error|disconnect|target_send_rps" /tmp/chatroom-master.log | tail -n 220'
```

4. Check response-time percentiles, including P90.

```bash
kubectl exec -n "$NS" "$MASTER_POD" -- sh -lc \
  'grep -n "Response time percentiles" /tmp/chatroom-master.log | tail -n 3'
```

If a percentile section exists, print the latest section:

```bash
kubectl exec -n "$NS" "$MASTER_POD" -- sh -lc \
  'line=$(grep -n "Response time percentiles" /tmp/chatroom-master.log | tail -n 1 | cut -d: -f1); [ -n "$line" ] && sed -n "${line},$((line+260))p" /tmp/chatroom-master.log'
```

5. Check worker-side exceptions.

```bash
for i in $(seq 0 11); do
  p="${WORKER_PREFIX}-${i}"
  echo "== $p =="
  kubectl exec -n "$NS" "$p" -- sh -lc \
    "grep -RihE 'Traceback|ERROR|CRITICAL|Exception|lz4 decompress failed|worker_index must|Connection refused|RPCError' $WORKER_LOG_GLOB 2>/dev/null | tail -n 8 || true"
done
```

6. Check Kubernetes resource balance.

```bash
kubectl top pod -n "$NS" | grep 'shijian-jmeter-qa-sdb-64c-\(master\|worker\)'
```

## Required Analysis Metrics

Always report these metrics when available:

- Worker health: expected worker processes, actual worker processes, pod distribution, master connected worker count.
- Run milestones: start time, run-time limit, whether all target users spawned, target user count.
- Throughput: latest Aggregated request count, failure count, failure rate, RPS, failure/s.
- Failures: `connect_error`, `send_error`, `disconnect`, worker exceptions, and dominant error detail if present.
- Online users: explain whether `online_users` is global or per-worker/process local. In this chatroom script it is reported through Locust `response_time`, so values like `2778` usually mean per worker process when `100000 / 36 ~= 2778`.
- Sending behavior: compare expected room message rate against observed `send_room_room_*` RPS. For this scenario, expected send RPS is `room_count * room_msg_rps * sender_per_room`.
- Resources: master CPU/memory, worker CPU/memory range, imbalance or saturation.
- Response time P90: extract P90 from the latest `Response time percentiles` table when present.
- Latency validity: state whether the P90 is real business latency or synthetic. For this chatroom script, `send_room_room_*`, `join_chatroom`, `disconnect`, `connect_error`, `send_error`, `target_send_rps`, and `online_users` are custom metrics/counters and often not true end-to-end latency. `send_to_ack` is meaningful only if ACK metrics were enabled; `receive_chatroom` is meaningful only if receive metrics were enabled.

## P90 Rules

In Locust percentile tables, columns are:

```text
50% 66% 75% 80% 90% 95% 98% 99% 99.9% 99.99% 100%
```

Use the `90%` column as P90.

Report P90 at three levels when present:

- Aggregated P90.
- `send_to_ack` P90 if present.
- `receive_chatroom` P90 if present.

If only custom counter metrics have P90 `0`, say that P90 is not meaningful for real latency. Do not present `online_users` P90 as latency; it is a count encoded into response time.

## Output Template

Use concise Chinese output:

```text
结论：...

核心状态：
- worker：...
- 用户拉起：...
- 当前吞吐：...
- 失败：...
- 在线用户：...
- P90：...
- 资源：...

过程判断：
- ...

风险/注意：
- ...

下一步：
- ...
```

If the run is still ongoing, say it is a live snapshot. If the run has ended, call it final stats.
