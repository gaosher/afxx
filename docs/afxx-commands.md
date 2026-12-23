# afxx 命令参考

平台 API 覆盖程度、结构化 MCP 工具及待补接口见[实现对照表](PLATFORM_API_MAPPING.md)。

所有命令以 `afxx` 开头，参数放在子命令之后：

```bash
afxx env init --config /path/config.yaml
```

- 本文的"必填"仅指**命令行参数**。远端地址、源码路径、构建并行度等来自配置文件，见 [配置说明](CONFIGURATION.md)。
- 具体命令的帮助：`afxx <命令> --help`。

## 目录

1. [命令速查](#1-命令速查)
2. [典型流程](#2-典型流程)
3. [通用参数](#3-通用参数)
4. [ID 类型对照](#4-id-类型对照)
5. [配置与诊断](#5-配置与诊断)
6. [环境管理](#6-环境管理)
7. [部署与复跑](#7-部署与复跑)
8. [状态与证据](#8-状态与证据)
9. [平台问题与执行查询](#9-平台问题与执行查询)
10. [dry-run 说明](#10-dry-run-说明)
11. [MCP 调用](#11-mcp-调用)

---

## 1. 命令速查

按一级命令（`afxx` 后的第一个词）分成若干子表。带二级命令的，二级命令紧跟其后，如 `afxx env init`。

### 无二级命令

直接使用，如 `afxx deploy`。

| 命令 | 作用 | 执行方式 |
| --- | --- | --- |
| `help` | 查看顶层命令 | 本地 |
| `doctor` | 检查配置、本地工具、npussh 登录 | 本地检查 |
| `deploy` | 同步源码，构建并安装 AF | 默认跟随日志，可 `--detach` |
| `replay` | 通过 afx replay 复跑 seed | 异步，每次返回 workflow_id/run |
| `env status` | 查询环境任务及等待变化 | 查询 |

### `config`

| 二级命令 | 作用 | 执行方式 |
| --- | --- | --- |
| `init` | 生成带注释的 YAML 配置 | 本地写文件 |

### `env`

| 二级命令 | 作用 | 执行方式 |
| --- | --- | --- |
| `init` | 准备 Python、CANN、venv 和平台凭据 | 跟随日志，可 `--detach` |
| `update` | 显式更新环境组件或查询版本 | 跟随日志，可 `--detach` |
| `check` | 检查远端环境及 Python 依赖 | 同步返回结果，不创建任务或 ID |

### `replay evidence`

| 二级命令 | 作用 | 执行方式 |
| --- | --- | --- |
| `list` | 列出 replay 的远端证据文件 | 查询 |
| `read` | 读取单个远端证据文件 | 查询 |

### `issue`

| 二级命令 | 作用 |
| --- | --- |
| `list` / `cases` | 筛选问题 / 查询关联用例 |
| `claim` / `renew` / `release` | 领取、续租或释放问题 |
| `preview` / `detail` | 失败摘要和 seed / 问题详情及历史轮次 |
| `submit-summary` | 提交人工检视后的总结 |

### `verify`

| 二级命令 | 作用 |
| --- | --- |
| `submit` | 采集 NPU 当前安装包身份，本机向平台提交验证 |
| `status` | 单次查询验证及关联回归状态、计数和非 pass seed |
| `wait` | 每 120 秒阻塞查询，不续租；skip 不提前返回 |
| `tasks` | 查询指定轮次任务，支持过滤、分页和按需展开 |

旧 issue verify/status/verify-check/wait/wait-for-verify 已移除，不保留别名；回归候选预览入口也已移除。

### `execution`

| 二级命令 | 作用 | 执行方式 |
| --- | --- | --- |
| `show` | 查看平台执行详情、Shape 和日志 | 只读 |

## 2. 典型流程

> 示意，按需取舍。

```text
首次准备：config init → 编辑配置 → doctor → env init（成功）→ env check（同步结果）
独立复测：deploy → status（成功）→ replay → replay status（查询诊断结果）；replay 本身不依赖 deploy
平台修复：issue claim → 复现/修改 → deploy → status（成功）
        → verify submit → verify status（验证和关联回归通过）
        → 生成 summary.yaml → 人工检视 → issue submit-summary
```

## 3. 通用参数

| 参数 | 适用命令 | 说明 |
| --- | --- | --- |
| `-h` / `--help` | 所有命令及命令分组 | 显示帮助；不读取配置，不连接远端 |
| `--config PATH` | 除 `help`、`config init` 外的业务命令 | 默认 `~/.config/afxx/config.yaml`。仅使用显式指定或默认路径，**不会**查找工作目录或配置环境变量 |
| `--workflow-id ID` | `deploy`、`replay`、`deploy status`、`replay evidence list/fetch` | 见下方规则 |
| `--request-key KEY` | `issue claim/release/submit-summary` | 可选；claim 默认生成随机键，其他操作按上下文生成稳定键，重试沿用原键 |
| `--dry-run` | `env init/update`、`deploy`、`replay`、`doctor` | 默认关闭；跳过远端连接，见 [第 10 节](#10-dry-run-说明) |
| `--detach` | `env init`、`env update`、`deploy` | 默认关闭（CLI 跟随日志直到结束）。开启后提交即返回，用对应的 `env status` / `deploy status` 查询。MCP 下自动开启 |
| `verify submit` | `--issue-id ID` | 采集当前安装的包；同 issue/租约/包复用回执，包变化生成新验证，不选择历史部署 |

**`--workflow-id` 规则**

- 格式：1–128 位字母、数字、`_`、`.`、`-`。
- deploy/replay 省略时自动生成新分组；查询命令需指定已有 ID。
- 修改源码或配置后继续使用同一 workflow_id，每次 deploy/replay 提交新增 run。
- 断线先查询原分组或操作回执，不盲目重新提交。

## 4. ID 类型对照

AFXX 不再接受旧的 `request_id` / `--request-id`：修复分组改用 `workflow_id` / `--workflow-id`，MCP 操作回执改用 `operation_id`，底层执行查询改用 `job_id` / `--job-id`，领取请求改用 `request_key` / `--request-key`。更新调用方后重启 MCP 服务以刷新工具参数。历史分组和回执目录不搬迁，旧记录仍可读取；查询旧 MCP 回执时，将原返回的 `request_id` 值作为 `operation_id`，不要使用旧的目录哈希字段。AFX 自身协议中的 `request_id` 保持不变。

四类 ID 容易混淆，不可互换：

| ID | 示例 / 格式 | 用在哪里 |
| --- | --- | --- |
| 平台问题 ID | `F152` | `issue *` 命令的 `--issue-id` |
| AFXX job ID | 1–128 位字母、数字、下划线、点或连字符（排除 .、..、requests） | status 的 `--job-id` 或旧 verify 兼容入口；deploy/replay 使用 workflow_id/run |
| AFX attempt ID | AFX 单次执行 ID | `replay status --attempt` |
| 平台 exec UUID | 平台返回的 exec_uuid，未必为标准 UUID；8–64 位字母、数字、`_`、`-` | `case execution --exec-uuid`（不接受数字 exec_id 或 AFXX job ID） |

`--job-id` 引用哪类 job：

| 命令 | `--job-id` 指向 |
| --- | --- |
| `replay` | 不引用 job，使用流程 workflow_id |
| `verify submit` | `--issue-id ID` | 采集当前安装的包；同 issue/租约/包复用回执，包变化生成新验证，不选择历史部署 |
| `replay status --attempt` | **replay** job |
| `replay evidence list/fetch` | replay 的 workflow_id/run |

---

## 5. 配置与诊断

### `config init`

生成带注释的 YAML 配置。

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `--source PATH` | 是 | 本地源码目录 |
| `--output PATH` | 否 | 默认 `~/.config/afxx/config.yaml` |

- 不覆盖已有文件。
- 不接受 `--config`。

### `doctor`

检查配置、本地工具与 npussh 登录。

- 正常模式：查询登录服务。
- `--dry-run`：跳过连接工具及登录检查，仍检查 Git。

## 6. 环境管理

| 命令 | 作用 | 约束 |
| --- | --- | --- |
| `env init` | 准备 Python、CANN、venv、TF 独立环境和平台凭据 | 目标 venv 必须不存在。已配置 platform 时，非交互调用需提前准备好本地 token |
| `env update` | 更新显式指定的组件；未指定组件时报错 | `--afx VERSION/latest`、`--triton-ascend VERSION/latest`、`--torch-npu YYYYMMDD/latest`、`--torch VERSION`、`--cann YYYYMMDD/latest`、`--ops`、`--save-config`；afx、triton-ascend、torch-npu、cann 省略值默认 latest；torch 必须带确切版本，变更时必须配 torch-npu；ops 必须配 cann |
| `env check` | 检查远端环境及 Python 依赖 | 同步返回检查结果，不创建任务/ID，不支持 --dry-run 或 --detach |

`env init` / `env update` 默认跟随日志，可用 `--detach` 提交即返回。update 读取实际环境和已有清单，版本漂移只记录；Python 更新先建立实际环境的回滚基线，不能恢复时在安装前报错。占用全部属于同一 AFX client 时交互确认关闭，非交互使用 --stop-client 授权；成功或回滚至 ready 后恢复 daemon，其他进程占用仍拒绝。必须指定至少一个组件，默认不改写配置。`--save-config` 在成功后回写实际版本，保留注释；异步任务在后续 status 查询终态时回写，配置被编辑则拒绝覆盖。CANN 默认仅 Toolkit，带 --ops 时使用同批次 OPS。Python 失败尝试回滚；CANN 安装开始后失败需检查现场恢复。详见 [更新规则](CONFIGURATION.md#初始化和更新环境)。

有 Autofuse 安装登记时，Python 更新及回滚校验检查实际加载的 pyautofuse、编译 adapter 和 codegen，核对加载目录并记录哈希。该校验与部署开关 `build.enable_mlir` 无关。

## 7. 部署与复跑

复现时可使用 `afxx replay --seed <seed> --backend <backend> --dump --no-upload`，任务进入 client 共享复测队列，结果单独保存在 NPU 的 `workflow-state/<workflow_id>/replay/run-N/results.sqlite`。MCP 提交时同样通过 `backends` 指定后端，并设置 `dump=true, no_upload=true`。dump 由本次提交参数控制，默认关闭。

### `deploy`

默认跟随远端日志直到终态，日志写入 stderr，stdout 返回 JSON 结果；部署失败返回对应错误码。`--detach` 提交即返回，MCP 自动启用。`Ctrl+C` 只停止查看，不停止远端任务；连接中断后可通过 `deploy status` 继续查询。

部署包含环境检查、源码同步、编包安装和安装后验证：

1. 采集远端环境并检查构建依赖；编译前不导入 torch、torch_npu 或 AFX，避免旧 AF 库损坏阻止重新部署。
2. 冻结本地源码快照，通过 npursync 同步到专用远端源码目录。包含未提交修改和未忽略的新文件，排除凭据、agent 私有配置、构建目录及依赖缓存。远端源码以快照为准，补齐缺失文件、覆盖修改并删除多余源码；排除的构建产物和缓存保留。同步后校验文件集合及内容。
3. 执行 `bash build.sh --pkg -j <并行度>`，启用 MLIR 时追加 `--enable-mlir`。优先使用 `build.jobs`；未配置时按远端有效 CPU 核数计算，最多 32，探测失败回退到 8。源码和构建目录在远端复用。
4. 检查目标库占用，校验并安装 AF run 包，再检查 torch、torch_npu 和 AFX 导入。确认实际加载的 pyautofuse、adapter、codegen 位于目标安装目录，并且哈希与本轮产物一致。仅启用 `build.enable_mlir` 的源码部署在安装、复用和客户端恢复核验时额外检查编译接口和已加载 codegen 的 `RunMlirCodegen` 导出符号（需要 `nm`）。CI 包（含 `env sync`）只做通用安装核验，不受本地 MLIR 构建开关影响。安装后检查失败仍判定部署失败。


源码复用先比较本次冻结快照与远端受管理工作区的文件集合、SHA-256、权限和软链接目标，构建目录等既有排除项不参与比较。不以 Git HEAD 或版本号判断。匹配时只上传源码清单和任务元数据（共用执行代码不存在时另行上传），不上传源码，也不在远端复制 snapshot；执行阶段拿到部署源码锁后重新检查，仍匹配则直接复用，变化则报 `SOURCE_CHANGED` 并停止，不覆盖源码或继续构建。此时重新提交 deploy 创建新轮次；`--force` 仍上传快照并同步。`source_sync.state` 为 `reused` 或 `synced`。

源码不一致时先上传任务元数据，再用 rsync 增量上传本轮 snapshot：接收端持有同一源码锁，通过 `--copy-dest` 以受管理的远端源码为基准，相同文件在远端复制、修改文件传输差异数据；不使用硬链接，不修改正在构建的工作区。没有可用基准（首次部署）或指定 `--force` 时不使用 copy-dest。snapshot 仍是独立完整快照，同步到工作区前按本轮清单校验；`--delete` 清除上传重试中快照的多余文件。

安装复用要求当前成功部署记录完整且未变化、源码快照哈希及 build/runtime/python_env 配置指纹一致，并在目标 Python/CANN 环境重新探测 pyautofuse、adapter、codegen 的路径和哈希。全部匹配才跳过编包和安装；通常不操作客户端，但历史记录为 restore_failed 时执行下述恢复核验。返回 `installation_state=reused` 和 `reused_from`（原部署报告路径）。源码位置与 workflow_id 不参与构建指纹。旧版本记录没有指纹、身份证据缺失或不一致时照常部署，不凭版本号猜测对应关系。复用仍生成新轮次，保留原安装时间和包来源；它确认磁盘安装包身份，不代表当前所有 worker 的执行环境已经验证。


| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `--issue-id ID` | 否 | 关联已领取的问题，并在部署期间自动续租。**不会**提交 verify |

### `replay`

AFXX 使用 AFX 0.13.4+ 的 `afx replay <seed...>`，一次提交整批 seed × 后端到 client 共享复测队列，不依赖活动 fuzz run 或本机 seed 历史。设备和并发由 client 调度。 每次 AFXX 提交新建 run，返回 workflow_id/run；不需要部署记录。

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `--workflow-id ID` | 否 | 流程分组，省略生成新分组；同一 ID 多次提交自动递增 run，不去重 |
| `--seed SEED` | 与 `--seeds-file` 二选一 | 单个 nnsmith seed |
| `--seeds-file PATH` | 与 `--seed` 二选一 | 本地 seed 文件，每行一个；启用批量复跑 |
| `--dump` | 否 | 传入 AFX 逐任务 dump；通过 replay evidence list/fetch 读取产物 |

历史查询：

- `replay list --workflow-id ID`：仅列出各轮 run、created_at、state、total、collected；total 尚未知时为 null。用 replay status 查看某轮的状态计数、seed 列表和 dump 概况。
- `replay status --workflow-id ID [--run N] [--full]`：默认最新一次，返回流程状态、AFX 原始状态计数和 dump 概况；--full 返回完整结果和环境，不自动下载文件。

replay status 默认还返回去重排序的 failed_seeds 和 skipped_seeds：前者来自 AFX task failed、attempt fail/error/unsupported 或 shape correctness fail/error；后者仅来自 task cancelled 且 reason=no_autofuse_coverage。其他取消、运行中或缺失结果不据此归类。多后端结果不同时同一 seed 可出现在两个列表中；列表只包含 seed，不展开单例诊断。--full 保留完整记录。

历史索引在 local.state_dir/replay-groups/；保留该目录才能跨 CLI/MCP 查询相同流程。断线后先查询，重复 replay 会再执行一次。

## 8. 状态与证据

### `env status`

环境初始化/更新使用 `env status --job-id ENV-...`，仅接受 ENV-INIT-/ENV-UPDATE- 任务 ID。部署、测试、复跑分别使用 `deploy status`、`test status`、`replay status`，按 workflow_id/run 查询。全局 `afxx status` 和 `afxx job status` 已移除，不保留别名。

| 用法 | 额外参数 | 返回 |
| --- | --- | --- |
| `env status --job-id ID` | 无 | 环境任务概要及状态游标 |
| `env status --job-id ID --wait` | `--since CURSOR`：上次状态游标；`--timeout SECONDS`：默认 30，范围 (0, 50] | 状态变化、终态或简短超时回执 |

`--since`、`--timeout` 只能与 `--wait` 一起使用；不传 since 时，以首次查询为基线等待下一次变化，已到终态则直接返回。init 成功后，查询也会完成凭据同步，用于 detach / MCP 或中断日志跟随后的恢复。环境查询不接受 attempt/fields。

`replay status --workflow-id ID [--run N] --attempt AID [--fields metadata.graph,shape_results]` 读取本轮单次执行，固定解析后的 run，不下载证据。--attempt 与 --full 互斥，--fields 必须搭配 --attempt。MCP 使用 `afxx_replay(action="status", workflow_id=ID, run=N, attempt=AID, fields=[...])`；环境查询使用 `afxx_run(command="env status", arguments=["--job-id", ID])`。底层任务查询函数仅在内部复用，不公开 MCP job 查询工具。

### `replay evidence list`

按目录浏览 replay 的远端证据，默认展开证据根目录的一层。

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `--workflow-id ID` | 是 | replay 流程 ID |
| `--run N` | 否 | 轮次，省略为最新一次；翻页时固定返回的 run |
| `--path PATH` | 否 | 展开指定远端证据目录的一层 |
| `--offset N` | 否 | 默认 0；仅 --full 使用返回的 next_offset 翻页 |
| `--full` | 否 | 返回原始文件详情及关联；path 限定该目录下的文件 |

终端显示目录树；重定向和 MCP 返回结构化 directories，每组包含根路径 path 和 entries。文件仅列 name、type、size_bytes，子目录列 name、type、file_count（递归统计可下载文件）。根路径与条目名称拼接后可继续 list 或整目录 fetch。

默认隐藏锁文件、空日志及不支持的类型，不读取内容；当前层一次返回，子目录折叠，不返回 next_offset。`--full` 每页最多 32 个文件，保留 path、size_bytes、kind，以及不可下载时的 reason。文件通过 association_refs 引用本页去重后的 associations（task/attempt、seed、backend、关联依据及非空 shape_indices）；保留非空 failures、errors、manifests 和 dump_enabled。省略可推导的状态、计数和空字段。只按 manifest/diagnostics 判断归属，不凭目录名猜测。

优先在任务终态浏览，避免新增文件改变排序。目录计数需要扫描该轮证据文件的元数据。不存在的分组/轮次、配置冲突和 dry-run 均不会发起证据读取。

### `replay evidence fetch`

下载所选远端证据文件或目录，目录递归保留相对结构；替代原 `read` 命令。

| 参数 | 必填 | 说明 |
| --- | --- | --- |
| `--workflow-id ID` | 是 | replay 流程 ID |
| `--run N` | 否 | 轮次，省略为最新一次；返回解析后的 run |
| `--path PATH` | 是 | 证据范围内的远端文件或目录绝对路径 |
| `--max-bytes N` | 否 | 下载前检查总大小，默认 536870912（512 MiB） |
| `--max-files N` | 否 | 下载前检查文件数，默认 10000 |

默认缓存为 `/tmp/afxx-evidence/<workflow_id>/run-<N>/<来源标识>/`。返回 local_path、manifest_path、file_count、total_bytes、skipped_count 和 reused；详细来源、SHA256、用例关联及跳过原因存入本地 evidence.json。远端来源独立隔离，校验一致时复用缓存，被系统清理后重新下载。

list 默认只展示文本和张量证据；fetch 使用相同规则，支持 `.npz/.npy/.pt/.pth`，排除与 TXT 重复的 `.pbtxt`，不下载凭据、符号链接、锁文件、空日志和不支持的二进制。`list --full` 保留排除项并标注 reason。文本按 UTF-8 校验，张量按原始字节下载。超限返回 EVIDENCE_LIMIT_EXCEEDED 及数量/大小；缩小选择范围或显式提高上限，不自动截断下载。传输后校验 SHA256，变化或不完整时不发布缓存。

下载后使用本地工具搜索、按行读取或加载张量；不默认下载整个共享 dump。

## 9. 平台问题与执行查询

- 所有 `issue *`、`case execution` 命令都支持 `--config`。
- verify submit 仅需 `--issue-id`，内部按 issue、租约和当前包身份保存回执；claim/release/submit-summary 使用可选的 `--request-key`，默认自动生成，旧参数不再接受。
- `verify submit` 连接 NPU 采集包身份，本机提交平台请求；其余命令由本地处理，按需访问平台。`issue preview --full` 读取本地领取回执。
- preview、renew、submit-summary 需要本地领取记录；verify submit 需要已领取问题。detail、verify status/wait 和 case execution 不要求先领取。

### 领取与续租

| 命令 | 必填参数 | 可选参数与说明 |
| --- | --- | --- |
| `issue claim` | `--issue-id ID` | 必须明确指定问题。自动生成的 request-key 会在请求前输出，**重试需保留** |
| `issue renew` | `--issue-id ID` | 使用本地保存的领取上下文 |

### 查看信息（只读）

| 命令 | 必填参数 | 可选参数与说明 |
| --- | --- | --- |
| `issue preview` | `--issue-id ID` | 查看受影响用例、失败摘要和 seed。`--full`：返回完整领取复现信息和相关知识。**这不是回归候选集** |
| `issue detail` | `--issue-id ID [--full]` | 默认问题概况、领取信息、当前轮次编号；--full 返回平台完整详情 |
| `case execution` | `--exec-uuid UUID` | 默认返回执行摘要及最多 50 个 Shape；--full 返回完整平台响应（含 IR 和日志） |

### 验证与回归

| 命令 | 必填参数 | 可选参数与说明 |
| --- | --- | --- |
| `verify submit` | `--issue-id ID` | 采集当前安装的包；同 issue/租约/包复用回执，包变化生成新验证，不选择历史部署 |
| `verify status` | `--issue-id ID`、`--round-no N` | 查询一次；`round-no` 使用 `verify submit` 的返回值 |
| `verify wait` | `--issue-id ID`、`--round-no N` | 每 120 秒查询，不续租；默认持续等待，`--timeout SECONDS` 可设总时限 |

验证通过后的回归由平台安排，没有单独的 AFXX regression run 命令。

### 提交总结

| 命令 | 必填参数 | 说明 |
| --- | --- | --- |
| `issue submit-summary` | `--issue-id ID`、`--summary-file PATH`；可选 `--request-key ID` | `--summary-file` 为本地 YAML，建议按 [证据链模板](../skills/afx-issue-summary/assets/summary.yaml) 填写。这是**平台写操作**，不是生成本地总结；修复流程不会自动提交，需人工检视后执行 |

权限、租约及总结格式见 [Agent 调用约定](AGENT_USAGE.md)。

release 与 submit-summary 默认按操作、平台、issue、租约及内容生成稳定 key；相同输入重试复用 key，可用 `--request-key` 覆盖。同一手动 key 对应不同内容时返回 REQUEST_CONFLICT。MCP release 使用 `afxx_issue(action="release", issue_id=..., request_key=...)`；总结使用 `afxx_run(command="issue submit-summary", arguments=[...], request_key=...)`。两者均可省略 request_key，不接受 workflow_id，也不经过 NPU。

## 10. dry-run 说明

适用命令：`env init/update`、`deploy`、`replay`、`doctor`。

| 命令类型 | dry-run 行为 |
| --- | --- |
| 任务命令（env / deploy / replay） | 跳过远端连接，仍生成本地配置、脚本和请求记录；`deploy` 还会生成源码快照。本地目录见响应中的 `local` |
| `doctor` | 只做本地检查 |

注意：

- dry-run 成功只代表**本地准备完成**，不证明远端环境可用或编译成功。
- 正式执行时去掉 `--dry-run`，正式提交创建新的 run，不使用 dry-run 的执行 job。
- dry-run 不会输入或同步 token。

## 11. MCP 调用

MCP 与 CLI 共用命令实现。优先使用结构化工具，不需要拼命令参数：

| 工具 | 主要参数 |
| --- | --- |
| afxx_deploy | workflow_id、dry_run |
| afxx_test_wait | workflow_id、operation_id，选填 run、timeout、blocking、wait_timeout |
| afxx_deploy_wait | workflow_id、operation_id，选填 run、timeout、blocking、wait_timeout |
| afxx_replay | workflow_id、seed / seeds_file（二选一）、backends、dump |
| afxx_client | action=status/start/stop/restart、operation_id（变更操作必填）、timeout |
| afxx_issue | action=claim/preview/release、issue_id（必填）；其余参数按 action 校验 |
| afxx_verify | action=submit/status/wait、issue_id；其他参数按 action 校验 |
| afxx_operation_status | operation_id（本机调用记录，不需要 config） |

业务工具均支持可选的 config。其余操作可用 `afxx_run(command, arguments, config, workflow_id, operation_id, request_key)`；arguments 是 CLI 参数数组，不经 shell。`afxx_help` 提供 CLI 帮助。

业务工具的 `content.text` 仅返回调用结果、顶层 state 和错误摘要（错误消息最多 240 字符，截断时注明）；完整 JSON 只保存在 `structuredContent`，包括 `--full` 的查询结果，不再重复输出两份。调用成功不代表任务完成或用例通过，agent 应读取结构化状态、计数和查询标识。`afxx_help` 仍返回帮助文本。仅消费文本结果的 MCP 客户端应改用 CLI 获取完整 JSON。

### 统一业务摘要与只读查询

`deploy` 的提交/status/wait、`replay` 的提交/status、`verify` 的 submit/status/wait、环境任务提交及 `env status`、MCP operation 回执新增顶层 `summary` 和 `next_query`。原始 `data`、`ok` 和三种 ID 保留；完整诊断仍按原来的 `--full` 获取。CLI、MCP 和等待器共用状态转换，不能将 `ok=true` 或 operation 的 `completed` 当作业务通过。

`summary` 包含 `phase`、`outcome`、`terminal`、`reason`。outcome 为 pending/running/passed/failed/blocked/unknown；terminal 仅说明当前业务任务是否结束。验证提前发现失败可为 failed 且 terminal=false。部署安装已验证但 client 恢复失败为 blocked、phase=restore_client；查询失败或缺少业务结果为 unknown。回归尚待生成时仍为 running。replay 采集完成不构成精度通过证明：有失败结果为 failed，否则保留 unknown，结合原始计数和单例结果诊断。

`next_query` 为只读查询描述，或信息不足时为 null：

```json
{"command":"deploy status","arguments":{"workflow_id":"F001","run":2}}
```

MCP 调用仍 pending 时返回 `{"tool":"afxx_operation_status","arguments":{"operation_id":"..."}}`。只有仍在等待调用结果时才继续查询该回执；completed 或 worker 无法确认存活（unknown）时，不再回指同一 operation。根据已知 ID 转向业务状态；缺少定位信息时 next_query=null，需结合原始错误和日志排查，不能据此认为成功。
正常成功终态、dry-run 和 replay 采集完成均返回 next_query=null；replay 的采集完成仍不等于用例通过。客户端 start/restart 返回 daemon_running=true 且 idle/running 时表示启用完成，不再轮询回执。失败的 deploy/replay/test 可指向完整状态诊断；安装恢复失败指向 client status；verify 失败指向 non_pass 查询。
CLI 保留 command 和命名 arguments；MCP 统一返回 tool 和可直接调用的 arguments，优先使用 afxx_deploy/afxx_replay/afxx_verify/afxx_client，没有对应结构化工具时使用 afxx_run（arguments 为 CLI token 列表）。显式 config 保留，run/round 使用已返回编号，不猜最新轮次。next_query 只提供只读指引，不会自动执行，也不指定轮询频率。

### 配置冲突

工具 config 和 arguments 中的 `--config PATH` / `--config=PATH` 同时出现时，展开为绝对路径后必须一致；不同则返回 CONFIG_CONFLICT，不执行 CLI。同一路径会去重。显式配置覆盖 MCP 服务 `--config`，服务配置仅作为默认值；都未设置时使用 `~/.config/afxx/config.yaml`。`config init` 仅通过 CLI 执行，不在 `afxx_run` 允许命令中；`afxx_help(command="config init")` 仍可查看帮助。

### 长调用和查询

`deploy` 使用 `workflow_id`，`verify submit` 使用 `issue_id`；两者自动生成独立的 `operation_id`。`env init/update` 自动分配操作回执和远端 job ID，不接受手工指定 ID。`client` 变更操作及 `verify wait` 使用 `operation_id` 作为本机调用去重键；`deploy wait` 同时使用 `workflow_id` 和 `operation_id`。调用 `afxx_operation_status(operation_id=...)` 查询返回的回执；平台幂等键仍为 `request_key`。
```text
afxx_client({"action":"restart","operation_id":"F152-restart-1","config":"/absolute/task.yaml"})
afxx_operation_status({"operation_id":"F152-restart-1"})
# completed 后检查 data.result.ok=true 且 data.result.data.state=running

afxx_verify({"action":"submit","issue_id":"F152",
                   "workflow_id":"repair-F152","config":"/absolute/task.yaml"})
afxx_operation_status({"operation_id":"<返回的本机回执ID>"})
# 从 data.result 取得 CLI 的轮次回执，再查询 afxx_verify(action="status")
```

调用记录返回 data.operation_id、command、state 和 log（full=True 时含 config）；pending 表示本地 worker 仍可确认存在，completed 表示 CLI 已退出（包括错误），data.result 默认是结果摘要，full=True 返回原始 CLI JSON。顶层 ok=true 只表示记录查询成功；必须检查 data.result.ok/error。worker 消失且无结果时返回 unknown，先读日志、查询远端状态，不自动重跑。OPERATION_NOT_FOUND 表示此本机/账号没有该记录。

本机记录位于 `~/.local/state/afxx/mcp-operations/<sha256(operation_id)>/`：request.json 保存调用参数、配置哈希和 worker PID，result.json 保存 CLI 回执，stderr.log 保存诊断。重复同一 operation_id 和输入返回原记录；不同命令、参数、配置内容或工作目录返回 REQUEST_CONFLICT。启动前配置文件内容变化返回 CONFIG_CHANGED，不执行 CLI。

MCP 断开、取消提交响应的等待或服务退出，不会停止已启动的长调用；用返回的 operation_id 重连查询。同一台机器、同一账号下可恢复，删除记录后不能再恢复查询；无法确认远端状态时不要换键重试。这里不提供通用 cancel：停止 client/fuzz 应调用相应 CLI/MCP 接口。同步只读查询取消会结束本地查询，不代表取消远端任务。

replay 不创建调用回执，直接返回 workflow_id/run，用 replay status 查询。

completed 不代表 deploy/env 的远端 job 完成或 verify 通过：读取顶层 summary，并按 next_query 查询，无需自行从嵌套回执拼接标识。MCP 仍为 env init/update 注入 --detach；结构化工具不自动串联 restart 和 verify，顺序由 skill 控制。

## MCP 服务

`afxx mcp [--config PATH]` 启动 stdio MCP 服务，由 MCP 客户端管理进程。该命令不输出普通 CLI 的 JSON 响应，不触发 NPU 操作；`afxx mcp --help` 查看参数。

## 安装本地 skills

```bash
afxx skills install
afxx skills install --agent claude-code
afxx skills install --agent opencode
```

随 wheel 提供 afx-issue-repair 和 afx-issue-summary；功能、精度和性能指导随 repair 的 references 安装，省略 `--agent`（或指定 `codex`）时安装到 `~/.agents/skills/`，Claude Code 到 `~/.claude/skills/`，OpenCode 到 `${XDG_CONFIG_HOME:-~/.config}/opencode/skills/`。三者共用 Skill 正文，非 Codex 目标不安装 `agents/openai.yaml`。命令独立于工作流配置和远端连接，返回统一 JSON，包含每个 skill 的路径和 reused 状态。相同内容重复安装会跳过；已有内容不同或目标为符号链接时返回 SKILL_CONFLICT，并保留已有文件。更新默认位置时使用 `afxx skills upgrade`，其他目标使用 `afxx skills upgrade --agent <claude-code|opencode>`，默认不保留旧目录，追加 `--backup` 时保留备份；更新失败时恢复旧目录，不修改其他安装目标。

## Client 生命周期

```bash
afxx client status --config "$TASK_CONFIG"
afxx client start --config "$TASK_CONFIG"
afxx client stop --config "$TASK_CONFIG" --timeout 300
afxx client shutdown --config "$TASK_CONFIG" --timeout 300
afxx client restart --config "$TASK_CONFIG" --timeout 300
```

四个接口不创建 workflow job，按远端当前用户的存活 client 选择目标。只有一个时使用其实际 home；daemon 与对应 supervisor 算一个 client，两个独立 daemon 即使 home 相同也算冲突。多个存活 client 时包括 status 在内均返回 PLATFORM_CLIENT_CONFLICT。无法识别 home 或发现旧版常驻 client 时返回 PLATFORM_CLIENT_UNTRACKED，不猜测目标、不强杀进程。

没有存活 client 时：status/stop/shutdown 返回 stopped、daemon_running=false、home=null；restart 返回 PLATFORM_CLIENT_NOT_RUNNING。只有 start 使用 AFX 当前 data_home（AUTOFUSEX_HOME → active-home.json → 系统默认目录）启动。已有目录沿用 AFX 保存的身份、平台地址、设备和凭据，不与 workflow 配置比较。首次创建才使用 platform.client_token_file 等配置。

status 不启动 daemon、不加载 CANN、不读取平台 token；retest_readiness 当前固定为 not_checked。start 默认只启动 daemon。stop 仍调用 `afx stop` 停止会话、保留 daemon。

start（无存活 daemon）、restart 及部署后恢复通过 `afx env replace-local` 注册当前配置的 Python/CANN 环境。restart 先停止会话，等待 daemon/supervisor 退出，再替换 local 并启动；原来 idle 的客户端保持 idle，原来 running 的会话重新启动。环境从干净的受管理变量集合生成，不拼接旧 CANN/Python 路径；启动后复查 Python、env 和 revision。AFX 保留客户端身份、历史、上传进度及持久化 fuzz/retest 开关，AFXX 不重新创建 client home 或覆盖这些开关。AFX 若返回 environment_in_use，保留错误并停止恢复，不强杀残留进程。

需要支持 `env replace-local` 的 AFX 版本（0.13.3 起）；旧版本不会通过直接写数据库回退。部署安装失败且未修改包时，恢复原先记录的 Python/env；安装成功后使用新环境并核验实际 AF 包。

--timeout 范围为 (0,3600] 秒，默认 300，控制等待期限；SSH、准备和单次 AFX 请求另有开销。中断本地命令不意味着远端已取消，先查询 status。MCP 使用同名 `client status/start/stop/restart`，参数与 CLI 一致。

平台派发、runner 环境和结果身份问题仍待定位；这些接口只管理生命周期，不保证复测已领取或使用了正确候选包。默认 replay 使用 AFX 队列入口；--no-upload 也复用 client 共享复测队列。

### 平台查询与释放租约

这些命令在本机使用配置中的平台地址和 `platform.token_file`，不依赖 NPU 登录、远端 AFX 或已领取的 issue（释放除外）。CLI 和 MCP 共用实现，保留统一 JSON 成功/错误返回。

| CLI | 结构化 MCP 工具 | 平台接口 |
| --- | --- | --- |
| `afxx issue release --issue-id F152 [--request-key release-F152-1]` | `afxx_issue(action="release", issue_id, request_key)` | `POST /api/issues/{issue_id}/release` |
| `afxx case spec --case-key <seed>` | `afxx_case(action="spec", case_key=...)` | `GET /api/cases/{case_key}/spec` |
| `afxx case history --case-key <seed> --limit 50` | `afxx_case(action="history", case_key=..., limit=50, after=None)` | `GET /api/cases/{case_key}/history` |
| `afxx case execution --exec-uuid <uuid>` | `afxx_case_execution(exec_uuid=...)` | `GET /api/executions/{exec_uuid}` |
| `afxx retest list [--full]` | `afxx_run(command="retest list")` | `GET /api/retests` |

所有入口支持可选配置路径：CLI `--config`，MCP `config`。通用 MCP `afxx_run` 也支持这些命令。

- `issue release` 释放本地领取记录对应的租约，不取消远端 job 或平台复测。平台确认后标记本地租约已释放，后续 preview/renew 不再使用它。网络异常使用同一 `request-key` 重试；本地保留请求与成功回执，不会重复释放。重新领取后默认生成新的 request-key；手动覆盖时需换新 key，旧请求不能释放新租约。平台决定释放后的 issue 状态，不保证所有状态都回到 open。
- `case spec` 返回保存的图元数据（节点、shape variants、weights 等），不是一次执行的结果；`{}` 表示没有保存 spec。不存在的 case 保留平台错误。
- `case history` 返回 `case`、`executions`、`total`、`next_cursor`，按执行 ID 倒序。将 `next_cursor` 作为下一次 `--after`，为 null 时结束。`limit` 为 1–200，默认 10。`--full` 可查看 `stale_graph`、`case_revision` 和 `is_head`，避免把旧图执行误认为当前图结果；具体日志使用 `case execution --exec-uuid ...`。
- `retest list` 默认返回批次身份（`kind`、`batch`、`requested_by`、`created_at`、`issue_id`、`round_no`、`round_kind`）和平台任务计数（`tasks`、`running`、`passed`、`failed`、`skipped`、`invalid`、`unknown`、`cancelled`），只保留平台实际提供的字段，不推导状态。`running` 包含 pending/leased 任务。
- `--full` 原样返回平台完整列表，包括参与人、分配汇总、环境等待计数及其他字段；它不会额外请求逐条任务。当前平台返回最近最多 50 条，包含手动复测和 issue 验证／回归轮次，不按当前用户过滤；AFXX 暂无分页和筛选参数。指定验证轮次的进度使用 `verify status --issue-id ... --round-no ...`。

### 问题发现与平台身份

```bash
afxx issue list --status open --limit 50
afxx issue list --dimension <dimension> --backend <backend> --q <text> --after <next_cursor>
afxx issue cases --issue-id F152 --role affected --scope current
afxx issue cases --issue-id F152 --role regression --after 100
afxx platform me
afxx platform summary --scope mine
afxx platform summary --scope mine --full
```

四个命令均为本机只读 HTTP 查询，使用 `platform.token_file`，无需领取 issue、登录 NPU 或启动 client；支持 `--config`。

- `issue list`：筛选项 `--dimension/--backend/--status/--q` 均可选。`--limit` 默认 50，范围 1–200。返回 `issues` 和 `next_cursor`，将字符串游标原样传入 `--after`；null 表示结束。查询不自动领取问题。
- `issue cases`：必须指定 `--issue-id`；`--role` 为 affected（默认）或 regression。`--scope` 为 all（默认，包含历史）、current（当前关联）或 history（历史关联）；regression 仅支持 all。本地全量验收取 affected 的 current 与 regression 的 all。返回 `cases` 和整数 `next_cursor`，下一页传 `--after` 并保留 role/scope。原样保留平台返回字段。平台当前固定每页最多 100 条，未公开 limit，CLI 不接受该参数。空列表不保证 issue 存在，需要时使用 issue detail 核实。
- `platform me`：返回当前 token 的 user_id 和 role；平台要求 developer 或更高权限，鉴权错误原样沿用统一错误码。
- `platform summary`：`--scope mine` 为默认值，可选 all；默认返回总体计数、users 汇总及 clients 摘要（身份、在线与心跳、daemon 和 fuzz/retest 状态、活动阶段、不可用后端、当前版本、NPU 使用量和任务计数）。待处理控制、未成功的升级及错误信息仍保留；不把不同层次的状态合并为健康结论。`--full` 原样返回平台响应，包括 runtime 快照、详细设备与身份、多组时间戳、成功的历史升级记录、hourly 趋势和 db_bytes。摘要不限制客户端数量，不将缺失值或 null 推断为 0。scope 控制运行快照可见性，非“只返回我的客户端”过滤器；实际可见范围由平台身份权限决定。平台在线标记不等价于能够领取某个 verify 任务。

没有新增独立结构化 MCP 工具。已有通用 `afxx_run` 可使用相同命令和参数 token，例如 `command="issue list", arguments=["--status", "open"]`。

### 用例列表

```bash
afxx case list --backend af-mlir --status fail --limit 50
afxx case list --backend af-mlir --status accuracy_fail --arch A2A3
afxx case list --after 12345
afxx case list --case-key <seed>
afxx case list --case-id 12345
afxx case list --q 'backend:af-mlir status:fail'
```

对应 `GET /api/cases`，本机只读 HTTP 查询，无需领取 issue 或连接 NPU。支持 `--config`。返回 `groups`（每组含 case、executions、more_executions）和整数 `next_cursor`；按用例 ID 倒序分页，将游标传给下一次 `--after`，并沿用原筛选条件，null 表示结束。`--limit` 默认 50，范围 1–200。more_executions=true 时用 `case history` 查询完整执行历史；保留执行的 is_head/stale_graph 信息。

`--status` 支持 pass、fail、function_fail、accuracy_fail。status/arch 必须与 backend 一起使用；q 使用平台搜索语法，不能再混用独立 backend/status/arch。case-key/case-id 二选一，精确查询不能混用 q、backend、status、arch 或 after，避免平台静默忽略参数。搜索语法的解析与错误由平台负责。

MCP 仅通过 `afxx_run(command="case list", arguments=[...])` 调用，不新增独立工具。

### 结构化 MCP 定位接口

| MCP 工具 | 必填参数 | 可选参数 | 对应 CLI |
| --- | --- | --- | --- |
| `afxx_case_execution` | `exec_uuid` 或 `exec_uuids`，二选一 | `config/full/section/offset/limit` | `case execution` |
| `afxx_verify` | `action`、`issue_id` | submit: 无额外参数；status: round_no/full；wait: round_no/operation_id/timeout | `verify submit/status/wait` |
| `afxx_evidence_list` | `workflow_id` | `run`、`path`、`offset=0`、`full=false`、`config` | `replay evidence list` |
| `afxx_evidence_fetch` | `workflow_id`、`path` | `run`、`max_bytes=536870912`、`max_files=10000`、`config` | `replay evidence fetch` |

以上工具共用 CLI 实现并直接返回统一 JSON 结果，不创建长操作回执。前两个只查询平台，不要求领取租约或连接 NPU；后两个通过配置连接远端读取已有 replay 产物，不触发新的执行或 dump。

`exec_uuid` 为 8–64 位字母、数字、下划线或连字符，不是数值 exec_id；`round_no` 为 1–999999。`workflow_id` 为 1–128 位字母、数字、下划线、点或连字符（排除 .、..、requests）。list 的 offset 仅用于 --full 文件列表分页；fetch 的 path 是远端证据文件或目录绝对路径。fetch 返回本地路径供直接分析，仍执行证据目录和符号链接限制。

平台错误、EVIDENCE_UNAVAILABLE、日志缺失/截断和分页信息沿用 CLI 返回，不改写为成功或完整证据。调用示例：

```json
{
  "workflow_id": "repair-F152",
  "run": 1,
  "path": "/remote/results/dump/kernel.cpp",
  "offset": 0,
  "limit": 8192
}
```

`afxx_client` 合并 client 生命周期入口：status 默认 timeout=30，直接返回查询结果，不接受 operation_id；start/stop/shutdown/restart 默认 timeout=300，必须提供 operation_id，返回可通过 afxx_operation_status 查询的回执。原四个独立 MCP 工具已移除，CLI 命令保持不变。

`afxx_issue` 将三个动作合并为一个结构化入口，所有动作必填 issue_id：

| action | 其他必填参数 | 可选动作参数 | 返回方式 |
| --- | --- | --- | --- |
| claim | request_key | 无 | 直接返回领取结果 |
| preview | 无 | full | 直接返回失败摘要与 seed |
| release | 无 | request_key | 直接返回释放结果 |

均支持 config，缺少必填参数或传入无关参数直接报错。验证动作统一使用 afxx_verify(action="submit|status|wait")；submit 按 issue、租约和当前包身份复用提交回执，wait 的 operation_id 用于本机后台调用恢复。

### MCP 查询收敛

- `afxx_case(action="spec|history|compare", ...)` 统一 case 查询。spec/history 使用 case_key；history 支持 after/limit（默认 10），spec 拒绝分页参数。compare 使用两个 exec_uuids，可选 full。原 case_spec/history 独立工具已移除。
- `afxx_verify(action="status", issue_id, round_no)` 默认分别返回 task_count 和 task_counts（status/result/function_status/fail_stage），默认同时返回精简 tasks，保留 task_id、case_key、npu_arch、backend、status、result、function_status、fail_stage（平台提供时）及 exec_uuid；无关联执行时 exec_uuid=null。full=true 展开完整任务字段，无回归时 regression 为 null。round_no 指验证轮次；任一查询失败整体返回错误，不能把摘要当作任务读取成功。CLI 默认已包含任务统计与 non_pass_seeds；--include-tasks 保留为兼容参数，加 `--full` 展开完整任务字段。轮次任务通过 status 统一返回，不提供独立 tasks 命令。
- 复测批次摘要使用 `afxx_run(command="retest list")`，完整响应增加 `arguments=["--full"]`；指定验证轮次仍用 verify 查询工具。原独立 retest_list 工具已移除。
- 优先使用结构化工具。仅在没有对应工具时使用 afxx_run，不熟悉参数先调用 afxx_help。短调用直接返回 CLI envelope；deploy 传 workflow_id；verify submit 传 issue_id；client 变更和等待操作传 operation_id；env init/update 自动分配 ID。长调用先返回 operation_id，再查 afxx_operation_status；CLI 完成后仍须按 job_id/round_no 跟踪远端执行。

当前注册 14 个 MCP 工具（11 个业务工具、3 个辅助工具），可通过 afxx_run 调用其声明的 CLI 命令。

### verify status

`afxx verify status --issue-id F152 --round-no 1 [--full]` 查询一次。MCP 为 `afxx_verify(action="status", issue_id="F152", round_no=1)`。
返回平台原始 outcome、state、phase、验证及关联回归的任务计数和 non_pass_seeds；完整任务用 verify status --full 查询。
验证 passed、回归尚未出现且平台仍在 verifying/regressing 时，顶层 state=running、terminal=false、awaiting_regression=true；verification.outcome 保留 passed。status 和 wait 共用此语义。只有平台本轮 verify_passed 事件明确记录 no regression candidates，才返回 reason=no_regression_candidates；不会仅凭 regression=null 推断。
需要阻塞等待用 verify wait，不接受 status --wait。平台用例失败通过返回数据表达；HTTP 或协议错误才返回 ok=false。


deploy 和 replay 使用 workflow_id 分组，各自从 run=1 计数，每次调用新增一轮；本地默认位于 `~/.local/state/afxx/<workflow_id>/{deploy,replay}/run-N/`，远端对应 `workflow-state/<workflow_id>/{deploy,replay}/run-N/`。本地锁分配轮次，内部执行 ID 保持唯一，提交仍有幂等保护。旧记录不搬迁，查询沿用已保存的路径。修改代码后继续使用同一分组。断线先查询 `deploy list/status` 或 `replay list/status`，不要盲目重提。

`afxx deploy list --workflow-id repair-F001` 列出部署记录；`afxx deploy status --workflow-id repair-F001 [--run N]` 查询最新或指定部署。历史记录不选择运行包。verify 使用 `--issue-id F001` 读取当前安装身份；同 issue/租约/包的重试复用冻结请求和回执，包变化后生成新验证。

MCP deploy/verify 的本机 operation ID 自动生成，与修复分组不同；使用返回的回执 ID 查询 operation_status，deploy 的 CLI 结果中的 workflow_id/run 用于分组查询；verify 使用 issue_id/round_no 查询。结构化 `afxx_issue` 不再接受 `deploy_job_id`，传入会报参数错误；verify 仅需 issue_id，采集当前安装的包。CLI 的旧 `--job-id` 兼容入口不属于此结构化接口。

### deploy 客户端协调

`afxx deploy` 在编包及包校验后、安装前停止唯一目标 AFX 客户端，安装验证成功后恢复原运行意图；MCP `afxx_deploy` 默认行为相同。CLI `--ignore-client` 或 MCP `ignore_client=true` 跳过客户端启停和环境切换，但安装前仍检查目标库占用。无需单独 stop/start，远端 worker 不依赖本地日志连接持续在线。

支持 running（重新 start 会话）、idle（只启动 daemon）、stopped（不启动）。不保证原 run/队列进度续跑；paused、过渡状态或活动管理 operation 在停止前拒绝。注册的 Python 必须属于 AFXX 配置的 venv，不能仅比较最终 Python 二进制（不同 venv 可能共用该文件）。CANN 路径允许不同：停止旧 daemon 后安装，使用 AFXX 配置的 CANN 环境重新启动。running 和 idle 恢复后均核对注册 local 的 CANN 路径，并使用其 Python 和环境变量探测 AF 库路径与哈希；一致才记录 execution_environment_state=verified。idle 只恢复 daemon，不启动 fuzz。重启不会强制覆盖 AFX 保存的 local 环境，旧注册值未对齐也会失败。安装前失败使用原注册环境尝试恢复旧会话，安装开始后失败保持停止；恢复失败保留已验证安装并返回 DEPLOY_CLIENT_RESTORE_FAILED，不能继续 verify。status 返回 client_coordination 和 installation_state。

生命周期锁仅约束 AFXX 调用，不是 AFX 的全局接单屏障；协调期间其他入口不得启动任务。原本运行中的平台验证应先结束。停止/恢复失败后查同一 job 和 client status，不绕过占用检查、不强杀。安装已验证但恢复失败时，可重新提交同配置、同源码的 deploy（不加 --force/--clean）：包身份仍一致就跳过编包和安装，在新轮次恢复客户端并核验 Python、CANN 和 AF 哈希；已经手动恢复的客户端只核验，不重复启动。原部署记录保持不变，新轮次记录 installation_state=reused 和恢复核验结果。恢复再次失败仍报 DEPLOY_CLIENT_RESTORE_FAILED；自动启动的客户端会尝试 shutdown，不能视为部署成功。

环境操作 `env init/update` 分别自动生成 `ENV-INIT-<UTC时间戳>` / `ENV-UPDATE-<组件名>-<UTC时间戳>` 任务 ID，不接受 `--workflow-id`。时间戳格式为 `YYYYMMDDTHHMMSSffffffZ`，使用 UTC、精确到微秒；更新的组件名按 TORCH、TORCH-NPU、AFX、TRITON-ASCEND、CANN、OPS 固定顺序组合。通过返回的完整 ID 使用 `env status --job-id ID` 查询，历史 ID 仍可查询。

MCP 调用记录与远端环境任务分别自动分配 ID；调用记录使用 `ENV-INIT-<UTC时间戳>` / `ENV-UPDATE-<UTC时间戳>`，不包含组件名。先用调用回执查询 `afxx_operation_status`，再用其中 CLI 结果的任务 ID 查询远端状态。

`env check` 在 CLI/MCP 均同步返回检查结果，不生成任务或 MCP 调用记录；不支持 workflow_id、--dry-run、--detach。远端仅临时解包检查代码并在结束后清理，检查失败返回 ENV_CHECK_FAILED 和检查详情，连接中断可直接重跑。

`env check` 默认返回目标环境、采集时间、state、后端版本与包身份 `backend_versions`、依赖检查总数/失败数及采集错误数；失败时附带失败检查项的完整诊断。采集错误始终展示，即使依赖检查通过，也不能将其理解为所有环境探测都成功。

```bash
afxx env check --full
```

`backend_versions` 来自 `afx env versions`，按后端返回 `{version, sha256}`，任务快照 `environment.json` 也保存该字段。不可用后端按 AFX 返回省略，空对象不代表采集失败；命令失败记入采集错误。Python 包清单、CANN 版本文件和实际加载的 Autofuse 产物路径及哈希分别采集。MLIR bridge 仅在启用 MLIR 的源码部署验收中检查。

`--full` 展开环境与全部依赖检查，Python 包清单使用精简结构：

- Python `version`、`executable`、`prefix` 和 `package_count`。全部包保留 `version`、`location`；`location` 是本次响应中 `locations` 的引用，公共安装路径只出现一次。缺失安装位置返回 null。
- 不逐包返回 wheel 来源、归档哈希等历史安装元数据；用 `afxx env check --package torch-npu` 按包读取原始位置和来源。包名匹配忽略大小写，将 `-`、`_`、`.` 视为等价；未找到时 `package_found=false`、`packages={}`。采集失败仍保留原错误，不推断包不存在。
- `--package` 单独使用时保留默认检查摘要，只展开选定包；与 `--full` 组合时保留其他完整环境字段，但 Python 包列表仍只展示选定包。
- CANN 实际路径、Toolkit 和 OPS 的版本文件内容。
- 运行时配置和 AF 探测结果。
- 全部依赖检查明细，包括通过的检查项。

MCP 使用 `afxx_run(command="env check", arguments=["--full"])`。按包查询使用 `afxx_run(command="env check", arguments=["--package", "torch-npu"])`。这些参数仅改变输出范围，不增加检查项目、不创建任务，也不改变成功判定规则。原始采集数据及部署等任务保存的 `environment.json` 不裁剪。

### 更新本机 skill 和 MCP

各 agent 的自动配置范围与验证限制见 [Agent 接入与当前限制](AGENT_COMPATIBILITY.md)。

```bash
afxx skills upgrade  # 默认 ~/.agents/skills/；也支持 --agent claude-code、--agent opencode
afxx mcp upgrade --agent codex
afxx mcp upgrade --agent claude-code
afxx mcp upgrade --agent opencode
afxx mcp upgrade --agent deepseek-harness --profile web
```

使用当前 Python 环境中安装的 AFXX，不从 PyPI 更新包。skill 同步包内资源，默认不保留被替换的目录，使用 `afxx skills upgrade --backup` 可保留备份；MCP 更新所选 Agent 的注册，保留其他服务、环境变量及原有 `--config` 参数，变更前备份配置，重复执行无变化时不写入。返回值包含配置和备份路径。各 Agent 的文件位置、作用域与冲突处理统一见[注册与升级](AGENT_COMPATIBILITY.md#注册与升级)。

`--profile` 仅用于 DeepSeek Harness，默认 `web`，要求已初始化。`--opencode-format v1|v2` 仅用于 OpenCode，默认由已有结构或客户端版本识别；该参数不迁移配置格式。

MCP 命令不会终止现有服务进程；更新后需重连 AFXX MCP 或重新开启客户端会话。HTTP 类型的同名服务不会自动覆盖。

日志跟随连接中断时，错误信息和 `data.follow_command` 返回可直接执行的 `npussh ... tail -F ...` 命令，继续查看同一任务，不重新提交。默认显示最近 100 行并持续跟随；环境任务同时跟随 `job.log` 和 `uv.log`（后者尚未创建时会等待重试）。任务结束后按 Ctrl+C 退出查看，再用 status 或 deploy status 确认终态。

`deploy status` 默认返回精简状态、日志路径、包路径/哈希、客户端协调状态及环境告警摘要，不展开依赖明细和完整环境快照。需要完整记录时使用 `afxx deploy status --workflow-id <ID> --run <N> --full`；MCP 的 `afxx_run(command="deploy status", arguments=[...])` 使用相同参数与返回规则。原始任务记录不裁剪。

`replay evidence list` 默认按目录展开一层，`--path` 查看子目录；当前层一次返回，子目录保持折叠；仅 `--full` 使用 `next_offset` 翻页，固定 `--run`。不返回内容摘录，隐藏锁文件、空日志和不支持的类型；`--full` 查看原始文件清单及关联。需要日志、IR、kernel 或张量时使用 `replay evidence fetch --workflow-id ID --run N --path <目录或文件绝对路径>` 下载后本地分析。

修复组进度按命令组查询：

```bash
afxx deploy status --workflow-id F001 --run 1
afxx replay status --workflow-id F001 --run 2
```

deploy/replay 的 --run 分别计数；省略时查询最新轮次，后续查询建议固定返回的 run。MCP 使用 afxx_run(command="replay status", arguments=["--workflow-id", "F001", "--run", "2"])；需要完整诊断时追加 --full。旧 replay show 和 status --type replay 入口已移除。env 任务通过 env status --job-id ENV-ID 查询，全局 status 入口已移除。

verify 使用 AFX 返回的 Autofuse 公共包身份，支持开启和关闭 MLIR 的构建。AFX 按 pyautofuse 和 codegen 生成组合哈希，AFXX 接受 `af-legacy` 和 `af-mlir` 任一键并原样传递组合哈希。两个键都有时，`version` 和 `sha256` 必须一致。两个键均缺失时报 `AF_BACKEND_UNAVAILABLE`，查询失败、响应无效或身份冲突时报 `AFX_ENV_VERSIONS_FAILED`，均不提交验证。仅 codegen 改变也会生成新回执。旧单库身份的回执保留，但不作为新组合身份的重试回执。

verify 的幂等回执保存在本机 state_dir/verification/<issue_id>/<租约及包身份摘要>.json。远端在配置指定的 Python/CANN 环境运行 `afx env versions`，安装锁保持到提交结束；不上传平台提交模块或租约。回执使用版本及组合哈希，因而 AFX 返回键变化时仍可复用同一回执。网络异常后重试相同 issue_id，租约和包身份不变时复用已冻结的 request_key。会复用旧 workflow 目录中匹配的回执，原文件保留；多个不同去重键的未确认回执返回 VERIFY_RECEIPT_CONFLICT，先核对平台轮次，不另建请求。

### 客户端等待验证

`afxx verify wait --issue-id F001 --round-no 1 [--timeout 3600]` 默认持续等待，每 120 秒复用 verify status 单次查询；不提交任务，不重启或续租。stderr 显示进度，stdout 仅返回最终 JSON。

- event=completed：验证与关联回归通过，或已确认没有回归候选。
- event=failure_detected：已发现 fail/invalid/cancelled；skip 只记录计数，不触发提前返回；terminal=false 表示整轮尚未结束。
- event=attention：需要检查轮次状态。
- event=timeout：仅等待超时，不代表用例失败。
- Ctrl+C 返回 WAIT_INTERRUPTED；平台错误原样返回，任务不取消。

MCP 的 afxx_verify(action="wait") 要求 issue_id、round_no、operation_id（本机等待操作恢复键），返回后台回执。仅低频查询 afxx_operation_status；同一 operation_id 复用旧回执，等待器退出后若要重新等待需用新的操作ID，仍等待原 round_no。结构化 wait 支持 timeout；省略时持续等待。

### 部署阻塞等待

`afxx deploy wait --workflow-id F001 [--run 2] [--timeout 3600]` 固定启动时选中的部署轮次，每 60 秒读取简短状态，不下载完整报告。默认持续等待，stderr 刷新阶段，stdout 返回统一 JSON。event 为 completed、failed、attention 或 timeout；只有 state=success 且 passed=true 才继续，不能仅凭编包完成或安装完成判断通过。success 但 client_coordination 尚未 restored/unchanged 时返回 attention。dry-run 不可等待，unknown/not_found 返回 attention，连接错误保留错误码和已选轮次。Ctrl+C 返回 WAIT_INTERRUPTED，不取消远端任务。

MCP afxx_deploy_wait(workflow_id="F001", run=2, operation_id="wait-F001-2", timeout=3600) 的 workflow_id 是部署分组，operation_id 是本机等待回执键，重复调用复用同一等待操作。默认 run 在后台启动时选择并固定；建议带提交返回的 run。只查询 afxx_operation_status，检查其 result.data.passed；回执 completed 不等于部署成功。使用通用 afxx_run 时工具级 operation_id 是等待回执键，workflow_id 或 CLI arguments 中的 --workflow-id 是部署分组。等待器退出后重启等待需使用新的 operation_id，不重新 deploy。

### Client 停止错误与退出确认

`client stop/restart` 保留 AFX 返回的错误码和消息，不自动重试忙错误。stop 返回成功仅表示停止请求已受理，不证明会话或进程退出；restart 的后续行为由 AFX 管理，失败或超时后先查询 client status。

部署安装需要确认旧进程退出，使用内部 shutdown 协调流程：请求会话停止、等待收尾、停止 daemon 并确认 daemon/supervisor 退出。该流程也用于 client restart，client stop 仍仅停止会话；`afxx client shutdown --timeout 300` 显式执行完整关闭，可在 env update 前使用。连接断开时仍确认进程退出；AFX 的明确忙错误限时重试，其他错误直接返回，超时不强杀。

### 多后端复跑

`afxx replay --seed <seed> --backend af-legacy --backend af-mlir` 在同一 workflow_id/run 内一次提交两个后端。提交时至少指定一个 `--backend`，多个后端须互不重复。MCP `afxx_replay` 提交时传 `backends`，例如 `backends=["af-legacy", "af-mlir"]`。

AFX 一次接收全部 seed（最多 1000 个）和传入的后端，每项有独立 task/attempt ID，同批共享一个 AFX request_id 和 dump 批次目录。batch.total 按 seed × 后端统计，references 记录各项 backend。

### 查询摘要与完整内容

```bash
# 默认摘要，显式展开 IR、诊断及日志
afxx case execution --exec-uuid <exec_uuid>
afxx case execution --exec-uuid <exec_uuid> --full
# 默认汇总全部任务，显式展开任务明细
afxx verify status --issue-id F001 --round-no 1 --include-tasks
afxx verify status --issue-id F001 --round-no 1 --include-tasks --full
```

MCP 对应 afxx_case_execution(..., full=True)、afxx_verify(action="status", ..., full=True)、afxx_operation_status(..., full=True)。完整输出仍受平台自身日志保留与截断规则限制。精简只发生在展示层，不减少平台数据传输，不影响内部判断和原始回执存储。

执行摘要保留 log_missing/log_truncated，以 summary_truncated、shapes_truncated 和 shape.error_truncated 标明摘要截断。操作摘要保留 result.ok/error，以及 result.data 中的 workflow_id/run、issue_id/round_no、state/passed 等可用字段。completed 不代表验证通过。操作默认不返回 config 元数据；full=True 恢复完整回执。

### 精简查询字段约定与兼容性

- `case execution`：shape_count 为平台提供的 Shape 总数，returned_shape_count 为摘要实际返回数，shapes_truncated 标记列表截断。summary_truncated 标记 log_summary 截断，Shape 的 error_truncated 单独标记错误摘要截断。`--full` 返回原始平台响应，日志在 log、ASCIR 等内容在平台 detail 中；MCP 使用 full=True。
- `verify status --include-tasks`：task_count 是整轮任务总数，不是展示条数。保留 task_counts 独立分布，同时返回 task_joint_counts 数组，每项包含 status、result、function_status、fail_stage、count。例如 result=skip、function_status=runtime_fail、fail_stage=fused_kernel 的组合可直接统计，缺失值归为 unknown。
- verify status 默认返回 verification.tasks / regression.tasks 精简数组及 exec_uuid；--include-tasks 仅保留兼容，--full 展开完整任务字段。MCP 使用 afxx_verify(action="status")。内部验证和等待的完整任务判断不变。
- 操作与任务是两层状态：操作层位于 data.state，completed 表示 CLI 调用结束；结果层位于 data.result.data.state，queued/running/success/failed 表示远端或业务状态。data.result.ok/error 保留调用成功与错误，不能用 completed 替代成功判断。错误 code 原样保留，diagnostics_truncated 标记诊断截断；full=True 可读取原始错误。

### 按需读取执行证据

首次查询默认摘要，available_sections 列出平台现有证据；缺少某项证据时再选 section：

```bash
afxx case execution --exec-uuid <uuid>
afxx case execution --exec-uuid <uuid> --section logs --limit 8192
afxx case execution --exec-uuid <uuid> --section ascir --offset 0 --limit 8192
afxx case execution --exec-uuid <uuid> --section diagnostics
```

MCP afxx_case_execution 使用同名 section、offset、limit 参数。offset/limit 以 Unicode 字符计数，默认一页 8192、最多 65536；返回 content、format、total_chars、returned_chars、next_offset 和 truncated。沿 next_offset 继续，null 表示结束；format=json 时拼接各页 content 后解析。available=false 表示平台未提供此项，不能靠 full 恢复。ASCIR 按其原字段路径返回；diagnostics 包含 Shape 明细及移除 ascir_sources 后的 detail。

section 与 full 互斥；offset/limit 必须与 section 一起使用。分页在 AFXX 展示层完成，平台仍返回完整执行记录，不减少 HTTP 传输量。平台自身 log_missing/log_truncated 继续保留。

进度、计数与成功确认使用摘要；逐条任务读取 verify status 返回的 tasks。operation status 用于状态、错误和后续查询标识，具体诊断转到相应任务或执行查询。仅跨 section 核对且分项不足时使用 --full/full=True。

### config init 交互与参数

终端运行 config init 可交互填写配置。支持 --source、--environment、--afxx-root、--mlir/--no-mlir、--llvm-build-dir、--lld-bin、--output；--non-interactive 禁用询问。LLVM/LLD 路径是可选配置，可以与 --no-mlir 一起保存供 MLIR 专项测试使用。详见[交互式创建配置](CONFIGURATION.md#交互式创建配置)。

### Issue 编号

CLI 与 MCP 共用编号格式校验，接受 1–8 位大写字母加 1–9 位数字（如 F152、MF2768）；编号原样用于平台请求和本地租约记录，不删除或转换前缀。校验仅限制安全的编号形式，是否存在和是否支持该编号由平台决定；旧版平台详情接口可能仍限制单字母前缀，应报告服务端错误而不是改写编号。

### deploy status

`afxx deploy status --workflow-id ID [--run N]` 查询紧凑部署状态；省略 run 时选最新轮次，响应返回实际 run。默认包含部署摘要，不下载报告或日志。状态字段按阶段出现，包括 state、phase、exit_code、error_code/error、log、available_details、client_coordination、installation_state 和依赖检查摘要。需要部署报告和环境详情时使用 deploy status --full；持续等待使用 deploy wait。

verify status 默认返回平台轮次 outcome、分别统计的 task_counts，以及 verification/regression 各自完整、去重排序的 non_pass_seeds；无需 --include-tasks。非 pass 列表按平台 result 筛选（无 result 的 invalid/cancelled 也包含），pending/leased 不算非 pass；不展开单例诊断，精简任务及 exec_uuid 默认返回，--full 展开完整任务字段。AFXX 不因 skip 或空任务集合改判平台 outcome；验证结束但回归尚待生成时单独标记 awaiting_regression，等待器继续等待。

### case compare

```bash
afxx case compare --exec-uuids <A> <B>
afxx case compare --exec-uuids <A> <B> --section results
afxx case compare --exec-uuids <A> <B> --full
```

本机通过现有 execution 接口各读取一次，不连接 NPU、不提交复跑。必须指定两个不同的执行 UUID。
`executions.left/right` 记录身份，`same_case` 标记是否同一个 seed（未知为 null）。不同 seed 也可比较，但不能当作同一图的回归结论。
`sections.environment/coverage/fusion_graphs/results` 分别返回 state、available、difference_count、changes 和 truncated。
state 为 equal/different/unavailable/incomplete；后两种表示证据缺失或无法完整解析，不代表相同或没有融合覆盖。
changes 中 path 是规范化快照的 JSON Pointer，left/right 用 present 区分缺失与 null；较大值以 value_omitted 标记，完整值见 --full 的 snapshots。
默认只返回两次执行的身份与结果、各类比较状态和差异数，以及关键环境版本/包哈希和覆盖计数差异；单个差异值超过 160 字符时省略并标记。融合图和 shape 不展开 changes，只返回数量、变化数量及图解析错误计数。图变化数按规范化排序后的位置比较，新增/删除可能导致后续位置变化，不代表语义变化图数；shape 按 shape_index 对齐。
`--section environment|coverage|fusion_graphs|results` 只展开指定类别的全部差异（融合图类别还展开解析错误），不附带两份快照。展开值超过 1,000 字符时仍以 value_omitted 标记；完整值通过 --full 的 snapshots 获取。section 查询可能较大。
`--full` 展开所有规范化差异及快照，仍不返回原始日志、diagnostics 或 ASCIR 源码；与 --section 互斥。available_sections 列出可选类别，truncated/returned_difference_count 指示差异列表是否完整。两种选项仅影响输出，不减少平台 execution 详情请求。
覆盖比较保留原始计数和探针标记；融合摘要只静态解析保存的 ascir 构图语句，返回 shape_index、graph、op、显式 dtype，不执行源码、不推断最终 kernel 分组或语义等价性。
原始日志或源码使用 `case execution --section logs|ascir` 按需读取。

MCP：`afxx_case(action="compare", exec_uuids=["A", "B"], full=False)`；支持 `section="results"` 等同名类别，section 与 full=True 互斥；不接受 case_key/after/limit。spec/history 的原有参数不变。

### case execution 批量读取

```bash
afxx case execution --exec-uuids <A> <B> <C>
afxx case execution --exec-uuids <A> <B> --section logs --offset 0 --limit 4096
```

`--exec-uuid` 保留原有单条返回；与 `--exec-uuids` 互斥。批量接收 1..20 个 UUID（包含重复项），最多 4 个并发，复用平台单条接口；重复 UUID 只发一次请求，但保留每个输入位置。
批量 `data` 返回 `total`、`unique_count`、`succeeded`、`failed` 和有序的 `items`；计数按输入位置统计。
每项为 `{exec_uuid, ok, data, error}`。已知错误保留错误码和消息，单项失败不终止其他请求；全部失败时仍返回整批结果。
顶层 `ok=true` 只表示批量查询完成，必须检查 `failed` 或每项 `ok`。参数错误在请求前拒绝。
默认每条使用原有摘要；full/section/offset/limit 对所有记录应用相同设置。section 的 next_offset 仍属于各条记录，后续可单独查询分页。底层 HTTP 超时沿用现有接口设置；不自动重试或启动 NPU 任务。

MCP：`afxx_case_execution(exec_uuids=["A", "B"], section="logs", limit=4096)`，也支持通用 `afxx_run`。与单条 exec_uuid 二选一，结构化参数和 CLI 共用实现。

### 平台执行证据关联

- `verify status` 返回任务中的 exec_uuid 是该任务目标后端最新关联的 execution UUID；尚无关联 execution 时为 null。默认摘要和 --full 均保留该字段。非空 UUID 可直接传给 case execution（支持批量）或 case compare；null 不触发 history 回退。
- `case history` 默认环境摘要只保留每条记录自身的 torch_npu；--full 返回当前页完整环境及其他平台字段，不合并各次环境，也不逐条请求 execution 补充。缺失字段保持未知。保存的环境与 context 回退的取值优先级由平台决定。
- history 默认保留 user_name、npu_arch；client_name、user_id 等字段通过 --full 查看。

### case history 精简输出

默认每页 10 条，可用 --limit 调整（1..200）。case 只保留 case_key、case_source；每条 execution 保留 UUID、时间、后端、功能/精度结果、user_name、npu_arch 及自身 env 摘要。case_revision、stale_graph、client_name 仅在 --full 中返回。
env 仅展示 torch_npu，其他环境字段通过 --full 查看；环境缺失为 null，已知空环境保持 {}，不使用其他执行或当前环境填补。
错误摘要最多 240 字符，截断时 summary_truncated=true。重复 ID、性能指标、图元数据和 coverage_exclusions 明细默认省略；无覆盖记录返回 coverage_exclusion_count。
保留 total、returned_count、next_cursor；--full 仅展开当前页平台原始响应（其中无覆盖记录仍是平台返回的集合），不自动翻页或额外查 execution。
MCP 使用 afxx_case(action="history", case_key=..., full=True) 按需展开。

### issue detail 输出

默认返回 issue_id、status、dimension、backend、category、title、case_count、arches、owner_user、agent_id、lease_expires_at、round_no（平台提供时）。log_summary 最多 240 字符，截断时 summary_truncated=true；非空的 fix_ref、knowledge_id、close_reason、duplicate_of、caused_by 也会保留。

`--full` 返回平台完整响应，包括 events、rounds、repro、包身份和时间戳，不额外查询其他接口。默认不返回 full_available。验证进度使用 `verify status`，复现 seed 使用 `issue preview`。MCP 通过 `afxx_run(command="issue detail", arguments=["--issue-id", "F001", "--full"])` 展开。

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

MCP 使用 afxx_client(action="fuzz-start|fuzz-stop|retest-start|retest-stop", operation_id=<本机操作ID>)；先查询 operation_status 获取平台回执，再用对应的 fuzz-status/retest-status 查询实际状态。两个状态查询不传 operation_id。

### deploy/replay 结构化查询

afxx_deploy、afxx_replay 均支持 action="submit|list|status"，默认 submit，保留原提交行为。list 传 workflow_id；status 传 workflow_id，可选 run（默认最新）和 full。查询不接受 source/seed/dump 等提交参数；list 不接受 run/full。查询与 CLI 共用实现，不提交新任务，不产生异步操作回执。

deploy 等待使用 afxx_deploy_wait，默认后台返回回执。`blocking=true` 时最多等待 `wait_timeout` 秒（默认 300，范围 0 < 值 ≤ 300），完成即返回含结果的回执，否则返回原 operation_id；unknown 立即返回供恢复。继续等待须保持 operation_id、workflow_id、run、config 和 timeout 不变，blocking/wait_timeout 可调整，不新增等待器。`timeout` 是 CLI 等待器总时限，与单次调用等待时长不同；省略则持续等到部署终态。调用断开不取消后台等待器或部署。修复组查询使用上述工具，环境任务使用 afxx_run 调用 env status。

环境更新的任务 ID 包含所选组件，例如 `ENV-UPDATE-AFX-<UTC时间戳>`、`ENV-UPDATE-TORCH-NPU-<后缀>`、`ENV-UPDATE-CANN-OPS-<后缀>`。多组件按 TORCH、TORCH-NPU、AFX、TRITON-ASCEND、CANN、OPS 固定顺序组合；初始化仍使用 `ENV-INIT-<后缀>`。历史 ID 查询不变。

新环境更新记录在远端保存为 `<afxx_root>/ENV-UPDATE/<组件名>-<UTC时间戳>/`，本地为 `<local.state_dir>/ENV-UPDATE/<组件名>-<后缀>/`。对外 job_id 为 `ENV-UPDATE-<组件名>-<后缀>`，可直接传给 status；旧平铺记录按原索引查询，不自动搬迁。

自动分组 ID 使用 `DEPLOY-YYYYMMDDTHHMMSSffffffZ`、`REPLAY-YYYYMMDDTHHMMSSffffffZ`；环境任务使用 `ENV-INIT-<时间戳>`、`ENV-UPDATE-<组件名>-<时间戳>`。时间为 UTC，精确到微秒；本地加锁检查重名。手动 workflow_id 和历史 ID 保持兼容，内部执行 UUID 不变。

部署可用 `afxx deploy --force` 强制重新上传、同步源码并构建安装；`afxx deploy --clean` 删除远端源码目录的 `build/` 后重新构建安装（源码一致时仍可复用同步）。两者可组合，并保留 `--workflow-id` 分组。只删除受管源码目录下的 `build/`，拒绝符号链接。MCP `afxx_deploy(action="submit", force=True, clean=True)` 等价。deploy 成功或失败后在 `job.log` 输出远端阶段耗时及总耗时，明细在 `timing.json`；不含本地快照和上传时间。


`client shutdown` 保留 client home、身份、历史和配置，不自动重新启动；无存活客户端时返回 stopped。MCP 对应 `afxx_client(action="shutdown", operation_id="shutdown-001")`，与其他生命周期操作一样返回调用回执，通过 `afxx_operation_status` 等待结果。超时不强杀，更新仍检测到其他 venv 占用时按错误中的进程信息处理。


### 验证失败任务筛选

`afxx verify status --issue-id F001 --round-no 1 --non-pass` 返回验证及关联回归中已有非空 result 且不为 pass 的任务（包括 fail、skip、invalid 等），以及无 result 但 status 为 invalid/cancelled 的任务；无结果的 pending/leased/running 不返回；MCP 对应 `afxx_verify(action="status", issue_id="F001", round_no=1, non_pass=true)`。省略此参数时行为不变，仅 status 支持它。

筛选只影响 `verification.tasks` 和 `regression.tasks`，整轮状态、task_count、task_counts、task_joint_counts 及 non_pass_seeds 不变。任务保留 case_key、backend、task_id、exec_uuid 等定位字段，并增加 `source=verification|regression`、`execution_missing`。exec_uuid 缺失或为空的非 pass 任务仍返回；不得使用同 seed 的最新历史替代。无非 pass 结果时 tasks 为空；没有关联回归时 regression 仍为 null。可组合 `--full` 获取筛选后的完整任务字段。

MCP `afxx_operation_status` 的默认结果摘要保留 verify wait 的 `failures`（最多 20 项）、`failure_count` 和 `failures_truncated`，包含任务来源轮次和执行 UUID；UUID 为空也保留。列表截断时使用 `verify status --non-pass` 获取其余失败任务。

## 仓库 Autofuse 测试

```bash
afxx test --workflow-id MF14566 --source /path/to/graph-autofusion --module mlir
afxx test --workflow-id MF14566 --module framework --suite ut --detach
afxx test --workflow-id MF14566 --module all
afxx test status --workflow-id MF14566 --run 1 --full
afxx test list --workflow-id MF14566
```

CLI 提交时必须指定 `--module`，MCP 提交时必须指定 `module`。测试模块独立于部署开关 `build.enable_mlir`。`--suite all` 为默认值，运行所选模块支持的全部套件。

| 模块 | 可选套件 |
| --- | --- |
| `all`、`att`、`optimize`、`codegen`、`common`、`ascendc_api`、`framework` | `all`、`ut`、`st`。模块 `all` 运行仓库脚本的非 MLIR 全量测试。 |
| `autofuse_utils` | `all`、`ut` |
| `ascir`、`tools`、`backend`、`e2e`、`v35_1`、`v35_2`、`v35_3` | `all`、`st` |
| `mlir` | `all`、`ut`（UT/lit）、`st`（ST/E2E）。需要配置 `build.llvm_build_dir` 和 `build.lld_bin`。 |

AFXX 冻结并同步本次源码，复用运行环境注入和配置并行度（null 时远端自动计算），
执行 `bash scripts/test/run_autofuse_test.sh -m <模块> -j <jobs>`，按套件传入 `-u`、`-s` 或两者。MLIR 全套沿用仓库脚本的默认调用。
不安装包、不操作 client、不上传测试结果；同步和测试持有与 deploy 相同的源码锁。
CLI 默认跟随至结束；断线通过 workflow_id/run 查询，不能为等待结果重复提交。
MCP `afxx_test` 返回操作回执，先查 operation_status 取得 run，再用 afxx_test_wait 等待固定轮次；日志及详情按需使用 action=status。
状态中的 passed 表示脚本成功退出，单例通过/跳过详情见 job.log，不从退出码推算用例数量。
--source 仅覆盖本次运行，不修改默认配置；未提交源码也包含在快照内。

### 测试等待

`afxx test wait --workflow-id <ID> --run <N>` 固定测试轮次，每 60 秒查询摘要，不跟随 job.log；`--timeout` 限制等待器总时长，省略则持续等待。超时或中断不取消测试。

MCP 使用 `afxx_test_wait(workflow_id=..., run=..., operation_id=..., blocking=true, wait_timeout=300)`。默认后台模式立即返回回执；阻塞模式最多等待 300 秒，完成即返回，超时返回原 operation_id。继续等待时沿用同一 ID、run、配置及 timeout，不新建等待器；blocking 和 wait_timeout 可调整。日志按需通过 test status 查询。


### test / deploy 共用源码工作区

两类任务共用源码快照、复用检查及增量上传流程，远端源码锁覆盖同步和后续测试/构建全过程。
源码复用检查后发生变化时返回 `SOURCE_CHANGED`，提示重新提交原命令创建新轮次。
不需要单独执行 sync 命令，也不新增 sync 任务目录。

默认远端布局（已有配置可覆盖源码和状态目录）：
```text
<afxx_root>/
├── graph-autofusion/                 # test/deploy 共用源码工作区
│   └── build/                       # 共用构建目录，deploy --clean 可清理
├── workflow-state/<workflow_id>/
│   ├── test/run-N/                   # 测试请求、日志、结果和环境记录
│   └── deploy/run-N/                 # 部署请求、日志、结果及 packages/
├── runtimes/<sha256>/afxx/          # 各任务共用的不可变执行代码
├── workflow-env-state/              # 环境记录及缓存
├── venv/
└── Ascend/
```

每个 run 保存 `config.yaml`、`request.json`，deploy/test 另存 `source.json`。
`request.json.runtime` 固定本轮执行代码的 `sha256` 和远端 `path`，不在 run 目录复制 `afxx/`。
源码变化时临时创建该 run 的 `snapshot/`，通过 rsync 增量上传，完整性验证和工作区同步成功后清理；
源码一致时不上传源码，也不创建远端 `snapshot/`。本地仍创建冻结快照用于确定本轮源码身份。
任务记录按 run 隔离，源码和 build 不按 run 复制；同一工作区上的 test/deploy 串行执行。

源码锁沿用运行时注册目录下的 `source-<目录摘要>.lock`（系统临时目录中的用户专属 `af-workflow-<uid>/`），不放在各 run 内。

### 共用远端执行代码

deploy、test、replay 和 env 任务共用 `<afxx_root>/runtimes/<sha256>/`。本地从当前安装的 AFXX 提取 worker、构建/环境/复跑及其依赖模块，冻结到 `local.state_dir/runtimes/<sha256>/`；不包含 CLI、MCP、skill 安装器和本机任务提交模块。无需在远端安装 AFXX。

提交时先核对远端 runtime 的文件清单与 SHA-256；已有完整副本就复用，否则上传到临时目录，校验后加锁原子发布，再上传并启动任务。并发提交使用同一份最终 runtime，不覆盖已发布代码。runtime 损坏会阻止提交，不静默覆盖。

worker 直接从本轮记录的 runtime 启动，env/replay 子进程也显式使用该路径。升级 AFXX 或修改 editable 源码会生成新 hash；已提交任务和同 job-id 重试仍引用原代码。这里只管理执行代码，与 graph-autofusion 的源码复用和增量同步互相独立。

runtime 暂不自动清理；清理前须确认没有任务引用它。本次不提供旧任务目录内 `afxx/` 的执行兼容入口。dry-run 只生成本地任务材料和 runtime 缓存，不上传或连接远端。

### 部署固定流水线包

`afxx deploy --ci-package` 固定取 graph-autofusion PR 3175 的流水线产物，不接收 PR 编号。
根据远端设备选择 `cann-graph-autofusion_linux-aarch64_ubuntu24.run`（Ubuntu 24.04 aarch64）或
`cann-graph-autofusion_linux-x86_64.run`，其他 ARM 系统拒绝自动选择。

```bash
# 展示包地址、OBS 更新时间、大小及 ETag，交互确认后才下载和安装
afxx deploy --ci-package

# 仅查询待确认的信息，不创建部署任务、不下载包
# 此模式需要连接远端识别架构，并向包仓库发送 HEAD 请求
afxx deploy --ci-package --dry-run

# 用户已核对上一次展示的信息后，用返回的 confirmation 确认同一份包
afxx deploy --ci-package --confirm-package <confirmation> --workflow-id ci-deploy
```

OBS 的 Last-Modified 是包对象更新时间，**不是经过核验的源码提交时间或流水线完成时间**。
同一个 PR 地址可能保留较旧产物；请核对时间是否符合预期。AFXX 不会因 URL 有效就视为最新包。
确认绑定 URL、ETag、更新时间、大小和目标平台；提交时再次检查，下载使用 If-Match。
对象变化、时间/ETag 缺失或下载不完整时停止，要求重新查询确认，不停止 client 或安装。

此模式沿用已有环境配置，只替换 AF 包；不初始化 CANN/Python，不冻结或上传源码、不编译，
不接受 `--source`、`--force`、`--clean`。下载在 NPU 上执行，包保存在本轮 `packages/`，
校验并解包到 `package-content/` 后复用既有 client 停止/恢复、库占用检测和安装流程。
安装后将实际加载的 AF 库哈希与解包产物比较，报告保存下载来源、更新时间、ETag 和包 SHA-256；
不会把本地源码 SHA 冒充为流水线包源码身份。状态和等待仍用 `deploy status/wait`。

MCP：先调用 `afxx_deploy(action="submit", ci_package=True, dry_run=True, workflow_id="ci-deploy")`。
读取 operation 结果中的 `ci_package`，向用户展示时间与包地址，取得确认后再次调用，设置
`ci_package=True, confirm_package="<confirmation>", dry_run=False`。
没有确认时返回 `PACKAGE_CONFIRMATION_REQUIRED`，不得自动填写确认标识绕过用户确认。

`--failed-only` / MCP `failed_only` 已移除，统一使用 `--non-pass` / `non_pass=true`；此筛选不把 skip/no_autofuse_coverage 改写成 fail，不改变平台状态或等待器的停止规则。

`env update` 提交前检查 venv/CANN 占用，交互确认关闭 AFX 客户端。非交互/MCP 使用 `--stop-client` 显式授权；非 AFX 占用仍拒绝更新。更新成功或回滚至 ready 后恢复 daemon，不主动启动 fuzz；详情见 [环境更新](CONFIGURATION.md)。
