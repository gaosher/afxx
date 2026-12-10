# 平台验证与执行证据

主流程提交并等待 verify/回归，定位时按需读取失败任务和执行证据；本文件不决定修改或收尾。

## 验证目标与通过条件

verify 从当前环境的 `afx env versions` 获取 Autofuse 公共包身份。AFX 返回 `af-legacy` 或 `af-mlir` 任一键即可，两个键同时返回时版本和组合哈希须一致。开启和关闭 MLIR 的构建均按此规则处理。身份缺失、冲突或查询失败时停止提交并保留候选记录。整轮通过以 `summary.terminal=true` 且 `summary.outcome=passed` 为准，空任务、skip、未执行和 awaiting_regression 不自行判为通过。失败结果回到修复主流程，按对应类型参考定位。

## 确认客户端

按以下顺序执行，优先 MCP，无对应工具时使用 CLI：

1. 查询客户端：`afxx_client(action="status")`，或 `afxx client status`。客户端在线且部署时已核验当前环境时直接复用，不重启。
2. 无存活 client 时，调用 `afxx_client(action="start", operation_id=<操作ID>, timeout=300)`，或执行 `afxx client start --timeout 300`。已有唯一 client 但缺少本轮环境核验时，改用 `afxx_client(action="restart", operation_id=<操作ID>, timeout=300)`，或 `afxx client restart --timeout 300`。
3. MCP 启动或重启后，用返回的 `operation_id` 查询 `afxx_operation_status`，确认实际结果成功；CLI 等待命令结束并检查结果。再次查询客户端，确认 `daemon_running=true`。
4. 查询复测开关：`afxx_client(action="retest-status")`，或 `afxx client retest status`。未开启时，调用 `afxx_client(action="retest-start", operation_id=<操作ID>, timeout=300)`，或执行 `afxx client retest start --timeout 300`。
5. MCP 开启复测后查询对应操作回执，CLI 等待命令结束。请求受理后再次查询复测开关，确认已开启，再提交 verify。查询操作不传 `operation_id`。

