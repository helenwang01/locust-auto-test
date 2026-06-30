# Record

本目录用于沉淀压测执行记录、代码改动记录和问题记录。

## 目录约定

- `record/pressure/`：每次压测的执行记录和结果摘要
- `record/changes/`：为压测修正的代码改动说明
- `record/issues/`：压测中发现的问题、现象、结论和后续处理

## 建议命名

- 压测记录：`YYYYMMDD-HHMM-<scenario>.md`
- 改动记录：`YYYYMMDD-HHMM-<change>.md`
- 问题记录：`YYYYMMDD-HHMM-<issue>.md`

## 使用原则

- 先记结果，再记结论。
- 记录命令、参数、worker 数、失败率、CPU 以及异常日志摘要。
- 记录代码修改时，优先写“为什么改”和“改了什么”，不要只贴 diff。
