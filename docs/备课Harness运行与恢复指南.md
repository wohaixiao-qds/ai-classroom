# 备课 Harness 运行与恢复指南

> **当前执行范围（2026-12-01）**：用户已授权将 Codex 分支的 Harness 实现合入原项目 `main`，使用 `/Users/zhangyu/CodeDevelopment/ai-classroom` 的正常后端 `8100` 和前端 `5273`。下文关于“仅隔离工作树”“不回拷原项目”“禁止启动时初始化”的限制属于对应历史切片，不再限制本次已授权整合；正常应用启动仅执行 Harness 索引的增量初始化。实验数据库、任务、账本和未确认候选不迁入正常数据目录。代码合并、页面可用、真实生成、H8 与人工质量验收仍须分别判断，合并不代表 H8 通过。

> 2026-11-29 更新：第0节说明当前隔离工作树中的统一 Harness H5/H6 路径；第1～5节保留2026-11-26旧 Prep 的历史操作和局部政策，不应套用于新 Task。整体不变量以[统一 Agent Harness 设计](Agent%20Harness统一设计.md)及[统一开发计划](Agent%20Harness开发计划.md)为准。代码存在、隔离机制通过、真实模型运行和人工质量通过分别记录；本文不授权正式迁移或启用。

2026-11-28 起，课程终审报告使用 H4 v3 Gate/复审格式；Prep 规划审查 `review_plan()` 会生成内容寻址的准入报告，记录材料绑定、证据分配、目标考核 schema、规划结构和 deadline Gate。Research→Prep 交接也会在 `require_reviewed_material()` 生成并校验阶段准入报告，记录快照/结构/证据/上下文/覆盖收据 Gate 与必需证据语义审查摘要。报告保存在 `data/research/harness-reports/<stage>-<report_hash>.json`，相同哈希路径只接受相同字节。覆盖收据缺失、错绑或非通过，证据审查有缺项，或任一必需 verdict 非 `supported`，都会阻断进入 Prep；`partial/uncertain` 不按通过处理。课程终审旧 v2 报告不会授权新的发布/重发布，但仍有效的旧课继续保持已审可见，不批量改写旧课程或报告。H4当时仅实现阶段报告；2026-11-29的H5隔离路径已贯通 Task/Revision/WorkItem/BudgetRun/Attempt 身份，精确范围见[H5接线实施记录](Agent%20Harness%20H5接线实施记录-2026-11-29.md)，不能把旧入口一并算作已迁移。

Research 报告只保存安全哈希、Gate 状态码和审查摘要，不把来源正文/引文全文复制进报告。报告由当前材料重建，候选、目标上下文、覆盖审查请求、提示/规则或模型策略变化都会使旧收据无法通过当前 Gate。报告存在本身不等于人工质量通过，也不表示该材料已发布或已绑定全链 Task。

2026-11-28 起，H5 增加显式 Harness Runtime 服务：`preview_recovery_plan(task_id)` 从只读 SQLite 快照和 `data/harness-ledgers/<task_id>/<budget_run_id>.json` 生成无副作用计划；`start_planned_attempt()` 重新核对计划哈希后通过 owner epoch CAS 认领单个 WorkItem，再把 Attempt 身份装入共享 H3 ContextVar；`authorize_new_budget_from_plan()` 只接受仍然有效且已耗尽的计划，事务内再次核对 owner epoch 和当前 BudgetRun；`cancel_harness_attempt()` 撤销 owner、推进 epoch，并将未完成用量留为 unknown。计划可给出 `reuse / review_only / revise / blocked / inspect`，硬 Gate 未通过不能通过 `HarnessStore.accept_candidate()` 接受，成功 Attempt 也必须绑定已接受候选。

H5 的预览领域边界还提供 `prepare_preview`、`confirm_preview` 和 `reject_preview`。`current_revision_id` 表示正在准备的工作版本，`active_revision_id` 只在用户确认精确预览候选后更新；新版本准备期间旧活动版本继续保留。预览确认在事务外重建完整 WorkItem 图、候选/接受字节、Gate与语义报告及依赖，提交前再次核对文件和运行快照，再由 SQLite 事务切换活动指针；文件和 SQLite 并非跨介质原子事务，后续读取仍核验确切字节。owner epoch、候选 SHA-256 与幂等键阻止旧执行者或过期确认切换版本。拒绝记录理由并保持旧活动指针。H5实际后台worker接线已在隔离树通过，H6增加下述HTTP及生成中心适配；正式数据迁移、正式启用与H8真实模型质量验收未完成。

新路径为明确确认契约→Task→`executor.start_harness_step(..., run_to_preview=True)`→固定 `job_runner --harness-run`→各独立循环→精确候选→用户确认→活动版本。旧 `/jobs/resume`、`/jobs/restart` 保持原语义，未被悄悄改为H6操作，也不自动回填旧任务；只有标题或自由文本的旧点单不能推断 H1 批准。H6当前实施与证据见[H6实施记录](Agent%20Harness%20H6实施记录-2026-11-29.md)。

