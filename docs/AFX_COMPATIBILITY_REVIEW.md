# AFX 接口核对记录

核对日期：2026-12-06。范围：本地 AFX `e2b1584` 与 AFXX 当前工作区（基于 `06cc70e`，含 replay 默认后端调整）。未拉取远端代码，未运行真实 NPU 构建、执行或生产平台请求；结论不代表全部版本的端到端兼容保证。

## 已确认的实现缺口

### 共享 dump 输入的任务关联

最新 AFX 的 `autofusex/workloads/fuzz/scheduling/debug.py` 使用 `Seed.parse(seed).short` 创建目录，manifest 同时记录十进制 `seed` 和 `seed_short`。AFXX 的 `afxx/afx/replay.py::diagnostic_manifests` 仍用 `case['seed']` 拼接 `inputs/<case-id>` 路径。

使用真实 SamplingConfig 生成有效 seed、通过 AFX register_case 写出 manifest 后，AFXX 计算的共享输入路径与实际短 seed 目录不一致。放在实际 inputs 目录中的文件仍可列出，但返回 `association_state=unassociated`，缺少正确的 task/attempt 关联。后端产物使用 manifest 的 task.directory，不受同一拼接问题影响。

本次仅记录，未修改执行代码。后续应根据 AFX manifest 的短 seed 信息修正关联，并覆盖共享输入和后端产物两类路径；不能按文件名猜测归属。

### 契约测试样例已过时

`tests/test_afx_contract.py::test_real_afx_dump_manifest_is_readable` 仍向 AFX 传入字面值 `seed`，并假定目录为 `/seed/`。最新 AFX 要求可解析的有效 seed，测试因此在 register_case 处失败，尚未覆盖上述输入关联问题。

应改用真实有效 seed 与实际目录，并补充共享输入关联断言。本次保留失败证据，没有通过放宽断言掩盖兼容缺口。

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
- 工具表按当前 `afxx/mcp_server.py` 核对：verify 仅 submit/status/wait；case 包括 spec/history/compare；client 包括 shutdown 和独立工作负载控制。
- 区分 deploy/verify 等本机调用回执与 replay 的直接分组回执，避免错误查询 operation_status。
- 删除旧 `verify submit --job-id`、`verify tasks` 用法，以及 env check 创建任务、replay 上传错误会报错等过时描述。
- 任务目录移至 [任务记录](TASK_RECORDS.md)，补充共享 retest 队列与批次 debug 目录。

## 验证结果

- 真实 AFX 契约检查：19 通过，1 失败；失败为上述 dump manifest 测试样例。
- MCP 测试：128 通过，1 个后台进程存活测试未纳入本次运行；该项与接口字段核对无关。
- 有效 seed 的独立复现：输入路径不匹配，输入文件关联为 unassociated，manifest 已提供 seed_short。

测试通过的部分不覆盖真实 NPU 调度与平台上传；在修复 dump 契约与关联缺口前，不应宣称契约检查全部通过。
