# AFX 接口核对记录

核对日期：2026-12-06。范围：本地 AFX `e2b1584` 与 AFXX 当前工作区（基于 `06cc70e`，含 replay 默认后端调整）。未拉取远端代码，未运行真实 NPU 构建、执行或生产平台请求；结论不代表全部版本的端到端兼容保证。

## 环境版本接口接入（2026-12-07）

补充核对本地 AFX `0f688a2`：`afx env versions` 在当前进程环境调用 `collect` 和 `installed_packages`，无需客户端初始化或 daemon。AF-MLIR 与 AF-legacy 使用 pyautofuse 和 codegen 的组合指纹；可选 NPU 后端经 AFX 能力探测后返回，不可用者省略。

AFXX 的环境快照与 `env check` 统一调用该 CLI 并保存 `backend_versions`；verify 使用其中的 `af-mlir` 身份，不再解析 `afx status` 或直接导入 AFX 内部采集函数。部署仍独立核对实际加载库路径、哈希和 MLIR 能力，复跑仍以 attempt 保存的执行环境为准，不用当前版本查询改写历史结果。

契约测试调用真实 AFX CLI 和指纹逻辑，仅替换硬件探测输入，验证 codegen 单独改变会改变包身份、缺失后端不会产生伪造身份。不代表已完成真实 NPU 端到端验证。

## 关联问题与修复

2026-12-07 已修复下述问题：共享输入路径优先使用 manifest 的 `seed_short`，缺少该字段的旧 manifest 仍使用 `seed`；关联结果保留原始 seed 身份。以下问题描述记录修复前的行为。

### 共享 dump 输入的任务关联

最新 AFX 的 `autofusex/workloads/fuzz/scheduling/debug.py` 使用 `Seed.parse(seed).short` 创建目录，manifest 同时记录十进制 `seed` 和 `seed_short`。AFXX 的 `afxx/afx/replay.py::diagnostic_manifests` 仍用 `case['seed']` 拼接 `inputs/<case-id>` 路径。

使用真实 SamplingConfig 生成有效 seed、通过 AFX register_case 写出 manifest 后，AFXX 计算的共享输入路径与实际短 seed 目录不一致。放在实际 inputs 目录中的文件仍可列出，但返回 `association_state=unassociated`，缺少正确的 task/attempt 关联。后端产物使用 manifest 的 task.directory，不受同一拼接问题影响。

修复测试覆盖新旧 manifest、多后端共享输入、后端产物，以及长 seed 目录下的同名文件不被误关联。不按文件名猜测归属。

### 契约测试样例已过时

`tests/test_afx_contract.py::test_real_afx_dump_manifest_is_readable` 仍向 AFX 传入字面值 `seed`，并假定目录为 `/seed/`。最新 AFX 要求可解析的有效 seed，测试因此在 register_case 处失败，尚未覆盖上述输入关联问题。

现已改用 SamplingConfig 生成有效 seed，通过真实 AFX register_case 生成 manifest；同时断言共享输入和后端产物的任务/attempt 关联及文本读取结果。修复前新增共享输入断言失败，修复后通过。

## 已确认的覆盖差异

| 入口 | 当前范围 |
| --- | --- |
| AFX replay | 支持批量 seed、后端、dump、database、no-upload、device、static-only、perf、等待与批次查询 |
| AFXX replay / MCP | 暴露 seed/文件、后端、dump、no-upload；私有数据库由 AFXX 分配，等待由批次工作流负责；未开放 device/static-only/perf 和任意 database |
| 默认后端 | AFXX 显式指定 af-mlir；AFX 自身未指定时读取 client 配置 |
| dump 路径 | AFX 和 AFXX replay 都没有独立 dump-dir 参数 |
| 客户端完整关闭/重启 | AFXX 负责等待收尾、调用 daemon stop、确认退出；restart 另更新 local 注册环境，不能描述为直接透传 afx restart |
| 上传确认 | AFXX 不确认平台上传完成，仅保存 AFX 的上传策略 |

这些覆盖差异不全部是缺陷，也不表示本次新增了对应能力。

## 文档修正

- 从 README 移除重复的 MCP 工具表，统一指向 [Agent 操作约定](AGENT_USAGE.md)。
- 工具表按当前 `afxx/mcp_server.py` 核对：验证提交使用 issue submit-verify；verify 仅 status/wait；case 包括 spec/history/compare；client 包括 shutdown 和独立工作负载控制。
- 区分 deploy/verify 等本机调用回执与 replay 的直接分组回执，避免错误查询 operation_status。
- 删除旧 `issue submit-verify --job-id`、`verify tasks` 用法，以及 env check 创建任务、replay 上传错误会报错等过时描述。
- 任务目录移至 [任务记录](TASK_RECORDS.md)，补充共享 retest 队列与批次 debug 目录。

## 验证结果

2026-12-07 修复验证：以同一本地 AFX `e2b1584` 运行 `tests/test_evidence.py`、`tests/test_afx_contract.py` 和 `tests/test_replay_adapter.py`，使用 `--require-afx-contracts`，共 **69 项通过**。未运行真实 NPU 任务。

以下为 2026-12-06 修复前的核对记录：

- 真实 AFX 契约检查：19 通过，1 失败；失败为上述 dump manifest 测试样例。
- MCP 测试：128 通过，1 个后台进程存活测试未纳入本次运行；该项与接口字段核对无关。
- 有效 seed 的独立复现：输入路径不匹配，输入文件关联为 unassociated，manifest 已提供 seed_short。

上述历史失败现已修复；本地契约检查不覆盖真实 NPU 调度与平台上传。
