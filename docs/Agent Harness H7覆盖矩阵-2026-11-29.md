# AI Agent Harness H7 覆盖矩阵 · 2026-11-29

范围：只在现有 H5/H6 隔离树验证离线 Runtime 故障，不访问真实模型、业务外网、正式数据库、知识库或正式发布目录。实现未改生产代码；新增回归 `apps/api/tests/test_harness_h7_publication_reconcile.py` 与 `apps/api/tests/test_harness_h7_protocol_repair.py`，分别覆盖 provider 状态分类/旧发布入口重放，以及实际 Prep 串流截断恢复与有界停稿。H5/H6 遗留修改不计为 H7 变更。

## 运行与证据

风险专项基线：`h7-runtime-risk-suite-01.json`，175 项通过，无失败/错误/跳过；20 个真实 Harness worker 子进程，3,980 次 SQLite 连接均由守卫记录在隔离运行根，保护路径 unchanged。该报告涵盖强杀恢复、取消、迟到响应、预算、Research、协议错误、Store 提交、Gate、预览与发布旧版规则。

Research/协议/旧 Prep 补充：`h7-protocol-research-recovery-03.json`，135 项通过，无失败/错误/跳过；343 次临时 SQLite 连接、SDK 协议替身与相关现有 bounded repair / checkpoint 测试。该报告在最终 R9 测试修复之前运行，因此当前 H7 新增回归以之后的 R9 证据、R3 组合证据和最终全量报告为准。

R3 实际 Prep 串流恢复：`h7-r3-prep-protocol-03.json`，2 项通过、失败/错误/跳过均0；两个场景均调用真实 `run_prep(planning_only=True)`、真实 Anthropic SDK `MockTransport`、临时检查点和 review HTTP 协议替身。首个响应包含工具名和完整 JSON 参数、但缺少 SSE `message_stop`；循环记录 `incomplete_stream`、未登记候选且未执行工具，再使用既有单次传输补试提示恢复并通过规划审查。连续两个截断响应后恰好两次作者请求即停稿，无审查请求、无候选；父账本保留每次已知 token 和 `usage_complete=false`。执行期源快照不变，保护快照 unchanged。最初因 review fixture 输出不符合输入 claim ID 的测试失败保留在 `h7-r3-prep-protocol-01.json`/日志；修正的仅是测试协议替身，不计为生产缺陷或通过证据。

R9 实际旧入口故障注入：`h7-publication-writeback-08.json`，3 项通过，覆盖 R9 实际纵向测试和两项 provider taxonomy 测试；384 次 SQLite 连接均在临时目录，13 个 SDK mock transport fixtures，保护路径 unchanged。完整日志为 `publication-writeback-08.log`。较早 `h7-publication-writeback-01.json` 至 `-07.json` 与对应日志保留了注入、绑定输入、Course ID 派生及错误测试假设等诊断过程，不作为最终绿结果；没有覆盖或删除。

R9 的正例通过实际 legacy `job_runner._main()` / `_run_task()` / `_bound_prep()`、Prep 独立循环、发布审查、publisher、真实临时 SQLite 与 Anthropic SDK `MockTransport`。首次出版后，注入 `done` 状态写入失败；重试从原 binding / checkpoint 恢复，SDK 请求和作者调用数不再增加，发布目标字节 SHA/内容保持一致，旧已发布课程原字节不变，并将动作状态回写为 `done`。负例沿用 `test_publication.test_failed_publish_preserves_previous_published_bytes`：不合格候选不触碰旧发布字节。

最终 guarded discover：`.debug/harness-h5-o1-o2-20261129/h7-final-full-03.json`，840 项通过、失败/错误/跳过均0；23 个真实 Harness worker、15,410 次临时 SQLite 连接、516 次 SDK MockTransport，禁止/越界操作均0，`code_unchanged=true`，保护路径 `unchanged=true`。其 `matches_handoff_snapshot=false` 仅说明初始交接快照早于本轮新增测试及继承源更新，当前报告自身执行前后源快照一致。

