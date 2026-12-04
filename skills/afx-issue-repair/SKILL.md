---
name: afx-issue-repair
description: 使用 AFXX 领取 AFX 平台 issue，复现并定位 graph-autofusion 问题，实施修复、部署、提交验证与等待回归，通过后整理总结并 commit 等待检视。用于用户要求执行这套修复闭环或继续已有修复任务时。
---

# AFX Issue 修复

目标：claim → 复现与定位 → 修改 → deploy → verify → 回归 → 总结、commit、待检视。原问题仍失败时依据证据返回定位；错误原因改变时按下述停止条件收尾，环境或权限阻塞单独报告。创建/讨论 workflow 本身不代表要立即领取问题。

## 执行约定

### 工具与配置

- 本 Skill 可通过 CLI 或 MCP 执行，不依赖特定 agent。文中的 MCP 名称是 AFXX 发布的原始工具名；使用宿主实际提供的工具名称及参数，不硬编码服务器前缀。没有 MCP 时使用等价 CLI。等待操作使用宿主提供的进程/后台查询能力，沿用下述 AFXX 回执与恢复规则，不假设存在特定宿主工具。
- AFXX 在本地调用，NPU 作为执行资源。使用已配置的 `afxx`，或对应的结构化 MCP 工具；只有缺少对应工具时才用 `afxx_run`，不熟悉参数先查 `afxx_help`；不要重写同步、编包、安装或客户端复测循环。
- 需要核对平台接口参数、响应字段或未封装能力时，读取 [平台 API 参考](references/platform-api.md)，按需查询最新 OpenAPI；常规修复仍优先使用 AFXX CLI/MCP。
- 开始时查 `afxx help` 及本次需要的子命令帮助，以已安装版本为准。环境命令可能分组为 `env init/update/check`；所有命令默认读取 `~/.config/afxx/config.yaml`，用户指定配置时使用该路径；不能因复现需要就擅自替换既有环境。
- 启动时将选定配置展开为绝对路径，展示配置路径、connection.environment、afxx_root、local.source_dir 和平台地址（不输出 token）。默认配置不存在时提示 `afxx config init --source <源码目录>` 或请求已有配置路径，不搜索环境变量或当前目录。示例使用默认配置。worktree 只通过 deploy 的 `--source` 选择源码，不复制配置；用户指定非默认环境配置时，CLI 追加 `--config <绝对路径>`，MCP 传 `config`。
- 从配置定位 `local.source_dir`，在目标源码仓库读取 AGENTS.md，遵循其开发、测试、构建和提交要求。先记录原有修改，不覆盖或提交用户无关改动。
### 授权与凭据

- 用户要求执行完整修复流程时，按授权范围领取、部署、verify 和本地 commit；已有授权不重复询问。只做诊断或讨论时不发起这些写操作。不自动 push、合并或关闭 issue。
- 开始修复时说明本次配置的平台地址和数据范围：定位复跑使用 --no-upload，不上传执行结果及相关诊断；后续 verify 才提交平台验证；dump 在远端采集、按需读取，不自动上传整个 dump 目录。
- 用户已明确授权同一平台及数据范围后，后续修复轮次沿用授权，不重复询问；目标平台或数据范围扩大时重新核对。重试前先核对是否已提交，避免重复复跑。
- 远端 verify 使用 `platform.remote_token_file`，AFX client 使用 `platform.client_token_file`。`config init` 提供 token 后校验并同步到 NPU；`afxx platform login` 可单独准备本地 token；env init 不询问 token，仅在环境成功后同步已有凭据。已有环境可用 `afxx platform login --sync` 同步；异步 init 用 status/wait 完成同步。修复时复用已有凭据，遇到缺失或鉴权错误报告具体字段；不要为领取问题重建环境或重新签发 token。
### 客户端与任务记录

- 每个目标 NPU 环境只维护一个 AFX client，跨 issue、worktree 和部署轮次复用同一 client home 与身份。不要为单个问题初始化新 client、生成新 source_id 或另起旧版客户端；发现重复身份时先核对已有进程和平台记录，不自动删除平台记录。
- 一个问题的工作记录保留 issue_id、租约到期时间、基线/候选 deploy run、request-id、verify round_no、AF 包身份及证据路径。复用任务已有笔记或修复总结，不另造状态数据库、不复制 wheel/源码快照。
### 异步操作与重试

