# Agent 接入与当前限制

AFXX 提供一套 stdio MCP 服务，各 Agent 仅使用不同的注册配置。自动配置成功表示文件已更新，不代表客户端已连接或完整修复流程已验证。

## 支持范围

| Agent | MCP 自动配置 | Skill 安装/升级 |
| --- | --- | --- |
| Codex | `afxx mcp upgrade --agent codex` | 默认或 `--agent codex` |
| Claude Code | `afxx mcp upgrade --agent claude-code` | `--agent claude-code` |
| OpenCode | `afxx mcp upgrade --agent opencode`；支持 V1/V2 | `--agent opencode` |
| DeepSeek Harness（dsh） | `afxx mcp upgrade --agent deepseek-harness`；默认 web profile | 未提供专用目标 |
| GLM 官方工具 | 尚未针对具体客户端适配 | 未提供专用目标 |

Skill 安装与 MCP 注册是独立操作。具备终端执行能力的 Agent 可以只通过 CLI 使用 Skill。MCP 服务没有 Codex 专用业务分支，也不提供远程 HTTP/SSE 入口。

## 注册与升级

先在 AFXX 所在 Python 环境安装 `afxx[mcp]`，再选择目标：

```bash
afxx mcp upgrade --agent codex
afxx mcp upgrade --agent claude-code
afxx mcp upgrade --agent opencode
afxx mcp upgrade --agent deepseek-harness --profile web
```

命令支持首次注册和更新已有注册，启动信息统一为当前 Python 的绝对路径及 `-m afxx.cli mcp`。它不升级 AFXX 包、不修改业务配置、不重启客户端；完成后重连 AFXX MCP 或重新启动对应 Agent/profile。

| Agent | 配置位置与范围 |
| --- | --- |
| Codex | `$CODEX_HOME/config.toml`，默认 `~/.codex/config.toml` 的 `mcp_servers.afxx` |
| Claude Code | 用户级 `~/.claude.json` 的 `mcpServers.afxx`；设置 `CLAUDE_CONFIG_DIR` 时使用该目录下的 `.claude.json` |
| OpenCode | `$XDG_CONFIG_HOME/opencode/`（默认 `~/.config/opencode/`）中已有的 `opencode.json` 或 `opencode.jsonc`；均不存在时创建 `opencode.json`；可用 `OPENCODE_CONFIG` 指定文件 |
| DeepSeek Harness | `$DSH_HOME/profiles/<profile>/cordis.patch.yml`，默认 `~/.dsh/profiles/web/cordis.patch.yml`；须先初始化该 profile |

只更新目标文件内的 AFXX 启动字段，保留其他服务、环境变量、禁用开关、超时设置及原有 `--config` 参数。JSONC/TOML 注释保留；DeepSeek YAML 保留注释和 `!!js` 等标签，不执行表达式，序列化时可能调整缩进。实际变更前自动备份原文件，重复执行无变化时不写文件、不新增备份。

返回 `agent`、`config`、`command`、`args`、`changed`、`backup` 和 `reconnect_required`；OpenCode 另返回 `format`，DeepSeek 另返回 `profile`。不会在响应中打印已有环境变量或凭据。

同名远程服务、不符合预期的启动参数、重复键、错误结构或无法解析的配置会报错并保留原文件。配置是符号链接时拒绝覆盖。不要把注册成功理解为已获得客户端工具执行权限。

### Claude Code

自动配置仅操作用户级注册，不改项目 `.mcp.json`、项目授权和信任记录。项目或其他来源存在同名服务时，需在 Claude Code 中核对实际生效的配置。通过 `claude mcp get afxx` 或 `/mcp` 检查注册和连接。

### OpenCode

已有配置通过 `mcp.afxx`（V1）或 `mcp.servers.afxx`（V2）识别格式；尚无可识别结构时读取本机 `opencode --version`。无法识别时要求显式指定：

```bash
afxx mcp upgrade --agent opencode --opencode-format v1
afxx mcp upgrade --agent opencode --opencode-format v2
```

显式格式不能转换已有的相反结构；版本迁移由 OpenCode 处理。V1 的 `enabled`、V2 的 `disabled` 及其他设置保持原值。两个配置文件同时存在时要求用 `OPENCODE_CONFIG` 选择，避免写入一个实际被另一文件覆盖的注册。项目配置仍可能覆盖用户级注册，完成后用 `opencode mcp list` 核对。

### DeepSeek Harness

`--profile` 选择注册 MCP 的 DeepSeek 配置实例，不是浏览器模式或传输协议。默认 `web`，可省略；使用自定义实例时例如传 `--profile work`，只修改该实例的 patch。MCP 始终使用 stdio。

在指定 profile 的 patch 中插入 `id: mcp-afxx`、`name: '@deepseek-ai/dsh-mcp-client'`、`config.serverName: afxx` 的 stdio 条目；重复执行更新该条目。其他 profile 不随之修改。若 profile 尚无 `package.json`，先通过 DSH 初始化，再运行注册命令。

已有同名的独立 `dsh-mcp-client` 或 `dsh-mcp-manager/server` 条目可更新。若同名服务由 patch 的 manager `config.servers` 管理，或存在多条注册，命令报冲突，不另造第二个 AFXX 服务。自动配置不解析所有继承 bundle、全局 patch 或运行中 Settings；这些来源已有同名服务时，先统一其归属，再注册。自定义 profile 必须能够加载官方 `dsh-mcp-client`；AFXX 不安装 DSH 插件包。

此适配只注册 MCP，不添加专用 Skill 安装目标。重启或重载选定 profile 后检查 `afxx` 服务及其工具是否出现。

## 运行与验证边界

MCP 服务运行在能访问源码、AFXX 配置和 `npussh` 的本机，不需要在 NPU 上另装服务。不要依赖交互式 shell 自动激活虚拟环境；服务进程仍需能找到 `npussh` 等本地工具。

自动化测试覆盖各配置格式、首次注册、重复升级、设置和注释保留、冲突拒绝、CLI 参数，以及从生成配置启动共享 stdio 服务的工具发现和调用。另在隔离配置目录验证了本机 Claude Code 和 OpenCode 1.18.31 的 `mcp list`，均能连接 AFXX。这些检查不代替完整修复流程验证；OpenCode V2 和 DeepSeek Harness 尚未在真实客户端中验证。

实际接入后检查：工具 schema、错误和分页信息是否完整；长操作回执能否继续查询；断线恢复、权限提示和 Skill 发现是否符合预期。调用回执和业务完成判定统一见 [Agent 操作约定](AGENT_USAGE.md#mcp-工具与调用回执)。

## 上游配置依据

- [Claude Code MCP](https://code.claude.com/docs/en/mcp)：stdio 注册、用户级作用域和项目覆盖。
- [OpenCode MCP](https://opencode.ai/docs/mcp-servers)、[V1 迁移](https://opencode.ai/docs/migrate-v1)：本地命令、V1/V2 配置结构。
- [DeepSeek MCP client](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md)、[profile](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/boot/app-boot/README.md#profiles)：stdio 条目及 profile patch。
