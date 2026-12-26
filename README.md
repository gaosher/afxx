# AFXX — AFX Extensions

## 简介

AFXX 是面向 Autofuse 项目的开发与验证工具包，可通过 CLI 或本地 agent 使用。主要功能包括：

1. 准备 CANN、torch、torch_npu 和 AFX 运行环境
2. 同步本地 graph-autofusion 源码，构建、部署并运行仓库测试
3. 复跑用例、收集诊断证据，并通过技能处理 AFX 平台 issue

> 命令在本机执行，AFXX 通过 npussh/npursync 操作远端 NPU 环境。无需在远端额外安装 AFXX；AFX 和编译运行环境由 env init 准备。CLI 与 MCP 使用同一套实现。

## AFXX 安装

本地需要 Python 3.11+、Git、Node.js 20+、npussh/npursync、OpenSSH 和 rsync。npursync 随 npussh 提供；完整安装说明见[本地依赖](docs/LOCAL_DEPENDENCIES.md#本地启动环境)。

```bash
python3 -m pip install --upgrade afxx
afxx --version
```

完整执行与恢复规则供 agent 阅读：[Agent 操作约定](docs/AGENT_USAGE.md)。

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

`afxx config init` 会引导填写源码目录、远端环境、构建和软件配置；有默认值的选项可直接回车接受。LLVM/LLD 路径可稍后填写，MLIR 源码构建和专项测试在提交时检查。Python 3.11 由工具自动准备。

平台地址使用默认值，初始化最后会询问是否提供 AFX 平台 token，并隐藏输入、校验身份后同步到 NPU。也可跳过，稍后运行 `afxx platform login --sync` 登录并同步凭据。
纯平台查询及 issue 领取不必先初始化 NPU。配置调整、历史任务使用的配置及非交互创建方式见[配置说明](docs/CONFIGURATION.md)，字段默认值见[YAML 模板](afxx/resources/config.example.yaml)。

`afxx config init` 从 `npussh list` 多选环境并设置[别名和默认环境](docs/CONFIGURATION.md#一份配置选择多个环境)。无前缀命令与默认别名共享历史，也可使用 `afxx npu1 client status` 或 `afxx npu2 env update --afx latest` 选择环境。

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

如需通过 MCP 调用结构化工具，在本机安装 MCP 依赖，并选择 Agent 注册配置：

```bash
# 使用安装 afxx 的同一个 Python 环境
python3 -m pip install 'afxx[mcp]'
afxx mcp upgrade --agent codex  # 也支持 claude-code、opencode、deepseek-harness
```

`mcp upgrade` 支持首次配置，也会更新已有配置以使用当前 AFXX 的 Python 环境；完成后重连 AFXX MCP 或重启对应 Agent。DeepSeek Harness 默认使用已初始化的 `web` profile，可用 `--profile` 指定。

安装与接入细节见[Agent 接入](docs/AGENT_COMPATIBILITY.md)。

#### 3.3 调用 Skill
在 agent 对话中输入 Prompt：
```text
使用 $afx-issue-repair 修复 <issue ID>，完成本地复现、修复和平台验证后，commit 修复代码并生成 summary.yaml。
```

[afx-issue-repair](skills/afx-issue-repair/SKILL.md) 统一执行修复流程，按需读取功能、精度或性能分析参考；性能方法待补充。[afx-issue-summary](skills/afx-issue-summary/SKILL.md) 独立负责总结。

>Claude Code 使用 `/afx-issue-repair`
>OpenCode 使用自然语言“使用 afx-issue-repair skill”

Skill 会完成“领取 → 基线部署与复现 → 定位修复 → 部署验证 → 关联回归”，交付修复 commit、验证结论和 `summary.yaml`，不会自动 push 或发布总结。

#### 3.4 检视并提交总结

完成修复代码和 `summary.yaml` 的人工检视及调整后，可明确要求 agent 将总结发布到平台：

```text
修复代码和 summary.yaml 已检视完成，请提交 <issue ID> 的总结，文件为 <summary.yaml 绝对路径>，并确认平台归档结果。
```

## 功能介绍

### 环境管理

```bash
afxx env check
afxx env sync --dry-run  # 预览平台环境目标和流水线包
afxx env sync            # 确认后更新当前环境并安装流水线包
afxx env update --<组件> <version/yyyymmdd>
```

| 组件 | 参数 |
| --- | --- |
| AFX | `--afx` |
| torch_npu | `--torch-npu` |
| torch | `--torch` |
| Triton Ascend | `--triton-ascend` |
| CANN Toolkit / OPS | `--cann` / 配套 `--ops` |

更新只处理指定组件。版本格式、组合限制和配置回写见[配置说明](docs/CONFIGURATION.md)。环境任务断线后可用 `afxx env status --job-id <返回的ENV任务ID>` 查询。

#### TensorFlow 1.15 独立环境（TF profile）

从当前版本开始，`config.example.yaml` 默认 `tf_env.enabled: true`，`afxx env init` 在 Inductor 环境安装完成后继续安装独立 TF 环境；TF 不与 PyTorch/Inductor venv 混装。需配置匹配 CANN 版本的 `tf_env.plugin_whl`（`npu_bridge` wheel），aarch64 还需 `tf_env.tensorflow_whl`；`tf_env.enabled: false` 可关闭。已有配置未包含 `tf_env` 时 init 保持不安装；`afxx env update --tf` 会按默认路径 `<afxx_root>/envs/tf` 更新（自动启用 tf_env，并自动查找工作区内的 `npu_bridge` wheel）。

TF 1.15 与当前 PyTorch/Inductor 环境依赖冲突，需使用独立 profile。仓库提供安装脚本，按昇腾文档安装 Python 3.7、TensorFlow 1.15 及 TF Adapter（`npu_bridge`）：

```bash
# NPU 机器：需提供与 CANN 版本匹配的 npu_bridge wheel
scripts/install_tf115_env.sh --root <afxx_root>/envs/tf \
  --plugin-whl /path/to/npu_bridge-1.15.0-py3-none-manylinux2014_x86_64.whl

# 本地无 NPU 的 CPU 冒烟测试
scripts/install_tf115_env.sh --root /tmp/afxx-tf115 --skip-plugin
```

脚本会在目标目录下创建独立 `venv/`、`tfplugin/`、`env.sh` 和 `env.json`，不会修改 Inductor 环境。详细说明见 [TensorFlow 1.15 环境](docs/TF115_ENVIRONMENT.md)。

### 源码部署

```bash
afxx deploy --workflow-id repair-F001
afxx deploy status --workflow-id repair-F001
```

同步本地源码、构建并安装到远端，默认显示实时日志；Ctrl+C 只停止查看。未变化的源码和已验证安装包可自动复用；源码变化时通过 rsync 复用远端已有文件，增量上传到本轮独立快照。`--detach` 后台提交，`--force` 强制重新同步与构建，`--clean` 清理 build 后重建，`--source` 指定另一源码目录。完整选项见[部署参考](docs/afxx-commands.md#deploy)。

在 `config init` 时选择 `--no-mlir`，或将现有配置中的 `build.enable_mlir` 设为 `false`，即可部署非 MLIR 构建。仍可通过 `--llvm-build-dir` 和 `--lld-bin` 保留专项测试所需的工具链路径。

### 仓库测试

```bash
afxx test --workflow-id check-framework --module framework --suite ut
afxx test --workflow-id check-autofuse --module all
afxx test --workflow-id check-mlir --module mlir
```

提交测试时需要指定 `--module`。`all` 运行仓库的非 MLIR 全量测试，`mlir` 运行 MLIR 专项测试并使用配置中的 LLVM/LLD 路径。模块及套件列表见[测试参考](docs/afxx-commands.md#仓库-autofuse-测试)。

### AFX客户端管理

AFX daemon 管理执行队列，执行进程负责 fuzz、复测等任务。停止执行会话与关闭整个客户端是不同操作：

| 命令 | 用途 |
| --- | --- |
| `afxx client status` | 查询 daemon 与执行会话状态 |
| `afxx client start` | 启动 daemon |
| `afxx client stop` | 停止执行会话，保留 daemon |
| `afxx client shutdown` | 等待任务收尾并完整关闭客户端 |
| `afxx client restart` | 完整关闭、更新注册环境配置后重新启动 |
| `afxx client fuzz start/stop/status` | 单独控制或查询 fuzz |
| `afxx client retest start/stop/status` | 单独控制或查询平台复测 |

更新环境中的包前使用 shutdown。生命周期与超时规则见[命令参考](docs/afxx-commands.md#client-生命周期)。

### 用例复跑与定位

每次 replay 提交新一轮复跑，需用 `--backend` 指定至少一个后端。客户端需已初始化，未启动时会自动启动。

```bash
# 单个 seed，采集 dump，结果仅留在远端
afxx replay --workflow-id repair-F001 --seed <seed> --backend <backend> --dump --no-upload

# 批量 seed，每个 seed 分别跑两个后端
afxx replay --workflow-id repair-F001 --seeds-file /absolute/path/seeds.txt \
  --backend af-legacy --backend af-mlir --no-upload

# 查询摘要；单例详细结果加 --full
afxx replay status --workflow-id repair-F001
```

`--no-upload` 使用本轮私有结果数据库；省略时由 client 配置决定是否上传。流程成功仅表示结果收集完整，用例失败看 `failed_seeds` 和详细结果。

#### 定位 dump 与结果

```bash
afxx replay evidence list --workflow-id repair-F001 --run <run>
afxx replay evidence read --workflow-id repair-F001 --run <run> --path <返回的路径>
```

`--dump` 开启采集，目录由 AFX 管理，目前不能单独重定向。状态判定、私有结果和证据分页见[Agent 操作约定](docs/AGENT_USAGE.md#复跑单例结果与上传)。

### 平台问题处理

```bash
afxx issue claim --issue-id F001
afxx issue preview --issue-id F001
# 完成修复、部署和客户端恢复后提交验证
afxx verify submit --issue-id F001
afxx verify wait --issue-id F001 --round-no <返回的round_no>
```

verify submit 仅需 issue ID，使用 AFX 报告的 Autofuse 公共包指纹，适用于开启和关闭 MLIR 的构建。按 issue、租约和当前包身份保存本地回执，同一身份重试时复用。查询使用返回的 round_no。

验证与关联回归通过后，检视代码和 `summary.yaml`，再显式提交总结：

```bash
afxx issue submit-summary --issue-id F001 --summary-file /absolute/path/summary.yaml
```

完整闭环见[修复 skill](skills/afx-issue-repair/SKILL.md)，租约、验证轮次和发布规则见[Agent 操作约定](docs/AGENT_USAGE.md#平台验证与执行证据)。

### 平台数据查询

```bash
afxx issue detail --issue-id F001
afxx verify status --issue-id F001 --round-no <round_no>
afxx case history --case-key <seed>
afxx case execution --exec-uuid <exec_uuid>
```

这些查询不需要 NPU 连接。验证结果默认带精简任务及执行 UUID；日志等内容按需读取，详见[命令参考](docs/afxx-commands.md)。

## Agent 接入

Skill 可通过 CLI 工作，MCP 是可选项。工具清单、调用回执、等待与恢复规则统一见 [Agent 操作约定](docs/AGENT_USAGE.md#mcp-工具与调用回执)。宿主安装范围见[接入兼容性](docs/AGENT_COMPATIBILITY.md)。

升级 AFXX 后更新随包提供的 Skill；使用 MCP 时同步配置并重连：

```bash
afxx skills upgrade  # 默认不备份；需要备份时加 --backup
afxx mcp upgrade --agent codex  # 也支持 claude-code、opencode、deepseek-harness
```

## 任务记录与清理

### 远端目录结构

同一修复流程可为 deploy/replay 使用相同 `--workflow-id` 归组，两者各自递增 run。远端执行现场、本地查询索引和清理规则见[任务记录](docs/TASK_RECORDS.md)。

## 开发、测试与发布

```bash
python3 -m pip install -e '.[dev,mcp]'
AFX_SOURCE=/absolute/path/Autofuse-Debugger python3 -m pytest tests -q --require-afx-contracts
python3 -m build
```

发布前必须通过真实 AFX 契约测试，不能将跳过当作兼容通过；真实 NPU 执行需单独验证。[发布工作流](.github/workflows/publish.yml) 在推送 `v*` tag 时测试、构建并发布 PyPI。

架构见[设计说明](docs/DESIGN.md)，接口映射见[CLI/MCP/API 对照](docs/PLATFORM_API_MAPPING.md)。本项目采用 [Apache License 2.0](LICENSE)。

流水线包部署：`afxx deploy --ci-package` 固定下载 PR 3175 的对应架构 run 包，展示 OBS 包更新时间后交互确认。
跳过源码同步和编译，沿用客户端协调和安装校验。`--ci-package --dry-run` 只查询待确认信息；
非交互调用需用户确认后传 `--confirm-package <confirmation>`。详见[流水线包部署](docs/afxx-commands.md#部署固定流水线包)。