- 使用 MCP 时优先调用结构化工具。deploy、client start/stop/restart 和 verify submit 等长操作先选定工具级 request_id，提交后用 afxx_operation_status 查询返回的回执 ID（deploy/verify 自动分配，区别于修复分组）；data.state=completed 只表示 CLI 调用结束；必须检查 data.result.ok/error 和 data.result.data.state/passed，后者才是远端或业务状态。从 data.result.data 取得 request_id/run 或 issue_id/round_no 继续追踪；具体诊断转到对应任务或执行查询。MCP 断开后继续查询原 request_id；unknown 时先核对远端，不换键盲目重试。restart 的调用记录成功后才进入 verify，不因收到 pending 回执就继续。
- 部署断线后先查询 deploy list/status，不盲目重复提交；源码/配置改变后继续使用同一修复 request-id，每次 deploy 自动新增 run。同组、同租约、同包的 verify 重试取回原回执，包变化后生成新验证。

首次查询使用默认摘要。仅在具体诊断问题无法由摘要回答时，按 available_sections 读取对应 section 并分页；只有需要核对跨 section 信息且分项读取不足时才使用 --full/full=True。不得为确认进度、计数或操作成功使用 full。逐条平台任务读取 verify status 返回的 verification.tasks / regression.tasks，操作回执只用于获取状态、错误及后续查询标识。

## 1. 领取 issue

```bash
afxx doctor
afxx client status
afxx issue claim --issue-id <issue-id> --request-id <本次领取请求ID>
```

保存实际返回的 issue_id，不固定使用示例编号。data=null 表示暂无任务，正常结束并报告，不循环刷 claim。继续已有任务时先读取其领取记录和租约，不重复领取。

```bash
afxx issue preview --issue-id <issue-id>
```

读取复现信息、失败摘要和 related_knowledge。不另安排定时续租；恢复搁置任务或遇到租约错误时核对所有权和到期时间，必要时执行 `issue renew`。租约失效或被接管后停止写操作。

## 2. 复现并收集定位信息

原始基线优先使用 graph-autofusion 的 `upstream/master`。确认 upstream 指向目标上游仓库，获取最新 master 并记录解析后的确切 commit SHA；本轮复现和修复固定使用这个 SHA，不随上游移动而改变基线。

在该 SHA 上建立干净的独立 worktree，部署时用 `--source` 指向它；首次复现前执行下面的“deploy 主线基线 → 等待成功 → replay 复现”。修复分支从同一基线继续；已有基线部署只有满足下述全部条件才可复用。

创建 worktree 前记录原本地工作区的绝对路径、分支和 HEAD，作为第 7 步交付目标；不要把临时 worktree 当作原工作区。保留原工作区及配置，不通过 reset、清理或切分支覆盖用户已有修改。若用户指定其他修复分支，单独记录其与基线的差异，不把它冒充上游原始基线。upstream/master 不存在或获取失败时明确报告，不能静默替换为 origin/master、缓存引用或当前工作区。

使用 worktree 时，每轮 deploy 都显式传 `--source "$WORKTREE"`；MCP 使用 `afxx_deploy(source=<worktree绝对路径>, ...)`。省略时使用配置中的 `local.source_dir`。覆盖仅对本次部署生效并写入冻结配置，不改默认配置，无需 env update；仅 cd 到 worktree 不会切换部署源码。

```bash
WORKTREE="/absolute/path/to/repair-worktree"
```

以下示例使用默认环境配置。用户指定非默认配置时，继续传该配置，不为 worktree 另建副本。status、show、wait 和 evidence 从本地索引及冻结配置定位已有任务；自定义 local.state_dir 时仍需提供包含该路径的配置。replay、verify、client 使用选定的当前环境配置，不传源码位置。

基线和候选复现均使用 `replay --dump --no-upload`，通过 `afx fuzz replay` 在 NPU 本地执行，结果写入本轮独立数据库，不进入 client 上传队列。读取 [复现证据清单](references/replay-evidence.md)，优先按 AFX manifest 关联本轮 seed/task/attempt/backend，缺失关联时不凭目录时间猜测归属；不自动重启 client 开启全局 dump。

### 2.1 Deploy 主线基线

