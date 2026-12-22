---
name: afx-issue-repair
description: 编排 AFX issue 的领取、定位、修复、测试部署、全量验证、PR 检视与总结交付。按问题类型读取分析指导，使用 afx-issue-summary 生成总结；用于完整修复或继续已有修复任务。
---

# AFX Issue 修复

流程：领取 → 选择问题类型 → 复现、定位、修改及本地验收 → 总结草稿 → 可选 PR 与检视 → 平台验证及回归 → 总结定稿与交付。

## 执行约定

- 优先使用 MCP，参数以当前工具 schema 和帮助为准。需要时查询 `afxx_help` 或 `afxx <命令> --help`。
- 跨调用沿用同一配置，用户指定配置时显式传入。已有任务从当前阶段继续，沿用 workflow_id（默认 issue ID）、首次复现基线、修复 worktree 和任务记录。
- 完整修复包含领取、部署、验证和本地 commit。创建 PR 按用户选择执行，包含推送和评论触发流水线。合并 PR、关闭 issue 需另行授权。

### 子 agent 执行约定

- 读取[委派配置](agents/delegation.yaml)，按角色选择模型。`collector` 收集信息，`executor` 执行操作并等待结果。关闭委派时由主 agent 按原步骤执行；无法满足配置时说明原因并回退主 agent，不擅自更换指定模型。
- 仅并行执行输入就绪且资源互不冲突的任务。同一环境的测试、部署、复跑和平台验证串行执行；测试或部署使用 worktree 期间不得并发修改源码。
- 主 agent 明确任务上下文、授权范围和停止条件。子 agent 只执行指定步骤，遵守其等待、重试和停止规则，将完整结果写入独立文件，返回摘要、任务身份和证据路径。主 agent 核对结果、更新记录并决定下一步，未委派的步骤由主 agent 执行。

## 1. 领取 issue

继续已有任务时读取领取记录和租约，不重复 claim。新任务执行：

```bash
afxx doctor
afxx issue claim --issue-id <issue-id> --request-key <issue-id>
```

claim 返回 `data=null` 时结束；否则保存实际 issue_id，执行 `afxx issue preview --issue-id <实际返回的issue-id>`，保存复现信息、失败摘要、related_knowledge 和已有任务记录。

`request_key` 是自定义去重键，此处使用 issue ID。领取响应不明时查询原请求，重试沿用原键。

不安排定时续租；恢复搁置任务或出现租约错误时核对所有权和期限，必要时执行 `issue renew`。租约失效或被接管后停止写操作。

## 2. 选择类型并执行技术闭环

### 2.1 准备主线基线

1. 沿用选定配置，读取目标仓库适用的 AGENTS.md。
2. 已有基线和 worktree 时沿用。首次执行时核对 `upstream`，获取最新 `upstream/master` 并记录基线 SHA，获取失败则暂停。
3. 从基线创建符合命名约定的修复分支和独立 worktree，确认干净并将绝对路径记为 `WORKTREE`。用户指定其他分支时，记录其与基线的差异。

