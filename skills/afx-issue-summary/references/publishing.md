# 总结发布

## 检视后的独立总结提交

仅在总结经过人工检视且用户明确要求提交时，使用 `afxx issue submit-summary --issue-id <issue-id> --summary-file <本地summary.yaml> [--request-key <去重键>]`；不是修复循环的自动步骤。

请求 key 默认根据 issue、租约和总结内容自动生成，手动指定时重试须复用原值。直接使用修复流程生成并检视过的 summary.yaml，无需再转换格式。YAML 是 AFXX 的本地输入约定，平台实际接收 JSON。

格式和写作要求统一遵循[总结 Skill](../SKILL.md)及其[模板](../assets/summary.yaml)。平台自动关联 issue 不替代对当前修复证据的核对。

需要本地领取记录、有效租约、knowledge 权限及平台 summarizing 状态。网络重试复用原文件和 request-key；内容或租约改变不能复用旧键。只有返回 status=resolved 和 knowledge_id 才报告平台归档完成。此命令会发布知识，而非保存待审草稿。

平台状态、租约或权限检查失败不视为发布成功；不自动释放租约。内容或租约改变后的 REQUEST_CONFLICT 需先核对，不换键盲目重发。