## 0. 统一 Harness H6：当前隔离路径

### 0.1 使用范围与完整契约启动

本节对应 `/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom`。不要把代码回拷至正在被原 `uvicorn --reload` 监听的目录，也不要拿旧正式端口验收新接口。当前授权只允许临时数据库、独立本地服务、协议替身和浏览器验收；H0历史正式数据库指纹差异仍未归因，正式迁移和启用另行准入。

生成中心的新契约任务与旧 Prep 历史分开展示。创建前须检查完整学习契约：`contract_id/version`、`goal`、`scope.included/excluded`、`operations`、`pass_criteria`、`depth`、`prerequisites`、`evidence_requirements`、`applicability`。未知先修保留 `unknown`，不伪装为已确认。操作项包含可观察动作及掌握证据；通过标准、证据条件和适用边界也须一并展示，不能仅确认课程标题。

1. `POST /api/v1/harness/contracts/preview` 接收完整契约，返回去除 `approval` 的契约及规范化 `contract_hash`；这只是预览，不创建任务或调用模型。
2. 用户核对内容后，`POST /api/v1/harness/tasks` 提交同一 `contract`、`expected_contract_hash`、`confirmed=true`、`confirmed_by`、`reason`、`idempotency_key`、`project_key`。服务端验证内容哈希，以该次明确HTTP操作生成批准时间及批准记录；客户端自带的批准元数据不是授权凭据。内容变动后必须重新预览和确认。
3. 创建只保存契约并原子建立Task、Revision、初始2700秒BudgetRun及Research→Plan图，不启动worker。刷新详情后，按服务端 `capabilities` 明确继续才开始实际链路。

模型工具清单没有契约批准、追加预算、创建版本、预览确认或活动指针权限。HTTP授权人字段是本地操作审计，不是新增多租户身份认证体系。

### 0.2 HTTP接口与读写边界

以下路径均以 `/api/v1/harness` 为前缀。同步薄router把SQLite、文件和进程操作交由服务层执行，不在async事件循环内直接阻塞。

| 方法及路径 | 输入或返回要点 | 副作用边界 |
| --- | --- | --- |
| `POST /contracts/preview` | 完整 `LearningContract` → `contract/contract_hash` | 纯契约校验，无任务/模型操作 |
| `GET /tasks?limit=100` | 有界任务摘要，`limit`为1～200 | 只读；缺新索引时返回空列表，不创建数据库 |
| `POST /tasks` | 完整确认请求 → `HarnessOperationResult` | 创建新Task，不派发 |
| `GET /tasks/{task_id}` | 契约、版本、工作项、资源、停止原因、合法能力 | 只读，不认领、不对账、不恢复 |
| `GET /tasks/{task_id}/recovery-plan` | 完整 `HarnessRecoveryPlan` | 无模型、无写入的确定性计划 |
| `POST /tasks/{task_id}/continue` | 原计划及幂等键 | 核对计划/CAS后派发实际固定worker |
| `POST /tasks/{task_id}/new-budget` | 原计划、正整数时间增量、授权人、理由、明确确认及幂等键 | 新建BudgetRun，不自动继续 |
| `POST /tasks/{task_id}/new-revision` | 原计划及新的完整契约确认请求 | 新建Revision及初始图，不自动继续 |
| `POST /tasks/{task_id}/cancel` | 预期Revision及owner epoch | 先撤权，再尽力向核实身份的进程发信号 |
| `POST /tasks/{task_id}/reconcile` | 明确Attempt及预期owner epoch | 核对已退出进程的持久结算，不派发 |
| `GET /tasks/{task_id}/preview` | 通过核验的确切候选CSL JSON | 只读，`Cache-Control: no-store`，ETag为候选哈希 |
| `POST /tasks/{task_id}/preview-decision` | 预期Revision/epoch/候选哈希、决定、操作人、理由及幂等键 | 确认才切换活动指针；拒绝保留旧版 |

契约、HTTP请求及响应的唯一类型来源是后端Pydantic/FastAPI OpenAPI；前端从生成的 `api.gen.ts` 派生类型，不手写另一份共享生命周期。候选预览使用既有CSL schema，本轮未改变CSL内容契约。

### 0.3 运行详情如何读取

