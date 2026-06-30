# 2026-06-30 Chatroom Script Changes

## 变更背景

为了更方便在 Pod 中一键执行聊天室分布式压测，需要把启动和停止入口拆开，并支持每个 worker Pod 多进程。

## 已做变更

- 新增 `scripts/start_chatroom_pressure.sh`
- 新增 `scripts/stop_chatroom_pressure.sh`
- 启动脚本支持：
  - 每个 worker Pod 启多个 worker 进程
  - 自动计算 `EXPECT_WORKERS`
  - 写入 master 和 worker 的 `/tmp` 日志
- 停止脚本支持：
  - 按 `locustfile_chatroom_online.py` 进程名强杀
  - 覆盖同 Pod 内多个 worker 进程

## 设计取舍

- 仍然通过 `kubectl exec` 在 Pod 内执行，而不是改镜像入口。
- 保持脚本参数与命令行参数一致，便于临时变更压测规模。

## 后续建议

- 如果后续要更稳定，建议把这些脚本逻辑再收敛到一个统一的运维入口。
- 如果要保留历史结果，建议在 `record/pressure/` 下补充每次压测的摘要。
