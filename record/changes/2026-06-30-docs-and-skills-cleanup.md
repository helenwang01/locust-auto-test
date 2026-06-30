# 2026-06-30 Docs and Skills Cleanup

## 背景

仓库已经把压测执行和问题沉淀迁移到 `record/`，但 `agents/`、`skills/`、`docs/specs/` 里还残留了旧入口和过期索引。

## 本次处理

- 删除不再需要的独立规范文档：
  - `docs/specs/jingqi-chatroom-longconn-plan.md`
- 删除已经被新的记录体系替代的独立页面：
  - `docs/speech_pressure_monitoring.md`
- 修正文档索引中的失效引用和旧入口路径：
  - `docs/specs/README.md`
  - `docs/specs/core.md`
  - `agents/README.md`
  - `skills/README.md`
  - `skills/stress/locust_script.md`
  - `loadtests/README.md`
  - `README.md`

## 结果

- 文档入口统一收敛到 `docs/specs/core.md`、`docs/README.md`、`agents/README.md`、`skills/README.md`、`record/README.md`。
- 长连接压测入口统一指向 `loadtests/longconn/locustfile_singlechat_online.py`。
- 旧的聊天室建模说明已并入主规范和 record 记录，不再单独维护。