| 字段 | 含义与处理 |
| --- | --- |
| `task.revision_id/revision_no/contract_version` | 当前工作版本及契约版本；不等于当前阅读版 |
| `task.active_revision_id` | 最近用户确认的活动课程；新版本准备或拒绝期间仍可读 |
| `contract` | 该工作版本的完整批准契约 |
| `plan.plan_hash/snapshot_hash` | 计划及其快照指纹，必须原样随对应操作提交；前端不得自行重写计划 |
| `plan.expected_owner_epoch/budget_run_id/revision_id` | 操作的并发前置，任一变化均须刷新核对 |
| `plan.work_items[].decision/reason_code/source_hashes` | 复用、仅补审、首稿/接续/受限修订、阻塞或检查及来源依据 |
| `work_items[].candidate_hash/accepted_hash` | 保存候选与已接受成果分别呈现，存在候选不等于通过 |
| `work_items[].inherit_reason/stop_code` | 继承依据及安全停止码；不返回原料正文或模型思考 |
| `resources.current_*/remaining_active_seconds` | 当前BudgetRun授权、已用及计划余额，活动时间不含排队/人工等待 |
| `resources.task_authorized_seconds/task_used_seconds/budgets` | 全Task累计授权、累计已用和每次授权记录，不随恢复清零 |
| `resources.reserved_active_seconds/usage_unknown/balance_verified` | 在途预占、未知用量及余额是否可验证；不可验证时页面显示“余额待核验” |
| `resources.logical_calls/request_attempts` | 逻辑调用与底层实际请求分列；`call_limit/attempt_limit=null`表示全链绝对上限待校准 |
| `capabilities` | 服务端合法操作清单；按钮取自此字段，不能由前端按状态猜测可恢复性 |
| `stop_code/next_step` | 稳定停止原因与建议下一步；资源不足、缺证、完整性未知分别处理 |
| `preview/reconcile_attempt` | 精确预览身份/URL及已退出进程的对账参数；只在适用时出现 |

阶段进度从WorkItem派生为调研、规划、逐节、终审、预览，不另存一份可决定执行的stage。`accepted`指该工作项通过必要Gate及审查，不代表课程已由用户确认；Task只有确认精确候选后才成为 `delivered`。候选URL仅供候选预览，正式阅读使用活动课程API；不能把候选链接当发布链接。

### 0.4 人工操作区别、幂等与冲突

| 操作 | 必须满足什么 | 不会做什么 |
| --- | --- | --- |
| `continue` | 有效只读计划允许继续、当前身份及余额有效；worker认领复核CAS | 不创建预算，不改契约，不重写有效accepted成果 |
| `new_budget` | 当前有效计划明确耗尽，用户确认活动时间正整数增量及理由 | 不清零Task/旧ledger/局部计数/unknown，不自动派发；授权后刷新再继续 |
| `new_revision`（重建） | 新完整契约经明确确认、版本/目标及原计划核验通过 | 不原地修改已接受规划，不删除旧结果，不用新版本遮盖inspect，不自动派发 |
| `cancel` | 预期Revision与epoch仍有效 | 不保证供应商停止计费；不把未知用量退款；不删除旧确认课程 |
| `reconcile` | 能证明原worker已退出、唯一根phase已闭合、请求/账本完整且身份匹配 | 不补算未知尾部，不追加资源，不直接继续 |
| 确认/拒绝预览 | Revision、epoch、候选哈希及确切字节仍匹配 | 不调用作者；拒绝不切活动版本；确认不能接受未审新字节 |

初始授权2700秒与Prep局部额度是不同层次：新BudgetRun只增加明确授权的资源，不重置规划3＋2、修订次数或旧unknown。新Revision也不是隐式追加预算入口。

创建、继续、追加预算、新版本及预览决定使用幂等键；超时后只重试原请求体和原key，结果的 `created=false`表示返回已处理结果。相同key更换理由、额度、契约或候选不是合法重放。取消、对账依赖明确身份与幂等状态判断。并发点击可能得到同一结果或409，但只能有一个有效owner；页面提交中禁用重复操作，网络结果未知时保留原请求供显式重试，不能自动换key循环提交。

HTTP 404表示Task/索引不存在，接口不会借此自动迁移；409要求刷新或检查，不能自动追加授权；422表示请求/schema或契约校验不合法。业务错误在 `detail.code/message`，常见码为：

| 错误或停止码 | 含义与下一步 |
| --- | --- |
| `harness_not_found` | 任务或运行索引不存在；核对隔离根/Task，不自动建表 |
| `contract_hash_mismatch`、`contract_unapproved` | 契约已变更或未确认；重新展示完整契约并明确确认 |
| `task_plan_mismatch`、`stale_plan`、`view_changed` | 任务/计划不匹配或读取期间状态变化；刷新并重新核对，不盲重提 |
| `state_conflict` | owner、版本、幂等请求或当前状态发生冲突 |
| `invariant_blocked`、`operation_blocked`、`local_io_unavailable` | 身份/依赖/产物、操作前置或本地IO核验失败；检查记录，不靠增加预算放行 |
| `budget_exhausted` | 当前有效预算耗尽；仅服务端允许时显式追加资源 |
| `user_cancelled` | 已撤销执行权，保留历史及unknown；普通刷新不会唤醒 |
| `worker_interrupted_inspect` | 已确认旧进程退出；可请求核对，核对是否成功仍取决于持久证据 |
| `task_has_active_owner` | 恢复计划不可认领；可能仍是正常运行，页面显示持权worker进展或取消，不显示继续 |
| `unclosed_worker_phase`、`ledger_has_unresolved_request_reservation` | 根phase或请求预占未闭合；保持inspect，不清started、不归零退款 |
| `ledger_integrity_unknown`、`sqlite_and_file_ledger_usage_mismatch` | 账本完整性或跨介质使用量不一致；保留现场并检查 |
| `accepted_plan_revision_required`、`needs_material`、`final_review_blocked` | 按实际停止项处理已接受规划冲突、材料缺口或终审问题；追加资源不是内容合格证明 |

