# Agent 操作约定

本文是仓库中的导航入口。命令帮助优先用 `afxx_help(command=<命令>)`，无对应 MCP 工具时用 `afxx <命令> --help`；流程约束维护在对应 Skill，取证细节按需查阅其 references。任务步骤与授权范围以用户请求及所用 Skill 为准。

## 按任务阅读

| 当前任务 | 唯一维护入口 |
| --- | --- |
| 配置选择与修复流程 | [执行约定](../skills/afx-issue-repair/SKILL.md#执行约定) |
| 初始化、检查、更新环境 | `afxx_help(command="env")`，无对应 MCP 工具时用 `afxx env --help` |
| 客户端启停及业务状态 | `afxx_help(command="client")`，无对应 MCP 工具时用 `afxx client --help` |
| 部署、等待及安装期间的协调 | [部署与等待](../skills/afx-issue-repair/SKILL.md#22-部署) |
| 发布已检视总结 | [独立总结提交](../skills/afx-issue-summary/references/publishing.md#检视后的独立总结提交) |

### MCP 工具与调用回执

工具参数以当前 MCP schema 和 `afxx_help` 为准；回执查询使用 `afxx_operation_status`，参数以工具 schema 为准。宿主安装与支持范围见[接入兼容性](AGENT_COMPATIBILITY.md)。

### 复跑、单例结果与上传

抽样、提交与结果流转见[总编排复跑步骤](../skills/afx-issue-repair/SKILL.md#23-复跑)；结果字段与取证见[复跑与诊断证据](../skills/afx-issue-repair/references/replay-evidence.md)。

### 平台验证与执行证据

验证完成条件见[验证操作](../skills/afx-issue-repair/references/platform-evidence.md#平台验证与执行证据)；失败任务和执行 UUID 查询见[定位证据](../skills/afx-issue-repair/references/platform-evidence.md#获取证据)。

### 证据分页与续读

远端文件清单与字节分页见[复跑参考](../skills/afx-issue-repair/references/replay-evidence.md#dump-与分页)；平台执行详情与字符分页见[平台参考](../skills/afx-issue-repair/references/platform-evidence.md#获取证据)。

## 文档分工与维护

- [README](../README.md)：给人阅读的安装、快速开始和常用命令。
- [修复 Skill](../skills/afx-issue-repair/SKILL.md)：修复流程、任务决策、授权边界与停止条件。
- [功能指导](../skills/afx-issue-repair/references/functional.md)、[精度指导](../skills/afx-issue-repair/references/accuracy.md)、[性能指导](../skills/afx-issue-repair/references/performance.md)：类型特有的复现、取证、分析及验收要求；未实现的方法明确暂停。
- [总结 Skill](../skills/afx-issue-summary/SKILL.md)：总结写作、模板和交付要求。
- Skill references：按需读取的取证细节；流程约束保留在 SKILL.md 对应步骤，避免重复命令帮助。
- [命令参考](afxx-commands.md)、[配置说明](CONFIGURATION.md)：完整参数和配置；命令用法以当前安装版本的帮助为准。
- [任务记录](TASK_RECORDS.md)、[接口核对记录](AFX_COMPATIBILITY_REVIEW.md)：目录、保留规则、版本核对及已知限制。

Skill 内的操作引用使用安装目录中的相对路径，不依赖 AFXX 仓库的 `docs/`。新增或调整流程约束时更新对应 Skill，并检查相关引用；本页只更新导航。安装后的 Skill 通过 `afxx skills upgrade` 同步，不会因修改仓库文件自动更新。
