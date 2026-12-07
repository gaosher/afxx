# Agent 操作约定

本文供通过 CLI 或 MCP 使用 AFXX 的 agent 查阅，维护通用调用、结果判定和恢复规则。任务步骤与授权范围以用户请求及所用 Skill 为准；本文不另行定义 commit、push、PR 或总结发布的授权。

## 按任务阅读

先读[通用约定](#通用约定)，其余按当前操作选择：

| 当前任务 | 阅读入口 |
| --- | --- |
| 使用 MCP 或处理后台调用回执 | [MCP 工具与调用回执](#mcp-工具与调用回执) |
| 初始化、检查或更新环境 | [环境管理](#环境管理) |
| 启停客户端或控制 fuzz/retest | [客户端管理](#客户端管理) |
| 部署源码并等待完成 | [部署与等待](#部署与等待) |
| 复跑 seed、查看单例结果 | [复跑、单例结果与上传](#复跑单例结果与上传) |
| 查询平台验证与失败执行 | [平台验证与执行证据](#平台验证与执行证据) |
| 读取日志、IR、输入和生成代码 | [证据分页与续读](#证据分页与续读) |
| 发布已准备的总结 | [独立总结提交](#独立总结提交) |

安装与人工操作见 [README](../README.md)，参数全集见[命令参考](afxx-commands.md)，环境配置见[配置说明](CONFIGURATION.md)。完整修复流程见[修复 Skill](../skills/afx-issue-repair/SKILL.md)，总结内容和写作要求见[总结 Skill](../skills/afx-issue-summary/SKILL.md)。

## 通用约定

### 配置与查询目标

使用用户指定的配置，默认 `~/.config/afxx/config.yaml`；CLI 用 `--config`，MCP 用 `config`，不要传入冲突路径。新部署、复跑和 verify 使用当前配置；历史查询依赖本地索引及提交时保存的目标，不为查询历史任务重新初始化环境。

纯平台查询不需要 NPU；部署、复跑、客户端操作和包身份采集需要 NPU 连接。`config init` 仅在终端交互执行，不通过 MCP。凭据缺失时使用对应登录流程，不输出 token。

### 标识与记录

| 标识 | 用途 |
| --- | --- |
| `workflow_id` + 类型 + `run` | deploy/replay 分组与轮次；同组两类 run 独立递增 |
| `job_id` | 底层远端任务；env init/update 自动生成 ENV ID，用返回值查询 |
| `operation_id` | MCP 本机长操作回执，用于 operation_status |
| `request_key` | 平台写请求去重键，如 issue claim/release/submit-summary |
| `afx_request_id` | AFX replay 批次回执，不是 AFXX 分组 ID |
| task ID / attempt ID | 某个 seed × 后端的任务及执行结果 |
| issue ID + `round_no` | 平台验证轮次，使用 verify 返回的编号 |
| `exec_uuid` | 平台执行记录，不能用 attempt ID 或数值 exec_id 替代 |

保存提交返回的标识及本地索引，目录与保留规则见[任务记录](TASK_RECORDS.md)。省略 run 会查询最新轮次；持续等待、对比和证据分页应固定选定的 run。

### 响应与完成判定

CLI 的 stdout 返回 JSON，日志走 stderr；`--help` 返回帮助文本。响应包含 `schema_version`、`ok`、`command`、`data`、`error`，退出码 0/2 分别表示调用成功/失败。按 `error.code` 分支，保留 `data` 中的诊断。

| 层次 | 能确认什么 |
| --- | --- |
| 外层 `ok=true` | 本次提交或查询成功，不代表异步业务完成 |
| `accepted` | 控制请求被受理，实际状态需后续查询 |
| MCP `completed` | 本机调用结束，仍需检查 `data.result` 中的 CLI 响应 |
| 远端 `state`、平台 `terminal/outcome` | 按下文对应操作的成功条件判断 |

查询先读摘要，定位时按 section 或 evidence 文件读取；分项不足再用 `--full`。复跑单例结果通过 `replay status --full` 查看。缺失、截断、pending 和未知结果均不能计为通过。

### 中断与重试

断线、超时或 `unknown` 时，先查原回执、任务和日志，确认实际执行状态。MCP 取消或断开不停止已提交的远端任务；停止本地查看或等待也不等于取消执行。

每次 CLI deploy/replay 提交都会新增 run，即使 workflow_id 相同。MCP 回执去重与业务 run 分配是不同层次，不通过再次提交等待结果。`REQUEST_CONFLICT` 时核对首次请求；平台写入响应不确定时沿用原去重键，不盲目换键。操作特有的恢复方式见对应章节。

## MCP 工具与调用回执

MCP 可选，CLI 与 MCP 共用实现。优先使用专用工具，没有时用 `afxx_run` 调用 AFXX 命令；它不是任意 AFX CLI 的透传入口。完整参数见[MCP 参考](afxx-commands.md#11-mcp-调用)，宿主安装见[接入兼容性](AGENT_COMPATIBILITY.md)。

| 工具 | 调用与查询方式 |
| --- | --- |
| `afxx_help` / `afxx_run` | 命令帮助与通用 AFXX 调用 |
| `afxx_deploy` | submit 返回操作回执；list/status 直接查询 workflow_id/run |
| `afxx_deploy_wait` | 传 workflow_id/run 和 operation_id，后台等待部署 |
| `afxx_replay` | submit 直接返回 workflow_id/run；list/status 直接查询，不走 operation_status |
| `afxx_job_status` | 按 job_id 查询环境任务或底层执行记录 |
| `afxx_client` | 状态直接返回；变更操作使用 operation_id 并跟踪回执 |
| `afxx_issue` | claim 使用 request_key；preview/release 按动作参数直接返回 |
| `afxx_verify` | submit 使用 workflow_id；wait 使用 round_no/operation_id，二者返回操作回执；status 使用 round_no 直接查询 |
| `afxx_case` | spec/history/compare：图信息、历史和执行对比 |
| `afxx_case_execution` | 按单个或批量 exec_uuid 查询执行摘要与 section |
| `afxx_evidence_list` / `afxx_evidence_read` | 直接读取远端复跑证据清单或文本 |
| `afxx_operation_status` | 使用 operation_id 查询本机调用结果 |

收到操作回执后，低频查询 `afxx_operation_status(operation_id=...)`，完成后检查 `data.result`，再按业务标识继续查询。环境操作的 operation_id 与返回的 ENV job_id 分别保存。只读状态调用不传 operation_id。

## 环境管理

- **调用**：`env init` 初始化；`env update` 只更新显式指定组件；`env check` 同步检查。init/update 默认跟随日志，`--detach` 后台提交。
- **查询**：init/update 用 `status --job-id <返回的ENV任务ID>`；check 无远端任务或 MCP 操作回执。
- **成功条件**：init/update 为远端 `state=success`，并检查环境清单；check 依赖检查通过，同时检查采集错误，不能将部分采集失败理解为全部探测成功。
- **异常恢复**：check 断线可重跑；init/update 查询原任务。Python 更新失败同时查看原始错误和 rollback，CANN 不保证自动回滚。`CONFIG_SAVE_CONFLICT` 单独处理配置回写，不为回写重复更新环境。

更新 venv 包前先完整关闭客户端，更新仍会检查其他进程占用。组件组合、版本和 `--save-config` 详见[配置说明](CONFIGURATION.md)。

## 客户端管理

- **调用**：start 启动 daemon；stop 请求停止会话并保留 daemon；shutdown 等待收尾后停止 daemon/supervisor 并确认退出。restart 完整关闭后，每次按当前配置更新 local 注册环境，再启动并核验，恢复原先 idle/running 状态；这不是重建 venv。
- **查询**：生命周期用 `client status`；独立业务用 `client fuzz status` 或 `client retest status`。顶层状态可能汇总活动会话状态，daemon 在线不等于业务启用。
- **成功条件**：stop 回执不代表会话已停；shutdown 需确认进程退出；restart 需恢复和环境核验成功。fuzz/retest 控制返回 accepted 后，等待对应心跳确认实际状态。
- **异常恢复**：没有存活 client 可 restart 时用 start。多个存活 client、端点不可用或超时，检查响应中的 home、PID 和日志，不自行强杀或启动第二个 client。shutdown 超时不能继续更新环境。

独立 fuzz/retest 控制要求唯一在线 managed client，经平台下发。具体参数见[生命周期参考](afxx-commands.md#client-生命周期)。

## 部署与等待

```bash
afxx deploy --workflow-id repair-F001 --detach
afxx deploy wait --workflow-id repair-F001 --run <返回的run>
```

- **调用**：deploy 使用本地源码快照，包含未提交修改和未忽略新文件。默认协调目标 client，`--ignore-client` 不绕过库占用检查。
- **查询**：`deploy status/wait` 固定 workflow_id/run。wait 每 60 秒查询，省略 run 时固定等待开始时的最新轮次。
- **成功条件**：`state=success` 且 `passed=true`，包括安装校验及必要的客户端恢复；恢复失败不能继续 verify。
- **异常恢复**：超时或 Ctrl+C 后继续查询同一轮次。安装复用探测失败会回退构建，详情在 `reuse-probe.log`，不能仅凭该提示判定部署失败。

源码、构建配置和安装身份满足条件时可复用安装。同步规则及 force/clean 参数见[部署参考](afxx-commands.md#deploy)。

## 复跑、单例结果与上传

```bash
afxx replay --workflow-id repair-F001 --seeds-file /absolute/path/seeds.txt --dump --no-upload
afxx replay status --workflow-id repair-F001 --run <返回的run>
afxx replay status --workflow-id repair-F001 --run <返回的run> --full
```

- **调用**：AFX 0.13.4+ 一次接收整批 seed × 后端，最多 1000 个 seed。AFXX 默认指定 af-mlir，可重复指定不同 `--backend`；`--seed` 与本机 `--seeds-file` 互斥。复用 client 的队列和注册执行环境，未运行时 AFX 启动 daemon，仍需初始化配置，结束后不自动关闭。
- **查询**：status 摘要含 counts、failed_seeds、skipped_seeds 和批次进度。full 中 `result.references` 是任务状态、原因和 ID，`result.attempts` 是已收集的单例结果，另含执行环境。
- **成功条件**：`state=success` 仅表示收集完整，不代表用例通过。counts 分别保留任务、执行和精度状态；用例失败看原始结果，修复验收遵循所用 Skill。
- **异常恢复**：超时或查询失败保留回执和已收集结果，远端任务可能仍运行。`submission_state=unknown` 或分组 `submission_unknown` 不代表未入队。status 读取保存的报告，不会重启已退出的收集进程；按[通用恢复规则](#中断与重试)检查现场。

`failed_seeds` 来自 task failed、attempt fail/error/unsupported 或 correctness fail/error；`skipped_seeds` 仅来自 cancelled 且 reason=no_autofuse_coverage。列表去重排序，多后端结果可能交叉。

`--no-upload` 使用本轮远端私有数据库，不上传；省略时由 client 配置决定。AFXX 只记录 delegated/disabled，`server_confirmation=not_checked`，不确认平台收到结果。私有结果不能通过平台 case API 查询。

## 平台验证与执行证据

```bash
afxx verify submit --issue-id F001
afxx verify wait --issue-id F001 --round-no <返回的round_no>
afxx verify status --issue-id F001 --round-no <round_no> --failed-only
```

- **调用**：部署及客户端恢复成功后提交 verify。它采集当前安装 AF 的身份，由本机提交平台，不通过历史 deploy ID 选择包。issue 领取、租约处理和前置验证步骤遵循[修复 Skill](../skills/afx-issue-repair/SKILL.md)。
- **查询**：status/wait 使用返回的 issue ID 和 round_no；wait 每 120 秒检查验证及关联回归，不再同时重复轮询。status 默认含 tasks、exec_uuid、独立计数及 non_pass_seeds；`--failed-only`（MCP `failed_only=true`）筛选失败任务，保留整轮状态和统计。
- **成功条件**：`terminal=true` 且 `outcome=passed`。空任务、skip、未执行和 awaiting_regression 不能自行判为通过。
- **异常恢复**：超时或断开后继续查询原轮次；失败则读取对应任务证据。verify 按租约和实际包身份保存回执，同包重试复用，包变化生成新验证；不要把重新提交当作查询。

从任务的非空 exec_uuid 调用 `case execution`，再按 available_sections 读取日志等证据。无 UUID 时保留缺失状态，不猜测 ID，也不使用该 seed 最新历史冒充本轮执行。没有独立 `verify tasks` 命令。

## 证据分页与续读

| 来源 | 入口 | 分页单位与检查 |
| --- | --- | --- |
| 远端复跑文件清单 | `evidence list --workflow-id ID --run N` | offset 为文件游标，每页最多 32 项；固定 run，按 next_offset 继续 |
| 远端诊断文本 | `evidence read --workflow-id ID --run N --path <返回路径>` | offset/limit 为字节，最多 65536；续读带首次 sha256，防止拼接变化的文件 |
| 平台执行证据 | `case execution --exec-uuid ID --section logs/ascir/diagnostics` | offset/limit 为字符；保留 log_missing/log_truncated，按 next_offset 继续 |

`--dump` 仅开启采集，不支持单独重定向目录。产物以 AFX 回执的 debug_directories 和 manifest 为准。list 不返回内容摘录，优先在任务终态分页，避免新增文件改变排序。

文件归属依据 manifest 或诊断明确引用的路径；共享输入优先使用 seed_short，旧 manifest 回退 seed，关联保留原始 seed 身份。unassociated 不按文件名推断，空 shape_indices 不表示精确关联某个 shape。缺少 IR、kernel 或日志需报告证据缺口。

远端 read 只读取证据范围内的文本，拒绝符号链接、配置和二进制；清单列出数据库不代表能作为文本读取。不绕过接口拼 SSH 读取命令，不搬迁整个共享 dump 目录。

平台批量 exec_uuids 最多 20 个，检查每项 ok/error，不能用外层成功代替逐项检查。完整读取参数见[命令参考](afxx-commands.md)。

## 独立总结提交

- **调用**：在任务授权覆盖发布、总结满足检视要求后，使用 `issue submit-summary --issue-id ID --summary-file /absolute/path/summary.yaml`；可显式指定 request_key。格式与写作要求统一见[总结 Skill](../skills/afx-issue-summary/SKILL.md)及其[模板](../skills/afx-issue-summary/assets/summary.yaml)，发布步骤见[平台提交说明](../skills/afx-issue-repair/references/platform-evidence.md)。
- **查询**：检查提交回执；本地文件生成、commit 或 verify 成功均不代表平台已归档。
- **成功条件**：平台返回 `status=resolved` 和 `knowledge_id`。
- **异常恢复**：响应不确定时重试原请求和去重键；内容、租约或平台变化后的 REQUEST_CONFLICT 需核对，不换键盲目重发。平台状态或权限检查失败不视为发布成功，不自动释放租约。

## 进一步查阅

- 参数、工具 schema 和错误码：[命令参考](afxx-commands.md)。
- 环境更新限制、配置回写和重建：[配置说明](CONFIGURATION.md)。
- 索引、目录和现场保留：[任务记录](TASK_RECORDS.md)。
- AFXX 与 AFX 的覆盖差异及核对范围：[接口核对记录](AFX_COMPATIBILITY_REVIEW.md)。