稳定码用于定位，不包含原料、凭据、owner能力或原始异常。未知码保留展示并检查当前实现，不把所有阻塞统一解释为可重试。

### 0.5 unknown与强杀恢复边界

H5已验证的可恢复点是：首节accepted、根worker活动phase已持久闭合、Store结算前强杀。确认旧PID已退出后显式 `reconcile`，复核原ledger并幂等登记interrupted，再按新计划使用同BudgetRun继续；首节哈希及作者次数不变。

若进程在请求started、根phase未闭合时被杀，无法证明最后一段活动时间，保留原owner、原ledger、unknown和预占。GET不自动对账或spawn；重复对账也不能凭空补齐尾部。此时不提供 `continue/new_budget/new_revision` 绕过，不能使用停机墙钟、清started、删文件或提高测试额度“恢复”。更广强杀点的前向覆盖属于H7，当前不承诺任意点恢复。

历史BudgetRun仍可能有unknown，显式合法新BudgetRun不会抹掉它；`usage_unknown=true`不等于所有未来操作永久禁用，具体能力仍由当前完整性与恢复计划决定。供应商缺usage或连接关闭也不证明费用为零。

### 0.6 隔离验收、显式初始化与回退

导入应用、启动服务和worker前，先确认工作树、空闲端口及代理目标，安装文件/SQLite/SDK/网络/子进程守卫并向子进程继承。显式指定临时 `DATA_DIR`、`COURSES_DIR`、`TRACES_DIR`、`KB_DIR`、`HARNESS_LEDGER_ROOT`、`TMPDIR`；独立核查 `settings.web_public_courses`，它不随 `DATA_DIR`迁移。Store数据库及artifact根、Research/Prep缓存与审查报告/检查点、局部预算、日志、trace和ledger均须位于批准临时根。密钥使用离线哨兵，SDK只允许已登记的协议替身，业务外网连接为0。

新索引由隔离夹具显式初始化；`harness_store.initialize()`会写入schema，不能放进应用导入、GET或普通状态刷新中。数据库缺失时列表可空，但创建任务返回404而非偷偷建表。本段不是正式迁移命令，也不授权对正式库运行初始化。浏览器服务必须代理专用临时API，不能沿默认Vite代理误连正式8100端口。保护清单在验收前后只读复核，当前区间unchanged不代表H0历史指纹差异已解决。

旧接口保留明确映射：`/jobs/resume`继续旧绑定的可恢复工作；`/jobs/restart`在既有边界内创建独立旧运行并保存 `job_run_history`，不等于H6 `new_budget`，也不创建新的批准契约。旧HTTP语义、旧历史读取及学习数据保留，旧/笔记入口不自动迁入新Task；无定位证据的笔记材料与Plan Gate兼容缺口不伪造证据修补。

本轮复现入口使用现有 `.debug/harness-h5-o1-o2-20261129/run_guarded_tests.py` 和唯一label，禁止覆盖旧报告；命令及源哈希以对应JSON证据为准。`h6-handoff-baseline-20261129-01.json`证明825项H5接手基线通过；H6 HTTP10项及确认审计修复后的54项API/预览/活动版/阅读器组合通过；`h6-final-full-20261129-02.json`为最终835项隔离全量，15,026次临时SQLite、23个真实Harness child，禁止操作0、原保护unchanged。扩展258文件快照、前端/定向静态检查、浏览器桌面与375～1440 CSS像素交互、专用服务退出核验及失败诊断见[H6实施记录](Agent%20Harness%20H6实施记录-2026-11-29.md)；未把既有Store E501或全库递归mypy问题写成通过。第三轮sendmsg守卫告警保留为失败记录；第四轮严格loopback响应adapter复验干净，不能混淆两者。

增量Research Trace可能尚无review或total成本；HTTP以null、观测页以“未知”呈现，已知部分只求已知值并显示未知条数，显式0仍为0。读取不因缺失成本500，也不能据此推断费用归零。本轮浏览器发现并修复该读取契约缺陷，未改变生成/审查门槛。

确认及拒绝理由均保存并绑定幂等请求；同key更换理由返回409。旧H5未提供确认理由的调用保留None及原哈希语义；活动读取按决策记录中的实际理由核验，不要求将旧记录迁移或伪造理由。

