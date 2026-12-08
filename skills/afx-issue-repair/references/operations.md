# AFXX 调用与恢复

首次调用 AFXX 时阅读通用约定；涉及 MCP、环境更新或客户端启停时只读对应章节。流程顺序、授权范围和停止条件由用户请求与 SKILL.md 决定。

## 通用约定

### 配置与查询目标

使用用户指定的配置，默认 `~/.config/afxx/config.yaml`；CLI 用 `--config`，MCP 用 `config`，不要传入冲突路径。新部署、复跑和 verify 使用当前配置；历史查询依赖本地索引及提交时保存的目标；自定义 `local.state_dir` 时，继续提供包含该路径的配置，不为查询历史任务重新初始化环境。

纯平台查询不需要 NPU；部署、复跑、客户端操作和包身份采集需要 NPU 连接。`config init` 仅在终端交互执行，不通过 MCP。凭据缺失时使用对应登录流程，不输出 token。

### 标识与记录

| 标识 | 用途 |
| --- | --- |
| `workflow_id` + 类型 + `run` | deploy/replay/test 分组与轮次；同组两类 run 独立递增 |
| `job_id` | 底层远端任务；env init/update 自动生成 ENV ID，用返回值查询 |
| `operation_id` | MCP 本机长操作回执，用于 operation_status |
| `request_key` | 平台写请求去重键，如 issue claim/release/submit-summary |
| `afx_request_id` | AFX replay 批次回执，不是 AFXX 分组 ID |
| task ID / attempt ID | 某个 seed × 后端的任务及执行结果 |
| issue ID + `round_no` | 平台验证轮次，使用 verify 返回的编号 |
| `exec_uuid` | 平台执行记录，不能用 attempt ID 或数值 exec_id 替代 |

保存提交返回的标识，保留本地任务索引和远端执行记录，通过 AFXX 查询，不自行清理。省略 run 会查询最新轮次；持续等待、对比和证据分页应固定选定的 run。

### 响应与完成判定

CLI 的 stdout 返回 JSON，日志走 stderr；`--help` 返回帮助文本。响应包含 `schema_version`、`ok`、`command`、`data`、`error`，退出码 0/2 分别表示调用成功/失败。按 `error.code` 分支，保留 `data` 中的诊断。

| 层次 | 能确认什么 |
| --- | --- |
| 外层 `ok=true` | 本次提交或查询成功，不代表异步业务完成 |
| `accepted` | 控制请求被受理，实际状态需后续查询 |
| MCP `completed` | 本机调用结束；读取顶层 summary 和 next_query |
| 顶层 `summary` | AFXX 解释的业务状态；terminal 只表示任务结束，outcome 才是结论 |

deploy/replay/verify、环境任务及 operation 查询优先消费顶层 `summary`；只有 `summary.terminal=true` 且 `summary.outcome=passed` 才确认该业务通过。pending/running 继续已有等待，failed/blocked 读取诊断，unknown 按 `next_query` 核实。`next_query.command` 使用命名 arguments（CLI 转成选项），`next_query.tool` 直接调用对应 MCP；保留配置和编号，不自行从多层响应拼参数。next_query 仅只读，终态后不为执行该提示持续轮询；replay 采集结束仍可能是 unknown，需读取原始用例结果。

查询先读摘要，定位时按 section 或 evidence 文件读取；分项不足再用 `--full`。复跑单例结果通过 `replay status --full` 查看。缺失、截断、pending 和未知结果均不能计为通过。

### 中断与重试

断线、超时或 `unknown` 时，先查原回执、任务和日志，确认实际执行状态。MCP 取消或断开不停止已提交的远端任务；停止本地查看或等待也不等于取消执行。

每次 CLI deploy/replay 提交都会新增 run，即使 workflow_id 相同。MCP 回执去重与业务 run 分配是不同层次，不通过再次提交等待结果。`REQUEST_CONFLICT` 时核对首次请求；平台写入响应不确定时沿用原去重键，不盲目换键。操作特有的恢复方式见[复跑参考](replay-evidence.md)和[平台与部署参考](platform-evidence.md)。

## MCP 工具与调用回执