替换环境失败、environment_in_use 或恢复超时时，先用 `afxx_help(command="client")` 查询帮助，无对应 MCP 工具时用 `afxx client --help`；检查返回的 home、PID 和日志，核实原操作是否结束；部署恢复失败另见[部署协调](../SKILL.md#22-部署)；不手改 manager.sqlite、不强杀、不新建第二个 client。

## 提交验证

1. 确认验证当前安装的 AF 包，不选择历史部署。已提交时先查原轮次：`afxx_verify(action="status", issue_id=<issue-id>, round_no=<轮次>)`，或 `afxx verify status --issue-id <issue-id> --round-no <轮次>`。
2. 优先调用 `afxx_verify(action="submit", issue_id=<issue-id>)`；无对应工具时执行 `afxx verify submit --issue-id <issue-id>`。
3. MCP 用返回的 `operation_id` 查询 `afxx_operation_status`；CLI 等待命令结束。检查实际结果并保存 `round_no`；`submitted` 仅表示提交成功。
4. 响应丢失时先查原操作回执；仍需重试则使用同一 `issue_id` 提交，租约和包未变时自动复用原请求及回执。不重启客户端、不重复提交绕过派发问题。

## 等待结果

1. 固定已提交的 `issue_id/round_no`，优先调用 `afxx_verify(action="wait", issue_id=<issue-id>, round_no=<轮次>, operation_id=<等待ID>)`；无对应工具时执行 `afxx verify wait --issue-id <issue-id> --round-no <轮次>`。
2. 只保留一个等待器，由其每 120 秒检查验证及关联回归。MCP 查询 `afxx_operation_status(operation_id=<等待ID>)`；CLI 等待同一命令或进程会话结束。最多每 120 秒查询一次回执或进程，不并行轮询平台状态，不续租、重启或重复提交。
3. summary.terminal=false 时仍可能有任务执行，不覆盖候选包。超时、断线或中断后按 next_query 核实原轮次；原等待器仍在运行则继续查询，已退出则恢复原 issue/round 的 wait，MCP 使用新的 operation_id，不重提 verify。

## 获取证据

命令默认使用固定用户配置；仅使用非默认配置时追加 `--config <配置绝对路径>`，MCP 对应传 config 字段。这些只读操作无需先领取问题，也不连接 NPU。

| 目的 | AFXX 命令 | 使用方式 |
| --- | --- | --- |
| 生命周期与轮次 | issue detail --issue-id <issue-id> | 默认检查 status、当前 round_no 和租约；仅需追溯历史轮次 rounds 或事件 events 时追加 --full |
| 验证结果与执行 UUID | verify status --issue-id <issue-id> --round-no <verify-round-no> --non-pass | 从 verification.tasks / regression.tasks 直接读取失败任务的 exec_uuid；已有结果则复用 |
| 执行详情与日志 | case execution --exec-uuid <exec_uuid> | 使用已有可核验执行 UUID，默认读取环境、Shape、错误摘要及截断标记；按 available_sections 使用 --section logs/ascir/diagnostics 获取证据 |

`verify status` 返回任务中的 `exec_uuid` 均来自平台轮次任务 API，表示该任务目标后端最新的关联执行。已有非空 UUID 时直接传给 `case execution`，不再额外查 history 来获取同一 UUID。MCP 对应 `afxx_verify(action="status", issue_id=..., round_no=<verify-round-no>, non_pass=true)`；使用 `verification.tasks` 或 `regression.tasks` 中实际失败任务的 UUID，并保留其所属轮次。一次最多读取 20 个记录；批量读取使用 `case execution --exec-uuids <A> <B>` 或 `afxx_case_execution(exec_uuids=[...])`，逐项检查 ok/error。UUID 为 null 时保留证据缺口，结合任务状态、detail 和无覆盖记录分析；不能按同 seed 的最新 history 记录冒充本轮执行。

`case history` 默认保留各次执行自身的 torch_npu、user_name 和 npu_arch。需要核对 AF 包哈希、其他环境版本或 client_name 时，用 --full 查看当前页完整字段，再按各自环境选择历史对比对象，使用 `case compare --exec-uuids <A> <B>`。缺失版本或哈希保持未知，不使用当前机器环境补齐。

同一诊断过程中复用已读取的执行详情；记录 exec_uuid、section、offset/limit 及截断情况，不重复获取已有页面。任务状态、运行中的记录或尚缺证据的记录仍需重新查询，不能把不完整缓存当作最终结果。

`verify status` 默认返回计数摘要和验证及关联回归的精简任务列表，包含 case_key、backend、status、result 和 exec_uuid；`--full` 展开完整任务字段；正常等待使用 verify wait，不反复获取完整任务。task_count 是整轮任务总数；task_counts 是各字段独立分布，task_joint_counts 是 status/result/function_status/fail_stage 联合分类。定位非 pass 结果时使用 `--non-pass`（MCP `non_pass=true`），获取验证及关联回归中非空 result 不为 pass 的任务，以及无 result 的 invalid/cancelled；无结果的 pending/leased/running 不返回。任务保留 `source` 和 `execution_missing`；UUID 缺失的失败任务仍返回，应记录证据缺口。此参数只筛选 tasks，不改变整轮状态、计数或 non_pass_seeds。使用非空 exec_uuid 查询执行。需要失败任务完整诊断字段时使用 `verify status --non-pass --full`。按实际 result 区分 fail、skip、invalid；no_autofuse_coverage 不改判为 fail，非 pass 列表为空也不代表尚未结束的轮次已通过。

`case execution` 的 shape_count 是总数，returned_shape_count 是本次返回数，shapes_truncated 表示 Shape 列表截断；summary_truncated 和各 Shape 的 error_truncated 表示错误摘要截断。需要日志、ASCIR 或详细诊断时调用 `case execution --section logs|ascir|diagnostics`；MCP 使用 section 参数。offset/limit 按字符分页，默认 8192、最多 65536 字符，沿 next_offset 继续，null 表示结束。JSON section 拼接全部 content 后解析。log_truncated=true 表示平台日志截断，log_missing=true 表示日志缺失；--full 不能恢复平台已丢弃的内容。

已有 related_knowledge 可直接阅读；当前不扩展 knowledge show/search。

## 分清三类失败

- 代码失败：具有候选包身份匹配的编译、正确性或性能失败证据。记录原错误是否仍存在、实际错误原因及证据，返回调用方；不自行决定修复或收尾。
- 环境或执行失败：依赖缺失、NPU 占用、网络不可达、结果 invalid、包不匹配。先处理环境，不据此改变算法或宣称修复失败。
- 不确定状态：超时、响应丢失、任务仍 pending。只读查询原 job/round，返回实际状态与证据缺口；不在定位过程中重提 verify。
