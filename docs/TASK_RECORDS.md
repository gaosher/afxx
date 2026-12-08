# 任务记录与清理

部署、复跑和环境任务的目录、归组及保留规则。Agent 的执行与恢复流程见[操作约定](AGENT_USAGE.md)。


## 远端目录结构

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

同一修复流程可为 deploy 和 replay 显式传入相同的 `--workflow-id`（如 `repair-F001`），将记录归入同一目录。两者各自递增 `run`，不要求一一对应；省略 `--workflow-id` 时，每次提交创建新分组。

任务目录仅展示常用文件，实际内容随操作类型变化。`env check` 不创建任务目录。原有执行记录不搬迁，仍可按原索引查询。

AFX client 数据目录由 AFX 自己管理，不随 afxx_root 改变；实际 home 可用 `afxx client status` 查看，常见默认布局为：

```text
~/.local/share/autofusex/
├── client.json                client 配置与身份
├── client.log                 客户端日志
├── supervisor/                守护进程相关文件
├── runs/<AFX-run-id>/          fuzz 等执行会话
├── retest/shared/             共享复测队列与默认结果数据库
│   ├── tasks.sqlite
│   └── results.sqlite
└── debug/<批次目录>/           开启 dump 后生成的 manifest、输入与后端产物
```

`--no-upload` 的独立结果数据库保存在 AFXX 本轮 replay 目录，队列仍使用 client 的共享队列。dump 以 `replay evidence list` 返回的路径为准，不手动猜目录。

## 本地目录结构

默认状态目录是 `~/.local/state/afxx`，可通过 `local.state_dir` 覆盖。deploy/replay 与远端使用相同的分组及轮次目录：

```text
~/.local/state/afxx/
├── repair-F001/
│   ├── deploy/run-1/          本轮提交配置、请求及源码快照
│   ├── deploy/run-2/
│   └── replay/run-1/          本轮提交配置及请求
├── ENV-INIT-<id>/             环境初始化提交材料
├── ENV-UPDATE-<id>/           环境更新提交材料
├── runtimes/<sha256>/        各任务共用的执行代码与 runtime.json 清单
├── requests/                 提交回执与幂等记录
├── deploy-groups/            部署轮次索引和锁
├── replay-groups/            复跑轮次索引和锁
├── issues/                   issue 领取记录及修复材料
├── verification/             平台验证回执
└── mcp-operations/           MCP 本机长操作记录
```

本地保存提交材料和查询索引，远端保存执行日志、结果及构建产物，不是完整镜像。源码快照确认远端启动后清理。

历史目录不自动搬迁；查询旧任务时，将 `local.state_dir` 指向原目录（原默认值为 `~/.local/state/graph-autofusion/dev_workflow/jobs`）。该目录内的新任务也采用分组布局，旧任务沿用原路径。

## 记录与清理规则

| 位置 | 内容 |
| --- | --- |
| 本地 `local.state_dir/requests/` | 部署等提交的幂等记录 |
| 本地 `local.state_dir/deploy-groups/`、`replay-groups/` | 本地加锁分配轮次及历史索引 |
| 本地 `local.state_dir/issues/` | issue 领取记录及修复材料 |
| 远端 `workflow-state/<workflow_id>/{deploy,replay}/run-N/` | 冻结配置、请求、状态、环境、日志、报告及本轮 AF run 包 |
| AFX 当前 home 的 `runs/`、`retest/`、`debug/` | 执行会话、共享复测队列和 dump |
| 旧底层 status 返回的 `evidence_path` | 兼容查询下载的报告与日志；replay status 不下载 |

保留本地索引才能跨 CLI/MCP 查询同一组历史。源码快照是普通目录树：本地在确认远端启动后清理，远端在同步校验成功后清理；失败或状态不明确时保留现场。删除快照不等于归档未提交源码，原始修复仍需通过 Git 等方式保存。

全量 CANN 包下载到远端 `/tmp`，安装成功后清理，失败保留。AF run 包、任务报告和环境恢复所需记录持续保留。本机 evidence_path 也在 `/tmp`，重要证据需另行归档。环境重建见[冻结配置说明](CONFIGURATION.md#从冻结配置重建环境)。

任务请求中的 `runtime.path` 和 `runtime.sha256` 指向远端 `<afxx_root>/runtimes/<sha256>/`。同一代码内容只需保存一份；任务目录不再携带 AFXX 源码。runtime 不随源码 snapshot 清理，也不会被新版本覆盖；仍被任务引用时不可删除。
