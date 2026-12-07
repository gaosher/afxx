# Agent 操作约定

面向通过 CLI 或 MCP 操作 AFXX 的 agent。人工安装与常用操作见 [README](../README.md)；参数全集见[命令参考](afxx-commands.md)，配置见[配置说明](CONFIGURATION.md)。本文描述执行、查询、完成判定和恢复规则；issue 修复步骤遵循[修复 skill](../skills/afx-issue-repair/SKILL.md)。

## 调用前准备

- 使用用户指定的配置；默认 `~/.config/afxx/config.yaml`，其他配置通过 `--config` 或 MCP 的 `config` 指定。不要同时传冲突的配置路径。
- 新部署、复跑及 verify 使用当前配置；历史任务查询使用本地索引和提交时保存的目标。不要为了查询历史任务重新初始化环境。
- 纯平台查询使用本机平台配置，不需要 NPU。部署、复跑、客户端操作及包身份采集需要 NPU 连接。
- `config init` 仅由用户在终端交互执行，不通过 MCP。缺少身份凭据时让用户通过登录命令提供，不输出 token。
- 优先读取摘要。需要定位时读取指定 section 或 evidence 文件；分项不足再使用 `--full`。复跑单例记录可通过 `replay status --full` 查看。

## 返回值和完成判定

CLI 的 stdout 是一个 JSON 对象，日志走 stderr；`--help` 输出帮助文本。退出码 0 表示调用成功，2 表示请求失败。响应包含 `schema_version`、`ok`、`command`、`data`、`error`；失败时按 `error.code` 分支，保留 `data` 中的诊断。

**查询成功、请求被接受、本机调用完成、远端任务成功和用例通过是不同层次。**

| 操作 | 查询入口 | 完成条件 |
| --- | --- | --- |
| `env init/update` | `status --job-id <返回的ENV任务ID>` | 远端 `state=success`；检查环境清单和更新/回滚结果 |
| `env check` | 同步返回，无任务 ID | `ok=true` 且依赖检查通过；同时检查采集错误 |
| `deploy` | `deploy status/wait --workflow-id ID --run N` | `state=success` 且 `passed=true`，含必要的客户端恢复 |
| `replay` | `replay status --workflow-id ID --run N` | `state=success` 仅表示结果收集完整；用例结论另看原始结果 |
| `client stop` | `client status` | stop 回执仅表示停止会话请求已发出，不表示 daemon 退出 |
| `client shutdown` | 调用结果及 `client status` | 会话收尾，daemon/supervisor 确认退出 |
| `client fuzz/retest start/stop` | 对应 workload 的 `status` | `accepted` 仅表示受理，等待心跳确认实际状态 |
| `verify submit` | 保存返回的 `round_no` | 提交成功不表示验证通过 |
| `verify status/wait` | 同一 issue、同一 `round_no` | `terminal=true` 且 `outcome=passed` |
| `issue submit-summary` | 提交回执 | 平台返回 `status=resolved` 和 `knowledge_id` |

## MCP 工具与调用回执

