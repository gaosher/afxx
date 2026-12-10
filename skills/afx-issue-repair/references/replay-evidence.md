# 复跑与诊断证据

复跑提交、dump 设置和结果流转见修复主流程，本文件只说明已有结果及证据的读取。

- **查询**：status 摘要含 counts、failed_seeds、skipped_seeds 和批次进度。full 中 `result.references` 是任务状态、原因和 ID，`result.attempts` 是已收集的单例结果，另含执行环境。
- **成功条件**：`state=success` 仅表示收集完整，不代表用例通过。counts 分别保留任务、执行和精度状态；用例失败看原始结果，修复验收遵循对应类型参考。


`failed_seeds` 来自 task failed、attempt fail/error/unsupported 或 correctness fail/error；`skipped_seeds` 仅来自 cancelled 且 reason=no_autofuse_coverage。列表去重排序，多后端结果可能交叉。

`--no-upload` 使用本轮远端私有数据库，不上传；省略时由 client 配置决定。AFXX 只记录 delegated/disabled，`server_confirmation=not_checked`，不确认平台收到结果。私有结果不能通过平台 case API 查询。

执行环境以 attempt.contexts.environment 为准，environment.json 仅为提交端快照；使用本轮回执和 attempt ID 关联证据。

## Dump 与分页

准备阶段失败先检查子命令日志；执行失败按 manifest 关联 seed/task/attempt/backend，不凭时间或文件名猜测。

| 来源 | 入口 | 分页单位与检查 |
| --- | --- | --- |
| 远端复跑文件清单 | `replay evidence list --workflow-id ID --run N` | offset 为文件游标，每页最多 32 项；固定 run，按 next_offset 继续 |
| 远端文件或目录 | `replay evidence fetch --workflow-id ID --run N --path <远端路径>` | 下载到 `/tmp/afxx-evidence/<workflow_id>/run-<N>/<来源标识>/`，返回本地路径和清单 |

MCP 对应 `afxx_evidence_list/fetch`；固定 run，list 使用 next_offset 翻页，fetch 后在本地读取或搜索。

`--dump` 仅开启采集，不支持单独重定向目录。产物以 AFX 回执的 debug_directories 和 manifest 为准。list 不返回内容摘录，默认隐藏锁文件和空日志；文件的 association_refs 引用本页顶层 associations，不跨页复用引用 ID。即使 files 为空，也按 next_offset 继续，直到 null；仅排查采集或关联问题时使用 --full。优先在任务终态分页，避免新增文件改变排序。

文件归属依据 manifest 或诊断明确引用的路径；共享输入优先使用 seed_short，旧 manifest 回退 seed，关联保留原始 seed 身份。unassociated 不按文件名推断，空 shape_indices 不表示精确关联某个 shape。缺少 IR、kernel 或日志需报告证据缺口。

list 默认展示文本和张量证据（含 `.pbtxt`、`.npz/.npy/.pt/.pth`），标注 kind、reader 和 fetchable；`--full` 同时显示排除项及原因。fetch 沿用相同类型规则，只下载所选文件或目录，保留目录结构，排除凭据文件、符号链接、锁文件、空日志和不支持的二进制。

fetch 默认上限 512 MiB、10,000 个文件；超限时缩小目录或明确提高 `--max-bytes`/`--max-files`（MCP 为 max_bytes/max_files）。下载前后校验 SHA256，相同内容复用缓存；本地 evidence.json 保存远端来源、逐文件哈希、关联信息和跳过原因。系统清理临时缓存后重新 fetch，不将缓存当作长期归档。文本用本地搜索工具；张量文件用 NumPy（不启用 pickle）或 PyTorch weights_only 读取，不直接输出完整数组。

dump 位于 `<client-home>/debug/<批次目录>/`，批次名由 AFX 分配，不等于 workflow_id/run。共享输入位于 `<seed_short>/inputs/<case-id>/`，后端产物位于 `<seed_short>/<backend>/attempt-<attempt-id>/`；旧 manifest 可能使用原始 seed 目录，以回执和 manifest 为准。旧 worker 候选目录只有诊断明确引用路径时才关联。

```bash
afxx replay evidence list --workflow-id repair-F001 --run 1
afxx replay evidence fetch --workflow-id repair-F001 --run 1 --path <远端文件或目录>
```

平台执行 UUID 的证据与字符分页见[平台参考](platform-evidence.md#获取证据)。
