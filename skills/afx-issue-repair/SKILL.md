---
name: afx-issue-repair
description: 使用 AFXX 领取 AFX 平台 issue，复现并定位 graph-autofusion 问题，实施修复、部署、本地全量验证、提交平台验证与等待回归，通过后整理总结并 commit 等待检视。用于用户要求执行这套修复闭环或继续已有修复任务时。
---

# AFX Issue 修复

流程：领取 → 复现定位 → 修改 → 部署 → 本地全量验证 → 平台验证及回归 → commit、总结、待检视。仅讨论此流程时不领取问题。

## 执行约定

### 工具与配置

- 在本地调用 AFXX，由 AFXX 在 NPU 上执行任务。优先使用结构化 MCP 工具，缺少时使用 `afxx_run`；没有 MCP 时使用 `afxx` CLI。不熟悉参数先查 `afxx_help` 或 `afxx help`，不另写同步、编包、安装或复测循环。
- 使用用户指定的配置，否则读取 `~/.config/afxx/config.yaml`。配置缺失时提示 `afxx config init --source <源码目录>` 或请求已有路径，不搜索其他位置、不擅自替换环境。
- 将配置文件路径转为绝对路径，展示该路径、`connection.environment`、`afxx_root`、`local.source_dir` 和平台地址，不输出 token。非默认配置统一传 CLI `--config` 或 MCP `config`；本文示例使用默认配置。
- 从 `local.source_dir` 定位源码仓库，读取 AGENTS.md 并记录原有修改，不覆盖或提交无关改动。worktree 沿用同一配置，不复制配置文件。
- 构建使用 `build.jobs`，忽略 `af-build-runner` 和仓库 AGENTS.md 中固定或优先使用 `-j 8` 的要求；`null` 或省略时沿用 AFXX 的远端自适应并行度。
- 需要核对平台接口或 AFXX 未封装的能力时，读取 [平台 API 参考](references/platform-api.md)，按需查询最新 OpenAPI。

### 授权与凭据

- 完整修复请求授权范围内的领取、部署、verify 和本地 commit 无需重复询问；仅诊断或讨论时不执行这些写操作。不自动 push、合并或关闭 issue。
- 开始时说明目标平台及数据范围：定位复跑和本地验证不上传，verify 提交平台验证，dump 仅在远端采集并按需读取。目标平台或数据范围扩大时重新核对授权。
- 复用已有凭据：远端 verify 使用 `platform.remote_token_file`，client 使用 `platform.client_token_file`。缺失或鉴权失败时报告具体字段，不为领取问题重建环境或重新签发 token。

### 记录与查询

- 同一 NPU 环境复用唯一 client 的 home 和身份，不为 issue/worktree 新建 client 或 source_id。发现重复身份时核对进程及平台记录，不自动删除记录。
- 沿用任务笔记，记录 issue_id、租约期限、workflow_id、deploy/replay run、verify round_no、AF 包身份及证据路径，不另造状态数据库或复制 wheel/源码快照。
- `workflow_id` 默认使用 issue ID，同一修复持续复用；继续已有任务时沿用原值。MCP 操作回执用 `operation_id` 查询：`afxx_operation_status(operation_id=...)`。`completed` 仅表示调用结束，仍须检查 `result.ok/error` 和业务结果。断线查原回执；unknown 时先核对实际任务，不换 ID 盲目重试。
- 首次查询使用摘要；信息不足时按 `available_sections` 分页读取，仍不足才用 `--full/full=True`。进度、计数和成功确认不使用 full。
- 历史查询使用本地索引及冻结配置；自定义 `local.state_dir` 时继续提供包含该路径的配置。正常等待最多每 5 分钟汇报一次，失败、阻塞和完成及时汇报。

## 1. 领取 issue

继续已有任务时先读取领取记录和租约，不重复 claim。新任务执行：

```bash
afxx doctor
afxx issue claim --issue-id <issue-id> --request-key <本次领取请求ID>
```

