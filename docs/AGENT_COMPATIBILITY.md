# Agent 接入与当前限制

本文描述 AFXX 当前实现的接入范围，区分 MCP 服务、自动配置和 Skill 安装。协议兼容不代表已经完成具体 agent 的端到端验证。

## 支持范围

| Agent | MCP 自动配置 | MCP 接入与验证范围 | Skill 安装/升级 |
| --- | --- | --- | --- |
| Codex | 支持 `afxx mcp upgrade --agent codex` | 已提供配置适配；有工具契约测试及日常调用实践，不保证所有客户端版本行为一致 | 支持 `--agent codex` |
| Claude Code | 未实现 | 可按其配置方式尝试注册 stdio 服务；尚未完成专项端到端验证 | 支持 `--agent claude-code` |
| OpenCode | 未实现 | 可按其配置方式尝试注册 stdio 服务；尚未完成专项端到端验证 | 支持 `--agent opencode` |
| DeepSeek Harness（dsh） | 未实现 | 尚未适配或验证，不承诺其 MCP 接入能力 | 未提供专用目标 |
| GLM 官方工具 | 未实现 | 尚未针对具体客户端及版本适配、验证；模型支持不等于客户端支持 | 未提供专用目标 |

Skill 安装只负责把包内资源放入相应目录，不会注册 MCP，也不代表完整修复流程已经在该 agent 上验证。

## MCP 服务的边界

- AFXX 提供 `afxx mcp` **stdio 服务**，由本机 agent 启动子进程。当前没有提供远程 HTTP/SSE 服务入口。
- CLI 与 MCP 共用业务实现，不需要为每个 agent 重写部署、复跑或平台查询逻辑。
- MCP 可选；具备终端执行能力的 agent 也可以通过 CLI 使用修复 Skill。
- MCP 服务运行在能访问源码、配置和 `npussh` 的本机，不需要在 NPU 上另装 MCP 服务。

## 安装与升级限制

`afxx mcp upgrade --agent codex` 支持首次注册和更新已有配置，指向执行该命令的 AFXX Python 环境。它不升级 AFXX 包，也不会重启已运行的 MCP 服务；完成后需要重连或重新开启客户端会话。

Claude Code、OpenCode 目前需要手动注册以下启动信息：

```text
command: /absolute/path/to/afxx
args: ["mcp"]
```

需要指定配置时，args 使用 `["mcp", "--config", "/absolute/path/config.yaml"]`。配置文件位置、字段结构及作用域由各 agent 决定；README 中的 `mcpServers` 示例不能不加区分地用于所有客户端。

不要依赖交互式 shell 自动激活虚拟环境。使用 AFXX 可执行文件的绝对路径，并确保该服务进程能找到 `npussh` 等本地工具。更新包后，已有服务进程可能仍加载旧代码，需重连。

## 尚未完成的跨 agent 验证

以下行为不能仅凭服务能启动就视为验证通过：

- 工具发现、名称前缀和参数 schema 是否正确展示。
- 结构化结果、错误码和分页信息是否完整保留。
- 权限提示是否能覆盖远端执行和平台上传。
- 长操作回执是否正常返回，以及调用超时、断线、重连后的恢复方式。
- Skill 是否被发现，以及能否按查询摘要、等待和证据读取约定执行。

部分长操作返回本机调用回执，需要查询 `afxx_operation_status`；调用完成不等于远端部署或平台验证完成。具体规则见[命令参考](afxx-commands.md#11-mcp-调用)。不同 agent 的等待能力仍需分别验证。

## 当前使用建议

Codex 可使用自动配置。Claude Code、OpenCode 可先安装 Skill，通过 CLI 使用；需要 MCP 时手动接入，并核验上述行为。dsh 和 GLM 工具待明确具体客户端版本与接入机制后再适配。

后续优先补 Claude Code、OpenCode 的 MCP 自动配置、升级和端到端验证；当前不扩大对其他客户端的兼容承诺。
