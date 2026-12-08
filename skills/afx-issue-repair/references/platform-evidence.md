# 平台证据与阻塞处理

在需要失败任务、回归候选或执行日志时读取本文件。统一调用 AFXX CLI/MCP，由 AFXX 处理鉴权、响应和错误；skill 不自行拼 HTTP 请求，不直接读取 token。

## 平台验证与执行证据

```bash
afxx issue submit-verify --issue-id F001
afxx verify wait --issue-id F001 --round-no <返回的round_no>
afxx verify status --issue-id F001 --round-no <round_no> --non-pass
```

- **调用**：部署及客户端恢复成功后提交 verify。它通过 `afx env versions` 取得当前环境的 `af-mlir` 版本和组合哈希；后端缺失或查询失败时不提交，不回退到单库哈希。身份由本机提交平台，不通过历史 deploy ID 选择包。issue 领取、租约处理和前置验证步骤遵循[修复 Skill](../SKILL.md)。
- **查询**：status/wait 使用返回的 issue ID 和 round_no；wait 每 120 秒检查验证及关联回归，不同时重复轮询。失败任务和执行详情按下文[获取证据](#获取证据)读取。
- **成功条件**：`summary.terminal=true` 且 `summary.outcome=passed`。空任务、skip、未执行和 awaiting_regression 不能自行判为通过。
- **异常恢复**：超时或断开后继续查询原轮次；失败则读取对应任务证据。verify 按 issue、租约和实际包身份保存回执，同包重试复用，包变化生成新验证；不要把重新提交当作查询。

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

已有 claim 返回的 related_knowledge 可直接阅读；当前不扩展 knowledge show/search。修复总结先在本地整理并等待人工检视，不自动发布平台知识或关闭 issue。

## 分清三类失败

- 代码失败：具有候选包身份匹配的编译、正确性或性能失败证据。按主流程第 3 步的停止条件判断：原错误仍存在才回定位/修改；原因已改变则记录新错误并收尾，不扩展修复范围。
- 环境或执行失败：依赖缺失、NPU 占用、网络不可达、结果 invalid、包不匹配。先处理环境，不据此改变算法或宣称修复失败。
- 不确定状态：超时、响应丢失、任务仍 pending。查询原 job/round；提交 verify 的响应丢失时使用同一 issue_id 重试 verify，当前包和租约不变时复用幂等请求。

## 常驻客户端边界

启停、状态确认及超时恢复统一见[客户端管理](operations.md#客户端管理)。本节补充平台身份和派发诊断。

AFXX 的 verify 使用配置 venv/CANN 调用 AFX managed 接口，client 目录采用远端 AFX 的当前目录，优先 AUTOFUSEX_HOME，再读取默认目录的 active-home.json，最后使用系统默认目录。目标是每个 NPU 环境只有一个 client，所有修复任务复用同一目录和身份；daemon、执行会话和 worker 是这个 client 的组成部分，不是额外 client。

- PLATFORM_CLIENT_START_FAILED：查看 client.log，核对 endpoint、client token 权限、NPU 可见性和官方命令版本；未提交 verify。
- PLATFORM_CLIENT_MISMATCH：managed 配置中的 endpoint、token 或设备与当前配置不同。AF 包哈希变化允许复用已有进程，领取新包任务依赖 AFX 刷新包身份。deploy 默认负责停止和恢复；使用 `--ignore-client` 时不协调，不能假定已有进程已刷新。不要手改 launch.json、删除记录或跳过校验来强行提交。
- PLATFORM_CLIENT_UNTRACKED：迁移目录中仍有旧版 client 存活，不能再启动一个 managed client 与其并行领取。

没有在本次任务中授权客户端协调时，报告进程/日志、候选身份及所需处理，等待用户处理或明确授权；不自行 kill 常驻进程。已有明确授权时在其范围内处理，不重复请求。AFX 环境信息可能缓存，不能只看到 PID 存活就认为它识别了新包。

平台复测派发问题待平台侧定位。已观察到 runner 环境中 AF 哈希缺失、installed 为空，但这不等同于已确认平台派发问题的完整根因；保留轮次、pending/领取记录、执行身份与日志作为证据。仅看到心跳在线或 fuzz 运行不能宣称复测已接收。不改领取协议、不引入复测专用的第二个 client；fuzz 与 retest 开关分别通过 client fuzz/retest status 查询，不用 fuzz 运行推断复测已开启。

## 部署与等待

```bash
afxx deploy --workflow-id repair-F001 --detach
afxx deploy wait --workflow-id repair-F001 --run <返回的run>
```

- **调用**：deploy 使用本地源码快照，包含未提交修改和未忽略新文件。默认协调目标 client，`--ignore-client` 不绕过库占用检查。
- **查询**：`deploy status/wait` 固定 workflow_id/run。wait 每 60 秒查询，省略 run 时固定等待开始时的最新轮次。
- **成功条件**：`summary.terminal=true` 且 `summary.outcome=passed`，包括安装校验及必要的客户端恢复；恢复失败不能继续 verify。
- **异常恢复**：超时或 Ctrl+C 后继续查询同一轮次。安装复用探测失败会回退构建，详情在 `reuse-probe.log`，不能仅凭该提示判定部署失败。

源码、构建配置和安装身份满足条件时可复用安装。force/clean 参数通过 `afxx deploy --help` 查询。

## 部署期间的客户端协调

主线基线和每轮候选部署都使用 `afxx deploy --source <worktree绝对路径>`（沿用选定的环境配置）。deploy 默认协调目标安装的唯一 AFX 客户端；若仍有本轮平台 verify/回归未结束，先等待终态。其他共享任务不在本次协调范围内时，不直接停止它们；先处理共享任务，或使用 `--ignore-client`，安装前仍需通过库占用检查。

远端 worker 先同步、编包并校验包，再记录客户端状态及原 local 环境、停止并等待 daemon/supervisor 退出，检查本次待替换 AF 库的占用，然后安装和验证。安装成功后恢复原 running/idle 状态；原 stopped 保持停止。

running 通过 start 新建执行会话，**不保证恢复原 run、队列进度或全部执行参数**；需要原任务精确续跑时先等待任务结束，或使用 `--ignore-client` 保留 client。paused、过渡/异常状态、活动管理 operation 在停止前报错。旧注册 Python 与目标不同允许在停机后替换，不要求 agent 预先手动对齐。

恢复时先通过 AFX `env replace-local` 注册目标 Python 和完整受管理环境，不拼接旧 Python/CANN 路径；省略的旧变量被移除，探测缓存由 AFX 清除。AFX 保留客户端身份、历史、上传进度和持久化 fuzz/retest 开关。agent 不直接修改注册数据库，也不重新初始化 client home。

- 编包失败不影响客户端；停止超时不安装，查询原 deploy 和 client 状态，不强杀。
- 安装前占用检查失败时尝试恢复旧会话；安装开始后失败保持停止，不在可能混装的环境运行。
- `client_coordination.state=restored` 只表示原状态已恢复。安装成功后，running 和 idle 恢复均需 execution_environment_state=verified，已用 AFX 注册的 Python 和环境变量核对目标 CANN 和 AF 库；idle 不启动 fuzz。替换后启动时核对 Python/env/revision，环境不一致时会报恢复失败，不能继续 verify。unchanged 表示原本没有运行的 daemon。
- `DEPLOY_CLIENT_RESTORE_FAILED` 表示安装已验证但恢复失败；报告保留安装与恢复结果，并尝试停止未验证的新会话。确认安装已验证、仅 client 恢复失败后，先处理恢复错误，再用同 workflow_id、同源码和同配置重新 deploy，不加 `--force`/`--clean`。AFXX 核对源码、构建配置和当前包身份仍一致时，跳过编包和安装，在新 run 中恢复并核验 client；已经手动恢复的 client 只核验，不重复启动。保存新 run，等待部署成功且执行环境核验通过后才能继续 replay/verify；原失败记录保留。超时或状态不明时先查询原轮次和 client，不能直接重提，也不能仅凭安装成功继续验证。
- AFXX 持有客户端生命周期锁覆盖停止到恢复，防止其他 AFXX 生命周期命令插入；**这不是 AFX 全局维护屏障**。期间不得从其他入口启动 client、replay 或其他使用目标 AF 库的任务。安装前发现残留占用则报 PID，不删除锁或跳过检查。

部署后不要再次固定 restart。已核验的 running/idle 客户端均可复用；原 stopped 需要验证时先 client start，再核对 retest 开关，不额外启动 fuzz。不能用 source 成功、PID 存活或心跳在线代替实际执行环境身份。

## 检视后的独立总结提交

仅在总结经过人工检视且用户明确要求提交时，使用 `afxx issue submit-summary --issue-id <issue-id> --summary-file <本地summary.yaml> [--request-key <去重键>]`；不是修复循环的自动步骤。

请求 key 默认根据 issue、租约和总结内容自动生成，手动指定时重试须复用原值。直接使用修复流程生成并检视过的 summary.yaml，无需再转换格式。YAML 是 AFXX 的本地输入约定，平台实际接收 JSON。

格式和写作要求统一遵循[总结 Skill](../../afx-issue-summary/SKILL.md)及其[模板](../../afx-issue-summary/assets/summary.yaml)。平台自动关联 issue 不替代对当前修复证据的核对。

需要本地领取记录、有效租约、knowledge 权限及平台 summarizing 状态。网络重试复用原文件和 request-key；内容或租约改变不能复用旧键。只有返回 status=resolved 和 knowledge_id 才报告平台归档完成。此命令会发布知识，而非保存待审草稿。

平台状态、租约或权限检查失败不视为发布成功；不自动释放租约。内容或租约改变后的 REQUEST_CONFLICT 需先核对，不换键盲目重发。