所有运行均经 `.debug/harness-h5-o1-o2-20261129/run_guarded_tests.py` 安装的文件、SQLite、SDK、网络、子进程守卫。H7 接手清单及报告绑定的源清单位于 `.debug/harness-h7-20261129/handoff-snapshot.json`；专用临时服务未额外启动。本轮未触碰原 checkout 的 8100 `uvicorn --reload`。正式 DB/课程/知识库以及冻结保护路径仍按守卫报告核对 unchanged；H0 原始正式库历史指纹差异仍未归因，不由 H7 新快照替代。

## R1–R10 运行矩阵

| 场景 | 正例 | 反例 | H7 结论 / 证据 |
|---|---|---|---|
| R1 单来源搜索/抓取失败 | `test_research_incremental.test_http_fetch_error_is_returned_to_model_without_aborting_research`：403 工具结果作为错误回填，已保存的 6 份材料来源保留。 | `test_pipeline_stops_before_prep_and_publish_when_material_is_insufficient`：确有材料覆盖缺口时停止在 Research；Prep、发布及 Vault 同步均未发生。 | 通过；专项与协议回归报告。未调用真实搜索服务。 |
| R2 限流、超时、认证及未知 HTTP 状态 | `ProviderFailureTaxonomyTests.test_http_failure_classes_are_bounded_and_keep_usage_unknown`：协议替身覆盖 401/403/408/418/429/500/503/599 分类；停用可选备用凭据切换以单独验证状态分类，SDK max_retries=0。 | 同一用例断言单次 attempt、响应不可用时 usage 未知；`test_pre_response_timeout_is_retryable_once_with_usage_unknown` 验证超时一请求、可重试诊断及 unknown usage。备用凭据双 attempt 的独立上限由 `test_call_budget.test_fallback_is_two_attempts_for_one_logical_call` 验证。 | 通过；`h7-protocol-research-recovery-03.json`、最终全量报告。首轮 401 多一次请求是未隔离备用凭据 fallback 的测试错误，原失败报告保留；未发现无限重试。 |
| R3 SSE 半截、无效 JSON、参数错误及有界纠错 | `test_harness_h7_protocol_repair.PrepTruncatedStreamRecoveryTests.test_truncated_plan_stream_is_inert_then_bounded_retry_is_accepted` 实跑 Prep 独立循环和 SDK：截断工具流不登记候选，既有一次传输补试后完整规划被接受；检查点、请求次数、重试提示及未知用量均核实。完整链至预览由 `test_harness_worker_chain.test_one_child_reaches_exact_preview_and_original_dispatch_replays` 覆盖。 | `test_repeated_truncation_stops_at_existing_failure_limit_without_candidate` 两次截断后停止且没有作者以外的审查请求、候选或工具副作用；`test_llm_response.test_valid_looking_tool_is_rejected_when_stream_ends_early`、`test_partial_json_cannot_be_accepted_by_the_sdk_partial_parser`、`test_invalid_stream_block_index_is_a_safe_protocol_failure`、`test_non_object_tool_arguments_are_rejected` 继续覆盖无效流/参数的 SDK 入口负向边界。 | 组合缺口已补齐；只沿用已有 `MAX_TRANSPORT_RETRIES=1` 和失败上限，没有改生产循环/额度。没有新增进程级 Prep worker，因为本问题边界是 SDK 收流后独立循环是否执行工具，当前实际 Prep＋SDK＋检查点证据直接覆盖此边界；R4 进程退出另由真实 worker 场景覆盖。 |
| R4 进程退出/重启/双 worker | `test_harness_worker_recovery.test_closed_section_worker_reconciles_once_and_continues_without_rewriting`：真实 worker 在根 phase 已闭合、Store 未结算点 SIGKILL，确认 PID 死亡后对账幂等并同一 BudgetRun 继续；accepted 字节与作者调用数不变。并发认领反例/正例见 `test_harness_api.test_concurrent_continue_live_cancel_and_replay_do_not_double_spawn`。 | `test_unclosed_request_retains_owner_and_reservation_and_refuses_continuation`：真实 worker 在 request started 且 root phase 未闭合时 SIGKILL；保留 owner/预占/unknown，reconcile 返回阻塞，刷新/继续不 spawn。 | 通过，严格限于已持久闭合窗口；未声称任意强杀点可恢复。见风险专项报告与 worker protocol JSONL/观测记录。 |
| R5 取消、deadline、迟到响应 | `test_harness_worker_chain.test_live_cancel_revokes_before_sigterm_and_cannot_resume_or_submit`、`test_local_sse_deadline` 的 loopback SSE 实测。 | `test_harness_api.test_killed_unclosed_phase_stays_inspect_and_cannot_buy_past_unknown`、`test_harness_worker_budget`、H6 HTTP `test_exhausted_worker_budget...` 覆盖取消/期限后的新派发、追加预算绕过与迟到结果；迟到响应不得提交。 | 通过；实际进程/隔离 loopback/SQLite。迟到服务端可能继续计算不等于费用已知，账本保留 unknown。 |
| R6 文件与 SQLite 提交窗口 | `test_commit_protocol.test_first_commit_interruption_recovers_only_complete_known_version`、`test_database_failure_recovers_last_committed_plan` 验证已知完整候选按原提交凭据恢复。 | `test_commit_protocol.test_unknown_external_change_cannot_be_reconciled`、`test_corrupt_immutable_version_is_not_overwritten` 与 `test_harness_recovery.test_unregistered_attempt_staging_file_does_not_block_retry` 验证未知/孤立/损坏字节不能冒充已接受成果或覆盖不可变文件。 | 通过；临时文件与实际 SQLite/事务。跨文件和 SQLite 不形成原子事务，依靠候选哈希和重新核验。 |
| R7 候选、证据、契约及规则版本变化 | 同哈希/依赖不变时 `test_harness_recovery.test_preview_is_read_only_and_produces_stable_plan` 与精确候选重放复用已有证据。 | `test_harness_research_review` 的候选篡改、上下文变化、依赖字节变化；`test_harness_final_review.test_changed_reviewer_or_prompt_policy_invalidates_saved_report`；`test_harness_recovery.test_user_approved_new_contract_creates_new_revision_and_stales_old_plan`。 | 通过；受影响成果阻断、补审或新 Revision；仅显示变化不作为旧契约授权依据。 |
| R8 耗尽与显式追加 | `test_harness_worker_budget.test_deadline_then_explicit_budget_preserves_unknown_and_local_counters` 实际 worker 账本证明追加后继续。 | 同用例及 `test_harness_recovery.test_exhaustion_requires_new_budget_and_does_not_reset_prior_ledger`：普通 continue 不增加预算、不清零计数/unknown；新预算需要显式授权与独立 BudgetRun。 | 通过；首次/追加均在临时 SQLite 与 ledger。 |
| R9 发布后状态回写失败 | 新增 `PublicationWritebackRecoveryTests.test_status_write_failure_replays_publish_without_authoring_or_losing_old_course`：真实旧 worker/Prep/审查/发布，注入 `done` 回写失败后重跑，只补状态、不重复 SDK/作者请求；已发布字节与旧课程保持。 | `test_publication.test_failed_publish_preserves_previous_published_bytes`、`test_stopped_task_cannot_replace_published_course` 验证发布失败或失权时旧发布物不被覆盖。 | 通过；全过程仅临时发布目录。H7 新测试最终证据 `h7-publication-writeback-08.json`。 |
| R10 硬 Gate 失败而语义通过 | `test_harness_reports.test_gate_failure_precedes_semantic_pass_and_uses_safe_reason_code` 明确记录语义审查 supported/pass，而硬 Gate 阻断；报告分栏保留两个结论。 | `test_publication.test_gate_failure_is_not_reclassified_as_semantic_review_failure`：Gate 失败时不发起语义请求仍然阻断；`test_harness_final_review.test_gate_failures_precede_actual_sdk_calls` 验证实际 SDK 调用前硬闸。 | 通过；Gate 优先，语义结论不能覆盖硬 Gate。 |

