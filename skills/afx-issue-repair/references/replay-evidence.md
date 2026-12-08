# 复跑与诊断证据

本 Skill 的基线和候选复现均使用 `--dump --no-upload`（MCP：`dump=true, no_upload=true`）；旧版 AFX 先升级，不回退到独立执行或默认上传。

```bash
afxx replay --workflow-id repair-F001 --seeds-file /absolute/path/seeds.txt --dump --no-upload
afxx replay status --workflow-id repair-F001 --run <返回的run>
afxx replay status --workflow-id repair-F001 --run <返回的run> --full
```

- **调用**：AFX 0.13.4+ 一次接收整批 seed × 后端，最多 1000 个 seed。AFXX 默认指定 af-mlir，可重复指定不同 `--backend`；`--seed` 与本机 `--seeds-file` 互斥。复用 client 的队列和注册执行环境，未运行时 AFX 启动 daemon，仍需初始化配置，结束后不自动关闭。
- **查询**：status 摘要含 counts、failed_seeds、skipped_seeds 和批次进度。full 中 `result.references` 是任务状态、原因和 ID，`result.attempts` 是已收集的单例结果，另含执行环境。
- **成功条件**：`state=success` 仅表示收集完整，不代表用例通过。counts 分别保留任务、执行和精度状态；用例失败看原始结果，修复验收遵循所用 Skill。
- **异常恢复**：超时或查询失败保留回执和已收集结果，远端任务可能仍运行。`submission_state=unknown` 或分组 `submission_unknown` 不代表未入队。status 读取保存的报告，不会重启已退出的收集进程；按[通用恢复规则](operations.md#中断与重试)检查现场。

`failed_seeds` 来自 task failed、attempt fail/error/unsupported 或 correctness fail/error；`skipped_seeds` 仅来自 cancelled 且 reason=no_autofuse_coverage。列表去重排序，多后端结果可能交叉。

`--no-upload` 使用本轮远端私有数据库，不上传；省略时由 client 配置决定。AFXX 只记录 delegated/disabled，`server_confirmation=not_checked`，不确认平台收到结果。私有结果不能通过平台 case API 查询。

执行环境以 attempt.contexts.environment 为准，environment.json 仅为提交端快照。AFXX 先保存 AFX 回执，再用同一 afx_request_id 等待并按 attempt ID 读取结果。必要时在同一 client home 下通过 `afx replay --request-id <afx_request_id> --wait` 查询原批次，不重新提交 seed；提交响应丢失先检查 replay-submit.log。

## Dump 与分页

| 来源 | 入口 | 分页单位与检查 |
| --- | --- | --- |
| 远端复跑文件清单 | `replay evidence list --workflow-id ID --run N` | offset 为文件游标，每页最多 32 项；固定 run，按 next_offset 继续 |
| 远端诊断文本 | `replay evidence read --workflow-id ID --run N --path <返回路径>` | offset/limit 为字节，最多 65536；续读带首次 sha256，防止拼接变化的文件 |

`--dump` 仅开启采集，不支持单独重定向目录。产物以 AFX 回执的 debug_directories 和 manifest 为准。list 不返回内容摘录，默认隐藏锁文件和空日志；文件的 association_refs 引用本页顶层 associations，不跨页复用引用 ID。即使 files 为空，也按 next_offset 继续，直到 null；仅排查采集或关联问题时使用 --full。优先在任务终态分页，避免新增文件改变排序。

文件归属依据 manifest 或诊断明确引用的路径；共享输入优先使用 seed_short，旧 manifest 回退 seed，关联保留原始 seed 身份。unassociated 不按文件名推断，空 shape_indices 不表示精确关联某个 shape。缺少 IR、kernel 或日志需报告证据缺口。

远端 read 只读取证据范围内的文本，拒绝符号链接、配置和二进制；清单列出数据库不代表能作为文本读取。不绕过接口拼 SSH 读取命令，不搬迁整个共享 dump 目录。

dump 位于 `<client-home>/debug/<批次目录>/`，批次名由 AFX 分配，不等于 workflow_id/run。共享输入位于 `<seed_short>/inputs/<case-id>/`，后端产物位于 `<seed_short>/<backend>/attempt-<attempt-id>/`；旧 manifest 可能使用原始 seed 目录，以回执和 manifest 为准。旧 worker 候选目录只有诊断明确引用路径时才关联。

```bash
afxx replay evidence list --workflow-id repair-F001 --run 1
afxx replay evidence read --workflow-id repair-F001 --run 1 --path <返回路径> --offset 0 --limit 8192
afxx replay evidence read --workflow-id repair-F001 --run 1 --path <同一路径> --offset <next_offset> --limit 8192 --sha256 <首次sha256>
```

平台执行 UUID 的证据与字符分页见[平台参考](platform-evidence.md#获取证据)，不能与本节字节偏移混用。
