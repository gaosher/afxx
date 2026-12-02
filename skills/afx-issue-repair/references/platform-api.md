# 平台 API 参考

## 何时读取

AFXX 帮助无法回答平台参数或响应字段的含义、实际响应与封装不一致，或需要确认未封装能力时使用本参考。常规领取、部署、复跑和验证继续使用 AFXX CLI/MCP，无需每次加载 OpenAPI。

## 权威来源

[AFX 平台 OpenAPI](https://autofuse.online/openapi.json) 描述平台 HTTP API。按需获取最新定义，不随 skill 打包完整快照。用户配置其他平台地址时，应核对该目标平台的 OpenAPI，不能用公共平台定义替代目标版本。

OpenAPI 说明平台能力；AFXX 的命令、参数和默认输出以已安装版本的帮助为准。仓库中的 `docs/PLATFORM_API_MAPPING.md` 记录封装关系，但有快照日期，不保证与在线平台同步，也不是已安装 skill 的必需依赖。

## 按接口查询

1. 用 HTTP 方法和路径定位 `paths` 中的操作，例如 `GET /api/issues/{issue_id}/rounds/{round_no}/tasks`，不要只按 summary 或命令名称猜测。
2. 读取该操作及路径级 parameters、requestBody、responses；按 `$ref` 继续读取实际引用的 schema。鉴权同时检查操作级及顶层 security 和相关 securitySchemes。
3. 只提取本次需要的接口和引用定义，不把整份 JSON 输出到 agent 上下文。同一任务可缓存下载文件，记录来源和获取时间；遇到契约差异再刷新。
4. schema 未声明的业务含义不能凭字段名推断；与实际响应有差异时分别记录定义和观察结果。获取失败时明确说明未核实最新版本，不把旧快照当作最新定义。

## 调用边界

优先调用现有 AFXX 结构化 MCP 工具或 CLI。发现平台新增能力，不代表 AFXX 已经封装，也不代表获得额外写操作授权。需要直接调用未封装 API 时，沿用本次目标平台、凭据和授权范围，不输出 token；不要据此重写 client 的心跳、任务领取或上传循环。