H7 离线 Runtime 故障矩阵和当前验收结论见[实施记录](Agent%20Harness%20H7实施记录-2026-11-29.md)与[覆盖矩阵](Agent%20Harness%20H7覆盖矩阵-2026-11-29.md)。R3 已用实际 Prep 规划循环与 Anthropic SDK `MockTransport` 验证：截断 SSE 不执行工具、已有一次传输补试可接受有效规划，连续截断则在当前失败限额停稿并保留 known tokens/unknown usage；见 `h7-r3-prep-protocol-03.json`。在 root phase 已闭合、Store 尚未结算的已测窗口，确认旧 PID 退出后可幂等对账并同 BudgetRun 继续；请求 started 但 root phase 未闭合时，状态必须保持 inspect/unknown/预占，不允许 continue、new_budget、新 Revision 或自动 spawn。H7 没有承诺任意强杀点均可续跑。H8仍需另行批准的真实模型与冻结材料运行，并安排人工盲审/第二人关键项复核；这些运行说明不构成授权。

回退时先关闭新创建/派发入口，按授权停止本轮专用服务及已核实身份的worker；保留Task、旧ledger、unknown、候选、Trace和活动版本。只回退本轮增量及生成类型，不用HEAD整文件覆盖继承修改、不把隔离树回拷原热重载目录、不清库、不自动复活旧未结束任务、不回滚用户之后的学习数据。隔离API和浏览器通过只证明机制和交互，不是正式启用、H8真实模型质量或人工盲审通过。

以下第1～5节保留历史任务 `PREP-HARNESS-REPAIR` 的旧Prep语义，对应2026-11-26完整修复报告PH-1～PH-6；其1800秒、action/binding、restart和静态发布规则不替代第0节的新Task规则。历史实施结果及未通过项另记在《备课Harness修复实施与验证-2026-11-26》。

## 1. 旧 Prep 入口：在生成中心如何处理停稿

停止新增调用与材料充分是两件事。任何预算耗尽都不会自动跳过规划、逐块证据或整课目标验收。

| 页面提示/能力 | 可以做什么 | 会保留什么 |
| --- | --- | --- |
| 继续未完成审查 | 在原有剩余预算内恢复未评项；有效旧意见按输入、模型和规则哈希复用 | 原候选、已用预算、审查断点 |
| 继续 | 取消进程确已退出、检查点与输入有效时继续；正文完整只差终审时直接使用终审保留，已审且只差发布/完成回写时重放提交，均不重启作者 | 原课程 ID、检查点 ID、版本记录 |
| 本次预算已用完 | 查看缺口与草稿；明确授权后可通过下述 API 创建独立新运行，当前没有新增前端按钮 | 原绑定快照、草稿、耗尽的账本、未完成项 |
| 完成目标所需原始材料不足 | 按明确缺口补充真实材料，后续显式建立新的材料版本 | 旧证据与缺口，不会用自造示例代替必需真实资料 |
| 当前产物需要检查 | 先核对检查点、材料或版本冲突；不要通过改 JSON/清空账本强行继续 | 冲突现场与旧版本 |

任务详情可以展开“未解决缺口”和“保存的产物位置”。没有创建正文时显示实际规划候选或断点，不能把预留的课程 ID 当成已有课件。服务端也会检查恢复能力，直接调用恢复接口不能绕过禁续跑状态。

历史记录缺少完整计数时按只读检查处理。系统不会推算未知调用为零，也不会为了显示“继续”给旧课自动补一份预算。本轮只做盘点，不批量迁移旧任务、重审旧课程或修改学习记录。

## 2. 开发者：循环与资源规则

保留独立 Agent 循环及共享基础设施，不引入总调度 Agent。状态决定工具面：初稿只接收 `sections`；候选被拒后只接受绑定当前候选哈希的局部 `patches`；已接受规划的变更必须带修订理由、版本并重审。审查 `claim_id` 与 `section_id` 分开。只有可唯一证明的 claim 别名才能由程序定位为 section，程序不改裁判结论。

未接受候选的目标/复杂度，只有审查明确拒绝对应字段时才可改；通过后的规划继续冻结。不能借修订把整课目标降级、改掉其他已通过节，或重发写节额度。规划有限协议纠错与传输补试各自计数，恢复不重置。

### 2026-11-26 追加：初始规划 3＋2 政策

这是现有备课循环的受控修订政策，不新增 Agent 或 ReAct 循环，也不改变课程 s3 的主题。
工具定义、局部修订上下文及执行器共同使用逐节字段白名单：只展示被拒节及其可改字段，
`goal/complexity` 仍需审核明确授权，补证只允许追加冻结材料中的合法 ID。结构与内容门禁均保留。

- 新任务的 `runtime.planning_policy.version=1`：默认 3 次内容调用，每次最多追加 1 次，累计最多追加 2 次。
  初稿及被拒的内容补丁仍计数；传输补试、协议纠错及冻结材料查证沿用独立上限。
  已接受规划后的 `plan_repair` 额度不变。