MCP 可选，CLI 与 MCP 共用实现。优先使用专用工具，没有时用 `afxx_run` 调用 AFXX 命令；它不是任意 AFX CLI 的透传入口。参数以 `afxx_help` / `afxx <命令> --help` 和当前工具 schema 为准。

| 工具 | 调用与查询方式 |
| --- | --- |
| `afxx_help` / `afxx_run` | 命令帮助与通用 AFXX 调用 |
| `afxx_deploy` | submit 返回操作回执；list/status 直接查询 workflow_id/run |
| `afxx_deploy_wait` | 传 workflow_id/run 和 operation_id，后台等待部署 |
| `afxx_test` | submit 返回 operation_id；取得 workflow_id/run 后以 list/status 查询仓库测试，不安装、不上传结果 |
| `afxx_replay` | submit 直接返回 workflow_id/run；list/status 直接查询，不走 operation_status |
| `afxx_run(command="env status", arguments=["--job-id", ID])` | 查询环境初始化/更新任务 |
| `afxx_client` | 状态直接返回；变更操作使用 operation_id 并跟踪回执 |
| `afxx_issue` | claim 使用 request_key；preview/release 按动作参数直接返回 |
| `afxx_verify` | submit 使用 issue_id；wait 使用 round_no/operation_id，二者返回操作回执；status 使用 round_no 直接查询 |
| `afxx_case` | spec/history/compare：图信息、历史和执行对比 |
| `afxx_case_execution` | 按单个或批量 exec_uuid 查询执行摘要与 section |
| `afxx_evidence_list` / `afxx_evidence_read` | 直接读取远端复跑证据清单或文本 |
| `afxx_operation_status` | 使用 operation_id 查询本机调用结果 |

收到操作回执后，低频查询 `afxx_operation_status(operation_id=...)`，完成后检查 `data.result`，再按业务标识继续查询。环境操作的 operation_id 与返回的 ENV job_id 分别保存。只读状态调用不传 operation_id。

## 环境管理

- **调用**：`env init` 初始化；`env update` 只更新显式指定组件；`env check` 同步检查。init/update 默认跟随日志，`--detach` 后台提交。
- **查询**：init/update 用 `env status --job-id <返回的ENV任务ID>`；check 无远端任务或 MCP 操作回执。
- **成功条件**：init/update 读取 `summary.outcome=passed` 且 `summary.terminal=true`，并检查环境清单；check 依赖检查通过，同时检查采集错误，不能将部分采集失败理解为全部探测成功。
- **异常恢复**：check 断线可重跑；init/update 查询原任务。Python 更新失败同时查看原始错误和 rollback，CANN 不保证自动回滚。`CONFIG_SAVE_CONFLICT` 单独处理配置回写，不为回写重复更新环境。

env update 会检查占用并请求关闭 AFX 客户端的授权；MCP/脚本在用户已授权关闭时传 --stop-client，不要预先手动 shutdown，以便更新器记录并恢复 daemon。其他进程占用仍拒绝更新；回滚失败保持停止。组件组合、版本和 `--save-config` 参数通过 `afxx env update --help` 查询。

## 客户端管理

- **调用**：start 启动 daemon；stop 请求停止会话并保留 daemon；shutdown 等待收尾后停止 daemon/supervisor 并确认退出。restart 完整关闭后，每次按当前配置更新 local 注册环境，再启动并核验，恢复原先 idle/running 状态；这不是重建 venv。
- **查询**：生命周期用 `client status`；独立业务用 `client fuzz status` 或 `client retest status`。顶层状态可能汇总活动会话状态，daemon 在线不等于业务启用。
- **成功条件**：stop 回执不代表会话已停；shutdown 需确认进程退出；restart 需恢复和环境核验成功。fuzz/retest 控制返回 accepted 后，等待对应心跳确认实际状态。
- **异常恢复**：没有存活 client 可 restart 时用 start。多个存活 client、端点不可用或超时，检查响应中的 home、PID 和日志，不自行强杀或启动第二个 client。shutdown 超时不能继续更新环境。

独立 fuzz/retest 控制要求唯一在线 managed client，经平台下发。具体参数通过 `afxx client --help` 查询。