## E1–E12 映射与 H8 边界

| 验收 | H7 对应证据 | 结论 |
|---|---|---|
| E1 契约一致 | H6 `test_harness_api.test_new_revision_requires_new_complete_contract_and_stale_plan_blocks`；H5 Research/Plan 实际 worker 同契约哈希 | H7 运行行为通过；仅证明当前离线调用链，不代表旧笔记入口已迁入。 |
| E2 身份与单 owner | H5 worker recovery、H6 concurrent continue/cancel/replay | 通过：Attempt/Revision/BudgetRun 绑定、owner CAS、无双派发。 |
| E3 预算预占与结算 | H7 worker 两个强杀窗口、provider taxonomy、call_budget fallback | 通过；断点 unknown 与已知用量区分，备用 key 是有界的第二 attempt。 |
| E4 Deadline 与迟到隔离 | `test_local_sse_deadline`、H6 HTTP late-response 和 worker budget 案例 | 通过已测期限边界；真实供应商在途计费未知仍不能推断为零。 |
| E5 取消与 owner 栅栏 | live cancel、stale owner/epoch 与双 worker 测试 | 通过。 |
| E6 Gate 不可绕过 | R1/R6/R10、publication Gate 及候选字节检查 | 通过已覆盖的来源、证据、字节、依赖和硬 Gate。 |
| E7 语义审查边界 | Research admission 与 review receipt 政策变化/缺失/partial 用例 | 通过离线语义收据边界；模型审查不等于人工结论。 |
| E8 版本与证据继承 | R7、双 Revision active 指针预览/拒绝/确认 | 通过；仅继承哈希/依赖/收据均相符的 accepted 产物。 |
| E9 原子提交与幂等 | R6、R9、强杀对账重放 | 通过已测崩溃窗口；文件和 SQLite 仍非跨介质原子事务。 |
| E10 恢复与资源授权 | R4、R8、continue/new_budget/new_revision/cancel | 通过，闭合/未闭合 phase 分界保持严格。 |
| E11 负向阻塞与人工质量 | R1/R10 负向材料/Gate 阻断 | H7 的确定性 Runtime 负向阻塞通过；**H8 人工盲审与关键项第二人复核未执行**。 |
| E12 发布与回滚 | R6/R9、精确候选确认、旧活动版及旧发布字节保留 | 通过隔离字节/指针行为；不代表正式发布或生产回滚授权。 |

