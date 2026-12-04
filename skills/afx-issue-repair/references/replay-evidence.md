# 复现证据清单

本 skill 的基线和候选复现均使用 `afxx replay --dump --no-upload`（MCP: `dump=true, no_upload=true`）。AFXX 将本轮独立结果数据库保存在远端 `workflow-state/<request_id>/replay/run-N/results.sqlite`，保留供后续查询，不在复跑结束时删除，绕过 client 队列，不调用同步上传；保留本地结果、日志和 dump，供 evidence 读取。该模式显式使用 AFX --standalone --no-upload 独立复跑入口，尚未接入 client 复测队列，不享有其资源调度；不要通过关闭整个 client 的上传来实现。若已安装版本不支持 --no-upload，先升级，不回退到默认上传。平台 verify 不受此选项影响。

## 精确查询与归档

AFXX request_id/run 保存队列路径、task ID、attempt ID、结果摘要和日志，不复制共享数据库。结果通过 `afx results list <database> --attempt <id>` 精确读取；task→attempt 尚无公开查询接口，仅在适配层只读查询队列表。

记录原始 seed、issue_id、平台执行 UUID、request_id/run；使用 `replay status --request-id ID --run N` 查询原运行。入队或 task completed 不等于精度通过，需核对全部 backend/shape；CPU not_checked 可为正常参考状态。超时保留原回执，先查询，勿盲目重复提交。

执行环境以 attempt.contexts.environment 为准，environment.json 只是提交端快照。使用 replay status --full 按需读取完整报告和环境；日志和 dump 使用 evidence list/read 读取，不自动下载共享目录。

## Dump

`--dump` 或 `replay.dump: true` 传递给 AFX 逐任务开启采集。使用 `evidence list/read --request-id ID --run N` 按需读取远端产物；不自动复制整个共享 dump 目录。优先使用 AFX 回执的 debug_directories 和批次 manifest.json，按 seed/task/attempt/backend 关联证据，共享 inputs 关联同一 case 的任务。旧版新增或变化的 worker 目录仍仅作候选，须有诊断明确路径才能关联；文件种类及保留期限由 AFX 管理，缺少 IR/kernel 时仍需报告证据缺口。

新版 dump 根目录为 `<client-home>/debug/<replay-id>-YYYYMMDD-HHmmss/`（北京时间），其中 `<seed>/inputs/<case-id>/` 保存共享输入，`<seed>/<backend>/attempt-<attempt-id>/` 保存后端产物。AFX replay-id 与 AFXX request_id/run 不同；AFXX 逐 seed/后端提交时，一轮可关联多个 dump 批次，以 evidence 返回的路径和关联为准，不要求它们都位于 replay/run-N 下。manifest 缺失或损坏时记录证据缺口，不改用共享目录中“最新”的文件。

省略 --run 选择最新一次，返回值包含 request_id 和解析后的 run。翻页或续读固定该 run，并使用 next_offset；文件续读可传上次 sha256 检查内容未改变。evidence 命令不接受 --job-id，不创建复跑、不下载整库。