首次基线准备完成后进入[第 2.2 步：部署](#22-部署)；已有任务保留当前候选及执行阶段，不重新部署基线。

### 2.2 部署

基线和候选部署均委派 `executor` 按以下步骤执行：

1. 已提交任务结束后再部署；部署期间不启动使用目标 AF 库的其他任务。不为 issue/worktree 新建客户端，不擅自停止授权范围外的共享任务。
2. 优先调用 `afxx_deploy(source=<WORKTREE绝对路径>, workflow_id=<workflow-id>)`，查询返回的 `operation_id` 取得 run；无对应工具时执行 `afxx deploy --source "$WORKTREE" --workflow-id <workflow-id> --detach`。沿用配置及 workflow_id。
3. 优先用 `afxx_deploy_wait(workflow_id=..., run=..., operation_id=<固定等待ID>, blocking=true, wait_timeout=<等待秒数>)` 等待；单次使用当前环境允许的最大时长，上限 300 秒，只设置 `wait_timeout`，不设置 `timeout`。pending 时沿用同一等待 ID 和 run 继续，不另行轮询；无对应工具时执行 `afxx deploy wait --workflow-id <workflow-id> --run <run>`，等待同一 CLI 会话。
4. 确认部署结果为 `summary.terminal=true` 且 `summary.outcome=passed`，返回部署结果、源码和包身份供主 agent 核对。
5. 失败或阻塞时按 AFXX 诊断处理，不进入复跑；超时、断线或状态不明时核实原任务，不盲目重提。无法解决则暂停流程，不绕过检查或手工修复客户端注册信息。

基线部署成功后按类型参考要求执行[第 2.3 步：复跑](#23-复跑)；候选部署成功后，按其验收要求执行[第 2.5 步：本地验收执行](#25-本地验收执行)。

### 2.3 复跑

根据用户说明、失败阶段和实际证据确定问题类型，按类型读取复现条件与取证要求：[功能](references/functional.md#复现条件与取证要求)、[精度](references/accuracy.md#复现条件与取证要求)、[性能](references/performance.md#复现条件与取证要求)；未实现时记录缺口并暂停。类型不明确时先询问。

收到平台失败反馈时，委派 `collector` 按[平台取证](references/platform-evidence.md#获取证据)读取执行摘要和 diagnostics；已有失败 exec_uuid 时直接复用。

1. 主 agent 确定复跑范围。首次基线复现选择最多 15 个不同 seed（不足则全选），最好能覆盖不同算子组合、dtype 和 shape。使用用例记录的输入和后端，固定本轮选定的代码包，不修改用例及通过标准。本地或平台验证失败时，只复跑指定失败用例，使用原候选包。
2. 委派 `executor` 提交复跑并等待结果。优先调用 `afxx_replay(action="submit", workflow_id=..., seeds_file=<用例列表绝对路径>, backends=[<指定后端>], dump=true, no_upload=true)`；无对应工具时执行`afxx replay --workflow-id <workflow-id> --seeds-file <用例列表绝对路径> --backend <指定后端> --dump --no-upload`

   非 nnsmith 用例按上述复现要求执行；缺少复现方式时先补齐。

3. 固定返回的 run，用 `afxx_replay(action="status", workflow_id=..., run=...)` 读取结果；无对应工具时用 `afxx replay status --workflow-id <workflow-id> --run <run>`。返回设备、源码/包身份、逐例结果及 seed/task/attempt/backend 关联。超时或断线先查原 run，不重复提交。
4. 主 agent 判断是否复现，判定标准见 [功能](references/functional.md#复现判定)、[精度](references/accuracy.md#复现判定)、[性能](references/performance.md#复现判定)；判定依据未补齐时记录缺口，不自行推断；`state=success` 不代表用例全部通过。判定依据不足时暂停结果流转；已有明确判定时：复现原问题则按[定位与测试步骤](#24-定位修改与测试)取证定位；全部通过则记录“本批用例全部通过，未复现原问题”，按类型验收要求进入[本地验收执行](#25-本地验收执行)，不以抽样通过认定解决。无覆盖或其他错误先核实差异；无执行阻塞且仍未复现时进入本地验收，无法消除阻塞则暂停。

### 2.4 定位、修改与测试

委派 `collector` 按[复跑证据清单](references/replay-evidence.md#dump-与分页)收集固定 run 的实际 IR 和日志。主 agent 分析根因，方法见 [功能](references/functional.md#根因分析)、[精度](references/accuracy.md#根因分析)、[性能](references/performance.md#根因分析)；证据不足继续取证，受阻则暂停。

每轮修改前，在修复 worktree 执行 `git fetch upstream master` 和 `git rebase upstream/master`，记录本次上游 SHA；先保存本次未提交改动，rebase 后恢复，不覆盖用户修改。发生冲突时结合上游变更与修复意图解决冲突，执行 `git rebase --continue`；获取失败或无法确定冲突解决方式时报告并暂停。保留已有复现证据和根因结论；rebase 后检查上游变更及冲突处理是否影响相关代码，仅对受影响的结论补充验证。最终测试、部署和全量验收使用 rebase 后的源码。

根因确认后，主 agent 按仓库规范完成最小完整修复并补充必要测试用例，记录依据及预期行为；仅修改 graph-autofusion，不按 seed 硬编码或改变验收标准，仓外问题记录遗留项。没有新证据时先补定位，不重复部署或复跑。检视意见先核实：不成立记录依据并回到原检视步骤，成立后修改。

主 agent 根据根因、改动路径和原失败后端显式选择仓库测试模块，覆盖原失败路径及受影响的公共组件。MLIR 测试使用 `--module mlir`，需要配置 LLVM/LLD 路径。公共组件或其他 Autofuse 路径用仓库对应模块（如 framework、optimize、codegen、e2e）；跨模块改动按影响运行多个模块，或用 `--module all` 覆盖仓库的非 MLIR 全量测试。两条路径均受影响时分别验证。

委派 `executor` 按选定的模块和套件执行测试：

1. 优先调用 `afxx_test(action="submit", source=<WORKTREE绝对路径>, workflow_id=..., module=<模块>, suite=<套件>)`，查询返回的操作回执取得 run；无对应工具时执行 `afxx test --source "$WORKTREE" --workflow-id <workflow-id> --module <模块> --suite <套件> --detach`。
2. 用 `afxx_test_wait(workflow_id=..., run=..., operation_id=<固定等待ID>, blocking=true, wait_timeout=<等待秒数>)` 等待；单次取环境允许的最大时长，上限 300 秒，不设置 `timeout`。pending 时沿用同一等待 ID 和 run 继续，不另查状态；无对应工具时执行 `afxx test wait --workflow-id <workflow-id> --run <run>`，等待同一会话。断线先核实原任务，不重复提交。
3. 等待结束后返回实际测试结果及 job.log 路径。

主 agent 根据执行结果及 job.log 判断通过、skip 和覆盖；失败继续定位，测试通过且覆盖满足要求后，源码相对当前部署有变化（含 rebase 带入的变更）则按[第 2.2 步：部署](#22-部署)部署候选；源码一致时沿用当前包及有效验收结果。尚未完成全量验收时进入[第 2.5 步：本地验收执行](#25-本地验收执行)，已完成则进入[第 3 步：生成总结草稿](#3-生成总结草稿)。

### 2.5 本地验收执行

委派 `collector` 整理用例清单，返回分批结果及分类统计。用 `afxx issue cases --issue-id <issue-id> --role affected --scope current` 获取当前受影响用例，用 `--role regression --scope all` 获取全部关联回归用例，不纳入历史 affected 用例。MCP 使用 `afxx_run(command="issue cases", arguments=[...])` 传相同参数。按 `next_cursor` 传 `--after` 翻页；合并去重，保留每个用例的 affected/regression 分类和后端；使用用例记录的输入和后端，不修改用例及通过标准。nnsmith 用例按后端分组，每批最多 1000 个 seed。

主 agent 核对清单，当前包已有完整清单的有效通过证据时可复用。需要执行时，委派 `executor` 按批次验收，不开 dump、不上传。非 nnsmith 用例按其复现方式执行；nnsmith 用例优先调用 `afxx_replay(action="submit", workflow_id=..., seeds_file=<本批列表>, backends=[<原后端>], dump=false, no_upload=true)`；无对应工具时执行 `afxx replay --no-upload --seeds-file <本批列表> --backend <原后端> --workflow-id <workflow-id>`

固定返回的 run，用 `afxx_replay(action="status", workflow_id=..., run=...)` 查询；无对应工具时用 `afxx replay status --workflow-id <workflow-id> --run <run>`。每批结束后返回逐例结果和源码/包身份，遇到未通过或结果缺失时交回主 agent 判断是否继续。

主 agent 核对逐例结果、源码/包身份和完整覆盖，不以流程成功代替用例验收。按问题类型验收标准（[功能](references/functional.md#验收标准)、[精度](references/accuracy.md#验收标准)、[性能](references/performance.md#验收标准)）判断结果：

- 不满足验收标准需要继续修复时中断本地验收，返回[第 2.3 步：复跑](#23-复跑)，开启 dump 复跑当前失败用例，修复并部署后重新全量验收；
- 用例未执行、结果缺失或失败原因无法确定时，先查询执行结果进行定位；仍无法判断则暂停。
- 全量验收及必要测试完成，且结果满足对应类型验收标准后，进入[第 3 步：生成总结草稿](#3-生成总结草稿)；

需要中断验收时，停止提交后续批次，等待已提交任务结束后再部署。

## 3. 生成总结草稿

先确认本地验收和必要测试齐全；缺测试时按[第 2.4 步：定位、修改与测试](#24-定位修改与测试)补齐。无源码修改时用 git log/blame/diff 静态追溯历史修复来源，按[功能根因分析](references/functional.md#根因分析)记录依据或未定位结论；其他类型缺少历史修复判断方法时记录缺口，不回退、bisect 或部署历史版本。

调用 [afx-issue-summary](../afx-issue-summary/SKILL.md) 生成或更新草稿，记录该技能确定的原件路径，然后进入[第 4 步：创建 PR 并获取检视意见](#4-创建-pr-并获取检视意见)。无源码修改时也生成草稿。

## 4. 创建 PR 并获取检视意见

### 4.1 确认源码修改

- 无修改：记录提交、PR、流水线和平台检视不适用，直接进入[第 4.3 步：用户检视与意见处理](#43-用户检视与意见处理)，仅处理已有意见，不主动要求代码检视。
- 有修改：仅暂存并 commit 本次修复及必要测试，不包含总结或无关修改；核对提交内容与部署源码清单一致，保存提交 SHA。获取最新 upstream/develop 并记录 SHA，用 `git merge-tree --write-tree upstream/develop HEAD` 检查冲突；用 `git diff --name-only --no-renames <最近一次rebase的上游SHA> HEAD`（尚未 rebase 时使用首次基线 SHA）检查全部修改路径（含删除及重命名前后路径）。按目标仓库规范逐项确认路径属于本次 Autofuse 修复、受影响的共享代码或必要测试，并记录跨目录修改的依据。跳过 PR 也须完成这两项检查；检查失败则暂停后续流程并报告，不为该检查实际 merge/rebase 到 develop 或丢弃改动。

### 4.2 可选 PR 与平台检视

1. 用户尚未明确是否创建 PR 时，先询问并等待答复；已有决定则沿用。选择创建后执行下一步；选择跳过则不检查凭据、不推送，直接进入[第 4.3 步：用户检视与意见处理](#43-用户检视与意见处理)。
2. 运行[PR 凭据检查脚本](scripts/prepare_gitcode_pr.py)：`python3 <脚本绝对路径> --repo "$WORKTREE" --check`。
     - 返回 ready 时继续；
     - 返回 needs_input 时引导用户在本机终端运行 `python3 <脚本绝对路径> --repo "$WORKTREE" --decision create`，配置后重新检查。不在聊天中收集 Token。
3. 读取 `gitcode-pr` 和 `gitcode-pipeline`，缺失则暂停并报告。每次更新 PR 前重做[第 4.1 步的冲突及修改范围检查](#41-确认源码修改)。
4. 主 agent 使用 `gitcode-pr` 创建或更新面向 upstream/master 的草稿 PR，确认 PR head 等于已验证源码的提交 SHA；使用 `gitcode-pipeline` 评论触发流水线。
5. 委派 `collector` 使用 `gitcode-pipeline` 跟踪该提交的门禁，再使用 `gitcode-pr` 获取平台检视意见，返回门禁结果及意见。

### 4.3 用户检视与意见处理

1. 有源码修改时，展示修复摘要、总结草稿路径及 PR（如有），主动询问检视意见；跳过 PR 时也执行。等待用户给出意见或明确无需补充，已有针对当前版本的回复则沿用。
2. 主 agent 对平台及已有用户意见均按[定位、修改与测试](#24-定位修改与测试)先核实：成立后修改，不成立记录依据，证据不足继续核实。代码变化返回[第 2 步：选择类型并执行技术闭环](#2-选择类型并执行技术闭环)，完成测试、部署、全量验收并更新草稿后，返回[第 4.1 步：确认源码修改](#41-确认源码修改)。

### 4.4 进入后续流程

创建了 PR 时须门禁通过、平台检视完成；有源码修改时须收到当前版本的用户检视回复；所有分支均须处理已确认的阻塞意见。条件未满足时停留在本步骤。

- 本地验收通过：进入[第 5 步：平台验证及关联回归](#5-平台验证及关联回归)。
- 功能问题因错误原因改变而符合[收尾条件](references/functional.md#验收标准)：进入[第 6 步：总结交接、等待检视](#6-总结交接等待检视)，保留实际失败结果，不称为通过。

## 5. 平台验证及关联回归

复用当前环境的唯一 client home 和身份，不为 issue/worktree 新建客户端；异常时检查返回诊断及日志，不强杀、不修改注册数据库。

委派 `executor` 按[客户端确认](references/platform-evidence.md#确认客户端)核验候选环境及复测开关，再按[提交验证](references/platform-evidence.md#提交验证)提交当前包，保存轮次。需要核对未封装的平台接口时查阅[平台 API 参考](references/platform-api.md)。按[等待结果](references/platform-evidence.md#等待结果)沿用一个等待器跟踪验证及回归，返回轮次和实际结果，不重复提交；任务未结束时不得覆盖候选环境。

- `verify submit` 使用候选环境中 AFX 报告的 Autofuse 公共包指纹，支持开启和关闭 MLIR 的构建。若两个 Autofuse 键均缺失或给出的包身份不一致，保留本地验收和候选记录，将平台验证记为阻塞。
- pending/running：继续等待原轮次。
- failed：保留本轮 issue/round、候选源码/包身份及失败记录；按[第 2.3 步](#23-复跑)委派 `collector` 收集本轮失败任务的执行证据，再复跑失败用例，由主 agent 定位并决定是否修改；代码变化后重新执行修复及本地验收，重新完成草稿及 PR 阶段，再验证新包。
- blocked/unknown：核实环境和证据缺口，不能计为通过。
- 整轮终态 passed：进入[第 6 步：总结交接、等待检视](#6-总结交接等待检视)。无回归候选如实记录，用户要求必须回归时先补足要求。

平台验证失败后，若功能问题符合[错误原因改变时的收尾条件](references/functional.md#验收标准)，核对本地闭环及当前代码的适用检视要求后可收尾，保留平台实际失败结果，不重复 verify；该停止规则不用于精度或性能问题。

## 6. 总结交接、等待检视

### 6.1 确认结论

区分“错误原因改变、修复可接受”与“平台验证及回归通过”。核对 worktree 的 HEAD、源码及 PR head（如有）与最终已验证版本一致。复用已有提交；代码再次变化则返回[第 2 步：选择类型并执行技术闭环](#2-选择类型并执行技术闭环)，沿用用户是否创建 PR 的决定。


### 6.2 补齐总结并定稿

调用 [afx-issue-summary](../afx-issue-summary/SKILL.md)，在草稿原件中补齐结果并定稿。

### 6.3 交付修复结果

1. 保留修复 worktree 和分支供检视。若为 detached HEAD，在最终 SHA 上创建符合命名约定的未占用分支。
2. 交付 worktree 路径、分支、最终 SHA、总结原件绝对路径、PR（如有）、验证及检视结论和阻塞项。检视引起代码变化时返回[第 2 步](#2-选择类型并执行技术闭环)。
3. 提醒用户检视完成且无需继续修改后清理 worktree，并提供带实际路径的 `git worktree remove "<修复 worktree 绝对路径>"` 命令。