- 追加必须已经完成至少两轮不同候选的有效复审。按“节 ID＋问题类型＋目标字段”合并重复检查后，
  原问题集合须严格减少，剩余问题不得新增或加重。同一份复审最多解锁一次追加。
  未完成审查、必要材料缺失或没有新进展，均不追加；连续两次有效修订无进展则停稿。
  此处“新增”是审核意见的新问题定位，不代表已证明作者新引入错误；审核新发现或分类变化
  也会保守阻止自动追加。任务 47 的历史审核只读回放即触发此条件，详见本轮证据包。
- 扣除既有终审保留后，还为正文保留“建骨架 1 次＋每节写作及审查各 1 次”的最低请求数；
  预算单位按本节原文包、复杂度输出额度及审查输出额度估算。追加阶段的作者、备用传输和并发审查
  在父账本调用入口共同受此保留额约束，不能在并发中越过保留线。
- 正文最低时间按各节 `basic/intermediate/complex` 的 1/2/3 权重，每权重 30 秒估算。
  每次追加还须剩余至少 240 秒；这 240 秒由该次作者和复审共用，恢复不重新计时，父级 1800 秒不延长。
  这些是待真实耗时校准的工程保留初值，不是完成整课所需资源或质量的保证。
- 策略、复审问题指纹、追加原因及资源记录与已用额度一起持久化。旧断点没有此政策时按 version 0 读取，
  保留原 3 次上限，不追溯补发。任务 47 的失败记录和账本不变，也不会自动重新派发。

无须数据库迁移、新依赖、模型配置或前端契约变更。新启动的正式 worker 读取新代码后使用该政策；
不要为此重启、清零或续跑正在执行／已耗尽的旧任务。前端任务事件记录追加及拒绝原因，
原有停稿缺口继续保留；`remaining_budget` 仅追加数值型规划余额。

本轮父预算的初始资源政策：

| 项目 | 当前值 |
| --- | --- |
| 备课父墙钟 | 1800 秒；不代表主题调研到出课全链期限 |
| 正文前保留终审时间 | 120 秒；是待真实耗时校准的初值，不是已测 P95 |
| 父级逻辑请求 / 底层尝试 | 100 / 112；备用 key 补试是同一逻辑请求下的新 attempt |
| 终审保留逻辑请求 / 尝试 | 12 / 16；作者定点修订不能支出该保留 |
| 预算单位 / 终审保留 | 4,000,000 / 400,000 |
| 审查修复共享池 | 根账本最多 3 次；并非每批各给 3 次，恢复不补充 |

预算单位是**请求 JSON 的 UTF-8 字节数 + 请求的最大输出 token 数**，用于保守预占，并非供应商 tokenizer 测量或人民币成本。供应商返回的输入、输出、cache read/create 分别记录；缺字段保留 `null`，`usage_complete=false`，不把未知记零。即使返回已知 token，保守输入预占值仍保留，不能把这一列当实际付费 token 总数；字节与 token 的换算也不是经过证明的严格上界。

规划接受后才从实际剩余时间扣掉终审保留，再按 `basic/intermediate/complex` 的 1/2/3 权重分配各节时间；分配基数、各节额度和已用量一起保存。恢复后不按原始 1800 秒再分一次。复杂度是资源政策，不能证明教学难度或课件质量。

恢复详情中的 `seconds` 是父墙钟余额，`usable_seconds` 是当前阶段可用余额：普通作者阶段扣除 120 秒终审保留，`ready_for_final_review / final_review_pending` 可使用保留。可用时间不足 1 秒按零处理。`ready_to_publish` 重放仍校验已审版本，但不再要求模型调用额度。

调用前将时间预占写入断点：作者请求最多预占 240 秒，可能包含审查的工具及终审预占该阶段剩余期限；正常结束按实际耗时结算。若进程在途被取消或终止，旧 action 无权结算，恢复把 `reserved_time_s` 转记到 `charged_unknown_time_s`，不重复扣账，也不当免费时间退回。因此一次强制中断可能耗尽剩余阶段额度；这是保守止损边界，不代表上游恰好运行了同样秒数。不要手改这两个字段来恢复额度。

审查各批先获首审机会，随后消耗共享修复池。并发 worker 使用父上下文，调用前原子预占，自动 SDK 重试关闭。整个预算台账由作者、规划审查、写节审查、整课审查和定点修订共用；旧 `trace_prep` 的作者汇总不能替代父账本。

## 3. 开发者：提交、恢复和取消

- 课程 ID、资源路径必须留在批准目录内；绝对路径、父目录、反斜杠及符号链接越界均拒绝。
- 单文件使用同目录独占临时文件，写入/flush/fsync 后原子替换；替换前做文件哈希比较与有效 action 检查。
- 规划保存不可变 `.plan-versions/<文件名>/<sha256>.json`，`.commit.json` 记录前后哈希，SQLite `plan_hash` 是授权指针。正常恢复只协调已知提交中断；任意外部改动仍报冲突。
- 首次提交若文件完整、不可变版本与提交日志一致而 DB 指针未提交，可由当前有效 action 补齐指针；否则保留现场。后续提交中断回到 DB 授权版本。
- SQLite 短事务将取消/接管与最终提交串行化。旧 action 的正文、报告、检查点均不得写回当前任务。
- 发布在同一份源字节上完成解析、验收和提交前复核；前端副本必须与该源快照逐字节相同。单课发布不会遍历无关坏课或复制整棵资源目录。
- 已审状态的发布重放不再需要模型额度；仍须通过输入/检查点/报告完整性检查和发布前复核。