H7 通过只表示当前冻结源快照下 R1–R10 已列出的离线 Runtime 场景及适用 E 项通过；不扩大到 H8真实模型/材料质量、具名盲审、H9 迁移或 H10 自动恢复。H8 仍需独立授权的真实模型/供应商运行、冻结材料/案例、成本与时间上限，以及盲审安排。旧/笔记入口与无定位证据兼容缺口、H0 历史正式库指纹差异仍保留。

## 变更归属与回退

H7 源码增量为 `apps/api/tests/test_harness_h7_publication_reconcile.py` 与 `apps/api/tests/test_harness_h7_protocol_repair.py`；另在 H5 的 `.debug/harness-h5-o1-o2-20261129/run-inventory.json` 注册两个 H7 测试，使现有守卫对其执行前后哈希校验。新增 H7 说明/覆盖矩阵、接手快照、日志和报告均在隔离树。没有生产模块、Agent 循环、HTTP/OpenAPI、前端、核心实体或依赖变化；没有改写 H5/H6 失败记录、保护快照、H6 原 patch 或数据文件。回退时只移除这两个 H7 测试、矩阵/实施记录及 H7 状态行，并从测试 inventory 中移除相应测试路径；保留 `.debug/harness-h7-20261129/` 和 H5 证据目录中的全部失败与成功证据，不回退继承代码、不提交、不合并、不回拷原热重载目录。