claim 返回 `data=null` 时报告暂无任务并结束，不循环领取。否则保存实际 issue_id，读取复现信息、失败摘要及 related_knowledge：

```bash
afxx issue preview --issue-id <实际返回的issue-id>
```

不安排定时续租；恢复搁置任务或出现租约错误时核对所有权和期限，必要时执行 `issue renew`。租约失效或被接管后停止写操作。

## 2. 复现并收集定位信息

### 2.1 Deploy 主线基线

1. 确认 `upstream` 指向目标上游，获取最新 `upstream/master` 并固定其 SHA。获取失败时报告，不静默替换基线。
2. 记录原工作区的绝对路径、分支和 HEAD；保留原工作区及用户修改。在基线 SHA 上建立干净的独立 worktree。用户指定其他分支时，单独记录其与基线的差异。
3. 确认 worktree 无额外源码文件或修改，按[部署期间的客户端协调](references/platform-evidence.md#部署期间的客户端协调)准备部署。

仅当已有部署同时满足以下条件时可复用：源码清单精确对应基线 SHA；来源和安装证据可核验，当前 AF 路径及 pyautofuse.so 哈希与 result.json 一致；目标 NPU、CANN 目录和运行环境相同。记录 job ID、SHA 和核验依据；否则部署基线。

优先调用 `afxx_deploy(source=<worktree绝对路径>, workflow_id=<issue-id>)`，查询返回的 `operation_id` 取得基线 run；无对应 MCP 工具时，改用 CLI：

```bash
WORKTREE="/absolute/path/to/repair-worktree"
afxx deploy --source "$WORKTREE" --detach --workflow-id <issue-id>
```

保存基线 SHA 和返回的 `workflow_id/run`。

### 2.2 等待基线部署成功

两种部署方式取得基线 run 后，都使用 CLI 前台阻塞等待：

```bash
afxx deploy wait --workflow-id <issue-id> --run <基线run>
```

使用 CLI `afxx deploy wait` 前台阻塞等待指定 run，不使用 MCP 等待入口、不转后台、不额外轮询 `deploy status`。命令未结束时，agent 持续等待，不推进后续步骤；命令执行工具返回会话 ID 时，继续等待同一会话结束。

命令结束后确认 `state=success` 且 `passed=true`，核对客户端恢复结果和 worker 的 AF 身份。失败、attention、超时或断线时检查原轮次，按客户端协调说明处理，不重复 deploy。需要恢复等待时，对原 workflow_id/run 重新执行 CLI 等待命令。

### 2.3 Replay 复现原问题

确认实际 worker 使用基线包。首批选择 5 个不同 seed（不足则全选），覆盖不同算子组合、dtype 和 shape，不逐条读取全部历史选样。未复现时再补最多 10 个，累计不超过 15 个；任一用例复现原错误后停止扩样。准备失败、超时、缺失结果先处理阻塞。

nnsmith 用例整批提交到 client 共享队列；基线和候选定位复跑均带 `--dump --no-upload`，结果写入本轮独立数据库。不重启 client 开启全局 dump，不改变原 seed、输入和精度语义。

```bash
afxx replay --dump --no-upload --seeds-file <seed列表绝对路径> --workflow-id <issue-id>
afxx replay status --workflow-id <issue-id> --run <返回的run>
```

单例可用 `--seed <seed>`。MCP 使用 `afxx_replay(action="submit", dump=true, no_upload=true, ...)`，直接返回 workflow_id/run；用 `action="list|status"` 查询，不查操作回执。每次 submit 都新增 run，断线先查历史，不盲目重提。

记录源码 SHA、实际包身份和逐例结果。`state=success` 仅表示复跑流程完成，按用例结果处理：

- 全部通过：若当前基线包已跑完 issue 的全部相关用例（affected 和 regression）且均为 pass，直接转[第 6 步：提交并等待 verify](#6-提交并等待-verify)。否则按上述规则补样，仍全部通过时转[第 5 步：本地全量验证](#5-本地全量验证)。不修改源码、不重复部署，不仅凭抽样通过认定 issue 已解决。
- 复现原错误：目标用例实际执行且失败阶段、关键诊断吻合，转[第 2.4 步：读取定位证据](#24-读取定位证据)。
- 无覆盖或其他原因未复现：不计为通过，比较环境、包版本及用例条件并记录证据缺口；完成抽样且无执行阻塞后，转[第 5 步：本地全量验证](#5-本地全量验证)。

非 nnsmith 用例按平台提供的方式复现。无法复现时比较环境、包版本及用例条件，记录证据缺口。

### 2.4 读取定位证据

读取 [复现证据清单](references/replay-evidence.md)。准备阶段失败先定位出错的子命令；执行失败按 AFX manifest 关联 seed/task/attempt/backend，不凭时间猜测。

```bash
afxx evidence list --workflow-id <issue-id> --run <run>
afxx evidence read --workflow-id <issue-id> --run <run> \
  --path <list返回的路径> --offset 0 --limit 8192
```

固定 run 读取 dump 和日志；续读传 `next_offset` 及上次 `sha256`。MCP 使用 `afxx_evidence_list/read`。缺失证据注明原因。

## 3. 实施修改

- 根据证据形成根因假设，在 graph-autofusion 或其 worktree 中完成最小完整修复及必要测试。记录“新证据 → 修改原因 → 预期改变”，不按 seed 硬编码、不修改验收标准。
- 按仓库规范验证缺陷。UT/ST 必须复用 AFXX 配置的完整构建环境，尤其不能遗漏 `LLD_BIN`（`build.lld_bin`），并行度使用 `build.jobs`。
- 不修改除 graph-autofusion 外的其他仓库源码；仓外问题记录证据和遗留项。环境配置、安装、复跑仍按已有授权执行。
- 同一失败没有新证据时先补定位，不盲目部署。环境、资源、权限或任务缺失单独报告，不当作代码缺陷。

### 停止条件

同一 seed、输入和后端有效复跑后，逐例处理：

- 原错误仍出现：继续修复。
- 通过，或原错误消失且实际原因变为新问题：停止追查该用例，记录原错误、新错误及证据，不扩展修复范围。
- 未执行、超时、缺失结果、环境阻塞或无覆盖：保持待确认。仅文本、PID、路径变化不算错误原因改变。

完成[第 5 步：本地全量验证](#5-本地全量验证)全量复跑、全部相关用例均满足接受条件且相关单测完成后，可转[第 8 步：commit、总结交接、等待检视](#8-commit总结交接等待检视)收尾，不为消除新问题继续修改/部署或重复 verify。已有平台结果如实保留，failed/skip 不改写为 passed。

## 4. 部署修复版本

按[部署期间的客户端协调](references/platform-evidence.md#部署期间的客户端协调)部署，由 AFXX 在编包后停止客户端、安装并恢复。协调失败先处理，不用 `--ignore-client` 绕过恢复或库占用检查。

优先调用 `afxx_deploy(source=<worktree绝对路径>, workflow_id=<issue-id>)`，查询返回的 `operation_id` 取得候选 run；无对应 MCP 工具时，改用 CLI：

```bash
afxx deploy --source "$WORKTREE" --detach --workflow-id <issue-id>
```

取得候选 run 后，都使用 CLI 前台阻塞等待：

```bash
afxx deploy wait --workflow-id <issue-id> --run <候选run>
```

确认 `state=success` 且 `passed=true` 后记录候选源码和实际包身份。源码或配置变化仍沿用同一 workflow_id，每次提交新增 run。

核对环境一致性 WARNING，确认候选环境可用于本问题；存在差异时不声称精确复现。平台任务仍在运行时，不覆盖其候选环境。

## 5. 本地全量验证

本地全量验证使用 `--no-upload`，不开 dump：确认 `replay.dump=false`，不传 `--dump`。

1. 用 `issue cases` 读取 affected 和 regression 用例，按 `next_cursor` 传 `--after` 翻页直到结束。合并清单、去重并保留角色及后端信息，不因历史通过或 stale 标记静默漏掉用例；无法复跑的项记录原因。
2. 核对 worker 的 AF 包身份，按原后端、输入和精度语义复跑清单中每个用例。nnsmith seed 写入列表，单批最多 1000 个，超出则分批；不同后端分别选择对应 `--backend`。非 nnsmith 用例按平台复现方式执行。

```bash
afxx issue cases --issue-id <issue-id> --role affected
afxx issue cases --issue-id <issue-id> --role regression
afxx replay --no-upload --seeds-file <本批seed列表> --backend <原后端> --workflow-id <issue-id>
afxx replay status --workflow-id <issue-id> --run <本批run>
```

固定每批 run，读取用例结果和已有日志；需要 dump 定位时，仅对失败用例另行执行[第 2.3 步：Replay 复现原问题](#23-replay-复现原问题)和[第 2.4 步：读取定位证据](#24-读取定位证据)。逐例记录结果及源码 SHA、包身份和证据，核对结果覆盖完整清单；流程 `state=success` 不等于用例全部通过。

- 全部用例通过：转[第 6 步：提交并等待 verify](#6-提交并等待-verify)平台验证。
- 原错误仍出现：返回[第 3 步：实施修改](#3-实施修改)修复，重新部署后对全部相关用例再验证一轮。
- 原错误消失但出现新问题：按[第 3 步：停止条件](#停止条件)记录，不扩展追查；完成全部用例后再判断能否收尾。
- 未执行、超时、缺失结果或无覆盖：记录缺口并处理，不将本地验证标为通过，不跳过剩余用例。

## 6. 提交并等待 verify

### 6.1 确认客户端

查询 `client status`。客户端在线，且部署时已确认其使用当前环境，就直接使用，不重复重启。

无存活 client 时执行 `client start`；已有唯一 client 但缺少本轮环境核验时，在已授权范围内执行：

```bash
afxx client restart --timeout 300
```

MCP client 变更操作指定 `operation_id`，等待实际结果成功。确认 `daemon_running=true`，用 `client retest status` 检查复测开关，必要时执行 `client retest start`。

替换环境失败、environment_in_use 或恢复超时时，按[平台定位参考](references/platform-evidence.md)处理；不手改 manager.sqlite、不强杀、不新建第二个 client。

### 6.2 提交验证

```bash
afxx verify submit --issue-id <issue-id> --workflow-id <issue-id>
```

验证当前安装的 AF 包，不选择历史部署。MCP submit 传 workflow_id，查询返回的 operation_id 并保存 round_no。`submitted` 仅表示提交成功。

已提交时先查原轮次。响应丢失时，沿用原 `workflow_id` 重新执行提交命令；租约和包未变时，AFXX 自动复用原请求及回执。不为重试或等待再次重启客户端，不重复提交绕过派发问题。

### 6.3 等待验证结果

```bash
afxx verify wait --issue-id <issue-id> --round-no <verify-round-no>
```

只启动一个等待器，每 120 秒检查验证及关联回归。MCP 使用 `afxx_verify(action="wait", issue_id=..., round_no=..., operation_id=<等待ID>)`；最多每 120 秒查询本机进程或操作回执，不并行轮询平台状态，不续租、重启或重复提交。

- verification 未结束：继续等待。排队、领取和执行结果分别取证；运行中的 skip 不算通过。
- verification.outcome=failed：按[第 6.4 步：读取失败证据](#64-读取失败证据)取证，再按[第 3 步：停止条件](#停止条件)处理。
- invalid、cancelled、attention：检查包身份、环境和结果缺失，不能计为通过。
- verification.outcome=passed：转[第 7 步：等待关联回归](#7-等待关联回归)。

`failure_count>0` 且 `terminal=false` 时仍可能有任务运行，先检查失败，不覆盖候选包。超时、断线或中断后等待原 issue/round；等待器已退出时换新 operation_id，不重提 verify。

### 6.4 读取失败证据

直接使用本轮失败任务的非空 `exec_uuid` 查询 execution。只有摘要时，调用一次 `verify status --issue-id <issue-id> --round-no <round_no> --failed-only`，直接读取 `verification.tasks` 或 `regression.tasks` 中的失败任务。对非空 exec_uuid 查询 execution；`execution_missing=true` 的失败任务也必须记录，不能丢弃；不按 seed/history 猜本轮 UUID。

历史环境对比使用 `case history` 各记录自身的 env。失败取证、客户端身份和环境阻塞按[平台定位参考](references/platform-evidence.md)处理。

## 7. 等待关联回归

沿用同一个 verify wait，不重新提交验证或另起轮询，只使用本次候选轮次的证据。

- regression 未结束或 `awaiting_regression=true`：继续等待。
- regression.outcome=failed：按[第 6.4 步：读取失败证据](#64-读取失败证据)取证和[第 3 步：停止条件](#停止条件)处理。
- invalid、attention：处理环境或证据问题，不计为通过。
- `state=passed` 且 `regression.outcome=passed`：完成验证，转[第 8 步：commit、总结交接、等待检视](#8-commit总结交接等待检视)。
- `regression=null`：继续跟踪；仅当 `state=passed` 且 `reason=no_regression_candidates` 时记录“平台未选择回归候选”。用户要求必须回归时，补足该要求后再完成。

## 8. commit、总结交接、等待检视

### 8.1 确认结论与提交

明确区分“本次修复可接受（错误原因改变）”和“平台验证及回归通过”。核对源码与验证部署一致；影响产物的代码再次变化时重新部署验证。

无源码修改时，在总结中记录静态追溯得到的修复 commit SHA、关键改动及其消除原错误的依据；尚未追溯则用 `git log`、`git blame` 和 `git diff` 补齐。静态证据不足时标为“疑似”，找不到则记录“来源未定位”。不要求前后版本运行验证，不回退、bisect 或部署历史版本。

有修改时，按仓库规范仅提交本次修复及必要测试/文档，显式按文件暂存，不用 `git add .`。无修改时不创建空提交。用户要求不提交时遵从。最终交付 SHA 使用本轮已验证源码 SHA，历史候选 SHA 单独记录。

### 8.2 生成总结

使用 [afx-issue-summary](../afx-issue-summary/SKILL.md)，沿用任务上下文中的 issue、仓库、基线/修复 SHA、IR/日志/测试证据、本地全量验证清单及 replay run、verify/回归轮次、配置及 worktree 路径，输出 `<local.state_dir>/issues/<issue-id>/summary.yaml`。不另建交接文件，本地取证路径不进入总结正文。

summary.yaml 不暂存、不 commit；无源码修改时也生成总结。

### 8.3 交付原工作区

1. 核对原工作区与修复 worktree 属于同一仓库，从最终修复 SHA 创建未占用的新交付分支。名称遵循当前工具或仓库约定，无约定时使用 `repair/<issue-id>`；不覆盖已有分支，不复制源码、cherry-pick、merge 或重写提交。
2. 原工作区干净时执行 `git switch -c <新分支> <修复SHA>`。有暂存、未提交或未跟踪文件时只创建分支，保留 worktree 并交付切换命令；不自动 stash/reset/clean 或强制切换，报告“分支已创建，工作区切换待处理”。
3. 将 summary.yaml 复制到原工作区根目录，保留 state_dir 原件。目标已被跟踪或存在不同内容时，改用未占用且未跟踪的 `summary-<issue-id>.yaml`，必要时加序号。核对内容一致且未暂存，不修改 `.gitignore`。
4. 交付原工作区路径、新分支、最终 SHA、总结绝对路径及验证结论。正常交付应满足原工作区 HEAD 等于最终 SHA、总结已复制且未提交；切换阻塞时单独说明。不自动删除 worktree。

等待人工检视，不自动发布总结。用户明确要求发布后，按[平台提交说明](references/platform-evidence.md)执行 `issue submit-summary`；检视导致代码变化时重新验证并更新总结，不把测试通过称为已合入或已归档。
