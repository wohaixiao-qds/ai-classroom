# 统一 Agent Harness 实施记录：H3

日期：2026-11-28。状态：**H3 共享账本、调用观测、工具尝试和累计 Deadline 机制已实现并通过隔离回归；正式入口尚未接入，H5 才负责把 Task/Revision/WorkItem/BudgetRun 绑定到 Research/Prep 生命周期。** 本轮没有真实模型、外网、正式数据库写入、知识库写入、课程发布、迁移或提交。

## 实现范围

- `app/core/call_budget.py` 新增可选的 `HarnessLedger` 与 `harness_budget_context`。账本以 `task_id`/`budget_run_id` 为身份，保留 revision/work item 关联、logical call、request attempt、usage 完整性、active time、工具动作和未知用量；不设置全链 logical/attempt/token 数值上限，保留现有 Prep `CallBudget` 局部策略。
- `app/core/llm.py` 在 Harness context 下为每次模型逻辑调用预占并登记每个底层尝试；完整响应结算 usage，响应中断、传输异常或缺 usage 保留未知状态和预占。Harness context 下关闭 SDK 无界自动重试，已有 key fallback 仍表现为一个 logical call 的多个 attempt。
- `app/core/deadline.py` 增加共享 Deadline 合并逻辑。调用方显式阶段期限与 Harness 累计活动期限取较小值；无显式期限时也不会越过共享期限，迟到结果由既有线程/流关闭和提交前检查隔离。
- `app/agent/tools.py` 给 `web_search`、`web_search_multi`、`fetch_page`、`read_snapshot`、`read_notes` 连接共享工具记录；`_net_retry` 在已有工具 logical call 下为每个底层网络尝试单独记账。工具无供应商 usage 时按工具完成语义记录，不伪造模型 token 费用。

## 循环边界与取舍

本轮没有改 Research、Prep、Tutor 的循环、提示词、工具清单或终止条件。每个循环仍独立运行；它们通过 `harness_budget_context` 选择性接入共享底座。H5 负责在确定性入口创建并传递该 context，不能从旧 action/binding 猜测映射。这样保留现有 Prep 恢复和局部预算行为，避免在正式入口尚未完成时把旧运行误标为统一 Harness 运行。

账本只保存模型/工具请求的安全摘要（模型、上限、流模式、请求字节数和哈希），不保存 prompt、工具参数正文、响应、思考或凭据。账本是 H3 的离线/隔离实现；正式 Task/BudgetRun 的事务映射、Trace 实体关联和跨进程 owner 仍由 H5/H2 生命周期接线完成。

## 验证

定向 H3 前置与回归测试使用临时目录、临时 SQLite、MockTransport、MagicMock SDK client 和本机 loopback SSE：

- H0～H2/H3 前置五组：42 项通过（契约 8、Harness Store 13、固定案例 6、LLM 响应 12、loopback Deadline 2）。
- H3 新增 `tests/test_harness_runtime.py`：4 项通过，覆盖模型 logical/attempt/usage、工具动作、unknown usage 预占和累计期限阻断。
- H3 与既有账本/LLM/SSE 回归组合：27 项通过。
- H3 修改文件 Ruff 通过；`app/core/call_budget.py`、`deadline.py`、`llm.py`、`agent/tools.py` 及新测试严格 mypy 通过。

没有运行会触及正式 `apps/api/data/classroom.db` 的全量测试，也没有执行正式迁移或真实供应商探测；H0 正式库基线差异仍保持原待归因状态。

## 未完成与后续

- H3 机制尚未由 H5 入口绑定真实 Task/Revision/WorkItem/BudgetRun，也尚未把 Research→Prep→review 的父账本 ID 做全链实跑核对。
- 工具的本地/网络耗时已可记录；可靠费用换算、跨进程数据库账本落位、取消时供应商计费确认和全链调用/attempt/usage 上限等待后续 Eval 校准。
- 本轮只更新代码、隔离测试和状态文档，未提交或推送。
