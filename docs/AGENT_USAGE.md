# Agent 操作约定

本文是仓库中的导航入口。可执行的调用、结果判定和恢复规则统一维护在 `afx-issue-repair/references/`，随 Skill 安装；本页不复制这些规则。任务步骤与授权范围以用户请求及所用 Skill 为准。

## 按任务阅读

| 当前任务 | 唯一维护入口 |
| --- | --- |
| 配置选择、ID 区别、返回值与重试 | [调用与恢复](../skills/afx-issue-repair/references/operations.md#通用约定) |
| 初始化、检查、更新环境 | [环境管理](../skills/afx-issue-repair/references/operations.md#环境管理) |
| 客户端启停及业务状态 | [客户端管理](../skills/afx-issue-repair/references/operations.md#客户端管理) |
| 部署、等待及安装期间的协调 | [部署与等待](../skills/afx-issue-repair/references/platform-evidence.md#部署与等待) |
| 发布已检视总结 | [独立总结提交](../skills/afx-issue-repair/references/platform-evidence.md#检视后的独立总结提交) |

### MCP 工具与调用回执

工具选择、同步结果与后台回执的区别，见[随 Skill 提供的 MCP 约定](../skills/afx-issue-repair/references/operations.md#mcp-工具与调用回执)。宿主安装与支持范围见[接入兼容性](AGENT_COMPATIBILITY.md)。

### 复跑、单例结果与上传

批量提交、单例结果、上传策略及异常恢复，见[复跑与诊断证据](../skills/afx-issue-repair/references/replay-evidence.md)。

### 平台验证与执行证据

验证完成条件、失败任务和执行 UUID 查询，见[平台参考](../skills/afx-issue-repair/references/platform-evidence.md#平台验证与执行证据)。

### 证据分页与续读

远端文件清单与字节分页见[复跑参考](../skills/afx-issue-repair/references/replay-evidence.md#dump-与分页)；平台执行详情与字符分页见[平台参考](../skills/afx-issue-repair/references/platform-evidence.md#获取证据)。

## 文档分工与维护

- [README](../README.md)：给人阅读的安装、快速开始和常用命令。
- [修复 Skill](../skills/afx-issue-repair/SKILL.md)：修复流程、任务决策、授权边界与停止条件。
- [总结 Skill](../skills/afx-issue-summary/SKILL.md)：总结写作、模板和交付要求。
- Skill references：上述流程需要的操作规则，每项规则只维护一处；SKILL.md 在对应步骤引用。
- [命令参考](afxx-commands.md)、[配置说明](CONFIGURATION.md)：完整参数和配置；references 只保留影响操作判断的语义。
- [任务记录](TASK_RECORDS.md)、[接口核对记录](AFX_COMPATIBILITY_REVIEW.md)：目录、保留规则、版本核对及已知限制。

Skill 内的操作引用使用安装目录中的相对路径，不依赖 AFXX 仓库的 `docs/`。新增或调整操作规则时更新对应 reference，并检查 SKILL.md 的阅读入口；本页只更新导航。安装后的 Skill 通过 `afxx skills upgrade` 同步，不会因修改仓库文件自动更新。
