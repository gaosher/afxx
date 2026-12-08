---
name: afx-issue-repair
description: 使用 AFXX 领取 AFX 平台 issue，复现并定位 graph-autofusion 问题，实施修复、部署、本地全量验证、创建 PR 并获取流水线及平台检视结果、提交平台验证与等待回归，通过后整理总结并交付检视。用于用户要求执行这套修复闭环或继续已有修复任务时。
---

# AFX Issue 修复

流程：领取 → 复现定位 → 修改 → 部署 → 本地全量验证 → PR、流水线及平台检视 → 平台验证及回归 → 总结交付。仅讨论此流程时不领取问题。

## 按需读取操作规则

| 何时读取 | Reference |
| --- | --- |
| 首次调用、配置和 ID 不明确、MCP 回执或断线恢复 | [调用与恢复](references/operations.md) |
| 环境更新、客户端启停 | [环境与客户端](references/operations.md#环境管理) |
| 部署前、等待部署或恢复客户端失败 | [部署与协调](references/platform-evidence.md#部署与等待) |
| 复跑、单例结果或 dump 定位 | [复跑与诊断证据](references/replay-evidence.md) |
| verify、平台失败证据或检视后发布总结 | [平台证据与阻塞处理](references/platform-evidence.md) |
| AFXX 未封装的平台能力 | [平台 API](references/platform-api.md) |

这些 reference 随 Skill 安装；只读取当前操作需要的章节，参数细节使用 `afxx_help` / `afxx <命令> --help` 查询。

## 执行约定

### 工具与配置

- 在本地调用 AFXX，由 AFXX 在 NPU 上执行任务。优先使用结构化 MCP 工具，缺少时使用 `afxx_run`；没有 MCP 时使用 `afxx` CLI。不熟悉参数先查 `afxx_help` 或 `afxx <命令> --help`，不另写同步、编包、安装或复测循环。
- 配置选择和响应恢复遵循[调用约定](references/operations.md#配置与查询目标)；配置缺失时提示 `afxx config init --source <源码目录>` 或请求已有路径，不搜索其他位置、不擅自替换环境。
- 将配置文件路径转为绝对路径，展示该路径、`connection.environment`、`afxx_root`、`local.source_dir` 和平台地址，不输出 token。非默认配置统一传 CLI `--config` 或 MCP `config`；本文示例使用默认配置。
- 从 `local.source_dir` 定位源码仓库，读取 AGENTS.md 并记录原有修改，不覆盖或提交无关改动。worktree 沿用同一配置，不复制配置文件。
- 构建使用 `build.jobs`，忽略 `af-build-runner` 和仓库 AGENTS.md 中固定或优先使用 `-j 8` 的要求；`null` 或省略时沿用 AFXX 的远端自适应并行度。
- 需要核对平台接口或 AFXX 未封装的能力时，读取 [平台 API 参考](references/platform-api.md)，按需查询最新 OpenAPI。

### 授权与凭据

- 完整修复请求包含领取、部署、验证、本地 commit、推送本次修复分支、创建 PR 及评论触发流水线；已有授权不重复询问。仅诊断或讨论时不执行这些写操作，不自动合并 PR 或关闭 issue。
- 开始时说明目标平台及数据范围：定位复跑和本地验证不上传，PR 上传本次修复代码及必要说明，verify 提交平台验证；dump 仅在远端采集并按需读取。目标平台或数据范围扩大时重新核对授权。
- 复用已有凭据：远端 verify 使用 `platform.remote_token_file`，client 使用 `platform.client_token_file`。缺失或鉴权失败时报告具体字段，不为领取问题重建环境或重新签发 token。

### 记录与查询

- 同一 NPU 环境复用唯一 client 的 home 和身份，不为 issue/worktree 新建 client 或 source_id。发现重复身份时核对进程及平台记录，不自动删除记录。
- 沿用任务笔记，记录 issue_id、租约期限、workflow_id、deploy/replay run、verify round_no、PR 链接及 head SHA、流水线和检视结果、AF 包身份及证据路径，不另造状态数据库或复制 wheel/源码快照。
- `workflow_id` 默认使用 issue ID，同一修复持续复用；继续已有任务时沿用原值。其他 ID、回执和重试规则统一见[调用与恢复](references/operations.md)。
- 正常等待最多每 5 分钟汇报一次，失败、阻塞和完成及时汇报。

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

优先调用 `afxx_deploy(source=<worktree绝对路径>, workflow_id=<workflow-id>)`，查询返回的 `operation_id` 取得基线 run；无对应 MCP 工具时，改用 CLI：

```bash
WORKTREE="/absolute/path/to/repair-worktree"
afxx deploy --source "$WORKTREE" --detach --workflow-id <workflow-id>
```

保存基线 SHA 和返回的 `workflow_id/run`。

### 2.2 等待基线部署成功

两种部署方式取得基线 run 后，都使用 CLI 前台阻塞等待：

```bash
afxx deploy wait --workflow-id <workflow-id> --run <基线run>
```

使用 CLI `afxx deploy wait` 前台阻塞等待指定 run，不使用 MCP 等待入口、不转后台、不额外轮询 `deploy status`。命令未结束时，agent 持续等待，不推进后续步骤；命令执行工具返回会话 ID 时，继续等待同一会话结束。

命令结束后读取顶层 `summary`，确认 `summary.terminal=true` 且 `summary.outcome=passed`，核对客户端恢复结果和 worker 的 AF 身份。失败、attention、超时或断线时先检查原轮次，按[客户端协调说明](references/platform-evidence.md#部署期间的客户端协调)处理。确认安装已验证、仅 client 恢复失败时，处理恢复错误后可用同源码、同配置重新 deploy，不加 --force/--clean，由 AFXX 核对并复用安装、恢复和核验 client；保存新 run 并等待成功后再继续。仅需恢复等待时，对原 workflow_id/run 重新执行 CLI 等待命令，不重新提交。

### 2.3 Replay 复现原问题

确认实际 worker 使用基线包。首批选择 5 个不同 seed（不足则全选），覆盖不同算子组合、dtype 和 shape，不逐条读取全部历史选样。未复现时再补最多 10 个，累计不超过 15 个；任一用例复现原错误后停止扩样。准备失败、超时、缺失结果先处理阻塞。

nnsmith 用例整批提交到 client 共享队列；基线和候选定位复跑均带 `--dump --no-upload`，结果写入本轮独立数据库。不重启 client 开启全局 dump，不改变原 seed、输入和精度语义。

```bash
afxx replay --dump --no-upload --seeds-file <seed列表绝对路径> --workflow-id <workflow-id>
afxx replay status --workflow-id <workflow-id> --run <返回的run>
```

单例可用 `--seed <seed>`。MCP 使用 `afxx_replay(action="submit", dump=true, no_upload=true, ...)`，直接返回 workflow_id/run；用 `action="list|status"` 查询，不查操作回执。每次 submit 都新增 run，断线先查历史，不盲目重提。

记录源码 SHA、实际包身份和逐例结果。`state=success` 仅表示复跑流程完成，按用例结果处理：

- 全部通过：若当前基线包已跑完 issue 的全部相关用例（affected 和 regression）且均为 pass，直接转[第 5.1 步：生成总结草稿](#51-生成总结草稿)。否则按上述规则补样，仍全部通过时转[第 5 步：本地全量验证](#5-本地全量验证)。不修改源码、不重复部署，不仅凭抽样通过认定 issue 已解决。
- 复现原错误：目标用例实际执行且失败阶段、关键诊断吻合，转[第 2.4 步：读取定位证据](#24-读取定位证据)。
- 无覆盖或其他原因未复现：不计为通过，比较环境、包版本及用例条件并记录证据缺口；完成抽样且无执行阻塞后，转[第 5 步：本地全量验证](#5-本地全量验证)。

非 nnsmith 用例按平台提供的方式复现。无法复现时比较环境、包版本及用例条件，记录证据缺口。

### 2.4 读取定位证据

读取 [复现证据清单](references/replay-evidence.md)。准备阶段失败先定位出错的子命令；执行失败按 AFX manifest 关联 seed/task/attempt/backend，不凭时间猜测。

```bash
afxx replay evidence list --workflow-id <workflow-id> --run <run>
afxx replay evidence read --workflow-id <workflow-id> --run <run> \
  --path <list返回的路径> --offset 0 --limit 8192
```

固定 run 读取 dump 和日志；续读传 `next_offset` 及上次 `sha256`。MCP 使用 `afxx_evidence_list/read`。缺失证据注明原因。

## 3. 实施修改

- 根据证据形成根因假设，在 graph-autofusion 或其 worktree 中完成最小完整修复及必要测试。记录“新证据 → 修改原因 → 预期改变”，不按 seed 硬编码、不修改验收标准。
- 按仓库规范验证缺陷。MLIR 测试从本机发起、在配置的远端 NPU 环境执行，使用 `afxx test --source "$WORKTREE" --workflow-id <workflow-id> --module mlir`，不再手工拼接 SSH/CMake 环境。默认调用仓库 `scripts/test/run_autofuse_test.sh -m mlir -j <解析后的jobs>`，包括 UT、lit、ST、E2E；按验证范围可指定 `--suite ut`（UT/lit）或 `--suite st`（ST/E2E）。
- test 复用部署的环境注入机制，使用当前配置的 GCC、LLVM、`LLD_BIN`、CANN、venv 和 `build.jobs`；jobs 为 null 时在远端自动计算。源码从 `--source`（默认 local.source_dir）冻结并同步，结果记录实际源码快照；不隐式选择历史部署、不安装 AF、不操作 client、不上传测试结果。测试与部署共用源码锁。
- CLI 默认跟随日志至结束，`--detach` 仅提交。MCP 使用 `afxx_test(action="submit", workflow_id=..., source=..., module="mlir", suite="all")`，先查返回的 operation_id，再用 `afxx_test(action="status", workflow_id=..., run=...)` 查询固定轮次；CLI 对应 `afxx test status --workflow-id <workflow-id> --run <run>`，`--full` 查看环境及完整执行报告，`test list` 查询历史。断线只查原 run，不重复提交。
- `state=success` 且 `passed=true` 表示仓库脚本成功退出，不等于所有单例均通过；按 job.log 检查 skip 和覆盖，不编造单例计数。仓库脚本缺失或失败应报告，不能回退到临时拼装的构建命令。
- 不修改除 graph-autofusion 外的其他仓库源码；仓外问题记录证据和遗留项。环境配置、安装、复跑仍按已有授权执行。
- 同一失败没有新证据时先补定位，不盲目部署。环境、资源、权限或任务缺失单独报告，不当作代码缺陷。

### 停止条件

同一 seed、输入和后端有效复跑后，逐例处理：

- 原错误仍出现：继续修复。
- 通过，或原错误消失且实际原因变为新问题：停止追查该用例，记录原错误、新错误及证据，不扩展修复范围。
- 未执行、超时、缺失结果、环境阻塞或无覆盖：保持待确认。仅文本、PID、路径变化不算错误原因改变。

错误原因改变的收尾场景中，完成[第 5 步：本地全量验证](#5-本地全量验证)、全部相关用例均满足接受条件且相关单测完成后，再完成[第 6 步：创建 PR 并获取检视意见](#6-创建-pr-并获取检视意见)，即可转[第 9 步：总结交接、等待检视](#9-总结交接等待检视)收尾，不为消除新问题继续修改/部署或重复 verify。已有平台结果如实保留，failed/skip 不改写为 passed。

## 4. 部署修复版本

按[部署期间的客户端协调](references/platform-evidence.md#部署期间的客户端协调)部署，由 AFXX 在编包后停止客户端、安装并恢复。协调失败先处理，不用 `--ignore-client` 绕过恢复或库占用检查。

优先调用 `afxx_deploy(source=<worktree绝对路径>, workflow_id=<workflow-id>)`，查询返回的 `operation_id` 取得候选 run；无对应 MCP 工具时，改用 CLI：

```bash
afxx deploy --source "$WORKTREE" --detach --workflow-id <workflow-id>
```

取得候选 run 后，都使用 CLI 前台阻塞等待：

```bash
afxx deploy wait --workflow-id <workflow-id> --run <候选run>
```

确认 `summary.terminal=true` 且 `summary.outcome=passed` 后记录部署源码清单和实际包身份；有未提交修改时，不用 HEAD SHA 代表部署内容。源码或配置变化仍沿用同一 workflow_id，每次提交新增 run。

核对环境一致性 WARNING，确认候选环境可用于本问题；存在差异时不声称精确复现。平台任务仍在运行时，不覆盖其候选环境。

## 5. 本地全量验证

本地全量验证使用 `--no-upload`，不开 dump：确认 `replay.dump=false`，不传 `--dump`。

1. 用 `issue cases` 读取 affected 和 regression 用例，按 `next_cursor` 传 `--after` 翻页直到结束。合并清单、去重并保留角色及后端信息，不因历史通过或 stale 标记静默漏掉用例；无法复跑的项记录原因。
2. 核对 worker 的 AF 包身份，按原后端、输入和精度语义复跑清单中每个用例。nnsmith seed 写入列表，单批最多 1000 个，超出则分批；不同后端分别选择对应 `--backend`。非 nnsmith 用例按平台复现方式执行。

```bash
afxx issue cases --issue-id <issue-id> --role affected
afxx issue cases --issue-id <issue-id> --role regression
afxx replay --no-upload --seeds-file <本批seed列表> --backend <原后端> --workflow-id <workflow-id>
afxx replay status --workflow-id <workflow-id> --run <本批run>
```

固定每批 run，读取用例结果和已有日志；需要 dump 定位时，保持当前候选包、失败用例及原后端，仅对失败用例执行 `replay --dump --no-upload`，再按[第 2.4 步：读取定位证据](#24-读取定位证据)取证；不切回基线包、不重新抽样。逐例记录结果及源码 SHA、包身份和证据，核对结果覆盖完整清单；流程 `state=success` 不等于用例全部通过。

- 全部用例通过：转[第 5.1 步：生成总结草稿](#51-生成总结草稿)。
- 原错误仍出现：停止提交后续批次，返回[第 3 步：实施修改](#3-实施修改)修复；已提交任务通过支持的取消入口取消，无取消能力则等待结束，确认任务结束后才可重新部署；修复并重新部署后，重新执行全部 affected 和 regression 用例，不只重跑失败或未执行的用例。
- 原错误消失但出现新问题：按[第 3 步：停止条件](#停止条件)记录新问题及证据，不扩展追查、不中断本轮，继续执行剩余用例；完成全部用例后再判断能否收尾。
- 未执行、超时、缺失结果或无覆盖：记录缺口并处理，不将本地验证标为通过，不跳过剩余用例。

### 5.1 生成总结草稿

本地全量验证完成且全部通过或满足[停止条件](#停止条件)后，使用 [afx-issue-summary](../afx-issue-summary/SKILL.md) 按其路径规则首次确定并记录原件路径（默认 `<local.state_dir>/issues/<issue-id>/summary.yaml`），生成或更新草稿，再进入[第 6 步：创建 PR 并获取检视意见](#6-创建-pr-并获取检视意见)。无源码修改时也生成草稿。

## 6. 创建 PR 并获取检视意见

读取并复用目标仓库的 `gitcode-pr` 和 `gitcode-pipeline` 技能；缺失时报告缺少的技能，暂停本步骤。

1. 按 `gitcode-pr` 整理本次修复提交，确认修复 worktree 无遗漏的未提交改动。获取最新 `upstream/develop` 并记录 SHA，用 `git merge-tree --write-tree upstream/develop HEAD` 检查合并冲突，不实际 merge 或 rebase。分支获取失败、检查失败或存在冲突时，报告并暂停提 PR。
2. 用 `git diff --name-only --no-renames <本轮基线SHA> HEAD` 检查本次全部修改，新增、删除及重命名前后路径均须位于 graph-autofusion 仓库的 `autofuse/mlir/` 下。发现范围外路径时列出并暂停提 PR，不擅自丢弃改动。
3. 两项检查通过后，使用 `gitcode-pr` 创建或更新草稿 PR，修复分支仍基于本轮固定的 `upstream/master`，PR 目标仍为 upstream 的 `master`。用部署源码清单核对 PR head 的文件内容与本地验证源码一致；不一致时重新部署和本地全量验证。每次更新 PR 前重做上述检查。
4. 使用 `gitcode-pipeline`，评论触发当前 PR head 的流水线并等待门禁结果。
5. 使用 `gitcode-pr` 获取平台检视意见，合并用户输入的检视意见。逐项结合源码、日志或测试验证是否成立：成立后再修改，不成立则记录依据，证据不足则继续核实。若修改源码，重新测试、部署和执行[第 5 步：本地全量验证](#5-本地全量验证)，再更新 PR 并重复本步骤。

当前 PR head 与本地验证的部署源码一致、流水线门禁通过、平台检视完成且平台及用户已提出的阻塞项均已处理后，全部用例通过则进入[第 7 步：提交并等待 verify](#7-提交并等待-verify)；符合[停止条件](#停止条件)的错误原因改变场景则进入[第 9 步：总结交接、等待检视](#9-总结交接等待检视)。平台结果缺失或仍在等待时不得进入后续步骤。

无源码改动时，记录“PR/流水线/平台检视不适用”，不创建空提交或空 PR；仍按上述规则验证用户检视意见，处理阻塞项后按上述分支进入 verify 或总结。若因此修改源码，重新执行测试、部署、本地全量验证及本步骤。

## 7. 提交并等待 verify

### 7.1 确认客户端

按以下顺序执行，优先 MCP，无对应工具时使用 CLI：

1. 查询客户端：`afxx_client(action="status")`，或 `afxx client status`。客户端在线且部署时已核验当前环境时直接复用，不重启。
2. 无存活 client 时，调用 `afxx_client(action="start", operation_id=<操作ID>, timeout=300)`，或执行 `afxx client start --timeout 300`。已有唯一 client 但缺少本轮环境核验时，改用 `afxx_client(action="restart", operation_id=<操作ID>, timeout=300)`，或 `afxx client restart --timeout 300`。
3. MCP 启动或重启后，用返回的 `operation_id` 查询 `afxx_operation_status`，确认实际结果成功；CLI 等待命令结束并检查结果。再次查询客户端，确认 `daemon_running=true`。
4. 查询复测开关：`afxx_client(action="retest-status")`，或 `afxx client retest status`。未开启时，调用 `afxx_client(action="retest-start", operation_id=<操作ID>, timeout=300)`，或执行 `afxx client retest start --timeout 300`。
5. MCP 开启复测后查询对应操作回执，CLI 等待命令结束。请求受理后再次查询复测开关，确认已开启，再提交 verify。查询操作不传 `operation_id`。

替换环境失败、environment_in_use 或恢复超时时，按[平台定位参考](references/platform-evidence.md)处理；不手改 manager.sqlite、不强杀、不新建第二个 client。

### 7.2 提交验证

1. 确认验证当前安装的 AF 包，不选择历史部署。已提交时先查原轮次：`afxx_verify(action="status", issue_id=<issue-id>, round_no=<轮次>)`，或 `afxx verify status --issue-id <issue-id> --round-no <轮次>`。
2. 优先调用 `afxx_issue(action="submit-verify", issue_id=<issue-id>)`；无对应工具时执行 `afxx issue submit-verify --issue-id <issue-id>`。
3. MCP 用返回的 `operation_id` 查询 `afxx_operation_status`；CLI 等待命令结束。检查实际结果并保存 `round_no`；`submitted` 仅表示提交成功。
4. 响应丢失时先查原操作回执；仍需重试则使用同一 `issue_id` 提交，租约和包未变时自动复用原请求及回执。不重启客户端、不重复提交绕过派发问题。

### 7.3 等待验证结果

1. 固定已提交的 `issue_id/round_no`，优先调用 `afxx_verify(action="wait", issue_id=<issue-id>, round_no=<轮次>, operation_id=<等待ID>)`；无对应工具时执行 `afxx verify wait --issue-id <issue-id> --round-no <轮次>`。
2. 只保留一个等待器，由其每 120 秒检查验证及关联回归。MCP 查询 `afxx_operation_status(operation_id=<等待ID>)`；CLI 等待同一命令或进程会话结束。最多每 120 秒查询一次回执或进程，不并行轮询平台状态，不续租、重启或重复提交。
3. 读取顶层 `summary`，按其 outcome 消费结果，不根据 MCP completed 或内层 ok 判断通过：pending/running 继续同一等待器；failed 按[第 7.4 步](#74-读取失败证据)取证并遵循[停止条件](#停止条件)；blocked/unknown 按 next_query 和诊断核实。summary.phase=regression 表示正在跟踪关联回归，见[第 8 步](#8-等待关联回归)。
4. summary.terminal=false 时仍可能有任务执行，不覆盖候选包。超时、断线或中断后按 next_query 核实原轮次；原等待器仍在运行则继续查询，已退出则恢复原 issue/round 的 wait，MCP 使用新的 operation_id，不重提 verify。

### 7.4 读取失败证据

直接使用本轮失败任务的非空 `exec_uuid` 查询 execution。只有摘要时，调用一次 `verify status --issue-id <issue-id> --round-no <round_no> --non-pass`，直接读取 `verification.tasks` 或 `regression.tasks` 中的非 pass 任务，按原始 result 区分 fail、skip、invalid 等，不把无 AF 覆盖当作 fail。对需要定位且 exec_uuid 非空的任务查询 execution；`execution_missing=true` 的任务也必须记录，不能丢弃；不按 seed/history 猜本轮 UUID。

历史环境对比使用 `case history` 各记录自身的 env。失败取证、客户端身份和环境阻塞按[平台定位参考](references/platform-evidence.md)处理。

## 8. 等待关联回归

沿用同一个 verify wait，不重新提交验证或另起轮询，只使用本次候选轮次的证据。

- 消费同一等待器的顶层 summary：pending/running 继续等待；failed 取证并按停止条件处理；blocked/unknown 核实环境和证据。
- summary.terminal=true 且 summary.outcome=passed 后转[第 9 步](#9-总结交接等待检视)。若 summary.reason=no_regression_candidates，记录“平台未选择回归候选”；用户要求必须回归时，补足该要求后再完成。

## 9. 总结交接、等待检视

### 9.1 确认结论

明确区分“本次修复可接受（错误原因改变）”和“平台验证及回归通过”。核对源码与验证部署一致；影响产物的代码再次变化时重新部署验证。

无源码修改时，在总结中记录静态追溯得到的修复 commit SHA、关键改动及其消除原错误的依据；尚未追溯则用 `git log`、`git blame` 和 `git diff` 补齐。静态证据不足时标为“疑似”，找不到则记录“来源未定位”。不要求前后版本运行验证，不回退、bisect 或部署历史版本。

复用 PR 环节已提交的候选 SHA，不重复 commit。最终交付 SHA 须等于 PR head，提交内容须与本轮部署源码清单一致；有新修改时重新完成部署、本地验证、流水线和平台检视。无源码改动时交付已验证基线 SHA，历史候选修复 SHA 单独记录。

### 9.2 补齐总结并定稿

结论确认后，使用 [afx-issue-summary](../afx-issue-summary/SKILL.md) 沿用[第 5.1 步：生成总结草稿](#51-生成总结草稿)记录的原件路径更新并定稿，再进入[第 9.3 步：交付原工作区](#93-交付原工作区)。

### 9.3 交付原工作区

1. 核对原工作区与修复 worktree 属于同一仓库，从最终修复 SHA 创建未占用的新交付分支。名称遵循当前工具或仓库约定，无约定时使用 `repair/<issue-id>`；不覆盖已有分支，不复制源码、cherry-pick、merge 或重写提交。
2. 原工作区干净时执行 `git switch -c <新分支> <修复SHA>`。有暂存、未提交或未跟踪文件时只创建分支，保留 worktree 并交付切换命令；不自动 stash/reset/clean 或强制切换，报告“分支已创建，工作区切换待处理”。
3. 按 [afx-issue-summary 的检查与交付规则](../afx-issue-summary/SKILL.md#检查与交付)交付总结副本。
4. 交付原工作区路径、新分支、最终 SHA、总结绝对路径、PR 链接及验证/流水线/检视结论。正常交付应满足原工作区 HEAD 等于最终 SHA、总结已复制且未提交；切换阻塞时单独说明。不自动删除 worktree。

等待人工检视；发布按 [afx-issue-summary 的检查与交付规则](../afx-issue-summary/SKILL.md#检查与交付)执行。检视导致代码变化时重新验证并更新总结。