版本文件和账本是运行产物，勿手工清零、删掉以“解锁”任务。原恢复协议未引入数据库迁移或依赖；下述重新运行入口会增量创建历史表，不重建既有表。`flock` 适用于当前 Unix 本地环境；未实现 Windows 等价锁。文件 `fsync` 与原子 rename 不代表目录已做 `fsync`，本轮不承诺断电后的完整持久性。

每次模型调用有绝对期限，SSE 超时会尽力关闭连接，迟到结果不交给调用方；后台工作线程有上限。HTTP 客户端关闭不能证明模型供应商已经停止计算或计费，异常断线用量仍按 unknown 保留。

## 4. 故障定位与验证

### 显式创建新运行（2026-11-26）

普通点单与`/jobs/resume`只继续当前绑定，预算耗尽等不可恢复状态会在派发前返回409，
不会再创建一个立即失败的action。重新运行是另一项明确操作，不会随普通重试自动发生。

前置条件：当前任务已结束、旧进程确已退出，恢复能力为`budget_exhausted`；冻结材料通过
现有门禁及指纹复核，大纲课程的目标/范围未变化，而且旧课程没有发布副本。
缺材料、产物损坏、审核服务故障或已完成课程不能通过此入口绕过其对应处理流程。

使用步骤：

1. 先按`GET /api/v1/jobs/detail?kind=...&target=...`读取当前失败任务的`job.id`及缺口。
2. 确定要花独立预算重新生成后，使用该ID调用下述POST。示例中的ID须替换为刚读取的值，
   不要用脚本自动追取最新ID并循环重派。

```sh
curl --get --request POST 'http://127.0.0.1:8100/api/v1/jobs/restart' \
  --data-urlencode 'kind=outline_prep' \
  --data-urlencode 'target=Agent Harness 全景::Agent 循环:模型只出请求，执行与停止都在 Harness' \
  --data-urlencode 'expected_action_id=替换为当前失败任务ID'
```

3. 成功返回新`action_id`。旧绑定完整快照存入`job_run_history`；新action、新绑定ID和
   预留课程ID在同一SQLite事务内建立，材料JSON与哈希原样继承，规划指针清空。
   旧课程、规划、材料、审查文件、恢复状态与账本不移动、不清零。新worker按新绑定创建
   独立runtime及父账本，当前初始规划政策为version1。
4. 相同`expected_action_id`重复请求返回已创建的同一action，不重复派进程。
   并发或过期请求可能返回409，应读取详情核对，不能自动换新ID重试。
5. 详情新增`previous_runs`，只显示历史绑定/课程ID、前后action及归档时间，不返回原料正文。
   历史未交付草稿始终排除在正式课程目录之外；旧worker继续受action提交守卫阻挡。

部署前备份`apps/api/data/classroom.db`，让API与新worker加载同一代码版本。
历史表通过现有建表路径幂等追加，不需重建数据库或安装依赖；既有action、绑定与学习表
在首次使用前不做批量回填。HTTP类型须从当前FastAPI OpenAPI重新生成。
本轮实际测试调用了同一正式路由函数，没有为测试重启已有服务。

若新进程启动失败，新绑定仍保留并显示失败，正常继续操作可接管它；相同重开请求不会
反复启动进程。若发现问题，先停止该新任务，再回退本次入口代码和生成类型，保留历史表
与全部运行产物；不要用旧数据库备份覆盖之后的学习数据，也不要把旧账本恢复到新ID下。

本次入口离线回归从`apps/api`执行：

```sh
PYTHONPATH=.:tests .venv/bin/python ../../.debug/prep-new-run-20261126/verify.py
```

510项测试通过，含新增18项入口/事务/并发/幂等/版本隔离测试；Ruff、定向严格mypy、编译、
diff检查均通过，606个保护文件未变、外网和供应商SDK构建均0。真实出课另记运行报告，
离线通过不等于已生成或发布课程。

先看任务详情的 `phase / stop_code / resume_policy / issues / artifact_locations / remaining_budget`，再按对应路径查看父预算和审查断点，不要先重派。

父账本位于 `data/research/budgets/prep-<binding-id>.json`，恢复能力侧车在 `data/job-state/<binding-id>.json`。规划/正文/审查分别通过文件哈希和材料指纹关联；同名课件不是恢复归属依据。

离线回归从 `apps/api` 执行：

```sh
PYTHONPATH=.:tests .venv/bin/python ../../.debug/prep-harness-implementation-20261126/verify.py
```

