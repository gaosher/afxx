# 复现证据清单

本 skill 的基线和候选复现均使用 `afxx replay --dump --no-upload`（MCP: `dump=true, no_upload=true`）。整批任务进入 client 共享复测队列，结果单独保存在远端 `workflow-state/<workflow_id>/replay/run-N/results.sqlite`，不上传平台。平台 verify 不受影响。需要 AFX 0.13.4+，旧版先升级，不回退到独立执行或默认上传。

## 精确查询与归档

AFXX workflow_id/run 保存 AFX request_id、队列路径、task/attempt ID、结果摘要和日志。任务关联直接来自 AFX 公共 replay 回执；结果通过 `afx results list <database> --attempt <id>` 精确读取，不再直接读取队列表。

记录原始 seed、issue_id、平台执行 UUID、workflow_id/run；使用 `replay status --workflow-id ID --run N` 查询原运行。入队或 task completed 不等于精度通过，需核对全部 backend/shape；CPU not_checked 可为正常参考状态。超时保留原回执，先查询，勿盲目重复提交。

执行环境以 attempt.contexts.environment 为准，environment.json 只是提交端快照。使用 replay status --full 按需读取完整报告和环境；日志和 dump 使用 evidence list/read 读取，不自动下载共享目录。

AFXX 首先保存回执，再按同一 AFX request_id 等待。AFXX 等待超时不会取消 AFX 任务；必要时在同一 client home 下使用 `afx replay --request-id <afx_request_id> --wait` 查询原批次，不重新提交 seed。提交响应丢失时先核查 replay-submit.log，不盲目重试。

## Dump

`--dump` 或 `replay.dump: true` 传递给 AFX 逐任务开启采集。使用 `evidence list/read --workflow-id ID --run N` 按需读取远端产物；不自动复制整个共享 dump 目录。优先使用 AFX 回执的 debug_directories 和批次 manifest.json，按 seed/task/attempt/backend 关联证据，共享 inputs 关联同一 case 的任务。旧版新增或变化的 worker 目录仍仅作候选，须有诊断明确路径才能关联；文件种类及保留期限由 AFX 管理，缺少 IR/kernel 时仍需报告证据缺口。

新版 dump 根目录为 `<client-home>/debug/<replay-id>-YYYYMMDD-HHmmss/`（北京时间），其中 `<seed>/inputs/<case-id>/` 保存共享输入，`<seed>/<backend>/attempt-<attempt-id>/` 保存后端产物。AFX replay-id 与 AFXX workflow_id/run 不同；整批 seed/后端共用一个 dump 批次，以回执和 manifest 为准。manifest 缺失或损坏时报告证据缺口，不猜测最新目录。

省略 --run 选择最新一次，返回值包含 workflow_id 和解析后的 run。翻页或续读固定该 run，并使用 next_offset；文件续读可传上次 sha256 检查内容未改变。evidence 命令不接受 --job-id，不创建复跑、不下载整库。