MCP 可选，CLI 与 MCP 共用实现。自动配置和宿主支持范围见[Agent 接入](AGENT_COMPATIBILITY.md)，完整参数见[MCP 参考](afxx-commands.md#11-mcp-调用)。

| 工具 | 用途与结果路径 |
| --- | --- |
| `afxx_help` | 查询命令帮助 |
| `afxx_run` | 调用没有专用工具的 AFXX CLI 命令，不是任意远端 AFX 命令入口 |
| `afxx_deploy` | `submit` 返回本机调用回执；`list/status` 直接查询部署分组 |
| `afxx_deploy_wait` | 后台等待固定部署轮次，返回本机调用回执 |
| `afxx_replay` | `submit` 直接返回分组、run 和提交状态；`list/status` 查询已有轮次 |
| `afxx_job_status` | 环境任务、底层执行 ID 和旧调用的查询入口；部署/复跑优先用专用工具 |
| `afxx_client` | 生命周期和 fuzz/retest 控制；只读状态直接返回，变更操作跟踪调用回执 |
| `afxx_issue` | issue 领取、预览和释放；其他操作用 `afxx_run` |
| `afxx_verify` | `submit/status/wait`，没有 `tasks` action |
| `afxx_case` | `spec/history/compare`：图信息、执行历史和执行对比 |
| `afxx_case_execution` | 单个或批量执行 UUID 的摘要和分段证据 |
| `afxx_evidence_list` | 远端复跑证据清单和关联信息 |
| `afxx_evidence_read` | 远端诊断文本分页读取 |
| `afxx_operation_status` | MCP 本机长操作的调用回执和 CLI 结果 |

MCP 的 issue claim 使用 request_key；verify submit 使用 workflow_id，status 使用 round_no，wait 使用 round_no 和 operation_id。client 变更操作使用 operation_id；只读 status 不接受该参数。用 afxx_operation_status(operation_id=...) 查询操作回执。

收到本机调用回执后，用其 ID 低频查询 `afxx_operation_status`；`completed` 后读取 `data.result` 的 CLI 响应，再按上表检查业务结果。不要把 `completed` 当作部署或验证通过。`afxx_replay` 的直接分组回执不走这条查询链路。

MCP 取消或断开不停止已提交的远端任务。`unknown` 时先查询已有记录，不直接换键重试。环境操作的 MCP 调用 ID 与 CLI 返回的远端 ENV 任务 ID 分别保存。

## ID、轮次和恢复

| 标识 | 含义 |
| --- | --- |
| MCP `operation_id` | 本机调用回执；用于 operation_status，与修复分组分开 |
| AFXX `workflow_id` + 类型 + `run` | deploy/replay 的本地索引与远端任务分组；同组两类 run 独立递增 |
| ENV `job_id` | `env init/update` 自动生成，不接受手工 `--workflow-id` |
| MCP 调用 ID | 本机长操作记录，不能用作平台轮次或 AFX 批次 ID |
| `afx_request_id` | AFX replay 批次回执，用于追踪已提交的队列任务 |
| task ID / attempt ID | 批次中某个 seed × 后端的任务与执行结果 |
| issue ID + `round_no` | 平台验证轮次，来自 verify 提交回执 |
| `exec_uuid` | 平台执行记录标识，用于 `case execution`，不要拿 attempt ID 替代 |

每次 CLI deploy/replay 提交都会新增 run，即使 `workflow_id` 相同。MCP 调用层的回执去重与业务 run 分配不是同一层；恢复时先查原回执和分组，不通过再次提交等待结果。省略 run 的查询选择最新轮次；持续等待、对比和证据分页应固定返回的 run。

ENV ID 分别为 `ENV-INIT-<UTC时间戳>` 和 `ENV-UPDATE-<组件名>-<UTC时间戳>`。用完整返回值查询，不自行推测 ID。

保留本地分组索引、请求和远端回执。查询目标和清理规则见[任务记录](TASK_RECORDS.md)。`REQUEST_CONFLICT` 时核对首次请求；不要通过改键绕过未知提交结果。

## 环境与客户端

`env init/update` 默认跟随日志，`--detach` 仅后台提交；Ctrl+C 停止查看，不取消任务。`env check` 同步返回，不创建任务或 MCP 调用记录，断线可重跑。采集错误不等同于依赖失败，也不能忽略。

`env update` 只更新显式指定组件，支持 `--afx`、`--torch-npu`、`--torch`、`--triton-ascend`、`--cann` 及配套 `--ops`。默认不回写本地配置；`--save-config` 的回写冲突应单独处理，不要为回写重复更新。组件限制和回滚边界见[配置说明](CONFIGURATION.md)。

客户端有两层状态：daemon 是否运行，以及其管理的执行会话状态。`client status` 的顶层可能汇总活动会话状态；daemon 在线不代表 fuzz 或平台复测已启用。

- `start` 启动 daemon；首次初始化需配置客户端凭据。
- `stop` 委托 `afx stop` 停止会话，保留 daemon。
- `shutdown` 请求停止会话、等待活动任务和操作收尾，再调用 `afx daemon stop`，确认 daemon/supervisor 退出。超时不强杀，也不继续更新环境。
- `restart` 先完整 shutdown，再按当前 AFXX 配置调用 `afx env replace-local`，启动并核验注册环境，恢复原先 idle/running 状态。每次都会更新注册配置，不是重建 venv；没有存活 client 时用 start。
- `fuzz/retest start/stop/status` 要求唯一在线 managed client，通过平台控制对应业务。接受回执之后查询心跳实际状态，不根据旧状态判定完成。

多个存活 client 或端点不可用时保留现场，检查响应中的 home、PID 和日志，不自行 kill 或启动第二个 client。更新 venv 包前使用 shutdown；环境更新仍会检查其他进程占用。

## 部署与等待

```bash
afxx deploy --workflow-id repair-F001 --detach
afxx deploy wait --workflow-id repair-F001 --run <返回的run>
```

提交使用本地源码快照，包含未提交修改和未忽略新文件；专用远端源码目录按快照同步，排除的构建缓存保留。源码、构建配置及安装身份满足条件时复用安装包；`--force` 强制同步和构建安装，`--clean` 清理受管 build 后构建。参数详见[部署参考](afxx-commands.md#deploy)。

默认协调唯一目标 client；`--ignore-client` 不跳过库占用检查。安装后校验或客户端恢复失败不能继续 verify。复用探测失败可回退正常构建，不等于本轮部署失败；具体异常保存在 `reuse-probe.log`。

`deploy wait` 每 60 秒查询，省略 run 时固定等待启动时的最新轮次。MCP 使用 `afxx_deploy_wait(workflow_id=..., run=..., operation_id=...)` 并查询本机回执。超时或 Ctrl+C 仅停止等待，恢复时继续查询同一轮次。

## 复跑、单例结果与上传

```bash
afxx replay --workflow-id repair-F001 --seeds-file /absolute/path/seeds.txt --dump --no-upload
afxx replay status --workflow-id repair-F001 --run <返回的run>
afxx replay status --workflow-id repair-F001 --run <返回的run> --full
```

AFXX 通过 AFX 0.13.4+ 的 `afx replay <seed...>` 一次提交整批 seed × 后端（最多 1000 个 seed）。默认显式指定 `af-mlir`，`--backend` 可重复选择不同后端；所选后端用于每个 seed。`--seed` 与本机 `--seeds-file` 互斥。

复用唯一存活 client 的 home；无存活 client 时 AFX 启动 daemon，仍需初始化配置，复跑后不会自动关闭。设备、并发和执行环境由 client 管理，不依赖活动 fuzz 会话。

修复复现使用 `--dump --no-upload`：队列仍共享，本轮数据库单独保存在远端 run 目录，不上传平台。省略 `--no-upload` 时上传由 client 配置决定，AFXX 只记录 delegated/disabled，`server_confirmation=not_checked`；不会核验服务器上传成功。

`status` 的 counts 分别统计 task state、attempt status 和 shape correctness。`failed_seeds` 来自 task failed、attempt fail/error/unsupported 或 correctness fail/error；`skipped_seeds` 仅来自 cancelled 且 reason=no_autofuse_coverage。列表去重排序，多后端时可能交叉；其他取消、pending 和缺失结果不能据此判定通过。

`--full` 的 `result.references` 保存各项任务 ID、状态、原因和 attempt ID，`result.attempts` 保存已收集结果；同时返回执行环境。私有结果不能通过平台 case API 查询。`state=success` 仅代表收集完整，修复是否通过需独立验证。

已提交但等待超时，或单项查询失败时，保留回执和已收集结果；`pending/result_unknown` 不代表任务停止。提交响应丢失时记录 `submission_state=unknown`，不能认定未入队。分组层还可能返回 `submission_unknown`。先查询记录与日志，不盲目重新提交。`replay status` 读取已保存报告，不会自动重启已退出的收集进程。

## 证据分页与续读

`--dump` 只控制采集开关，当前没有 dump 目录重定向参数。产物位于 client home 下的 `debug/<批次目录>/`；以 AFX 回执的 `debug_directories` 和 `manifest.json` 为准，不拼接猜测路径。

```bash
afxx evidence list --workflow-id repair-F001 --run 1
afxx evidence list --workflow-id repair-F001 --run 1 --offset <next_offset>
afxx evidence read --workflow-id repair-F001 --run 1 --path <files返回的路径> --offset 0 --limit 8192
afxx evidence read --workflow-id repair-F001 --run 1 --path <同一路径> --offset <next_offset> --limit 8192 --sha256 <首次返回的sha256>
```

list 只返回文件元数据和关联信息，每页最多 32 项，offset 是文件游标；read 的 offset/limit 是字节，单次最多 65536。固定 run，使用返回的 next_offset 续读，用 sha256 避免拼接变化中的文件。尽量在任务终态后分页，运行中新文件可能改变排序。

根据 manifest 或诊断中明确引用的路径建立 attempt/seed/backend 关联；最新 AFX 的短 seed 共享输入目录目前存在[关联缺口](AFX_COMPATIBILITY_REVIEW.md#共享-dump-输入的任务关联)，不能将缺少关联理解为没有输入文件。`unassociated` 不按文件名推断归属，空 shape_indices 不表示精确匹配某个 shape。缺少 IR、kernel 或日志时明确报告证据缺口。

read 仅允许任务证据范围内的文本，拒绝符号链接、配置和二进制文件。列表能列出数据库并不表示可以把它作为文本读取。不绕过接口拼 SSH 读取命令，不搬迁整个共享 dump 目录。

## 平台验证与执行证据

```bash
afxx issue claim --issue-id F001
afxx issue preview --issue-id F001
afxx verify submit --issue-id F001
afxx verify wait --issue-id F001 --round-no <返回的round_no>
```

按租约到期时间提前 `issue renew`。verify 在远端采集当前安装 AF 的身份，由本机提交平台；不通过历史 deploy ID 选择包。部署和客户端恢复成功后再提交。验证回执按租约和实际包身份保存，同包重试复用回执，包变化生成新验证。

`verify wait` 每 120 秒检查指定验证及关联回归；检查 `terminal/outcome`，空任务、skip、未执行或 awaiting_regression 不能自行判为通过。超时、断开后继续查询同一轮次，不重新提交，也不要并行重复轮询。

`verify status` 默认返回 verification/regression 的精简 tasks、exec_uuid、独立计数及 non_pass_seeds。没有 `verify tasks` 命令，也没有 `verify status --result fail` 参数；在返回 tasks 中筛选失败结果及非空 UUID，再读取执行证据。

```bash
afxx verify status --issue-id F001 --round-no <round_no>
afxx case execution --exec-uuid <exec_uuid>
afxx case execution --exec-uuid <exec_uuid> --section logs
```

平台 section 支持 logs/ascir/diagnostics，offset/limit 按字符分页，不能与远端 evidence 的字节单位混用。保留 log_missing/log_truncated 标记；无 UUID 时不要猜测或拿数值 exec_id 替代。批量 exec_uuids 最多 20 个，检查每项 ok/error，外层成功不代表全部成功。

用户明确要求放弃 issue 时才 release；释放不会取消已提交执行。修复完成先交付 commit 和 summary.yaml 等待检视，不自动 push、发布总结或声称平台 resolved。

## 独立总结提交

`issue submit-summary --issue-id F152 --summary-file /absolute/path/summary.yaml --request-key summary-F152-001` 读取 YAML 知识字段，使用本地平台 token 和领取记录中的租约提交。MCP 命令路径为 `issue submit-summary`，参数与 CLI 一致。仅在用户明确要求提交已检视总结时调用，不从修复循环自动发布。

本地必需 kind、title、symptom、root_cause、solution 五个非空字符串；未知字段拒绝，平台继续校验字段类型、长度、状态及权限。文件必须是 YAML，不能仅传自由文本 Markdown。body_md 可作为 YAML 多行字段携带完整正文。 `afx-issue-repair` 完成修复后交给独立的 [afx-issue-summary](../skills/afx-issue-summary/SKILL.md)，后者使用 [summary.yaml 模板](../skills/afx-issue-summary/assets/summary.yaml)，在 body_md 中保留完整证据链，供人工检视及后续知识检索；这是修复交付约定，不改变平台字段必填规则。

总结正文以技术分析为主：按独立根因展示最小实际错误 IR（无 IR 时使用实际日志、代码或输入输出），结合源码符号解释错误机制、修复行为和验证依据。错误机制应追溯关键类型、属性或操作的上游来源、转换过程与违反约束的位置。修复分析说明语义为何保持；替换操作、放宽判断或新增分支时，解释选择依据、适用边界、后续处理支持及直接替代方案的取舍。验证证据应区分编译通过、输出正确和边界行为保持，并对应修复依赖的语义假设；未证明的部分留作人工检视问题。片段附一行具体来源；修复后 IR 必须来自实际产物，没有时说明转换规则，不能伪造现场。顶层 symptom/root_cause/solution 保持简短，正文不重复概述。

复现条件只保留必要输入与基线 SHA。部署/request/attempt ID、环境目录、包哈希和构建过程留在任务记录，除非直接解释根因。提交前仍需核对已验证源码与 fix_ref 一致，但无需把核对流水账写进总结。每条根因的“验证依据”记录测试覆盖的语义与实际结果，必要时对照同输入修复前后行为，影响结论的限制在该处说明。不单列验证汇总章节；正文末尾保留一行平台地址、issue ID、verify/关联 regression 轮次与结果。无回归候选、skip 和未运行不计通过。

人工检视部分列具体代码语义及受影响分支；同类问题定位部分写识别信号、排查方法、预期观察和适用边界。总结应独立可读，正文包含理解结论所需的实际片段与分析，不包含本地或远端机器的绝对路径。源码与测试使用仓库相对路径和符号名，由 fix_ref 固定版本；外部引用仅保留可共享的平台记录或归档附件。没有可共享引用时说明产物类型（如“基线 AFIR dump”），原始路径留在任务记录；缺失证据明确说明，不自动上传附件。

记录存于 local.state_dir/issues/<issue-id>/summaries/<request-key摘要>.json，保存固定请求及成功回执，不保存 token。响应不确定时重试原命令；即使平台已变为 resolved，也会复用相同请求，避免重复发布。成功的本地重试直接返回回执。修改总结、租约或平台后重用同一 request-key 返回 REQUEST_CONFLICT；不要通过更换键盲目重试已发布总结。

SUMMARY_INVALID 表示本地文件或字段有误；PLATFORM_WRONG_STATE、PLATFORM_LEASE_LOST、PLATFORM_UNAUTHORIZED 等平台错误保持透传。平台检查失败不视为归档成功，不自动释放租约或修改 issue 状态。

## 错误处理

| 错误或状态 | 下一步 |
| --- | --- |
| `INVALID_ARGUMENT` / `CONFIG_INVALID` | 核对 help 和配置，不重复提交错误参数 |
| `AUTH_REQUIRED` / 凭据缺失 | 完成对应登录流程，不打印凭据 |
| `REMOTE_UNAVAILABLE` / `TRANSFER_FAILED` / `unknown` | 保存 ID，查询原调用/任务和日志；先确认是否已执行 |
| `REQUEST_CONFLICT` | 核对原请求及当前修改，不盲目换键 |
| `REMOTE_TASK_LOST` / `SNAPSHOT_UNAVAILABLE` | 排查索引、远端记录和快照；不能声称原任务成功 |
| `REPLAY_WAIT_TIMEOUT` / `REPLAY_INCOMPLETE` | 读取本轮完整记录、AFX 回执与日志，不把未知结果计为通过 |
| `PLATFORM_CLIENT_CONFLICT` / `PLATFORM_CLIENT_ENDPOINT_UNAVAILABLE` | 检查存活 client、端点和响应中的日志位置 |
| `PLATFORM_CLIENT_NOT_RUNNING` | 无客户端可 restart；需要启动时使用 start |
| `ENVIRONMENT_IN_USE` | 检查占用进程；shutdown 后仍需通过环境占用检查 |
| `PLATFORM_VERIFICATION_FAILED` | 检查 verification/regression 的失败项及执行证据 |
| `PLATFORM_WAIT_TIMEOUT` | 继续查询同一 issue 和 round_no |
| `CONFIG_SAVE_CONFLICT` | 环境更新可能已完成，只处理配置回写冲突 |

Python 更新失败同时读取原始错误和 rollback；CANN 安装不保证自动回滚。平台鉴权、租约和状态错误按服务端 code 处理，不绕过。缺失、截断和不确定状态均保留为未确认。

## 接口覆盖边界

AFXX 不是 AFX 全部 CLI 的透传层。当前 replay 暴露 seed/文件、多后端、dump 和 no-upload；AFX 的 `--device`、`--static-only`、`--perf`、任意 `--database` 尚未开放为 AFXX 参数，等待由 AFXX 批次流程负责。AFXX 的默认后端也不同于 AFX 读取 client 配置的默认行为。

shutdown/restart 的等待与注册环境替换仍由 AFXX 组合调用；不要将它描述为直接包装一个 AFX shutdown/restart 命令。公共契约与已知检视限制见[接口核对记录](AFX_COMPATIBILITY_REVIEW.md)。