该脚本拦截正式 SQLite 可写连接、供应商 SDK 构建及外网 socket，仅允许本机慢 SSE 夹具；检查本轮变更文件 Ruff、严格 mypy、编译、差异及正式保护文件指纹。前端运行 `pnpm lint`、`pnpm build`，HTTP 类型从当前 FastAPI OpenAPI 生成，静态 CSL 无变化时只检查漂移。

本次 3＋2 政策的独立验证入口同样从 `apps/api` 执行：

```sh
PYTHONPATH=.:tests .venv/bin/python ../../.debug/prep-planning-policy-20261126/verify.py
```

预期全量 unittest、Ruff、定向严格 mypy、编译及差异检查通过，正式保护文件变化为零，
供应商 SDK 构建及外网连接为零。本机 SSE 夹具连接不计作外网或真实模型调用。
若追加未获批准，先查看 runtime 的 `planning_policy.decision` 和 `reviews/grants`，
区分缺少进展、正文保留资源不足、时间不足及上限耗尽；不要手改 `version/grants/stage_calls`。
若审核服务不可用，继续使用既有“继续未完成审查”；恢复仍共享原有追加记录及截止时间。

只读历史盘点：

```sh
apps/api/.venv/bin/python .debug/prep-harness-implementation-20261126/inventory.py
```

盘点脚本只用 SQLite `mode=ro` 和文件读取，不调用可能建表/补列的 `_conn()`。真实派发脚本会封存源码、输入、schema/prompt 哈希和完整父账本，并为本实施版设置单次派发标记。不要删除该标记来挑一个成功结果；首次阻塞先回查证据。

### 规划考核与缺证复核（2026-11-26，PREP-GAP-CLOSURE）

新规划工具使用 `goal_check.checks`，每项保存 `operation/question/pass_rule`。
题目和总判分由程序按项组装，总门槛为全部满足；不能单独提交较宽松的总通过条件。
已保存的旧 `question/pass_rule` 契约继续兼容，仍接受原有语义审核。
结构对应不等于语义合格：操作是否考到、标准是否充分、跨 SDK 字段归属是否正确，
继续由规划审核和最终正文验收检查。新格式修订必须修改逐项契约，不能只覆盖总判分。

局部审核的 `missing_evidence` 先进入 `material_gap` 复核，输入为同一冻结材料的全部证据
摘录及上下文，不联网、不补充调研。复核仍计入父预算并沿用绝对截止时间，完整输入和
请求先保存到规划审核工件；缓存绑定模型、规则和输入指纹。

- 库内找到候选：退回作者定点补充本节 `evidence_ids` 并修订，不能自动接受规划。
- 确认必需原料缺失：须引用整课不可删减目标，保存查证范围与材料哈希后才允许
  `needs_material` 停稿；官方说明性示例不能冒充真实运行记录。
- 复核不完整、无法判定、响应格式错误或服务故障：保留候选并按未完成审查处理，不能放行。
- 老断点只有局部缺证意见、没有全库复核记录时，可通过原“继续”入口重审；作者调用、
  父账本、已消耗时间和追加记录全部保留，不因兼容转换补发额度。

本机后端使用已有虚拟环境，无依赖或数据库迁移。先让运行中的 worker 结束，
新启动的 worker 使用当前代码；本轮不自动重启 HTTP 服务。离线验证：

```sh
cd apps/api
PYTHONPATH=.:tests .venv/bin/python ../../.debug/prep-gap-closure-20261126/verify.py
```

预期测试及静态检查通过，SDK/外网/正式数据库可写连接均为零；结果见该目录的
`validation.json` 与 `tests.log`。排查缺证时查看规划审查工件的 `material_gap_review` 和
问题上的 `gap_verification`；候选 ID 只是补证线索，不能作为已通过的证明。
回退前先停 worker，仅回退本次考核编译、缺证复核和旧断点重审增量；保留已有预算、
旧草稿和审核记录，不通过删除断点或回退数据恢复额度。

## 5. 回滚与质量边界

回滚应按阶段只回退本轮补丁，保留用户原有未提交修改、草稿、版本、账本和审计记录。先停止相关进程，再处理兼容读取；不能让不识别 runtime v2 的旧代码直接续写新断点。需要回退发布时只能选仍有有效报告且哈希匹配的版本，不能关闭门禁。未经授权不执行正式数据回写、自动晋级、删除、依赖升级、提交或推送。

本次政策的修改前源码另存于 `.debug/prep-planning-policy-20261126-before/`。
回滚时只移除本次 `planning_policy`、逐节补丁 schema 和受保护预算的增量，保留该快照之前已有的 PH 修复；
不要用 Git HEAD 整文件覆盖当前工作区。已消耗的调用和追加记录不回退，历史停稿不自动变成可续跑。

完整成功替身测试只证明机制；固定材料真跑只证明该次输入、模型、通道和额度下的交付结果。自动门禁通过后，仍需人工核查全部目标、题面/判分、协议代码和真实轨迹声明，再抽查其他事实。已有人工抽查入口和版本化标签继续使用，未由人完成前不能声称独立人工核验通过。
