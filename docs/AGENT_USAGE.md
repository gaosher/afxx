# Agent 调用约定

命令默认从 `~/.config/afxx/config.yaml` 读取所需字段，可用 `--config` 覆盖。纯平台命令不依赖 NPU/构建配置；历史任务查询使用本地索引及提交时冻结的配置，当前环境配置变更不改变查询目标。新任务仍使用当前配置。详见[配置选择](CONFIGURATION.md#创建和选择配置)。

MCP 优先使用结构化工具。长操作先选定 request_id，再提交并用 afxx_operation_status 查询；completed 后读取 data.result 中的结果摘要；具体诊断优先转到对应任务查询；仅分项不足时使用 full=True，随后按下表追踪 job 或验证轮次。MCP 取消/断开不停止已提交的长操作；unknown 不得视为成功或直接换键重试。工具 config 与 arguments 内 --config 冲突时不执行。详见 [MCP 调用](afxx-commands.md#11-mcp-调用)。

## 命令与完成条件

| 命令 | 执行位置与返回方式 | 完成条件 |
| --- | --- | --- |
| doctor | 本地校验配置、工具和 npussh 登录 | 检查通过 |
| init / update | 提交远端任务，默认跟随日志；支持 --detach | 远端任务 success，环境清单 ready |
| deploy | 提交远端任务，返回 job ID | status 为 success，result.json 有效 |
| evidence list / evidence read | 本地通过 npussh 只读远端证据 | ok=true；按 next_offset 续读，检查 sha256 和未关联标记 |
| replay | 每次提交新 run，返回 request_id/run | replay status 的 data.state=success 表示诊断流程完成；用例结果看 counts，修复结论通过 verify 确认 |
| check | 提交远端依赖检查 | 任务 success、依赖检查通过 |
| status | 查询远端 job | 查询成功后继续检查返回的任务 state |
| issue claim / issue preview / issue renew | 本地直接调用平台 HTTPS | 保存领取响应、预览或续租到期时间 |
| issue detail / verify status / case execution | 本地只读查询平台，不要求租约或 NPU 连接 | ok=true 后读取 data；空 tasks/cases 不代表通过 |
| issue submit-summary | 本地显式发布已检视总结；不创建远端 job | 返回 status=resolved 和 knowledge_id |
| verify submit | 远端采集包身份，本机提交平台请求 | 返回 state=submitted，保存 round_no |
| verify status | 本地查询平台指定验证轮次 | 检查 terminal 和 outcome |
| verify wait | 本地每 120 秒查询平台，不续租 | terminal=true 且 outcome=passed |

fuzz 使用固定的 `<afxx_root>/fuzz/`，一次只允许一个运行。重复启动的任务报 `FUZZ_ALREADY_RUNNING`；`FUZZ_JOB_REPLACED` 表示该目录已由新 job 接管，应使用新 job ID 控制。历史记录仍用普通 status 查询。

deploy/replay 使用修复分组 request_id 和各自自动递增的 run，通过 deploy list/status、replay list/status 查询。verify submit 使用 --request-id 和 --issue-id，验证当前包；平台查询使用 --round-no。env 独立执行通过 status 查询。各命令的 --help 列出接受的参数。

所有公共命令 stdout 返回一个 JSON 对象，日志走 stderr。--help 返回帮助文本。

```json
{
  "schema_version": 1,
  "ok": true,
  "command": "issue preview",
  "data": {
    "issue_id": "F152",
    "snapshot": {
      "targets": []
    }
  },
  "error": null
}
```

```json
{
  "schema_version": 1,
  "ok": false,
  "command": "doctor",
  "data": null,
  "error": {
    "code": "AUTH_REQUIRED",
    "message": "请执行 npussh login"
  }
}
```

退出码 0 表示调用成功，2 表示请求失败。异步提交成功后继续查询远端任务。init/update 的最终响应为摘要，详细检查报告保存在远端任务目录。平台等待失败时 data 保留终态详情；等待超时时仅保留 issue_id、round_no 和 event=timeout。

## 部署和任务轮询

```bash
afxx deploy --request-id deploy-001
afxx status --request-id <job-id>
```

提交前生成并保存 request-id，允许 1–128 位字母、数字、下划线、点或连字符。init/update/deploy/replay/check 支持此参数。省略时自动生成，但若整个响应丢失，将无法从响应取回该值。

任务状态包括 prepared、queued、running、success、failed、unknown。prepared 为 dry-run 本地产物。非 replay 终态的 status 返回概要；replay 终态下载报告和日志，dump 按需通过 evidence list/read 读取。等待任务使用 status --wait --since，避免重复概要进入上下文；阶段变化或到达终态时汇报。unknown 时检查进程和日志。

init/update 默认跟随远端日志，Ctrl+C 停止本地查看，任务仍可通过 status 查询。

## Replay 分组

AFXX 使用 AFX 0.13.4+ 的 `afx replay <seed...>`，一次提交整批 seed × 后端到 client 共享复测队列，不依赖活动 fuzz run 或本机 seed 历史。设备和并发由 client 调度。

`--dump` 或 `replay.dump: true` 传递给 AFX 逐任务开启采集。使用 `evidence list/read --request-id ID --run N` 按需读取远端产物；不自动复制整个共享 dump 目录。使用 AFX 回执的 debug_directories 和 manifest.json，按 seed/task/attempt/backend 精确关联证据；文件种类及保留期限由 AFX 管理，缺少 IR/kernel 时仍需报告证据缺口。

`replay --request-id repair-F152 --seed <seed>` 每次通过 afx replay 提交，自动递增 run。无部署引用或 `--new-run`。查询使用 `replay list/status --request-id repair-F152`；status 默认最近一次，可指定 `--run 1`。MCP 的 afxx_replay(action="submit") 每次提交，直接返回 request_id/run；查询使用 action="list|status"，status 可指定 run/full，不查询 operation_status。deploy 同样使用 afxx_deploy(action="list|status")。

每次执行冻结提交配置并从本次 attempt 保存执行环境；组索引保存在 local.state_dir/replay-groups/。提交中断后用 list/status 确认远端状态，重新 replay 会创建新 run。对比区分变化、缺失、新增和无法对齐，不将未执行判为通过。

## 幂等与恢复

除 replay 外，同一 local.state_dir 中，request-id 绑定首次请求的配置、参数、job ID 和源码清单。相同请求重试复用原任务；配置或参数变化返回 REQUEST_CONFLICT。dry-run 与实际提交使用不同 ID。修改源码后应创建新请求。

本地请求锁保护冻结过程，远端启动锁和 launch.json 保护任务启动。上传中断可以重试同一请求，已确认远端启动后可清理本地快照。远端同步校验完成后清理远端快照。source.json 保存清理状态及源码清单。

保留 requests/、request.json、launch.json、source.json、result.json 及部署注册表引用。已确认启动但远端记录丢失时返回 REMOTE_TASK_LOST。清理后的快照无法用于重新上传原任务。首次准备不完整时先排查，再为新任务选择新 ID。

## 平台修复流程

```bash
afxx issue claim --issue-id F152 --request-id claim-001
afxx issue preview --issue-id F152
afxx issue renew --issue-id F152
afxx deploy --request-id deploy-001
afxx status --request-id <job-id>
afxx verify submit --issue-id F152 --job-id <job-id>
afxx verify wait --issue-id F152 --round-no <round_no>
```

claim 必须用 --issue-id 指定问题。领取回执存于 issues/<issue_id>.json，包含复现信息和租约。重复请求复用 request-id；无任务时返回 null。preview 默认输出失败摘要及去重 seed，--full 返回完整复现信息。

verify 与 deploy 分离，在远端采集当前 AF 身份后提交 `/api/issues/{id}/verify`，不查询历史部署。本机 local.state_dir/verification/<request_id>/ 保存按租约和实际包身份区分的固定请求与回执；同包重试复用回执，包变化生成新验证。

status/wait 以 verify 返回的 round_no 定位验证，跟踪同一候选包的下一轮 regress。只有相关轮次全部通过才返回 outcome=passed。wait 遇到失败和 invalid 均返回 PLATFORM_VERIFICATION_FAILED；等待超时可继续查同一轮次。查询保留历史轮次身份，不使用其他修复的结果。

AFX >= 0.4.1 managed client 在 NPU 常驻。首次初始化需配置 platform.client_token_file。AFXX client start 默认调用官方 daemon start；stop/restart 分别直接调用 afx stop/restart，停止和重启行为由 AFX 管理，不以启动 fuzz 会话作为复测前提；复测启用状态遵循 AFX 配置及平台控制。AFXX 不自动 stop/restart；环境变化需要刷新进程时使用同一环境、同一 data-dir 的 afx restart。replay 不指定数据库，由 AFX 接入现有队列。部署、更新仍执行环境占用检查。

## 错误处理

自动分支依据 error.code，message 用于展示。

| 错误码 | 处理 |
| --- | --- |
| INVALID_ARGUMENT / CONFIG_INVALID | 修正参数或配置；新任务使用新 ID |
| DEPENDENCY_MISSING / DEPENDENCY_UNUSABLE | 修复启动解释器或本地工具 |
| AUTH_REQUIRED | 执行 npussh login |
| AUTH_CHECK_TIMEOUT / AUTH_SERVICE_UNAVAILABLE | 检查 npussh list 和连接服务 |
| REQUEST_CONFLICT | 查询原任务，为不同请求使用新 ID |
| PREPARATION_FAILED / PREPARATION_INCOMPLETE | 检查本地任务现场 |
| TRANSFER_FAILED / REMOTE_UNAVAILABLE | 保存 job/request-id，重试同一请求或查询原任务 |
| REMOTE_TASK_LOST / SNAPSHOT_UNAVAILABLE | 排查记录和快照缺失 |
| JOB_NOT_FOUND | 检查目标环境、任务目录和 ID |
| ENVIRONMENT_SNAPSHOT_FAILED | 检查环境快照是否可写入 job 目录 |
| PLATFORM_CREDENTIAL_MISSING | 检查相应端的凭据文件 |
| PLATFORM_UNAVAILABLE / PLATFORM_RESPONSE_INVALID | 检查平台连接和响应，重试原请求 |
| PLATFORM_CONFLICT / PLATFORM_UNAUTHORIZED | 核对 issue 租约、请求键、用户及客户端归属 |
| PLATFORM_VERIFY_FAILED | 检查 AFX 包身份采集、平台响应和已保存请求 |
| PLATFORM_VERIFICATION_FAILED | 查看 data.verification 和 data.regression |
| PLATFORM_WAIT_TIMEOUT | 继续查询同一 issue 和 round_no |
| INTERNAL_ERROR | 保留现场并排查实现错误 |

verify submit 将远端已分类错误的 code 和 message 原样返回到 error.code 和 error.message。未分类异常及仅含错误文本的旧任务回执使用 PLATFORM_VERIFY_FAILED，并保留错误文本。SSH 连接或响应读取失败使用 REMOTE_UNAVAILABLE。

平台其他 HTTP 错误返回 PLATFORM_ 前缀的服务端错误代码。远端任务按阶段保存 error_code，包括 SOURCE_SYNC_FAILED、BUILD_FAILED、INSTALL_FAILED、INSTALL_VERIFY_FAILED、REMOTE_DEPENDENCY_FAILED、REPLAY_PREPARE_FAILED、REPLAY_FAILED、CANN_PREPARE_FAILED、CANN_INSTALL_FAILED、PLATFORM_CLIENT_FAILED 和 WORKER_FAILED。LAUNCH_UNCERTAIN 表示启动状态需要检查。

Python 更新失败时同时读取 result.json.error 和 rollback，分别确认原始错误与恢复结果。AF 安装失败会使部署注册表失效。平台提交错误通过独立 verify submit 重试，部署记录继续保留。

deploy/replay/check 保留提交配置，并将现场采集的 Python 包版本与来源、CANN 版本和 AF 加载身份写入 environment.json；缺失信息见 errors。日常任务不比对历史环境清单或检查缓存 wheel。运行依赖检查和 AF 部署产物完整性检查仍需通过。

客户端启动失败返回 PLATFORM_CLIENT_START_FAILED，检查远端 afx-client/client.log 和 runs/<run-id>/execution.log。PLATFORM_CLIENT_CONFLICT 表示有多个存活 client；PLATFORM_CLIENT_NOT_RUNNING 表示没有存活 client 可重启，应使用 start；PLATFORM_CLIENT_UNTRACKED 表示旧客户端仍存活，需要先停止旧进程再迁移。上述错误均不提交 verify，也不自动停止已有进程。

## 平台只读证据查询

- `issue detail --issue-id F152`：返回完整 issue 详情，包含 status、租约、rounds 和 events。
- `verify status --issue-id F152 --round-no 2`：查询验证轮次及关联回归，默认返回精简 tasks 和 exec_uuid；从返回结果中筛选失败任务。
- `case execution --exec-uuid exec-0001`：默认读取执行摘要、环境、Shape；日志、ASCIR 和诊断按 available_sections 使用 --section 分页读取。AFX 的执行 UUID 是 8–64 位字母、数字、下划线或连字符；不是数据库数值 exec_id，也不要求标准 UUID 格式。

这些命令均复用本地 platform.token_file 和统一 JSON/错误码，不创建远端 job，不改变 issue 状态。MCP 使用相同命令路径，例如 `afxx_run({"command":"verify status","arguments":["--issue-id","F152","--round-no","2"]})`。404 返回 PLATFORM_NOT_FOUND；异常成功响应返回 PLATFORM_RESPONSE_INVALID。

保留平台日志的 log_truncated/log_missing 标记；缺失日志不合成为空日志。任务接口不保证包含 exec_uuid，未拿到可核验执行 ID 时，使用已有 claim 复现信息、任务 detail、客户端日志或平台界面继续定位，不猜测 ID。

当前不提供 knowledge 查询命令。修复总结先保留本地并等待人工检视，检视后显式调用 issue submit-summary；不能因为本地 commit 完成就声称平台已经 resolved。

## 独立总结提交

`issue submit-summary --issue-id F152 --summary-file /absolute/path/summary.yaml --request-key summary-F152-001` 读取 YAML 知识字段，使用本地平台 token 和领取记录中的租约提交。MCP 命令路径为 `issue submit-summary`，参数与 CLI 一致。仅在用户明确要求提交已检视总结时调用，不从修复循环自动发布。

本地必需 kind、title、symptom、root_cause、solution 五个非空字符串；未知字段拒绝，平台继续校验字段类型、长度、状态及权限。文件必须是 YAML，不能仅传自由文本 Markdown。body_md 可作为 YAML 多行字段携带完整正文。 `afx-issue-repair` 完成修复后交给独立的 [afx-issue-summary](../skills/afx-issue-summary/SKILL.md)，后者使用 [summary.yaml 模板](../skills/afx-issue-summary/assets/summary.yaml)，在 body_md 中保留完整证据链，供人工检视及后续知识检索；这是修复交付约定，不改变平台字段必填规则。

总结正文以技术分析为主：按独立根因展示最小实际错误 IR（无 IR 时使用实际日志、代码或输入输出），结合源码符号解释错误机制、修复行为和验证依据。错误机制应追溯关键类型、属性或操作的上游来源、转换过程与违反约束的位置。修复分析说明语义为何保持；替换操作、放宽判断或新增分支时，解释选择依据、适用边界、后续处理支持及直接替代方案的取舍。验证证据应区分编译通过、输出正确和边界行为保持，并对应修复依赖的语义假设；未证明的部分留作人工检视问题。片段附一行具体来源；修复后 IR 必须来自实际产物，没有时说明转换规则，不能伪造现场。顶层 symptom/root_cause/solution 保持简短，正文不重复概述。

复现条件只保留必要输入与基线 SHA。部署/request/attempt ID、环境目录、包哈希和构建过程留在任务记录，除非直接解释根因。提交前仍需核对已验证源码与 fix_ref 一致，但无需把核对流水账写进总结。每条根因的“验证依据”记录测试覆盖的语义与实际结果，必要时对照同输入修复前后行为，影响结论的限制在该处说明。不单列验证汇总章节；正文末尾保留一行平台地址、issue ID、verify/关联 regression 轮次与结果。无回归候选、skip 和未运行不计通过。

人工检视部分列具体代码语义及受影响分支；同类问题定位部分写识别信号、排查方法、预期观察和适用边界。总结应独立可读，正文包含理解结论所需的实际片段与分析，不包含本地或远端机器的绝对路径。源码与测试使用仓库相对路径和符号名，由 fix_ref 固定版本；外部引用仅保留可共享的平台记录或归档附件。没有可共享引用时说明产物类型（如“基线 AFIR dump”），原始路径留在任务记录；缺失证据明确说明，不自动上传附件。

记录存于 local.state_dir/issues/<issue-id>/summaries/<request-key摘要>.json，保存固定请求及成功回执，不保存 token。响应不确定时重试原命令；即使平台已变为 resolved，也会复用相同请求，避免重复发布。成功的本地重试直接返回回执。修改总结、租约或平台后重用同一 request-key 返回 REQUEST_CONFLICT；不要通过更换键盲目重试已发布总结。

SUMMARY_INVALID 表示本地文件或字段有误；PLATFORM_WRONG_STATE、PLATFORM_LEASE_LOST、PLATFORM_UNAUTHORIZED 等平台错误保持透传。平台检查失败不视为归档成功，不自动释放租约或修改 issue 状态。

## 证据分页与续读

```bash
afxx evidence list --config "$CONFIG" --request-id <流程request-id> --run <run>
# 清单被截断时，用返回的 next_offset 继续分页（offset 为文件序号）。
afxx evidence list --config "$CONFIG" --request-id <流程request-id> --run <run> --offset <next_offset>
afxx evidence read --config "$CONFIG" --request-id <流程request-id> --run <run> \
  --path <files中的远端绝对路径> --offset 0 --limit 8192
# 读取后续字节时同时传首次返回的 sha256，拒绝拼接已变化的文件。
afxx evidence read --config "$CONFIG" --request-id <流程request-id> --run <run> \
  --path <同一文件路径> --offset <next_offset> --limit 8192 --sha256 <首次返回的sha256>
```

`read` 返回 content、bytes_read、next_offset、eof、sha256；offset/limit 单位为字节，单次上限 65536。文本按 UTF-8 解码，跨字节边界可能出现替代字符，需要时回读相邻字节。清单分页应在任务终态后进行，运行中的新增文件可能改变排序。接口只读本次 job 的日志和结果目录中的诊断文本，拒绝符号链接、任意配置文件和二进制；不需要平台 token，不创建新任务。文件缺失、变化、越界路径等返回 EVIDENCE_UNAVAILABLE；参数范围错误返回 INVALID_ARGUMENT。

MCP 对应 command 为 `evidence list` / `evidence read`，参数与 CLI 相同。不要让 skill 自己拼 SSH 读取命令。

清单中的 failures 来自 AFX 公共 attempt/shape 结果；每个文件的 associations 仅在 AFX diagnostics 明确引用该文件或其编译目录的完整路径时填入 attempt_id、shape_indices 和关联依据（reference_path 保留原始引用，区分文件/目录引用）。否则 association_state=unassociated，不按文件名猜测 kernel/Shape 归属。空 shape_indices 表示只有 attempt 级引用；一个文件可被多个 attempt 引用，不代表独占归属。

## Status 概要、字段查询与等待

```bash
# 运行中返回概要和 cursor；replay 终态自动下载全量现场。
afxx status --config "$CONFIG" --request-id <job-id>
# 默认 attempt 只返回简短身份、状态、错误摘要；详细字段需显式选择。
afxx status --config "$CONFIG" --request-id <内部执行目录ID> --attempt <attempt-id>
afxx status --config "$CONFIG" --request-id <内部执行目录ID> --attempt <attempt-id> \
  --fields error_stage,error_summary,diagnostic_view.summary,shape_results
# 独立读取环境或图，避免把整份 attempt 放入上下文。
afxx status --config "$CONFIG" --request-id <内部执行目录ID> --attempt <attempt-id> \
  --fields contexts.environment
# 只等待变化/终态；没有变化时返回小型 timeout 回执。
afxx status --config "$CONFIG" --request-id <job-id> --wait --since <cursor> --timeout 30
```

replay status 默认返回流程状态、AFX 原始状态计数和 dump 索引概况；--full 返回完整结果和环境。查询不下载报告或日志，dump 通过 evidence list/read 按需读取。用例的原始执行结果不会单独导致流程失败；结果缺失、等待超时、协议或上传错误仍会报错。

非 replay 终态仍返回概要和 cursor；`--attempt` 与 `--wait` 互斥。完整本地文件布局、缓存和失败重试规则见 [复现证据清单](../skills/afx-issue-repair/references/replay-evidence.md#replay-自动返回的证据)。按需提取文件内容，不要整体读取到上下文。

attempt 默认字段为 id、seed_short、backend、status、error_stage、error_summary（缺失的可选字段省略），字符串最多 512 字符，裁剪字段列于 attempt_truncated_fields。`--fields` 使用逗号分隔的字段或字典点路径，例如 metadata.graph、contexts.environment、diagnostic_view.summary、shape_results；选择结果以完整字段路径为键。显式选择的大字段会完整返回，按定位需要逐次读取。未知执行返回 ATTEMPT_NOT_FOUND，未知字段返回 ATTEMPT_FIELD_NOT_FOUND，不默默忽略拼写错误。

wait 默认 30 秒、允许 (0,50] 秒，CLI/MCP 均返回一次 JSON。携带 since 时与上次概要比较；未传时以首次查询为基线等待下一次变化。event=changed/terminal 返回新概要和 cursor；replay 终态直接返回上述 evidence_path 和 failures，不附 event/cursor；state=unknown 返回 event=attention，需处理进程不确定状态。没有变化时只返回 request_id、event=timeout、cursor，表示等待窗口结束而非任务失败。下一次继续使用返回的 cursor；不重复提交原任务。网络请求本身的超时独立于等待窗口。

status 的公开参数和输出使用 request_id；replay 查询使用 request_id/run。evidence 同样使用 request_id/run；fuzz 和 verify submit 接口仍使用 job_id。state 与 passed 含义不同；外层 ok 只表示查询成功。概要和字段投影在远端完成，避免轮询传回大图/日志。replay 终态使用 evidence list/read 按需读取远端证据。

### Job 记录入口

通过 status 获取部署摘要；replay status --full 返回完整复跑结果和 environment。result.json 按任务类型保存部署身份、replay 结果或环境更新/回滚结果；CANN 安装过程位于 result.json 的 cann 字段。Python 依赖检查位于 environment.json 的 dependencies 字段。请求、启动及状态继续独立保存，以保持不同进程的写入边界。

使用 `client status/start/stop/restart` 管理远端唯一 client，CLI/MCP 行为一致。部署前先查状态，需要暂停或刷新时在已有授权范围内调用 stop/restart；不要通过 SSH 拼接 kill 或启动第二个 client。stop 超时先查 status，不把请求已接受视为退出完成。start 只启动 daemon；stop/restart 直接委托 AFX，stop 回执不表示会话已结束，restart 可能启动执行会话；独立工作负载控制使用 client fuzz start/stop/status 和 client retest start/stop/status，无需 run ID。start/stop 只确认平台接受，随后查对应 status 确认心跳上报的实际状态；daemon 保持运行。默认省略历史 run，必要时用 --full；保留操作前状态，按用户约定恢复。详见 [生命周期接口](afxx-commands.md#client-生命周期)。

平台定位补充入口：`case spec --case-key <seed>` 读取图元数据，`case history --case-key <seed>` 分页读取执行历史，再用 `case execution --section logs` 分页读取具体执行日志。`retest list` 查询当前用户手动复测批次（不含 verify submit；后者使用 `verify status/tasks`）。这些都是本机 HTTP 查询，不需要启动远端 client。

用户明确要求退出已领取的 issue 时，使用 `issue release --issue-id <id> --request-key <稳定请求键>`；失败重试沿用该键，成功后本地租约不可再用，重新领取使用新的请求键。释放不等于取消已提交的执行。对应 MCP：`afxx_issue(action="release")`、`afxx_case(action="spec")`、`afxx_case(action="history")`、`afxx_run(command="retest list")`，参数与 CLI 对齐，均支持可选 `config`。

定位时先用 `afxx_verify(action="status", issue_id, round_no)` 读取整轮独立计数和联合分类；默认同时返回 verification.tasks / regression.tasks 和 exec_uuid，从中筛选失败项，再用 `afxx_case_execution(exec_uuid)` 读取摘要，section="logs"/"ascir"/"diagnostics" 按需分页读取证据。远端 dump 使用 `afxx_evidence_list(request_id=..., run=..., offset=...)` 和 `afxx_evidence_read(request_id=..., run=..., path=..., offset=..., limit=..., sha256=...)`；list offset 为文件游标，read offset/limit 为字节。工具直接返回 CLI 结果及错误，无须查询 operation_status。所有工具支持可选 config，且保留 afxx_run 通用调用方式。

验证闭环提交后使用 `verify wait`，MCP 为 `afxx_verify(action="wait", issue_id=..., round_no=..., request_id=...)`。每 120 秒查询验证及关联回归，skip 不提前返回，不续租。需要单次状态时使用 `verify status`；不要并行轮询同一轮次。claim 的 CLI/MCP 均必须指定 issue_id。

## 显式环境更新

使用 `afxx_run` 的 `command="env update"`，在 arguments 传 `--afx VERSION|latest`、`--torch-npu YYYYMMDD|latest`、`--torch VERSION` 或 `--cann YYYYMMDD|latest [--ops]`。不传 request_id，MCP 自动生成调用记录 ID；查询其结果后，使用 CLI 返回的 ENV 任务 ID 跟踪远端状态。必须显式指定至少一个组件，否则报 INVALID_ARGUMENT；不读取配置版本作为更新目标。torch 版本变化需配套 torch_npu，ops 不允许单独更新。配置只定位环境及包源，未指定组件沿用当前清单；CANN 安装失败不保证自动回滚，不能把 Python 回滚能力扩展到 CANN。

环境更新需要回写本地配置时，显式传 `--save-config`。MCP 异步任务成功后查询 status 完成回写；若返回 CONFIG_SAVE_CONFLICT，环境已更新但配置未覆盖，先检查用户编辑。不要为重试回写而重新更新环境。

环境操作 `env init/update` 分别自动生成 `ENV-INIT-<UTC时间戳>` / `ENV-UPDATE-<组件名>-<UTC时间戳>` 任务 ID，不接受 `--request-id`。时间戳格式为 `YYYYMMDDTHHMMSSffffffZ`，使用 UTC、精确到微秒；更新的组件名按 TORCH、TORCH-NPU、AFX、TRITON-ASCEND、CANN、OPS 固定顺序组合。通过返回的完整 ID 使用 `status --request-id ID` 查询，历史 ID 仍可查询。

MCP 调用记录与远端环境任务分别自动分配 ID；调用记录使用 `ENV-INIT-<UTC时间戳>` / `ENV-UPDATE-<UTC时间戳>`，不包含组件名。先用调用回执查询 `afxx_operation_status`，再用其中 CLI 结果的任务 ID 查询远端状态。

`env check` 在 CLI/MCP 均同步返回检查结果，不生成任务或 MCP 调用记录；不支持 request_id、--dry-run、--detach。远端仅临时解包检查代码并在结束后清理，检查失败返回 ENV_CHECK_FAILED 和检查详情，连接中断可直接重跑。

源码同步以本次快照覆盖专用远端目录，删除非排除范围内的多余文件；不要求恢复远端手工修改，也不读取旧源码清单。首次同步只接受空目录或带 `.af-workflow` 标记的目录，标记仅表示目录归属。构建目录、缓存和其他源码排除项保留；传输前后校验新快照，同步失败保留快照供重试。

首次查询使用默认摘要；不得为进度、计数或成功确认使用 full。只有明确缺失证据时读取对应 section；跨 section 核对且分项不足时才使用 --full/full=True。

修复 skill 的基线及候选复现使用 `replay --dump --no-upload`（MCP: `no_upload=true`），结果仅保存在 NPU 本地；平台 verify 保持原流程。

环境更新前需要完整退出客户端时，使用 `afxx client shutdown --timeout 300`；`client stop` 只停止会话、保留 daemon。MCP 使用 `afxx_client(action="shutdown", request_id="shutdown-001")` 并等待 `afxx_operation_status` 完成。shutdown 超时不强杀，不继续更新；成功后仍由 env update 检查其他进程占用。
