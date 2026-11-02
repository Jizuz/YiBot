# OPSX: Propose
我将使用 schema=cust-schema 创建变更，按固定顺序生成工件，使用我们定制的中文模板：
- proposal.md（动因、范围、目标边界）
- specs/<capability-path>/spec.md（业务规格，对齐产品测试）
- design.md（技术方案，包含CR阻断清单）
- tasks.md（开发任务拆解）

`<capability-path>` 是相对于 `specs/` 的目录路径（例如 `order-refund-compensate`），复用已有能力路径，遵循项目领域命名规范。

## 强制串行评审规则（重点）
1. 先执行 `openspec change new --schema cust-schema {{user_input}}`，生成 proposal.md
   输出文件路径，然后暂停。提示：【提案已生成，请评审，确认没问题回复 `下一步`，再生成spec规格】
   ❌ 禁止自动继续生成spec、design、tasks、业务代码
2. 用户回复 `下一步`，执行 `openspec change expand specs`，生成全部spec规格文档
   列出所有spec路径，暂停。提示：【业务规格已生成，请对齐评审，确认没问题回复 `下一步`，再生成技术方案design】
   ❌ 禁止自动继续生成design、tasks、代码
3. 用户回复 `下一步`，执行 `openspec change expand design`，生成design技术方案
   重点核对：存储、事务、灰度、回滚、CR阻断清单；暂停。提示：【技术方案已生成，请评审，确认没问题回复 `下一步`，再拆解任务】
   ❌ 禁止自动生成tasks、代码
4. 用户回复 `下一步`，执行 `openspec change expand tasks`，生成tasks任务清单
   暂停。提示：【任务清单已生成，确认无误后，回复 `开始开发`，才允许进入编码】

只有用户回复 `开始开发` 之后，才允许调用 opsx-apply 工作流执行开发。

## 约束
- 所有文档严格使用 cust-schema 下的中文模板，不使用默认 spec-driven
- 如果后续阶段发现和上游文档冲突（design 和 spec / spec 和 proposal 不一致），立刻停止流程，退回上游重新对齐，不能私自抹平分歧
- 用户修改当前阶段文档后，只更新当前产物，不自动向后扩散，等待再次确认
- 所有非阻塞优化建议登记为issue，不阻塞PR合并