修改源码前，先部署上述主线 worktree。deploy 会同步未提交修改，提交前必须确认 worktree 干净，不包含会被同步的额外源码文件。基线与每轮候选 deploy 前均执行[部署期间的客户端协调](references/platform-evidence.md#部署期间的客户端协调)，确认允许协调目标客户端；由 deploy 在包准备好之后停止并恢复，不能只在候选部署时处理。

```bash
afxx deploy --source "$WORKTREE" --detach --request-id <修复流程ID>
```

记录返回的 `request_id/run` 为基线部署记录，并保存对应的主线 SHA。按第 4 步使用 deploy wait 等待该轮成功后再复跑。这个步骤仅部署，不提交平台 verify。

仅当以下条件全部满足时，才可跳过本次 deploy，复用已有基线 job：

- 该 job 已成功，源码清单对应本次固定的 upstream/master SHA，且没有额外源码差异；仅有相同 HEAD 或包版本号不足以证明一致。
- deploy 的来源、源码清单和安装身份仍可读取核验；远端当前加载的 AF 路径及 pyautofuse.so 哈希与该 job 的 result.json 一致，没有被后续安装替换。
- 该部署属于本次目标 NPU、CANN 安装目录和运行环境；由 agent 核对来源，replay 本身不检查 deploy 引用。

记录复用的 job ID、SHA 和核验依据；任一条件不满足或无法确认，都重新部署主线基线。不能用来源不明的远端现有包代替。

### 2.2 等待基线部署成功

```bash
afxx deploy status --request-id <修复流程ID> --run <基线run>
```

只有 `state=success` 才进入复现，并按部署前记录恢复需要的客户端会话、核对实际 worker 使用的 AF 身份。queued/running 或提交响应的 ok=true 不代表部署完成；failed/unknown 时按客户端协调说明处理恢复，不继续 replay，也不能宣称已复现。

### 2.3 Replay 复现原问题

基线首批选择 5 个不同 seed，不足 5 个则全选；优先覆盖已有信息中的不同算子组合、dtype 和 shape，不为选样逐条读取全部执行历史。首批均通过或无覆盖、未复现原问题时，再补选最多 10 个不同 seed，累计最多 15 个。任一用例复现原始错误后不再扩充样本，进入定位；准备失败、超时或缺失结果先处理阻塞，不能视为抽样通过。

记录源码 commit、实际执行包身份和逐例结果。无覆盖单独记录，不计为通过；抽样均未复现仅记录“抽样未复现”，继续第 5/6 步平台验证及关联回归，不据此认定整个 issue 已解决。不为产生修复提交而修改代码。基线阶段不开展历史 PR 定位、git bisect 或版本回退实验；当前版本无需修改即验证通过时，按下述历史归因规则收尾。

对 nnsmith seed，使用本次修复的流程 request_id。replay 使用本轮独立数据库；先确认需要的基线已安装，不能以提交进程的环境替代 worker 身份：

```bash
afxx replay --dump --no-upload --seed <原始seed> --request-id <流程request-id>
afxx replay status --request-id <流程request-id> --run <run>
```

记录 replay 返回的 request_id/run，所有修复轮次复用同一流程 request_id；每次调用都会执行，不需要 --new-run。用 replay list 查看历史、replay status --run N 查看指定一次。

MCP 的 afxx_replay(action="submit") 直接返回 request_id/run，通过 afxx_replay(action="list|status", request_id=...) 查询；status 可传 run，不查 operation_status。断线先查历史，不能盲目重复 replay。

若 replay 在准备阶段退出，先按[准备阶段失败](references/replay-evidence.md)定位出错的子命令。目标 seed 实际执行且失败阶段和关键诊断与平台记录吻合后，才能报告已复现。

用 replay status 查询指定 run；state=success 仅表示复现与诊断流程完成，AFX 原始 task/attempt 状态是用例结果，不代表工具流程失败。按需使用 --full 读取完整结果，并按 [复现证据清单](references/replay-evidence.md) 使用 evidence list/read 读取远端 dump 和日志。修复成功以平台 verify/回归结论为准。缺失证据注明原因；保持原 seed、输入和精度语义。

```bash
afxx evidence list --request-id <流程request-id> --run <run>
afxx evidence read --request-id <流程request-id> --run <run> \
  --path <list返回的远端文件路径> --offset 0 --limit 8192
```

省略 --run 时查询最新一次，但翻页、续读和对比时必须固定首次返回的 run；不要在出现新复跑后混读另一轮。read 续读传 next_offset 和上次 sha256。MCP 使用 afxx_evidence_list/read(request_id=..., run=...)，定位 replay 设置 dump=true、no_upload=true；所有定位复跑结果仅保留在 NPU 本地。

非 nnsmith 用例使用平台给出的复现方式和目标环境，不强行传入 AFXX seed 接口。失败无法复现时，先比较环境、包版本和用例条件；明确“未复现”及缺失证据，不直接宣称修复。

## 3. 实施修改

代码修改仅限本次 graph-autofusion 仓库或其修复 worktree，包括必要测试和文档。不得为完成该 issue 修改 AFXX、AFX、torch_npu、CANN/已安装 site-packages 或其他仓库源码；问题落在仓外时记录证据和遗留问题，不越界修复。正常的环境配置、构建、安装、复跑及证据/总结输出仍按已有授权执行。

### 本次修复的停止条件

对同一原始 seed、输入和后端进行有效复跑后，若原错误已不再出现、实际错误原因变为另一个问题，当前按“本次修复可接受”处理：记录原错误、新错误和对应执行证据，不继续追查新问题，不因此开启新的修改/部署循环。仅报错文本、PID、路径变化不算原因改变；未执行、超时、缺失结果、环境阻塞或无覆盖 skip 也不能作为原问题已解决的证据。

批量用例逐例判断：通过或错误原因改变的用例结束追查，原问题仍出现的用例继续在仓内修复；待确认用例保持待确认。目标用例均满足上述接受条件、相关单测完成后，可转第 7 步总结并 commit，不必为了消除新错误无限追查或重复提交 verify。若已提交平台验证，如实记录其状态，不将 failed/skip 改写为 passed。交接结论明确区分“本次修复可接受（错误原因改变）”与“全部用例/平台验证通过”。

以复现证据形成根因假设，定位到源码后实施最小完整修复。依据目标仓库规范增加或调整能表达该缺陷的测试，先执行相关验证。区分算法/编译问题和环境、资源、任务缺失问题。

每轮记录“新证据 → 修改原因 → 预期改变”。不要仅为某个 seed 硬编码，不修改平台验收标准。连续重复同一失败而没有新证据时，停止盲目部署，先补定位信息；需要外部权限、资源或行为决策时报告阻塞点。

## 4. 部署修复版本

每轮部署默认协调 client，执行前阅读[部署期间的客户端协调](references/platform-evidence.md#部署期间的客户端协调)。由远端 worker 在编包完成后停止客户端、安装并恢复；agent 不再拆开执行 stop/deploy/start。

```bash
afxx deploy --source "$WORKTREE" --detach --request-id <修复流程ID>
afxx deploy wait --request-id <修复流程ID> --run <候选run>
```

部署只提交一次，然后启动一个 deploy wait，由本机脚本每 60 秒读取简短状态；固定返回的 run，不逐次调用 show/status/list。等 state=success 且 passed=true（包含客户端恢复检查）再继续。终态后按需读取一次 deploy status（MCP 用 afxx_deploy(action="status", request_id=..., run=...)），保留源码和实际包身份。失败、attention、超时或连接中断时检查原轮次，不重复部署；Ctrl+C 只停止等待。replay 仍使用 replay status 查询。\n\nMCP 使用 afxx_deploy_wait(request_id=<修复流程ID>, run=<部署run>, operation_id=<本次等待ID>)，返回后台回执；只低频查询 afxx_operation_status，不同时查远端 status/show。同一 operation_id 复用旧回执，等待器退出后重新等待应使用新 operation_id，固定原部署 request_id/run。外层无法持续阻塞时最多每 60 秒查询本机等待进程或回执；不要逐条转述进度，正常进度最多每 5 分钟汇报，失败、阻塞和完成及时汇报。

环境一致性 WARNING 不会自动阻止 AFXX；agent 应读懂差异，并确认候选环境能用于该问题。不能把带差异的配置视为精确复现证据。平台复测执行期间不覆盖它使用的候选环境。

## 5. 提交并等待 verify

每轮候选 deploy 成功后，首次提交该候选的 verify 前，查询 client status。若本轮 `client_coordination.state=restored` 且 `execution_environment_state=verified`，客户端仍在线、期间环境未改变，则复用恢复结果，不重复重启；running 和 idle 均适用。

原本 stopped 或没有存活 client 时使用 `client start`。已有唯一存活 client 但没有本轮环境核验结果时，在已授权的客户端协调范围内执行：

```bash
afxx client restart --timeout 300
```

AFXX restart 会等待旧客户端停机，通过 AFX `env replace-local` 替换完整受管理 Python/CANN 环境，再启动并核对注册值和 revision。需要支持该接口的 AFX（0.13.3 起）；环境替换失败、environment_in_use 或恢复超时时先处理原错误，不手改 manager.sqlite、不强杀或新建第二个 client。完整协调规则见[部署期间的客户端协调](references/platform-evidence.md#部署期间的客户端协调)。

start/restart 完成后确认 `client status` 中 daemon_running=true。idle 不代表失败，不为验证启动 fuzz；复测开关与 daemon 在线独立，使用 `client retest status` 核对，需要启用时在本次平台验证授权范围内执行 `client retest start`。请求接受或心跳在线仍不代表任务已领取，后续通过 verify wait 跟踪。

同一候选的 verify 已提交或响应丢失时，先查询已有轮次或按原请求幂等重试，不为等待、轮询或提交重试再次重启，避免打断在途复测。

```bash
afxx verify submit --issue-id <issue-id> --request-id <修复流程ID>
```

verify 在远端采集当前安装的 AF 身份，不选择历史部署，确保环境中唯一的 AFX client 启动，再向平台提交；已有 client 沿用 AFX 保存的凭据，首次创建时才使用 `platform.client_token_file`。

保存返回的 verify round_no，`submitted` 只表示提交成功，daemon 在线也不证明平台已派发或本机已领取。平台复测派发问题当前待平台侧定位；排队、领取和执行结果分别取证，不通过启动额外 client、重复提交 verify 或修改 AFX 领取逻辑绕过。

```bash
afxx verify wait --issue-id <issue-id> --round-no <verify-round-no>
```

只启动一次 verify wait，由客户端脚本每 120 秒检查验证及关联回归。CLI 持续阻塞，stderr 显示进度，stdout 退出时返回一次 JSON。MCP 调用 afxx_verify(action="wait", issue_id=..., round_no=..., request_id=<等待操作ID>)，返回后台回执；不要在 agent 层逐次调用 verify status。

等待器只读，不续租、不重启、不重复提交。首次失败（fail/invalid/cancelled）、attention 或终态返回。运行中的 skip 只记录计数，不触发提前返回，也不计为通过。failure_count>0 且 terminal=false 表示平台任务仍可能执行，先检查失败，不覆盖候选包。只有 state=passed 才通过。超时、中断和网络异常不算通过；恢复后继续等待原轮次，不重新提交 verify。

不要仅因 regression=null 就认定平台不会生成回归；awaiting_regression=true 时继续等待。外层无法持续阻塞时，最多每 120 秒查询一次本地进程或 afxx_operation_status，不同时查询平台 tasks/status/verify status。后台回执 completed 后检查 result 内的验证结果。不要逐条转述进度；正常进度最多每 5 分钟汇报一次，新失败、阻塞或最终完成及时汇报。同一 MCP 等待ID复用旧回执；等待器退出后若要重新等待，使用新的等待操作ID，保留原 issue/round。

- verification 未结束：继续等待。
- verification.outcome=failed：读取失败证据并按第 3 步停止条件分类；原错误仍存在才返回第 2/3 步。错误原因改变则记录遗留问题并收尾，不继续追查新错误。
- state=invalid：优先排查包身份、结果缺失和执行环境，不等同于代码缺陷。
- verification.outcome=passed：转第 6 步；不能提前 commit 为已验证修复。

验证失败后，已有本轮失败任务的非空 `exec_uuid` 就直接查询 execution；等待结果只有摘要时，调用一次 `verify status --issue-id <issue-id> --round-no <verify-round-no>`，从 `verification.tasks` 或 `regression.tasks` 中读取失败任务的 `exec_uuid`，在已返回的任务中筛选 `result=fail` 且 `exec_uuid` 非空的项，无需额外查询或从 history 寻找 UUID。历史环境对比使用 `case history` 各记录自身的 env，不按 seed 猜测本轮执行。失败任务查询、环境阻塞和客户端身份处理按 [平台定位参考](references/platform-evidence.md)。尤其第二轮 deploy 后可能遇到存活客户端的旧 AF 身份：先调用 `client status`，在已有客户端协调授权范围内使用 `client stop/restart`，不绕过检查或误报循环成功。

deploy 默认协调 client；`--ignore-client` 跳过启停但不绕过库占用检查。协调失败必须先处理，不用该参数绕过恢复检查。

## 6. 等待关联回归

平台在 verify 通过后自动选择并执行回归，无需再次提交 verify 来“触发回归”。同一个 verify wait 进程会继续跟踪关联回归，不另起轮询。

- regression 存在且未结束：继续等待。
- regression.outcome=failed：记录失败用例和证据；属于原问题且仍未解决时回到第 2/3 步，其他新错误按第 3 步的范围与停止条件记录为遗留，不自动扩展修复目标。
- regression.outcome=invalid：处理执行环境和证据问题后再决定重试，不能计为通过。
- state=passed 且 regression.outcome=passed：转第 7 步。
- regression=null：由等待器继续跟踪；仅 state=passed 且 reason=no_regression_candidates 时记录“平台未选择回归候选”，而非“回归用例全部通过”。running 继续等待，attention 检查证据；若用户要求必须执行回归，则报告缺口并补足要求后再完成。

只使用本次候选的轮次证据，不拿后续其他修复的通过结果替代当前结果。

### 当前版本已通过时的历史归因

若本次未修改源码，当前版本的 verify 及关联回归已通过（或平台明确无需回归），再追查一个历史修复 commit。先用相关源码的 git log、git blame 和 diff 查找候选，记录 SHA、修改内容及其与原始错误的关系。源码证据不足时标为“疑似修复 commit”；只有前后版本验证证据支持时才能称“确认由该 commit 修复”。默认不进行大范围 bisect 或多轮历史部署；找不到可支持的候选时如实记录“修复来源未定位”，不无限追查。历史归因不能改变本轮已验证的候选环境或替代本轮验证证据。

## 7. commit、总结交接、等待检视

无源码修改的已通过场景，不创建空提交；将已验证源码 SHA 与历史候选修复 SHA 分开记录，仍生成 summary.yaml 且不提交。后续交付所称“最终修复 SHA”使用本轮已验证源码 SHA，不能切换到未经本轮验证的历史候选 commit。

1. 核对将提交的源码与已验证部署一致；影响产物的代码若再次变化，重新部署验证。
2. 遵循目标仓库规范，只提交 graph-autofusion 仓内本次修复和必要测试/文档，记录完整 SHA。按文件显式暂存，不使用 `git add .` 把总结或其他修改带入提交；summary.yaml 不暂存、不 commit。用户要求仅出补丁或不提交时遵循该要求。
3. 读取并使用 [afx-issue-summary](../afx-issue-summary/SKILL.md) 生成可提交的 summary.yaml。交接 issue、源码仓库、基线与修复 commit、已有 IR/日志/测试证据位置、平台 verify/回归轮次、环境配置、worktree 路径及输出路径 `<local.state_dir>/issues/<issue-id>/summary.yaml`。直接沿用已有任务上下文，不另建交接文件；本地路径用于取证，不进入总结正文。
4. 将修复交付到第 2 步记录的原本地工作区：
   - 核对原工作区与修复 worktree 属于同一 Git 仓库。共享提交对象，无需复制源码或 cherry-pick；从已验证的最终修复 SHA 创建新的交付分支，分支名遵循宿主或仓库约定，无约定时使用 `repair/<issue-id>`，名称已占用时使用新名称，不覆盖已有分支。
   - 原工作区干净时，在原工作区执行 `git switch -c <新分支> <修复SHA>`。这使修复代码直接出现在原工作区，并保持已验证 SHA 不变；不向原分支 merge，也不重写修复提交。
   - 原工作区有暂存、未提交或未跟踪文件时，只创建指向修复 SHA 的新分支，不自动 stash、reset、clean 或强制切换。明确报告“分支已创建，工作区切换待处理”，保留修复 worktree，交付切换命令；不能宣称代码已回到原工作区。
5. 在代码提交完成后，将生成的 summary.yaml 复制到原工作区根目录，保留 state_dir 中的原件。若目标已存在且内容不同，或该路径已被 Git 跟踪，改用未占用且未被跟踪的 `summary-<issue-id>.yaml`（必要时加序号），不覆盖用户文件。复制后核对内容一致，确认总结没有进入暂存区或本次修复提交；后续也不要为使工作区干净而提交它。不修改 `.gitignore`。
6. 向用户交付原工作区路径、新分支名、修复 commit、工作区中的 summary 绝对路径和验证结论，等待人工检视。正常交付应满足：原工作区 HEAD 等于最终修复 SHA，总结已复制且未提交。若切换被原有修改阻塞，单独说明。不要自动删除修复 worktree。总结规则与模板由 afx-issue-summary 维护，不在这里重复。

不自动发布总结。人工检视且用户明确要求提交后，再按 [平台提交说明](references/platform-evidence.md) 执行独立的 issue submit-summary；若检视导致代码变化，重新验证受影响内容并更新总结。不得将测试通过推断为已经合入或平台归档完成。
