# AFXX — AFX Extensions

## 简介

AFXX 是面向本地 agent 的 AFX 开发与问题修复工具包，主要功能包括：

1. 准备 afx 运行环境 (cann, torch & torch_npu, afx)
2. 同步本地 graph-autofusion 源码，编包以及安装
3. 提供一套 skill，完成 afx 平台 issue 的 领取 -> 修复 -> 验证 -> 总结 闭环

> 命令在本机执行，AFXX 通过 npussh/npursync 操作远端 NPU 环境。无需在远端额外安装 AFXX；AFX 和编译运行环境由 env init 准备。CLI 与 MCP 使用同一套实现。

## AFXX 安装

本地需要 Python 3.11+、Git、Node.js 20+、npussh/npursync、OpenSSH 和 rsync。npursync 随 npussh 提供；完整安装说明见[本地依赖](docs/LOCAL_DEPENDENCIES.md#本地启动环境)。

```bash
python3 -m pip install --upgrade afxx
afxx --version
```

## 快速开始

完成以下三步，即可让 agent 使用 Skill 执行修复闭环。手动操作或查询时参阅[功能介绍](#功能介绍)。

### 1. 创建配置文件

```bash
# 通过 npussh 登录 npu 环境
npussh login
npussh list

# 交互式创建配置文件，默认位置 ~/.config/afxx/config.yaml
afxx config init

# doctor 检查配置、本地依赖和登录状态
afxx doctor
```

`afxx config init` 会引导填写源码目录、远端环境、构建和软件配置；有默认值的选项可直接回车接受，通常无需再手动编辑配置文件。启用 MLIR 时需提供远端 LLVM/LLD 路径，Python 3.11 由工具自动准备。

平台地址使用默认值，初始化最后会询问是否提供 AFX 平台 token，并隐藏输入、校验身份后同步到 NPU。也可跳过，稍后运行 `afxx platform login --sync` 登录并同步凭据。
纯平台查询及 issue 领取不必先初始化 NPU。配置调整、历史任务使用的配置及非交互创建方式见[配置说明](docs/CONFIGURATION.md)，字段默认值见[YAML 模板](afxx/resources/config.example.yaml)。

> `config init` 不覆盖已有文件，仅在终端通过 CLI 执行，不通过 MCP 调用。

### 2. 初始化环境

```bash
afxx env init
```

命令自动上传配置和执行工具，准备远端 Python、CANN 和 AFX 环境，并实时显示日志。等待返回 `ok=true` 且 `state=success` 后再继续；无需手动同步配置。检查、更新及断线恢复见[环境管理](#环境管理)。

### 3. 使用修复 Skill


#### 3.1 Skill 安装

```bash
afxx skills install
# 或选择 Claude Code / OpenCode（只执行所用目标）
afxx skills install --agent claude-code
afxx skills install --agent opencode
```

默认安装到 `~/.agents/skills/`，无需指定 `--agent`；也可通过该参数选择其他目标，均为当前用户的全局 Skill 目录：

| 参数 | 安装目录 |
|------|----------|
| 默认（或 `--agent codex`） | `~/.agents/skills/` |
| `--agent claude-code` | `~/.claude/skills/` |
| `--agent opencode` | `~/.config/opencode/skills/` |

#### 3.2 MCP安装（可选）

如需通过 MCP 调用结构化工具，在本机安装 MCP 依赖并写入 Codex 配置：

```bash
# 使用安装 afxx 的同一个 Python 环境
python3 -m pip install 'afxx[mcp]'
afxx mcp upgrade --agent codex
```

`mcp upgrade` 支持首次配置，也会更新已有配置以使用当前 AFXX 的 Python 环境；完成后重连 AFXX MCP 或重启 Codex。

安装与接入细节见[Agent 接入](#agent-接入)。

#### 3.3 调用 Skill
在 agent 对话中输入 Prompt：
```text
使用 $afx-issue-repair 修复 <issue ID>，完成本地复现、修复和平台验证后，commit 修复代码并生成 summary.yaml。
```

>Claude Code 使用 `/afx-issue-repair`
>OpenCode 使用自然语言“使用 afx-issue-repair skill”

Skill 会完成“领取 → 基线部署与复现 → 定位修复 → 部署验证 → 关联回归”，交付修复 commit、验证结论和 `summary.yaml`，不会自动 push 或发布总结。

#### 3.4 检视并提交总结

完成修复代码和 `summary.yaml` 的人工检视及调整后，可明确要求 agent 将总结发布到平台：

```text
修复代码和 summary.yaml 已检视完成，请提交 <issue ID> 的总结，文件为 <summary.yaml 绝对路径>，并确认平台归档结果。
```

## 功能介绍

- [环境管理](#环境管理)
- [源码部署](#源码部署)
- [客户端管理](#afx客户端管理)
- [用例复跑与定位](#用例复跑与定位)
- [平台问题处理](#平台问题处理)
- [平台数据查询](#平台数据查询)

CLI 保持结构化 JSON：交互终端自动缩进换行，管道、重定向及 MCP 保持紧凑输出。日志和进度走 stderr，结果 JSON 走 stdout；stderr 有内容不代表失败，应结合退出码、`ok` 和任务终态判断。

### 环境管理

#### 1. 创建本地配置

配置字段、默认值和创建方式见[配置说明](docs/CONFIGURATION.md)。

```bash
# 交互式创建配置文件，默认位置 ~/.config/afxx/config.yaml
afxx config

# 检查配置、本地依赖和登录状态。
afxx doctor
```

> `config init` 不覆盖已有配置，所有命令默认读取 `~/.config/afxx/config.yaml`，使用其他配置时需要追加 `--config /absolute/path/config.yaml`。

#### 2. 初始化远端环境

`env init` 根据配置文件自动准备 CANN环境、Python 3.11、uv、专用 venv、torch、匹配的 torch_npu、AF 所需依赖和 AFX。

```bash
afxx env init [--detach]
```

- init/update 分别自动分配 `ENV-INIT-<UTC时间戳>` / `ENV-UPDATE-<组件名>-<UTC时间戳>` 任务 ID；后续查询使用返回的完整 ID。
- `--detach`参数设置不跟随远端日志
- 提交成功不代表初始化完成，应确认任务 `state=success`。

通过 `status` 命令查询当前初始化任务的执行状态

```bash
afxx status --request-id <返回的ENV开头ID>
```
#### 3. 检查远端环境

使用 `env check` 检查虚拟环境、Python 依赖和 AFX 接口及版本。结果同步返回，展示摘要、失败项诊断和环境采集错误。该命令不创建任务，断线后可直接重跑。详细输出选项见[命令参考](docs/afxx-commands.md)。

```bash
afxx env check
```

#### 4. 按需更新

`env update` 以当前环境清单为基础，只更新命令明确指定的组件。默认不修改本地配置文件。

```bash
afxx env update --<组件> <version/yyyymmdd>
```

支持的组件及参数如下；`--afx`、`--torch-npu`、`--triton-ascend` 和 `--cann` 的版本或日期可填 `latest`，省略值时也默认使用 `latest`。

| 组件参数 | 版本或日期 | 说明 |
| --- | --- | --- |
| `--afx` | 版本号或 `latest` | 更新 AFX |
| `--torch-npu` | `YYYYMMDD` 或 `latest` | 更新匹配当前或目标 torch 的 Daily 版本 |
| `--torch` | 确切版本，如 `2.10.0+cpu` | 必须带值；变更版本时须同时指定 `--torch-npu` |
| `--triton-ascend` | 版本号或 `latest` | 从 nightly 索引安装或更新 Triton Ascend |
| `--cann` | `YYYYMMDD` 或 `latest` | 更新 CANN Toolkit |
| `--ops` | 无需值 | 必须与 `--cann` 一起使用，更新同批次 OPS |

同一命令可组合多个组件参数；追加 `--save-config` 可在更新成功后将实际版本回写配置。

更新前请停止占用目标环境的进程；更新失败后先检查报告再重试。占用检查、版本保护和回滚限制见[环境更新说明](docs/CONFIGURATION.md#环境更新限制与失败恢复)。

### 源码部署

#### 1. 部署源码

本地修改完成后执行：
```bash
afxx deploy
```
自动完成环境检查、源码同步、编包安装和安装后验证。

部署会自动复用未变化的源码和已验证的安装包，减少重复同步和编译。需要安装时，默认暂停并恢复 AFX client。详见[部署复用规则](docs/afxx-commands.md#deploy)和[客户端协调](docs/afxx-commands.md#deploy-客户端协调)。

可选参数：

| 参数 | 说明 |
| --- | --- |
| `--source <目录>` | 指定本次部署的本地源码目录；默认使用配置中的 `local.source_dir` |
 |
| `--request-id <ID>` | 指定部署分组；同一 ID 下每次提交新增一轮，省略则自动创建新分组 |
| `--dry-run` | 执行本地检查并生成源码快照，不执行远端部署 |
| `--detach` | 提交后立即返回，不跟随远端日志；之后通过 `deploy status` 查询 |
| `--force` | 强制上传和同步源码、重新构建安装，不复用已有部署 |
| `--clean` | 删除远端源码目录下的 `build/` 后重新构建安装；源码一致时仍可复用同步，可与 `--force` 组合 |
| `--ignore-client` | 跳过默认的 AFX client 停止和恢复；安装前仍检查目标库占用 |
| `-h` / `--help` | 查看命令帮助 |

构建选项和并行度由配置及环境决定，详见[部署流程](docs/afxx-commands.md#deploy)。

#### 2. 部署进度查询

默认实时显示远端日志。`Ctrl+C` 只停止查看，不终止远端部署；断线后应先查询状态，避免重复提交。

```bash
afxx deploy list --request-id repair-F001
afxx deploy status --request-id repair-F001          # 最新部署
afxx deploy status --request-id repair-F001 --run 1  # 历史部署
```

### AFX客户端管理

AFX 客户端由管理进程和执行进程协作运行：

| 进程 | 职责 |
| --- | --- |
| supervisor | 监护 daemon，负责重启及升级回退 |
| daemon | 常驻管理进程，负责平台心跳、任务领取、worker 管理及结果上传 |
| worker | 在指定的 Python/CANN 环境中执行测试，保存结果和诊断产物 |

执行会话由 daemon 管理，具体测试由 worker 执行。

AFXX 管理远端当前用户唯一存活的 client，采用其实际 home；发现多个存活 client 时直接报错。

下文列出本机 AFXX 命令及对应的远端 AFX 命令，无需重复执行。`<client_home>` 表示选定的客户端数据目录；远端命令为等价 CLI 表达，实际由 AFXX 调用 AFX 命令入口。

#### 1. 查询状态：status

查询 AFX daemon 是否在线，以及它管理的执行会话状态。
```bash
afxx client status

# 对应远端命令
afx daemon status
```

#### 2. 启动客户端：start

启动 AFX daemon 进程。
```bash
afxx client start

# 对应远端命令
afx daemon start
```
#### 3. 停止执行会话：stop

直接调用 `afx stop` 请求停止执行会话，daemon 保持在线。返回成功表示请求已受理，使用 `afxx client status` 确认会话状态。

```bash
afxx client stop

# 对应远端命令
afx stop
```

#### 4. 完整关闭客户端：shutdown

停止执行会话并等待收尾，再停止 daemon 和 supervisor、确认退出。更新 venv 中的包前使用此命令；`stop` 仍只停止会话。超时返回错误，不强杀进程；没有存活 client 时直接返回 stopped。保留客户端身份、历史及配置。

```bash
afxx client shutdown --timeout 300
afxx env update --triton-ascend
afxx client start
```

若更新仍报告 ENVIRONMENT_IN_USE，检查返回的其他占用进程。MCP 使用 `afxx_client(action="shutdown", request_id="shutdown-001")`，再用返回的调用 ID 查询 `afxx_operation_status`。

#### 5. 重启客户端：restart

复用完整 shutdown 流程，替换 local 执行环境后启动客户端，恢复原先 idle/running 状态并核验注册环境。失败或超时先查询状态；没有存活 client 时应使用 start。

```bash
afxx client restart --timeout 300

```

#### 6. 分别停止 fuzz / retest

仅停止指定业务，保留 daemon 在线，另一类业务不受此次控制影响：

```bash
afxx client fuzz stop    # 停止 fuzz
afxx client retest stop  # 停止平台复测
```

这两个命令要求客户端在线且为 managed 模式，通过平台 `POST /api/clients/daemon` 分别下发 `workload=fuzz` 或 `retest`、`state=stopped`，不调用对应的远端 AFX CLI 命令。

返回 `command_state=accepted` 仅表示请求已受理，使用对应的状态命令确认业务已停止：

```bash
afxx client fuzz status
afxx client retest status
```

### 用例复跑与定位

#### 用例复跑

replay 在远端当前安装的环境中复跑 seed。有 client 时复用其队列，没有时临时启动执行进程。

```bash
# 单个 seed 复跑
afxx replay --request-id repair-F001 --seed <seed>

# 一轮复跑多个后端；省略 --backend 时默认 CPU + AF-MLIR
afxx replay --request-id repair-F001 --seed <seed> --backend af-legacy --backend af-mlir

# 批量复跑：文件每行一个 seed
afxx replay --request-id repair-F001 --seeds-file /absolute/path/seeds.txt
```

replay 会校验存活 client 的唯一性，多个存活 client 时直接报错。AFXX 使用 AFX 0.13.4+ 的 `afx replay <seed...>`，一次提交整批 seed × 后端到 client 共享复测队列，不依赖活动 fuzz run 或本机 seed 历史。设备和并发由 client 调度。 上传由 client 按其配置负责，AFXX 不补传；实际策略见结果中的 upload 字段。

复现时可使用 `afxx replay --seed <seed> --dump --no-upload`：仍进入 client 共享复测队列，结果单独保存在 NPU 的 `workflow-state/<request_id>/replay/run-N/results.sqlite`，不上传平台。MCP 对应 `afxx_replay(no_upload=true)`；平台 verify 不受影响。

多轮复跑需要归为同一组时，每次显式传入相同的 --request-id，工具自动新增 run 序号。省略该参数则每次创建新分组。断线后先查询记录，重复执行 replay 会重新提交用例。

#### 复跑结果展示

```bash
# 列出本组复跑轮次概览：轮次、创建时间、状态、总数和已收集数量
# 比如：run-1、run-2、run-3
afxx replay list --request-id repair-F001

# 查看最新一轮
afxx replay status --request-id repair-F001
# 指定 --run 可查看历史轮次
afxx replay status --request-id repair-F001 --run 2
```

replay 用于复现与采集诊断。status 默认仅返回流程状态、批次进度、AFX 原始 task state / attempt status / shape correctness 的分别计数，以及 dump 概况，不列出单个用例。AFXX 不再生成 pass/fail/skip 或 passed 结论；结果缺失、超时或上传异常仍报错。--full 返回完整记录和环境；单个用例通过 case history / case execution 查询平台记录，dump 通过 evidence list/read 读取。

replay status 默认还返回去重排序的 failed_seeds 和 skipped_seeds：前者来自 AFX task failed、attempt fail/error/unsupported 或 shape correctness fail/error；后者仅来自 task cancelled 且 reason=no_autofuse_coverage。其他取消、运行中或缺失结果不据此归类。多后端结果不同时同一 seed 可出现在两个列表中；列表只包含 seed，不展开单例诊断。--full 保留完整记录。

- 单例精度、编译、执行失败或明确取消记 fail，`no_autofuse_coverage` 记 skip，均继续后续 seed。
- 已有任务 ID 的等待超时记 pending；单例结果查询失败记 result_unknown。继续后续 seed，保留任务/attempt ID，批次标为不完整，不自动重复提交。
- 未取得回执时停止提交，标记 submission_unknown；队列、鉴权或协议整体异常也停止。`batch.unsubmitted` 列出尚未提交的 seed。
- 上传状态单独记录，不改变用例执行结论。pending/未知结果是本次收集时的状态，不代表远端任务已停止。

`repair-F001` 的远端目录结构示意：

```text
repair-F001/
├── deploy/
│   ├── run-1/               基线部署
│   │   └── packages/          本次 AF run 包
│   └── run-2/               修改代码后的候选部署，文件结构同上
└── replay/
    ├── run-1/                 基线部署后复跑
    │   └── result.json          本轮用例结果、错误诊断和证据索引
    └── run-2/                 更新包后再次复跑
```

- 同一修复流程中，调用 deploy 和 replay 时需手动传入相同的 `--request-id` 才会被归入同一目录下，例如 `repair-F001`；工具不会自动关联。
- 该 ID 下，deploy 和 replay 各自递增 `run`，不要求一一对应。
- replay 和 verify 使用当前安装的包；历史部署用于追溯源码、包和日志。

远端文件位置见[远端目录结构](#远端目录结构)，完整查询参数见[命令参考](docs/afxx-commands.md#7-部署与复跑)。

#### 定位 dump 与结果

新版 AFX 将 dump 保存到 `<client-home>/debug/<replay-id>-YYYYMMDD-HHmmss/`，按 seed、后端和 attempt 隔离。AFXX 从回执取得批次目录，读取 `manifest.json` 关联 task/attempt；共享输入位于 `<seed>/inputs/<case-id>/`。通过 `evidence list/read` 按需读取，不搬迁整个 dump 目录。


```bash
# 开启 dump 复跑
afxx replay --request-id repair-F001 --seed <seed> --dump

# 列出某一轮的 evidence 文件
afxx evidence list --request-id repair-F001 --run n

# 读取其中一个文件的内容，支持通过 --offset --limit 分页读取
afxx evidence read --request-id repair-F001 --run 1 --path <返回的文件路径>
```

读取与分页参数见[状态与证据](docs/afxx-commands.md#8-状态与证据)。

### 平台问题处理

先配置[平台连接](docs/CONFIGURATION.md#平台连接)，本地 agent token 需要相应 issue 权限。

#### 1. 领取问题

```bash
afxx issue claim --issue-id F001
```

claim 必须指定 `issue_id`，领取后保存问题上下文和租约。

#### 2. 理解问题

```bash
# 获取失败摘要和全部去重 seed
afxx issue preview --issue-id F001
# 需要完整内容时加 --full
afxx issue preview --issue-id F001 --full

# 查看问题概况、领取信息和当前轮次编号
afxx issue detail --issue-id F001
# 展开完整历史事件、验证轮次和复现信息
afxx issue detail --issue-id F001 --full

# 查看关联用例
afxx issue cases --issue-id F001
```

需要单个用例的图信息和执行历史时，使用下文的[平台数据查询](#平台数据查询)。

#### 3. 定位和修复

通过[源码部署](#源码部署)、[用例复跑与定位](#用例复跑与定位)和[evidence 读取](#定位-dump-与结果)完成“部署基线 → 复现 → 定位 → 修改 → 再部署、复跑”。
建议同一修复流程指定相同的 `--request-id repair-F001`。
完整修复流程可参考[修复 skill](skills/afx-issue-repair/SKILL.md)。

#### 4. 平台验证与结果查询

确认最终部署成功后，按[客户端管理](#afx客户端管理)刷新执行进程。确认成功后提交验证。

```bash
# 提交平台验证，使用当前远端 cann 目录中安装的包
afxx verify submit --issue-id F001
```

`verify submit` 的请求链路：

```text
本机 AFXX
  → NPU：采集当前安装的 AF 包身份
  → 本机向平台提交 verify（远端安装锁保持至提交结束）
  → 平台创建验证任务
  → 符合条件的 client 领取并执行，上报结果
```

重复提交同一包的验证会返回已有回执；更新包后会创建新的验证轮次。查询超时继续查同一 `round_no`，无需重新提交。

`verify status` 由本机直接查询平台服务器：

```bash
# 使用 verify 返回的 round_no 查询验证及关联回归
afxx verify status --issue-id F001 --round-no <round_no>

# 阻塞等待验证及关联回归；默认持续等待，--timeout 可设总等待秒数
afxx verify wait --issue-id F001 --round-no <round_no>
```

#### 5. 获取失败结果

```bash
# 查询验证及关联回归任务，从结果中选取 result=fail 且 exec_uuid 非空的任务
afxx verify status --issue-id F001 --round-no <verify-round-no>

# 获取具体执行结果和日志
afxx case execution --exec-uuid <exec_uuid>

# 批量读取执行摘要，最多 20 个 UUID、4 个并发
afxx case execution --exec-uuids <A> <B> <C>
```

验证或关联回归失败时，使用对应的轮次查询失败任务，再回到定位和修复阶段。

`verify status` 默认包含 `verification.tasks` 和 `regression.tasks` 的精简任务信息及 `exec_uuid`。在返回结果中筛选失败任务；已有 UUID 时直接查询执行详情，需要完整任务字段时追加 `--full`。

#### 6. 修复总结

使用[总结 skill](skills/afx-issue-summary/SKILL.md)生成本地 `summary.yaml`，格式见[模板](skills/afx-issue-summary/assets/summary.yaml)。检视后可显式发布：

```bash
afxx issue submit-summary --issue-id F001 \
  --summary-file /absolute/path/summary.yaml [--request-key summary-F001]
```

submit-summary 和 release 均默认按操作、平台、issue、租约及请求内容生成稳定去重 key；可用 `--request-key` 手动覆盖。

发布需要满足平台状态、租约和权限要求，不会由 verify 自动触发。

#### 其他辅助操作

```bash
# 查找待处理问题
afxx issue list

# 修复期间按租约到期时间提前续租
afxx issue renew --issue-id F001

# 不再处理时释放租约
afxx issue release --issue-id F001 [--request-key release-F001]
```

完整参数见[命令参考](docs/afxx-commands.md)，平台 API 覆盖范围见[实现对照](docs/PLATFORM_API_MAPPING.md)。

### 平台数据查询

这些命令由本机直接查询平台，不要求先领取 issue；可见范围由平台权限决定。

#### 用例与执行记录

```bash
# 筛选失败用例
afxx case list --backend af-mlir --status fail --limit 50

# 查看图元数据
afxx case spec --case-key <seed>

# 查看用例执行历史，默认环境摘要仅含各次执行自身的 torch_npu
afxx case history --case-key <seed>
# 按需展开当前页，包含完整环境和无覆盖记录
afxx case history --case-key <seed> --full

# 对比两次执行，默认只显示差异
afxx case compare --exec-uuids <exec_uuid_A> <exec_uuid_B>

# 查看某次执行的结果和日志
afxx case execution --exec-uuid <exec_uuid>
```

列表返回 `next_cursor` 时，用 `--after` 继续分页。

`verify status` 的 tasks 返回任务目标后端的关联 `exec_uuid`，可直接用于下面的执行查询；为 null 时没有关联执行，不用同 seed 的历史记录替代。`case history` 中的 `env` 属于各条执行，AFX 版本字段为 `afx`。

批量 execution 保持输入顺序，每条独立返回 `ok/data/error`；单条失败不会中断整批。重复 UUID 只请求一次，结果保留重复位置。检查 `failed` 和每条 `ok`，不能只看顶层 `ok`。

`case compare` 从平台读取两条执行记录，对比环境、Autofuse 覆盖计数、保存的 ASCIR 构图和执行结果。
默认每类最多返回 20 项结构化差异，并提供总数与截断标记；`--full` 展开规范化快照，不带完整日志或源码。
缺失证据不视为零覆盖；构图摘要不代表最终 kernel 分组。MCP 使用 `afxx_case(action="compare", exec_uuids=["A", "B"])`。

#### 平台身份与运行概况

```bash
# 查询 token 对应的用户身份
afxx platform me

# 查看自己的运行概况
afxx platform summary --scope mine
```

#### 手动复测批次

```bash
afxx retest list
```

查询当前用户在平台页面手动发起的复测批次及任务状态

完整参数见[平台查询](docs/afxx-commands.md#平台查询与释放租约)，覆盖范围见[API 对照](docs/PLATFORM_API_MAPPING.md)。

## Agent 接入

### 等待部署

```bash
afxx deploy --detach --request-id F001
afxx deploy wait --request-id F001 --run 2
```

run 使用 deploy 返回的轮次；省略时固定等待器启动时的最新轮次。每 60 秒查询简短状态，stderr 显示阶段，stdout 结束时返回一次 JSON。只有 state=success 且 passed=true 才表示部署及客户端恢复完成；失败返回错误摘要和日志位置。--timeout 或 Ctrl+C 只停止等待，不取消部署。人工仍可用默认 deploy 的实时日志跟随。

MCP 使用 afxx_deploy_wait(request_id="F001", run=2, operation_id="wait-deploy-F001-2")，返回等待操作回执；低频查询 afxx_operation_status。不要重复 deploy 来等待，也不要将本机回执 completed 当成部署成功。

### 等待平台验证和回归

```bash
afxx verify wait --issue-id F001 --round-no 1
```

客户端每 120 秒检查一次，stderr 显示进度；首个失败（fail/invalid/cancelled）、异常或验证与回归完成时返回结构化 JSON；运行中出现 skip 继续等待，不计为通过。terminal=false 表示平台任务可能仍在执行。可用 --timeout 3600 限制总等待时间；Ctrl+C 只停止等待。连接错误退出后，恢复时重新等待原轮次即可。

MCP 使用 afxx_verify(action="wait", issue_id="F001", round_no=1, request_id="wait-F001-1")，返回后台操作回执；低频查询 afxx_operation_status，不再同时轮询平台。回执 completed 不等于验证通过，需检查 result。

### Skill 安装与使用

安装随 AFXX 发布的修复和总结 skill：

```bash
afxx skills install
# 或选择 Claude Code / OpenCode（只执行所用目标）
afxx skills install --agent claude-code
afxx skills install --agent opencode
```

每个目标均安装 `afx-issue-repair` 和 `afx-issue-summary`：

| `--agent` | 用户级安装目录 | 调用示例 |
| --- | --- | --- |
| 默认（或 `codex`） | `~/.agents/skills/` | `使用 $afx-issue-repair 修复 F001` |
| `claude-code` | `~/.claude/skills/` | `/afx-issue-repair 修复 F001` |
| `opencode` | `~/.config/opencode/skills/`，设置 `XDG_CONFIG_HOME` 时使用该目录下的 `opencode/skills/` | `使用 afx-issue-repair skill 修复 F001` |

安装后确认宿主能发现 Skill；若当前会话尚未刷新，重新打开会话。两份 Skill 内容共用，Codex 的 `agents/openai.yaml` 元数据仅安装到 Codex。

- 相同内容重复安装会跳过；
- 已有内容不同则返回 `SKILL_CONFLICT`，保留旧文件；使用 `afxx skills upgrade` 更新默认位置，其他目标追加 `--agent <目标>`；默认不保留旧 Skill，需要备份时追加 `--backup`。

Skill 调用 Prompt 示例：`使用 $afx-issue-repair 修复 AFX issue F001，完成本地复现、修复和平台验证，验证和回归通过后 commit 修复代码并生成 summary.yaml，等待检视。`

### MCP 配置与调用

Skill 定义修复流程，CLI 和 MCP 共用执行逻辑。**MCP 可选**：未接入 MCP 时，agent 也可以通过 CLI 使用 skill。

MCP 自动配置目前仅支持 Codex；Claude Code、OpenCode 的 Skill 已支持安装，MCP 需手动接入且尚未完成专项端到端验证。完整范围见 [Agent 接入与当前限制](docs/AGENT_COMPATIBILITY.md)。

#### 接入 MCP

在本机安装：

```bash
python3 -m pip install 'afxx[mcp]'
```

在支持 `mcpServers` 格式的客户端中添加：

```json
{
  "mcpServers": {
    "afxx": {
      "command": "/absolute/path/to/afxx",
      "args": [
        "mcp"
      ]
    }
  }
}
```

将 `command` 替换为本机 `afxx` 的绝对路径。

默认读取 AFXX 配置 `~/.config/afxx/config.yaml`；指定其他配置时，将 `args` 改为 `["mcp", "--config", "/absolute/path/config.yaml"]`。
客户端运行环境需能找到 `npussh` 等本地工具。

#### 调用与结果查询

Agent 可使用以下结构化工具：

| 工具 | 功能 |
| --- | --- |
| `afxx_deploy` | 同步源码、编包并部署，新增部署轮次 |
| `afxx_deploy_wait` | 后台等待固定部署轮次及客户端恢复，返回操作回执 |
| `afxx_replay` | 复跑指定 seed 或 seed 文件，支持多后端、dump 和上传 |
| `afxx_job_status` | 查询远端任务状态，可等待变化或查看指定 attempt |
| `afxx_client` | 查询、启动、停止或重启远端 client |
| `afxx_issue` | 领取、预览和释放 issue |
| `afxx_verify` | submit 提交验证；status 查状态；wait 等待；tasks 查任务明细 |
| `afxx_case` | 查看用例图结构或执行历史 |
| `afxx_case_execution` | 按 exec_uuid 查看某次执行的结果和日志 |
| `afxx_evidence_list` | 按 request_id/run 列出远端复跑产物 |
| `afxx_evidence_read` | 分页读取远端日志、IR、kernel 等产物 |
| `afxx_operation_status` | 查询 MCP 长操作的本机调用回执及结果 |

另有两个通用工具：

- `afxx_help` 查看命令帮助；
- `afxx_run` 调用尚未提供独立工具的 CLI 命令。

完整参数见[MCP 调用说明](docs/afxx-commands.md#11-mcp-调用)，查询和恢复规则见[Agent 调用约定](docs/AGENT_USAGE.md)。

## 任务记录与清理

### 远端目录结构

默认按 `afxx_root` 推导目录；配置覆盖路径时，以实际配置为准。目录按需创建，并非初始化后全部存在。

```text
<afxx_root>/
├── python/                    workflow 专用 Python
├── venv/                      torch、torch_npu、AFX 等 Python 包
├── Ascend/cann/                CANN 和 deploy 安装的 AF 库
├── graph-autofusion/           同步的源码
│   └── build/                 复用的编译目录
├── auth/                      平台凭据
├── workflow-env-state/        当前环境清单、依赖锁及包缓存
├── workflow-state/
│   ├── ENV-INIT-<后缀>/       环境初始化记录
│   ├── ENV-UPDATE-<后缀>/     环境更新记录
│   └── repair-F001/
│       ├── deploy/run-1/     配置、源码记录、日志、结果及 packages/
│       └── replay/run-1/     配置、日志和本轮结果
└── workflow-results/<执行ID>/ replay 结果与证据归档目录
```

任务目录仅展示常用文件，实际内容随操作类型变化。`env check` 不创建任务目录。deploy/replay 的远端目录与 request_id、类型和 run 对应。原有执行记录不搬迁，仍可按原索引查询。

AFX client 数据目录由 AFX 自己管理，不随 afxx_root 改变；实际 home 可用 `afxx client status` 查看，常见默认布局为：

```text
~/.local/share/autofusex/
├── client.json                client 配置与身份
├── client.log                 客户端日志
├── supervisor/                守护进程相关文件
└── runs/<AFX-run-id>/          AFX 执行会话
    ├── tasks.sqlite           任务队列
    ├── results.sqlite         执行结果
    └── debug/                 诊断产物（开启 dump 后按需生成）
```

dump 也可能位于 client home 的 `debug/` 下；以 `evidence list` 返回的路径为准，不需要手动查数据库或猜目录。

### 本地目录结构

默认状态目录是 `~/.local/state/afxx`，可通过 `local.state_dir` 覆盖。deploy/replay 与远端使用相同的分组及轮次目录：

```text
~/.local/state/afxx/
├── repair-F001/
│   ├── deploy/run-1/          本轮提交配置、请求、执行代码及源码快照
│   ├── deploy/run-2/
│   └── replay/run-1/          本轮提交配置、请求及执行代码
├── ENV-INIT-<id>/             环境初始化提交材料
├── ENV-UPDATE-<id>/           环境更新提交材料
├── requests/                 提交回执与幂等记录
├── deploy-groups/            部署轮次索引和锁
├── replay-groups/            复跑轮次索引和锁
├── issues/                   issue 领取记录及修复材料
├── verification/             平台验证回执
└── mcp-operations/           MCP 本机长操作记录
```

本地保存提交材料和查询索引，远端保存执行日志、结果及构建产物，不是完整镜像。源码快照确认远端启动后清理。

历史目录不自动搬迁；查询旧任务时，将 `local.state_dir` 指向原目录（原默认值为 `~/.local/state/graph-autofusion/dev_workflow/jobs`）。该目录内的新任务也采用分组布局，旧任务沿用原路径。

### 记录与清理规则

| 位置 | 内容 |
| --- | --- |
| 本地 `local.state_dir/requests/` | 部署等提交的幂等记录 |
| 本地 `local.state_dir/deploy-groups/`、`replay-groups/` | 本地加锁分配轮次及历史索引 |
| 本地 `local.state_dir/issues/` | issue 领取记录及修复材料 |
| 远端 `workflow-state/<request_id>/{deploy,replay}/run-N/` | 冻结配置、请求、状态、环境、日志、报告及本轮 AF run 包 |
| AFX 当前 home 的 `runs/` | managed client 管理的执行队列与结果 |
| 本机返回的 `evidence_path` | 本次 replay 下载的报告与日志 |

保留本地索引才能跨 CLI/MCP 查询同一组历史。源码快照是普通目录树：本地在确认远端启动后清理，远端在同步校验成功后清理；失败或状态不明确时保留现场。删除快照不等于归档未提交源码，原始修复仍需通过 Git 等方式保存。

全量 CANN 包下载到远端 `/tmp`，安装成功后清理，失败保留。AF run 包、任务报告和环境恢复所需记录持续保留。本机 evidence_path 也在 `/tmp`，重要证据需另行归档。环境重建见[冻结配置说明](docs/CONFIGURATION.md#从冻结配置重建环境)。

## 开发、测试与发布

### 测试与构建

```bash
python3 -m pip install -e '.[dev,mcp]'
AFX_SOURCE=/absolute/path/Autofuse-Debugger python3 -m pytest tests -q --require-afx-contracts
python3 -m build
```

未设置 AFX_SOURCE 的日常测试会跳过真实契约；发布前必须使用 `--require-afx-contracts`，不能将跳过当成接口兼容通过。测试使用临时数据，不连接生产平台；真实编包和 NPU 执行需单独验证。模块划分见[设计说明](docs/DESIGN.md)。

wheel/sdist 位于 `dist/`，包含执行模块、模板和 skill，不包含用户配置、token 或任务现场。

### 发布

[publish.yml](.github/workflows/publish.yml) 在推送 `v*` tag 时执行测试、构建、安装验证并发布 PyPI。

完整接口见[命令参考](docs/afxx-commands.md)、[CLI/MCP/API 对照](docs/PLATFORM_API_MAPPING.md)和[Agent 调用约定](docs/AGENT_USAGE.md)。本项目采用 [Apache License 2.0](LICENSE)。

### 更新本机 skill / MCP

升级 AFXX 包后，执行以下命令同步当前包自带的 skill，并让 Codex MCP 使用当前 AFXX 所在的 Python 环境：

```bash
afxx skills upgrade  # 默认更新 ~/.agents/skills/；其他目标使用 --agent claude-code 或 --agent opencode
afxx mcp upgrade --agent codex  # MCP 自动配置仅支持 Codex
```

Skill 更新默认不保留旧版本，追加 `--backup` 可保留备份，路径显示在返回结果的 `backup` 字段中；未备份时该字段为 `null`。MCP 配置变更仍自动备份。命令不会升级 AFXX 包或重启现有 MCP；完成后重连 MCP，使新版本生效。

`deploy status` 默认返回精简状态、日志路径、包路径/哈希、客户端协调状态及环境告警摘要，不展开依赖明细和完整环境快照。需要完整记录时使用 `afxx deploy status --request-id <ID> --run <N> --full`；MCP 的 `afxx_run(command="deploy status", arguments=[...])` 使用相同参数与返回规则。原始任务记录不裁剪。

`evidence list` 仅返回文件元数据和关联信息，不返回内容摘录；每页最多 32 个文件，使用返回的 `next_offset` 作为下一次的 `--offset`，并固定 `--run`。需要日志、IR 或 kernel 内容时使用 `evidence read --path <返回路径>`。

部署与复跑分别使用 `deploy status` 和 `replay status`，传入 --request-id 和可选 --run；省略 run 查询最新轮次，--full 展开完整记录。replay status 不下载文件，dump 通过 evidence list/read 读取。

查询先看摘要：执行证据使用 `case execution --section logs|ascir|diagnostics` 分页读取，逐条任务读取 `verify status` 返回的 tasks。`--full` / `full=True` 仅作为分项查询不足时的排查兜底。参见[查询摘要与完整内容](docs/afxx-commands.md#查询摘要与完整内容)。

verify status 默认返回平台轮次 outcome、分别统计的 task_counts，以及 verification/regression 各自完整、去重排序的 non_pass_seeds；无需 --include-tasks。非 pass 列表按平台 result 筛选（无 result 的 invalid/cancelled 也包含），pending/leased 不算非 pass；不展开单例诊断，精简任务及 exec_uuid 默认返回，--full 展开完整任务字段。AFXX 不因 skip 或空任务集合改判平台 outcome；验证结束但回归尚待生成时单独标记 awaiting_regression，等待器继续等待。

### 独立控制 fuzz／retest 与客户端查询

client status/start/stop/restart 默认只展示活动 run 的 ID 和状态；`--full` 展开历史会话和清理记录。daemon 存活但控制端点不可用时返回 `PLATFORM_CLIENT_ENDPOINT_UNAVAILABLE`，附 PID、home、manager-start.log 路径和原始错误类型；不自动杀进程。

```bash
afxx client fuzz start
afxx client fuzz stop
afxx client fuzz status
afxx client retest start
afxx client retest stop
afxx client retest status
```

这些命令要求远端有唯一存活的 managed client，无需 run ID。AFXX 读取该 daemon 最近上报的 machine_id，结合 home 精确匹配平台客户端；使用该 client 自身的平台地址与凭据，通过 `POST /api/clients/daemon` 下发 workload=fuzz/retest、state=running/stopped。不直接修改 AFX 数据库或控制文件，也不启动第二个 client。仅读取 manager.sqlite 中已上报的身份；身份缺失或匹配不唯一时报错，不退回旧 config 身份。

start/stop 返回 command_state=accepted 和平台 control 回执；顶层 state 是提交前最后一次心跳的实际状态，不代表已执行。用 client fuzz status / client retest status 查询 observed、pending、online 和 last_heartbeat_at，等待心跳确认。fuzz 与复测分别控制，daemon 保持运行；client stop 则请求停止全部执行会话，daemon 保持在线。fuzz-start 的配置由 AFX 决定，重启 fuzz 不承诺恢复原 run。平台工作负载协议只支持 start/stop，不提供 pause/resume。

MCP 使用 afxx_client(action="fuzz-start|fuzz-stop|retest-start|retest-stop", request_id=<本机操作ID>)；先查询 operation_status 获取平台回执，再用对应的 fuzz-status/retest-status 查询实际状态。两个状态查询不传 request_id。

### deploy/replay 结构化查询

afxx_deploy、afxx_replay 均支持 action="submit|list|status"，默认 submit，保留原提交行为。list 传 request_id；status 传 request_id，可选 run（默认最新）和 full。查询不接受 source/seed/dump 等提交参数；list 不接受 run/full。查询与 CLI 共用实现，不提交新任务，不产生异步操作回执。

deploy 等待仍用 afxx_deploy_wait。afxx_job_status 保留为底层执行 ID 和旧调用的兼容入口，修复组查询优先使用上述工具。

部署可用 `afxx deploy --force` 强制重新上传、同步源码并构建安装；`afxx deploy --clean` 删除远端源码目录的 `build/` 后重新构建安装（源码一致时仍可复用同步）。两者可组合，并保留 `--request-id` 分组。只删除受管源码目录下的 `build/`，拒绝符号链接。MCP `afxx_deploy(action="submit", force=True, clean=True)` 等价。deploy 成功或失败后在 `job.log` 输出远端阶段耗时及总耗时，明细在 `timing.json`；不含本地快照和上传时间。

### 切换客户端执行环境

`client restart` 及部署后恢复会先确认旧客户端停机，再通过 AFX `env replace-local` 替换当前配置的 Python/CANN 环境，启动后核对注册值。旧路径不会拼接到新环境中；客户端身份、历史和 fuzz/retest 持久化开关由 AFX 保留。需要 AFX 0.13.3 或更新版本；残留执行进程导致的 `environment_in_use` 会直接报错。
