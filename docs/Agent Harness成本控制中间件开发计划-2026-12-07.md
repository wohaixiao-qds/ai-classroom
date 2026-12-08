# Agent Harness 成本控制中间件开发计划

日期：2026-12-07

总任务：**COST-DEV-01**

实施依据：[成本控制中间件设计](Agent%20Harness成本控制中间件设计-2026-12-07.md)，以下简称“设计”。

状态：**次数/活动秒账户已在授权的二分查找世代启用，正常大纲预览及代理确认已通过，唯一第一课真实生成中；其余真实覆盖按§10分别记录。J4仍有工程与供应商依据缺项，现金硬控未启用。唯一切片进度见 §10。**

## 1. 目标、授权与交付范围

用户已明确要求“依托现有设计文档，写开发文档并且派发窗口干这个活”。本任务承接设计中的 COST-01～06，授权开始实际开发，不停留在二次设计、接手声明或只读审计。设计文档中“本次不实施”描述的是设计形成时的范围，不撤销本次开发授权。

交付结果是一套确定性的成本管家：在真实模型和工具派发前，以同一份 SQLite 账务核验部署、用户、Task/会话/job 的累计额度；按实际用量结算；用单步护栏、必要收尾保护及业务进展判断支持任务在额度内继续。替换重复硬帽是交付的一部分，不能只增加账本后保留旧限制继续否决。

- 生成链：同一课程的调研、规划、正文、审查和返修共享 Task 累计授权；父大纲与子课程分别授权。
- 交互链：答疑、定位、笔记及其他模型消费者按稳定 conversation/job 归属，共用用户和部署账；关联汇总不重复记费。
- 首期资源硬控：先接有明确授权的模型请求次数、活动秒及单步边界；token 观察与请求估算单位分别保留。
- 现金硬控：可靠价目、套餐证据和请求上界满足后启用；不具备条件的路由明确标“费用未知/现金硬控未启用”。

遵循 [AGENTS.md](../AGENTS.md) §2.0：快速检查后沿合法任务与预算直接真实运行，发现普通实现缺陷就修复并继续，不扩建模拟测试矩阵作为前置。本文不授予新的资源数额、旧任务继续生成、其他课程生成、真人确认、发布、学习记录或外部知识库写入权限，也不授权远程推送。确有未明确的额度、具体运行目标或政策交接时，只暂停依赖该决定的操作，其他实施继续推进。

本专项只替换设计明确列出的成本管理规则；[统一设计](Agent%20Harness统一设计.md)中的内容 Gate、owner/epoch、人工确认及发布规则继续适用。H0～H10、O1～O5 和 H8 的状态仍由原文档维护，不因本专项完成而自动通过。

## 2. 开工基线与既有改动

文档核查基线为原项目 `main`，设计提交 `75684cc`、风险规则修订 `fff587b`；执行窗口以接手时实际 HEAD 为准，先记录差异再修改。复用现有 FastAPI/Pydantic、SQLite、模型适配和 React UI，不以新建 Redis、预算服务、LLM 网关或依赖为前置。

### 2.1 已核实的实现缺口

| 位置 | 当前实现 | 本次要接通的行为 |
| --- | --- | --- |
| `core/harness_store.py` | schema v6；`BEGIN IMMEDIATE`、busy timeout 10000ms；已有 Task/Run/owner；启动时已调用 `initialize()` | 增量迁移、权威账户、不可变授权、原子预占与结算 |
| `core/call_budget.py` | `HarnessLedger` 文件账与 `CallBudget` 局部账仍参与否决和计时 | 新政策只由数据库准入；文件作为审计，移除重复扣款与计时 |
| `core/harness_resources.py` | 当前 Run 容量、阶段固定次数、下游估计混合参与判断 | Task 累计、业务续行与资源判断分离、版本化收尾计划 |
| `services/harness_runtime.py` | 恢复依赖文件账与 DB 活动秒一致，追加入口主要处理时间 | 与新账同步切换恢复、异常核账和各维授权 |
| `core/llm.py` | `create()`已有挂点，`stream()`直接透传；非 Harness 仍可能 SDK 隐藏重试/备用 key | 每个真实 provider attempt 独立准入、流式终态与 unknown |
| Agent 与工具入口 | 作者轮数、基础写数、局部总量、检查点及工具清单共同限制执行 | 同政策替换所有旧否决点，保留次数历史与独立行为护栏 |

第一课当前是**正文候选可读、等待用户审阅、未发布**，不是旧的局部额度阻塞状态。Task `7347bad9f5a64ac7b68f3975e3ff57a0` / Revision `f8caf8d459b94d31ae6e96003dbcf2ab` / Run `f6a973dbf9654365a92d34348dbfb3e0`；最近记录为 236/360 模型请求、5335.298544/9000 活动秒、预占 0，历史工具 unknown 和现金未知保留。此处是交接快照，执行前只读刷新；不因本次开发自动迁移或续行该课。历史“9＋57＞63”已有重复储备计算反例，不能继续作为真实余额不足证据。

### 2.2 六项继承未提交改动

接手时必须先保存下列文件的完整 diff 与字节 hash；不要恢复、覆盖或整文件纳入本次提交：

1. `apps/api/app/core/harness_store.py`
2. `apps/api/app/schemas/jobs.py`
3. `apps/api/app/services/harness_api.py`
4. `apps/web/src/features/studio/HarnessTasks.tsx`
5. `apps/web/src/types/api.gen.ts`
6. `docs/H8真实全链验收任务清单-2026-12-02.md`

本专项确需修改前五个重叠文件时，在现有版本上作最小变更，提交只纳入本专项 hunk。生成类型通过 OpenAPI 重建，保留既有 schema 对应结果，不手改生成文件。H8 清单不属于本专项。若无法安全区分归属，保留完整工作区并报告，不以 `git restore/reset` 清理。

## 3. Agent 循环实施前的设计交接

本节落实 AGENTS.md §1.4 对 Agent 循环的先解释要求。以下取舍均来自用户已经要求实施的设计，不再把同一方案变成逐文件许可；遇到设计以外的行为变化，先报告具体取舍。

1. **循环结构**：Research、Prep、系统大纲与 Tutor 仍各自运行独立的“组上下文→调用模型→执行工具→回填观察→判断下一步”。共用成本管家，不合并成一个中央大循环。模型每次实际请求和真实工具补试分别记账，worker Attempt 不等于 provider attempt。
2. **工具与回填**：继续按 Agent 精选工具。模型提交真实动作，程序校验、保存，再把实际成功/失败及下一合法动作回填。不给模型充值、清账、释放 unknown 或绕过 Gate 的工具；费用许可不能替代写入权限和内容接受。
3. **上下文组装**：先完成实际 messages、tools、路由和输出上界，再估价及申请。合法复用审查、裁剪无关上下文、拆小工作在业务层完成，必要契约、证据和有效反馈必须保留；请求变化后重新估算，不沿用旧许可。
4. **终止条件**：删除设计 §2.3 所列重复总量硬帽，保留单次请求大小/超时、取消、有限协议/传输补试、无进展和全部质量 Gate。循环记录轮数，但不靠更换 Run/Revision 清零或发额度。
5. **继续依据**：业务层 `continuation_decision()` 提供绑定工作版本的有效工作/进展/独立反馈/下一动作；管家核验其身份、版本和动作，再检查资源。有效原定工作可正常首次派发，不要求先有进展；基础软份额耗尽后，才凭已有可核验进展与明确下一动作调剂继续。新独立反馈的第一次修复不要求尚未产生的净改善；后续修改由真实重审比较稳定 finding。
6. **返修工作**：同反馈幂等创建或合并一个返修 WorkItem，内部可多次修改与重审，直至通过或触发资源/行为停止。不是“一份反馈只许写一次”；新 report/hash 不重置旧问题、复发及无进展历史。

## 4. 共用契约与启用单元

### 4.1 在 COST-01/02 先建立的最小契约

下表是逻辑记录和不变量，不要求机械建立同名服务或每项单独建文件。优先扩展现有 Store；SQL 过大时可抽出一个 `core/cost_store.py`，但必须复用同一连接/事务，使工作状态变化和储备失效可以一起提交。

| 契约 | 必须持久化/约束的内容 |
| --- | --- |
| 账户与政策 | 部署 ID、可信用户、scope 类型/ID、周期起止/时区、硬控维度/单位、上限、政策和版本；“未启用”与数值 0 分开 |
| 授权收据 | 目标账户与 Task/conversation/job、各维明确增量、可信授权人、理由、政策、幂等键和 payload hash；同键异内容冲突 |
| 执行与请求 | Run 只引用授权；请求持有 logical/provider attempt、实际路由/请求 hash、适用工作及 owner、预占周期、发送状态/期限、各维证据与完整性 |
| 活动片 | activity/通道/owner/片序号、单调计量政策、累计确认值、片预占原周期、对应工作/储备绑定、结束/unknown 证据 |
| 完成计划 | 必需工作/步骤、输入/工作/计划/账户义务版本、估算依据及政策、已转换与剩余资源、步骤领取和转换收据 |
| 账务事件 | 唯一事件键、目标及状态版本、各维变化、证据/操作人/原周期；账户投影与事件同事务更新 |
| `CostDecision` | `allow/wait/replan/deny`、快照/工作/政策绑定、实时 reservation、全部已知 blockers、retry、`evaluation_complete`；未知值为 null |

`CostDecision` 的后端 schema 在 COST-01/02 就定义，COST-05 的完整页面后续消费，避免“账本等 UI、UI 等账本”。内部记录使用现有类型约定；需要 HTTP 输出的模型以 Pydantic 为唯一来源。

唯一授权增量写入路径是 `authorize_increment` 的受控事务；`create_run`、恢复和引用授权都不能改上限。个人本地部署可复用服务端可信 `self` 身份；不能把 `HarnessBudgetRequest.authorized_by` 的客户端文字当权限依据，也不为本专项引入新账号系统。

### 4.2 联合交付顺序

| 单元 | 联合范围 | 可以启用/验证的能力 |
| --- | --- | --- |
| J1 基础落库 | COST-01＋COST-02 记录/授权/查询＋COST-05 最小结果 schema | 增量迁移、授权不变量、正常只读查询；尚不宣称已经接管真实消费 |
| J2 Harness 控制权切换 | COST-02 请求及活动片＋COST-03 软帽/储备＋COST-04 Harness 模型/工具/后台＋COST-05 必要恢复与核账 | 在明确的新政策或合法交接下，真实生成消费、继续与恢复使用同一权威账 |
| J3 全入口与正常 UI | COST-04 其余会话/消费者＋COST-05 多维展示/追加/历史/核账 | 生成、答疑、定位、笔记等统一管控，用户能读懂缺口并提交具体增量 |
| J4 现金能力 | COST-06 及对应实际路由适配 | 满足条件的路由开启可靠现金控制，其他路由如实标未启用 |

J2 是最小控制权切换闭环，内部允许小步提交，但不能只切数据库而让恢复继续读旧文件账，也不能先删旧硬帽、以后再补必要进展和储备。完整管理页面和现金不是 J2 真实运行的前置。每条合法路径接通就真实验证，再继续下一依赖片；没有具体运行授权时继续其他开发并列明缺口，不为凑验收新建付费 Task。

## 5. 切片实施清单

### 5.1 COST-01：口径、身份与授权

依赖：设计 §3～6、§14；先于可消费账户启用。

1. 在 `harness_resources.resource_policy()` 定义新政策版本及覆盖范围；冻结启用维度、单步边界、活动片口径、日/月周期与时区、无进展与有限补试规则。阈值说明其独立用途，不直接把所有旧计数都变成硬限，也不因代码已有常数就默认必须保留。
2. 区分部署、可信用户、Task/conversation/job 身份。显式配置/授权上层周期限额；没有有效数额时如实标未启用/待授权，不能虚构总账和用户额度已经生效。会话下一轮、重连、后台补评复用原消费范围。
3. 拆清 `create_task()`、`create_revision()`、`authorize_budget_run()` 的授权与执行语义；明确各维增量，Run 只能引用收据。现有只追加时间接口兼容为“其余增量 0”，不暗中补 360 次。
4. 一并处理 `_revision_manifest()`、Store 创建校验、Runtime `_contract_is_valid()` 的政策等值检查：旧政策可读、迁移有收据，新旧各走一条执行规则，不靠改全局常量使旧任务自然变成新政策。

完成证据：真实写入与查询能核对“Run/Revision 创建不改上限、重复授权不重复加额、只加秒不加次数/现金/上层”；无运行目标时不能靠制造授权记录凑结果，标待真实验证。本文不指定新的总账/月账数额。

### 5.2 COST-02：唯一账本、原子预占与结算

依赖：COST-01；启用时联合 COST-03、COST-04 Harness 路径及 COST-05 最小恢复。

1. 扩展 `harness_store.initialize()` 做幂等增量迁移，沿用现有 `_Transaction`。为请求幂等键、事件键、活动通道/片序号、授权键、工作步骤领取、账户周期建立必需约束和索引；不重建/清空业务库。修改正式 DB schema 前保存可恢复备份并记录实际版本。
2. 实现 `reserve_request`：先查同键成功记录并验证 payload 一致，返回当前状态；尚无成功预占的旧 wait/deny/replan 可在新快照重评。事务内核验身份/owner/版本/周期保护，一次性检查全部账户维度并转换储备；失败不留下半笔预占。
3. 实现 `reserved→dispatching` 带条件 CAS，只有改变状态者取得发送权。重放不再发包；明确未发送才释放，派发意图后无法证明是否已发按 unknown。真正补试用新 provider attempt，关联原 logical call。
4. 按维度幂等结算：确认、部分确认、unknown、可靠未发送释放、估算结案及迟到差额使用唯一事件键和状态版本。实际高于预占照实记并报告上界失效，不截断账目；固定原账户周期。
5. Runtime 单处提供活动通道计量：并行分支相加、父等待不计、串行嵌套去重；单调时钟、有界分片、序号与累计值幂等，续片前重新准入。剩余不足整片可领短片，失败停止新工作并尽力取消在途；未确认取消不能直接退款。
6. 活动片只转换当前领取量，未领后续仍保护；请求次数/现金固定请求周期，活动秒各片固定各自周期。崩溃末片未明部分保留 unknown，恢复新通道，不将停机墙钟计入活动秒。计量本地实际执行工作与模型/工具等待，排队、暂停、人工等待不计。
7. 改造 `HarnessLedger.attempt()/finish()`、`active_span()`、`run_tool_attempt/action()`：数据库是新政策唯一准入/计时权威，文件与 Trace 仅审计，导出失败可按事件补写。worker 结算只更新工作状态及汇总，不将逐请求费用再扣一次。
8. 在现有事务边界分操作记录锁等待/持锁/总耗时、busy/重试/最终失败及活动片频率；等待总量包含 SQLite busy timeout，重试有界，`ledger_busy` 不冒充额度耗尽。事务内禁止 HTTP、复杂估算及文件导出；实际 journal mode 先读后判断，不默认 WAL 已开启。

完成证据：正常路径的预占/派发/结算能追溯到同一真实 attempt；重复结算不重复扣费、单纯超时不当免费、活动秒不重复累计。锁竞争、崩溃和并发末额场景自然未出现则标未覆盖，不能仅凭 CAS 源码宣称真实通过。

### 5.3 COST-03：阶段软份额、收尾保护与返修

依赖：COST-01/02；与 J2 一起切换，详见设计 §7～8。

必须沿循环、工具写入口、检查点、恢复预检和 prompt 同时清理下表的旧否决；不能只把一个 `for range` 改大。

| 旧否决点 | 已核实挂点 | 新政策处理 |
| --- | --- | --- |
| Run 独立模型总帽与当前 Run 余量 | `call_budget.HarnessLedger`、`harness_resources.shared_capacity()`、Runtime | Task 跨 Run 累计，Run 保留归属与消耗明细 |
| Prep 累计 logical/attempt/token_units 总量 | `CallBudget`、`budgeted/protect_budget`、Runtime `_local_prep_requirements/resources()` | 移除重复总量否决，保留实际尝试/单位观察与单步检查 |
| Plan 基础次数与独立返修帽 | `agent/prep.py` 的基础 Plan 循环及 `MAX_PLAN_REPAIR_TURNS` / `repair_plan()` | 两个入口均变软份额与进展检查点，不能只替换基础 Plan 次数 |
| Section 基础写数/轮数和重复局部活动时间 | `agent/prep.py`、`harness_section_review.py`、Runtime `_work_item_decisions()` | 变成软份额与进展检查点；保留独立单次动作时限，不暗留阶段总时限 |
| Research/Outline 固定作者总轮数与恢复限制 | `agent/research.py`、`curriculum_research.py`、`system_outline.py`；`services/system_outline.py`、`harness_outline_research.py`；`research_progress.stage_limit/saving_only/tool_names`、Runtime `_outline_local_resources()` | 总轮数不独立否决；服务层恢复预检与 `turn_limit` 检查点校验同步切换，工具装配和提示词不再沿旧轮数撤工具/强制收笔；旧政策收据与历史校验只读兼容 |
| 固定 bounce、gap 等停止 | Research 循环、`research_progress` | 逐项区分重复阶段总量帽与有独立用途的有限补试/无进展；前者软化，后者明确政策及停止证据 |
| 一反馈一次写 | `section_final_continuation.load_continuation()`、`final_feedback_alternative()` 与旧 grant 消费 | 旧收据只读兼容；新政策使用幂等返修 WorkItem，项内多次修订/重审，不继承 `writes_per_feedback==1` 的新执行语义 |

1. `continuation_decision()` 拆清业务证据与资源结果。区分有效原工作首次派发、跨软份额续行、新反馈首修与后续修订，不能以“已有进展”为首次启动前提；稳定 finding 比较解决、改善、新增、回归及复发，无进展不以字数/hash/重复读取代替。服务/协议失败走有限补试，不伪记内容无改善。
2. 复用现有 WorkItem/返修存储，反馈绑定 Task、Revision、目标、原候选/review hash 和稳定 finding，幂等合并；下一步骤领取只成功一次。新 hash、重审或拆 finding 不自动重置资源或行为计数。
3. `refresh_completion_reserve()` 在事务外按当前必需工作估算，事务内校验工作/输入/计划/受影响账户义务版本、政策及 owner；CAS 检查受影响行。`save_candidate/accept_candidate/require_section_revision/return_final_section_revision` 等所有改变必要工作的路径，同事务增加版本并使旧储备失效。
4. 储备按工作去重，已被在途预占覆盖的部分不再预留；必要工作执行时按维度/领取量转换。实际需求高于本步旧估计，可在总授权内用未保护余量补差；估计本身不成为新的局部硬帽。
5. 跨周期首先保护相关账户下全部有效 Task 的未来义务，包括请求来自新 Task 的情况。日/月账户联合核验安装，周期保护绑定提交后的版本；纯账务初始化不先领取业务活动片。旧实际/unknown/在途仍在原周期；未派发预占过期先证明未发再重申。
6. 重算、适配与冲突重试有界。业务侧仅执行已有授权内的缓存复用、裁剪、拆分及兼容替代路由；不删必要证据、减小目标或降质量。请求/路由变化用新估算，已发送原 attempt 单独保留。

完成证据：基础三次或作者软份额耗尽后，资源和依据满足可继续；新反馈首修能启动且同项可依法多次修改。终审储备转换不双扣；“旧估计 11、授权 10、本步 3 校准为 1、其余 8”按总占用 9 判断。未自然出现的多 worker 储备竞争/跨周期场景单列未覆盖。

### 5.4 COST-04：全部真实消费入口

依赖：COST-01/02；Harness 部分随 J2，其他消费者随 J3。下表为已核实的最低扫描清单，实施时通过实际 SDK/HTTP 调用点再补漏，不能把文档清单当成天然完整。

| 入口 | 必须覆盖的工作 | 稳定直接归属 |
| --- | --- | --- |
| `core/llm.py` | `create`、stream 创建/进入/退出/中断、`_guard`、备用 key、`_StreamWithFallback` | 上层可信执行上下文中的 Task 或 conversation/job |
| `agent/research.py`、`curriculum_research.py`、`system_outline.py`、`prep.py` | 作者、修订、格式/传输补试与后台循环 | 所属 Task，带有效 Run/WorkItem/owner |
| `services/evidence_review.py`、`harness_section_review.py`、相关 Harness/发布服务 | 独立审查、coverage、返修后重审及并行分批 | 所审工作所属 Task；继承原输入/审查政策绑定 |
| `agent/tools.py` 与工具 provider | 搜索、抓取等真实网络/收费尝试及 provider 回退；本地 action 只记实际活动 | 调用方原消费范围；不在包装层再记同一请求 |
| `agent/tutor.py`、`routes/chat.py` | 流式答疑、断连、后台补评 | 原答疑 conversation/session |
| `services/outline_intent.py` | 前置定位聊天与流式输出 | 稳定定位 conversation；不能事后抄入新 Task |
| `services/note_writer.py` | `draft_events`、`build_draft`、`build_recheck` | 稳定笔记 job/会话；关联课程只用于汇总 |
| `services/grader.py`、`self_eval.py` | 评分、自评、抽样裁判 | 发起学习/对话动作的可信范围或稳定后台 job |
| `services/outline_attribution.py`、`curriculum_learning.py`、`human_evidence_review.py` | 归属检查、学习处理、人工证据复核中的模型消费 | 原操作范围/稳定 job；Harness 内调用继承 Task |
| `routes/learning.py`、业务 service、后台 worker/脚本 | 传递用户、scope、logical/action 与实际 attempt 身份 | 从服务端持久记录取得，不能相信请求自报归属 |

1. 非 Harness 不强建生成 Task/Revision/Run；其专属字段标不适用，仍核验可信 actor、scope、请求/attempt、授权与状态。没有多阶段收尾的会话使用空完成计划，不虚构终审开销。
2. 实际供应商请求统一经过准入。关闭不能逐次观测/预占的 SDK 隐藏重试，用现有有限补试规则显式创建新 attempt；合法备用 key/路由也逐 attempt 检查，禁用政策下不能擅开备用。不因接账改变已冻结模型集合。
3. 成本 `wait/replan/deny` 及 owner/版本失效必须作为可识别控制结果传播到调度层，不被普通 provider/工具异常捕获后继续消费。尤其核对 `agent/tools.py` 的 extract→直接 HTTP 回退和 `agent/tutor.py` 的异常回填循环；准入失败不能触发备用路由或下一次模型调用。业务层作合法适配后须重新申请准入。
4. 流式进入前取得派发权，退出时根据实际 usage 和发送证据结算；用户断开 SSE 不等于上游未消费。只得到部分 usage 就按维度保留剩余 unknown，不因没有 `final_message` 把整笔记成 0。
5. 并行审查/线程池/子进程显式传播可信上下文；串行子调用复用活动通道，并行分支分别计量。无上下文的正常消费者先补身份，不静默退回免费路径；明确标记遗留未覆盖路径及适用政策，不能误称系统全覆盖。
6. 网关/上游若有不可见内部重试，只能承诺应用可观测的 attempt；须核对实际服务契约与账单证据，不能用应用 1 次证明供应商内部也仅 1 次或可靠现金上界。

完成证据：真实生成请求、答疑/定位/笔记草稿及其正常触发的后台消费，各有唯一直接归属、预占及终态/unknown；课程关联汇总不再扣费。未授权的模型调用不为验收额外启动；笔记只验 draft，不执行写回知识库。

### 5.5 COST-05：恢复、核账、统一 API 与界面

依赖：最小恢复与 COST-02 同启用；完整界面在 J3 完成。复用现有 Task/WorkItem 状态，不新建平行工作状态机。

1. `build_recovery_plan()/preview_recovery_plan()` 从权威账户、未决请求和工作版本构建预检；`start_planned_attempt()/attach_harness_execution()` 在派发前重新核验 owner/epoch、授权、计划及周期保护。页面旧的“可继续”不是许可。
2. `HarnessExecution._settle()`、Store `_finish_attempt_in_transaction()` 区分逐请求账务与 worker 汇总；`reconcile_interrupted_harness_attempt()` 核查未决请求与末片，不因退出释放未知。数据库接管后不再用旧文件余额/hash 相等作为第二个准入硬门槛。
3. `authorize_new_budget_from_plan()`、`HarnessBudgetRequest`、`routes/harness.py`、`harness_api.py` 接入逐维明确增量和可信授权，重复 key 幂等、异内容冲突。申请列出剩余必要工作、估计依据/不确定性、现有可用及全部层级/维度缺口；Task 加额不自动抬高上层上限。
4. 启动、恢复、有限周期扫描与手动核账共用现有 Runtime，不另起对账服务。unknown 持久化时间、下次核查、复核期限、证据/供应商标识、次数与版本；按索引和批次有界扫描，缺供应商查询能力就明确说明，查询若收费也须准入。
5. 首期提供受控本地 CLI 或复用认证的运维 API 及记录详情，二者不必同时建设。处理目标按 `attempt_id＋维度` 或 `activity_id＋片序号` 定位，校验预期版本、证据范围、值、理由、幂等键和可信操作者；原账户/周期由系统读取，不可任意改。
6. 到期只转待复核并告警，不退款。原额转估算消耗须显式决定或既有政策预授权，余额不增加。完整迟到 usage 按总额差额替代旧估算；部分证据只覆盖相应分项，不用“已知输入费”撤销输出未知占用，不能确认完整就继续保留。
7. owner 过期禁止内容提交，但受控核账仍接收已发旧 attempt 的迟到费用；费用核账不能恢复旧 worker 权限。恢复遇版本/周期变化重算，同版本重复恢复不重建 Run、不加额、不重占储备。
8. 所有入口使用同一 `CostDecision`。区分等待在途、unknown、硬限、单步、计划过期、周期待保护、存储忙与身份失效；全部已知 blockers 一次返回，未知数值为 null，`evaluation_complete=false` 和空 blockers 不能解释为 allow。
9. `HarnessTasks.tsx` 展示 Task 累计、当前 Run、已确认/估算/在途/unknown/必要收尾/普通可用，支持历史周期与原周期差额；答疑/笔记在既有错误/资源展示位置使用相同语义，不另建复杂管理台。正常页面中文说明原因与下一步，内部键/hash/事件放诊断折叠区。
10. unknown 指标按账户/维度展示总量、占上限比例、最老年龄和待复核数；事务指标按设计 §10.4 记录。运维阈值在实施政策中明确为初始待校准值，既有设计建议不能直接写成实测容量结论；未有活跃 Task 也能查询和复核。

完成证据：正常页面与只读 API 同账，刷新不清零；授权和核账幂等；历史周期可读；同一预算恢复后累计保留。人工估算结案属于实际账务决定，不为验收擅自处置既有 unknown。

### 5.6 COST-06：可靠现金与套餐

依赖：COST-02/04，按实际 provider/model/路由逐个启用。缺价目或可靠上界时，继续完成资源控制与现金接口，明确现金硬控尚未启用，不编造费率。

1. 固定精度保存币种、价目版本、生效区间、输入/输出/缓存等计费项、工具费用、税费/超额等适用范围；估价基于最终请求与可证明输出上界，不能把 `model_request_units()` 的 UTF-8 字节加 `max_tokens` 当真实 token 或现金。
2. 按量、免费、固定套餐、套餐配额与超额收费分别表达。可靠不限量无超额套餐的单次边际现金可为 0，固定周期费只记一次；仅在可靠契约已证明本路由所有计费项的边际现金为 0 时，token usage 未知不额外冻结现金。按量或可能超额收费的未知分项继续保留相应现金预占；token、配额、活动秒的未知状态也分别保留。
3. 同套餐有外部消费者时，不能把本地余量当权威供应商配额；缺权威余量或超额计价证据时明确限制。配置现金硬限但无法估价/控制输出时，返回 `price_unknown` 等原因，不能按 0 放行。
4. 按实际完整账单/usage 核差，保留原费率/套餐证据；实际高于预占如实记录并暂停相应保证，直到修正上界。多币种不直接相加，未授权汇率不做精确总额。

完成证据：具备条件路由的真实请求可核对估算、预占、实际和差额；可靠零现金与未知 token 分列；不能只凭成功 HTTP 或界面显示 0 宣称现金封顶。无可靠价目时在 §10 标“实现/接线状态＋计价条件未满足”，不将整个现金能力写成已验收。

## 6. 文件地图与检查范围

路径均相对于仓库；下列为允许的直接相关范围，不要求每个文件都改。先确认调用链，再做最小修改，不顺带重构 Agent、升级依赖或改 CSL/学习契约。

| 文件/模块 | 主切片与检查重点 |
| --- | --- |
| `apps/api/app/core/harness_store.py`；必要时一个 `core/cost_store.py` | COST-01/02/03/05；迁移、事务、唯一键、工作状态与储备同事务 |
| `apps/api/app/core/call_budget.py`、`harness_resources.py`、`llm.py` | COST-01～04/06；权威准入、活动秒、所有实际 attempt |
| `apps/api/app/services/harness_runtime.py`、`harness_api.py` | COST-01/03/05；预检、启动、恢复、授权、迟到核账 |
| `apps/api/app/agent/` 中 §5.3/5.4 列出的循环与工具 | COST-03/04；软帽替换、真实观察、精选工具与停止规则 |
| `apps/api/app/services/research_progress.py`、`system_outline.py`、`harness_outline_research.py`、`harness_section_review.py`、`section_final_continuation.py` | COST-03；服务层作者轮数否决与 `turn_limit` 检查点校验同步切换，恢复及工具入口不残留旧硬帽，多次合法返修 |
| §5.4 消费矩阵中的 service、route 和实际 worker 入口 | COST-04/05；可信 scope、流式和后台全覆盖 |
| `apps/api/app/schemas/jobs.py`；必要时同层 `cost.py`；`routes/harness.py` | COST-01/05；Pydantic 唯一 schema、薄路由、可信身份与稳定错误 |
| `apps/web/src/features/studio/HarnessTasks.tsx` 及既有聊天/笔记展示 | COST-05；累计与 Run 区分、中文缺口、追加和未知 |
| `apps/web/src/types/api.gen.ts` | 只经 `pnpm -C apps/web gen-types` 从正常 FastAPI OpenAPI 生成 |
| 本文 §10 与 `AGENTS.md` 当前状态 | 每片记录实现、真实证据、限制与本地提交 |

快速检查使用项目已有工具：

```bash
# 在 apps/api 下，仅列出本片修改的 Python 文件
uv run ruff check <本片修改的文件>
uv run mypy <本片修改的文件>

# HTTP schema 变动后，从正常 API 生成；前端变动时检查
pnpm -C apps/web gen-types
pnpm -C apps/web exec tsc -b
pnpm -C apps/web exec oxlint <本片修改的前端文件>
pnpm -C apps/web build

git diff --check
```

若存量问题阻塞检查，用实际基线对比并明确新旧归属，不虚报全绿；不修改无关文件让检查“变绿”。仅成本改造未动 CSL 时不扩为 CSL 重构/测试工程。结构/静态通过后直接正常路径验证，不把扩充 Mock、副本环境或重复回归当下一片前置。

## 7. 旧任务迁移与政策切换

按“只读核账→追加迁移收据→明确政策交接→合法恢复”处理具体目标，不批量默迁所有旧任务。

1. 先核对 Task、Revision、Run、来源文件 hash、授权证据、provider attempt/活动秒及 unknown。按原 attempt 去重；不能同时将请求明细和 worker 汇总导入为两笔消费，也不能将各 Run 的 360 政策字段相加成总授权。
2. 历史仅有活动秒聚合时，保留带证据的历史聚合与原归属/不确定性，不伪造片序号、单调时钟或可拆分的周期。授权/费用不完整则标待核验，不能凭显示值补零。
3. 迁移只追加可追溯收据，原候选、accepted、审查、失败、次数和旧账本字节不覆盖。新账承接历史导入须有唯一来源键，重复操作不重复扣账；文件导出与历史文件分开，不能重写旧证据。
4. 切换前旧冻结政策有效。切换收据绑定精确输入、政策、源码/行为差异及新旧账快照；一次交接移除作者总轮/局部总量/一次写限制，并接上续行、储备、恢复及权限校验。不能先删旧限制放行，之后才补新机制。
5. 完成交接后，规则内调剂与返修自动执行，不再逐轮请求“多写一次”。迁移/恢复不加资源；确需追加时由可评审申请写明每层每维增量与原因，经有效授权事务落账。
6. 实际新请求前先核查 owner/epoch 和未决请求/活动片，再刷新工作/储备及全部周期保护；旧 wait/deny 不能永久缓存，成功预占收据也不能变第二次发送权。

第一课已经到等待用户审阅，不将它人为打回返修来凑迁移验收，不启动其余六课。需要新的真实运行目标时，先列明具体工作、原余额、政策及预期最小消费；没有该项授权只暂停消耗动作，继续完成其余实施。

## 8. 真实验收与证据记录

设计 §13 是完整行为预期，下表映射到实施单元。它是验收清单，不要求另建测试框架或付费故障演练。优先正常流程；自然出现的错误就保留证据、修复、继续，未出现的场景明确标未覆盖。

| 编号 | 单元/切片 | 必须核对的真实行为与证据 |
| --- | --- | --- |
| V1 | J1、COST-01/02 | schema 正常升级/重复启动可读；Run/Revision 不加额；明确增量只改相应维度；授权重放及异内容冲突 |
| V2 | J2、COST-02/04/05 | 真实 provider attempt 的预占→一次派发→完整/部分结算；DB 为权威、审计导出不控制余额；重放不重复扣费/发包 |
| V3 | J2、COST-03 | 旧基础写数/作者份额不再独立硬停；新反馈首次修复及同项后续修订依据准确；无进展/有限补试仍能停 |
| V4 | J2、COST-02/03 | 必要工作储备按步骤/维度转换，无双扣；本步估计校准后按最终总占用准入；版本漂移返回重算 |
| V5 | J2、COST-02/05 | 实际活动秒通道及片记录；并行求和、串行去重、父等待不计；跨片周期各自归属；崩溃末片不退款 |
| V6 | J2/J3、COST-03/05 | 正常暂停/恢复同账；候选/政策/周期变化使旧预检失效；所有有效未来义务先受保护；恢复幂等 |
| V7 | J2/J3、COST-02/05 | unknown 可查/到期待复核；有证据按维度核销；显式估算不返余额；迟到完整/部分 usage 不重复替代；旧 owner 只核费不写内容 |
| V8 | J3、COST-04/05 | 正常答疑/定位/笔记 draft 和后台调用有可信 scope，与生成共用上层账；流式终态或 unknown；课程关联汇总无复制扣款 |
| V9 | J3、COST-05 | 正常生成中心和相关交互页面显示全部已知限制、当前 Run/累计/历史周期及具体增量申请，完整刷新保持；unknown/未启用不写成 0 |
| V10 | J4、COST-06 | 可靠价目/套餐路由实际估价与差额；未知费率不可冒充免费；零现金和未知 token 分列；无计价条件明确未通过现金验收 |
| V11 | J2/J3、COST-02/03/05 | 自然并发、末额竞争、锁忙、进程退出和迟到回调：无半笔预占/重复发送/旧计划放行，锁忙不误报硬限；未发生不声称通过 |
| V12 | 全部 | Gate/真人确认/发布与知识库边界保留；失败、旧账及候选不清；没有暗建 Task/Run 绕限或现金保证越界 |

证据沿既有 `.debug/` 记录，按本片保留最少可定位信息：代码提交/政策 hash、Task/会话/job、相关请求/片/事件、前后账户投影和工作状态、正常 API/UI 观察、静态检查及未知限制。日志不记录密钥或无必要全文。无需制作独立“交付封包”才允许继续。

每次进度将“代码已实现、静态通过、真实通过、自然未覆盖、外部条件不足”分开写。不能以源码 CAS、模拟结果、某次 HTTP 200 或页面有数值替代真实消费、质量或现金结论。

## 9. 启用、回退与剩余决策

新政策启用前，J2 所需准入、结算、活动片、储备、旧帽替换及必要恢复必须形成一致路径。按政策/范围选择唯一权威；未交接的旧任务可保留旧业务规则，但若属于已经启用的部署/用户账户，其新消费也必须经过同一权威账准入、结算及有效未来义务保护。尚未接入的目标暂停新派发，或明确列为未覆盖范围，不能宣称总账已经覆盖；不同时接受两套余额。静态历史无须为此批量迁移，不阻塞 J1。部署/用户上限、实际模型集合、具体运行目标和现金启用条件必须有真实依据，未明确项准确列出，不自行补成无限或提高额度。

若新路径故障，先停止该政策的新派发，保留在途结算和 unknown 核账；尚未切换的目标只有满足上述同账户统一准入边界才可继续原业务路径。已切换目标需要可追溯恢复方案，不能直接读回旧文件“余额”或让老 worker 绕账。schema/事件/授权/历史费用不删除；新账发生真实消费后不能用回滚数据库快照抹去费用。

不以兼容为由长期双跑两套准入，不在本任务引入 Redis 第二账本。只有实际锁指标/目标持续不满足或跨机器多写成为需求时，按设计 §10.4 评估唯一权威存储迁往 PostgreSQL。

## 10. 唯一实施进度表

执行窗口接手后只在此表维护 COST-01～06 的完成事实；AGENTS.md 留摘要和链接，不新建平行任务清单，不修改原 H/O/H8 的验收结论。联合单元可以交叉推进，但每行必须分别写明实现、静态、真实和限制。

| 切片 | 实施状态 | 已实现/本地提交 | 静态检查 | 真实验收/证据 | 未覆盖或待决定 |
| --- | --- | --- | --- | --- | --- |
| COST-01 口径与授权 | 当前二分查找世代已启用，共享450次/12000秒；大纲/第一课精确代理Gate已落库 | 既有账户/授权代码；尾片审核按当前Task/Revision/Run与显式request清单绑定，保留旧收据读取 | 3个Python文件Ruff/strict mypy、正常OpenAPI重建/TS通过 | 当前世代`5a9b42d6…`；大纲决定`5a09e344…`、首课契约hash`a0731e16…`；child仅本地上界，上层未重复授额 | 450/12000仍为同一共享上层池；unknown不清，现金省略；首课预览未完成 |
| COST-02 原子账户与结算 | 当前统一账请求/活动片继续实跑；精确尾片恢复审核已接通 | 当前根Task无handoff；兼容正常直接recovery settle与旧envelope correction两类证据，保留hash/CAS/原周期，收据只追加不改金额 | 本片`cost_tail_policy`/schema/router Ruff/strict mypy通过，diff通过 | 4b2f snapshot200→代理风险收据200→正常reconcile200→保护刷新200→fresh allow→continue；原样重放created=false；原链Attempt67d2576a…完成编排并转独立审查 | 原model1次与activity15秒unknown保留，15秒不是实际上界；以后新尾片仍独立阻塞；不能宣称所有异常路径已通过 |
| COST-03 软份额与收尾 | 大纲独立审查已通过；唯一第一课因真实连续无进展停止 | 恢复/作者准入共用权威checkpoint中的stagnant≥2原阈值；保留历史4次无进展，不增机会；补已有摘录及来源缺口提示，单次恢复内复用原文校验计算 | 本片4个Python文件Ruff/定向strict mypy通过 | epoch9实际入模hash与账本精确一致，含Oracle原文/ID/保存动作，模型仍重复旧范围；31点/5有效来源未变。正常API现blocked/content_no_progress，三层fresh成本allow，保护10次/660秒 | 一次指定Oracle摘录保存/审查已获代理批准，cp/hash/摘录匹配；正式接口不能精确限制该一次动作，按批准中的停止条件未执行；首课Plan/正文/终审/预览未完成 |
| COST-04 全部消费入口 | Harness大纲通过并真实进入第一课；全部消费者覆盖仍待验证 | 既有逐provider attempt/工具入口及活动计量；本片修重复读取的摘录回填、恢复首轮证据提示和原文反复校验耗时，增加活动续片分步耗时日志 | 本片4文件静态通过；77文件外部helper限制见§10.1 | epoch6/7重复读取、epoch8零provider发送却活动超界、epoch9真实无进展分开取证；等价性能修复后epoch9未新增活动超界 | SQLite COMMIT等待与恢复规范化已有证据，未证明全部超界根因；答疑/note_writer/grader/线程池等未全部真实实证，不称全入口验收完成 |
| COST-05 恢复与可视化 | 大纲Gate已通过；首课恢复预检已正确停止，无首课预览 | root/child身份与精确CAS审计保留；Research恢复预检读取原检查点；新实现兼容收据grants={}，不授额、不清历史 | 前片OpenAPI/TS/CostPanel检查通过；本片4个Python文件Ruff/strict mypy、diff检查通过 | 正常reconcile→refresh→recovery显示Research content_no_progress、Plan dependency_not_accepted、Task仅cancel；正常5273完整刷新无继续/预览入口，三层保护有效，余额/unknown与API一致 | 当前首课未预览；暂停原因技术折叠仍显示通用attempt_blocked，精确原因见API。旧localhost/Safari/200%及其它恢复失败分支未覆盖 |
| COST-06 现金硬控 | J4 接口与部分接线已实现；仍缺工程适配，未启用 | `d96106a` 精确请求/路由绑定估价、整数有理数计价、全部计费项/套餐核验协议、固定费原周期保护与可靠零边际现金条件；核验 I/O 在 SQLite writer 外；本轮补请求次数为 1 的精确 hash 上界及稳定工具路由，不推定 token/cache 上界 | 本轮 3 个生产文件 Ruff/strict mypy 通过；现金接口/缺项只读复核；77 文件 mypy 限制见下 | 价目、账户、两个具体核验器注册表均为空；未登记真实套餐/支付事实，未启用或真实验收现金路由 | 具体事实/证据适配器、token/cache 上界、未来工具/路由、共享套餐权威准入/结算仍缺工程实现；供应商材料/权限另列 §10.3，不能概括为仅缺外部资料或称现金封顶 |

J1 基础提交为 `d630ca3`，J2～J4 后端接线为 `d96106a`，正常界面及生成 HTTP 类型为 `b594c12`；`d11b825` 记录前次实施限制，`ecb6c09` 修复首次配置、旧账周期与只读锁路径。本轮沿同一 main（接手 `ecb6c09`，保留其后预览提交 `68d7b9e`）继续工具发送边界和收尾，并依用户新增授权归档明确的 H8 测试任务、保留 ReAct 父子课程作为后续目标。不把源码完成当作 V2～V11 全部通过，不以现金条件不足阻止次数/活动秒和只读页面验证。

### 10.1 本次正常入口复验与修复（2026-12-07）

1. **服务与只读页面**：前次确认端口无监听后，按既有方式启动 `uv run uvicorn app.main:app --port 8100 --reload` 与 `pnpm -C apps/web dev`；本轮核准 reloader 97485/Web 97508 后复用，保持运行，未停止未知进程。正常 API 的成本状态/历史、资源政策、操作历史及价目查询均返回 200；账户、操作历史和价目为空，资源政策返回 `cost-control-v1` 与 `hy4-autonomy-v1`；未配置范围、未导入旧源、缺失请求为 404，非法 `limit=0` 为 422。正常 IPv6 Studio 已实看 0 账户/0 启用、现金未知、监控样本不足、第一课旧用量与首次配置入口、未配置/未导入空态、日/月预览和完整刷新；桌面 document/body/innerWidth 均为 1460，无横溢。本轮在 **390×844** 实测 document/body/innerWidth 均为 390，251 源预览的 `pre` client/scrollWidth 均为 298，长 JSON 正常换行；账户/历史空态、首次配置、留空币种、仅选择日/月、两种只读预览和完整刷新通过。刷新后周期恢复未选、币种为空、配置/启用禁用，视口已恢复；未提交配置/授权/导入。前次 viewport 返回成功却未生效、DevTools 文件权限失败仍保留为历史，不再作为当前窄屏结论。localhost 初始空白而 IPv6 正常，根因未知；普通服务端错误 UI、有账户/授权/unknown 数据、Safari/200% 和提交分支未验。
2. **首次配置、显式零与空态**：任务没有 `cost_view` 时仍显示稳定 `task:<id>` 配置入口；已存在的定位会话始终返回稳定候选 scope key，读取不创建范围或账户。只将 `404 + cost_not_configured` 视为正常空态并清除旧视图，其他错误仍显示告警。增量输入留空省略该维度，明确 0 则保留，原提交重放也区分二者；现金即使为 0 仍须币种。首次配置表单仅有周期/币种/理由，没有额度输入；本轮真实看到了留空/禁用和无账户状态。显式 0 的额度输入依赖已配置账户，仍仅静态和契约复核通过，未为验证创建账户或提交授权。
3. **旧账秒精度缺陷**：worker `_now()` 只存整秒，旧源却用精确 float 比较，9/14 原账各 1 条 source 超出所记 ended_at 0.038950～0.717781 秒，使 21314.212713 活动秒误报 `period_unproven`。本次将整秒结束解释为 `[t,t+1秒)`，精确时间仍按原精度核验；区间必须完整落在原周期，跨日/月或缺失闭合证据仍保留未知。正常只读月预览 14/14 返回 200，全部活动聚合取得上海 2026-12 月归属，合计 **1503 finished 模型请求、34521.026817 活动秒**，与 14/14 `used_json` 一致。此为这 14 份 Harness 原账下界，已含第一课 236/5335.298544；不含非 Harness 旧聊天等，不能当作完整 local/self 月基数或资源授权。第一课 250 条原 provider attempt 均有 execution、0 在途；日预览因聚合跨自然日只保留 lifetime 证据，月预览有闭合证据，不再误称 lineage 缺失或要求用户为精度 bug 补证。旧工具/现金 unknown 不直接阻塞仅次数/活动秒启用，原周期证据要求仍保留；未导入或清账。
4. **V11 实际 SQLite 故障与有限复验**：启动后实际出现 locked/500/503；`.run/api.log:13014` 的 writer wait=4.394ms/hold=10384.681ms、16763 的 wait=0.612ms/hold=10364.013ms，均已取得 writer 后在 `review_due` COMMIT 失败。数据库为 rollback journal，取证时仅 API child 打开该文件；只读 status 未发现嵌套写。确认大纲预览外层 `BEGIN` 内又经 project/runtime snapshot 打开 reader，具有 writer 等 COMMIT 时新 reader 受阻、旧 reader 未释放的锁环条件；线程取样未证明完整锁环，不能称唯一根因已证实。本次让 projection 先完成再开只读预览快照，快照内仍核验 Revision/accepted/hash/owner，决定路径保留事务重算、CAS及幂等优先；空核账扫描先短只读查待办，无记录不取 writer，事务内仍重查。未清理数据、切 WAL 或改 timeout。最新 worker 启动后至上海 16:33:32 的 **20分40秒**，5902 个 HTTP 200、0 locked/ERROR/5xx；空 COST 表没有 writer 事务。正常读链已复验，实际并发写/争用、崩溃/迟到及监控阈值校准仍未覆盖，不将有限成功追认为全部锁故障已修复。
5. **静态及继承 H8 环境**：前次 `cost_legacy/cost_store/harness_store/outline_intent_store` 4 文件 Ruff/strict mypy、TS/Vite 及 3 TSX 定向 oxlint 通过（0 错误/4 effect 警告、大 chunk 提示保留）。本轮沿原 H8 文档的确切旧目录找到 `/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom/.debug/harness-h8-20261129/frozen_replay.py`，SHA-256 `ea688e90e300c24861cb82d4cbe70725dd34aa4776d328254174eaf2d0fe36b3`；纠正前次“外部也未找到”的有限搜索结论。此可选导入自 `5032c63` 继承，仓库/依赖/脚本没有受版本管理的模块或安装/生成步骤；旧 `run_case.py` 只把其同级目录加到 `PYTHONPATH` 并假定 helper 已存在。仅将确切目录加入 **MYPYPATH** 后复跑原 77 文件，缺失导入消失，报错 **12 条全在外部 helper**（未标注接口/调用及第 97 行旧 `harness_runtime.harness_store` 非导出）；本次应用文件诊断为 0，整个 strict 检查仍未通过。没有运行/import 此 helper、改服务 PYTHONPATH、设置 replay 标志、加 ignore/stub 或夹带 H8。若另行维护这项历史能力，最小后续为版本化/定位真实 helper 并按当前真实接口补类型；不以复制或假模块凑绿。本轮归档 6 个生产文件和 `tools/call_budget/cost_runtime` 3 个生产文件分别 Ruff/strict mypy 通过，两个变更测试文件 Ruff 通过；重试/跨源跳转两个定向账务检查通过，仅使用已有 fixture transport，无真实网络消费。现有 `read_snapshot` 测试仅将禁止联网挂点同步为 `OpenerDirector.open`，运行仍在继承文本断言失败：要求“超出”，HEAD 与本轮业务文本均为“已到快照末尾”；保留失败，不改业务文本凑绿。前次 77 文件语法/Ruff、OpenAPI 和 CSL 结果保留；本轮未改前端或 HTTP schema。
6. **工具逐次发送与可靠上界**：只读现金复核发现旧工具将 retry/timeout 等请求字段混入价目 route，且 `urllib` 自动跳转可能绕过逐次准入。现分开绑定最终请求与稳定路由（endpoint/action、认证、实际选中代理及显式服务计价选项）；普通 query、正文、Content-Length 与其他传输头仅绑定请求，普通内容变化不再使精确价目失配。正文读取也在 attempt 内；关闭隐式代理/跳转 handler，准入前固定实际代理、头和 bytes 正文，每次显式网络重试/HTTP 跳转/提取回退分别准入和结算，移除 extract 外层重复预占。跳转最多 11 次发送，跨源清除认证/Cookie/Host 后重新构造请求；拒绝 URL 内嵌认证及不支持的代理协议，成本停止/超时继续上抛。无网络捕获验证了 query/正文长度/timeout 只改请求身份、服务选项/凭据/实际代理改变路由身份；连同上述 fixture 检查只证明应用接线，未调用供应商。`provider_attempt` 默认只生成精确 request/route hash 绑定的 **1 次请求**现金估价上界；字节数和 `max_tokens` 不冒充可支付 token 上界，正价 token/cache 缺证据仍保留 unknown。
7. **数据边界与外部变化**：上海 16:33:32 的 47 表行数/完整内容 hash 与启动前一致，14 张 COST 表为空。这是当时的只读快照，不是整个后续时段不变的声明：17:36:04 正常 cancel 接口将非本次 H8 清理对象 RAG Task `7476c1c99d134e29807fd349ba581ddc` 从 `awaiting_user`/epoch5 改为 `cancelled`/epoch6，Run `f424bac9149845ea95f50dc4b0af87c3` 从 active 改为 closed；本窗口未发该请求，操作者未知，未恢复或重放。统一序列化算法后，归档前与 16:33 快照确有这两表变化，其余 45 表相同。17:54 的本次归档独立比较见下一项；不将备份之间序列化差异误算为额外业务变化。无新增消费/账户/授权/Task/会话、旧账导入、政策交接、续行、确认或发布。
8. **用户授权的 H8 清理与保留目标**：先按截图核对实际 project_key、父子绑定及依赖，未按标题猜删。物理删除 Task/Revision/Run/Attempt/WorkItem/checkpoint 和原 ledger/artifacts 会破坏仍由 `legacy preview/reconcile` 使用的在线费用证据，外键也是 NO ACTION。因此采用最小可恢复的**业务归档**：正常列表隐藏、禁止新执行和新启用，保留原行/文件、授权、unknown、原周期结算/恢复及有效未来义务，不退款或归零。上海 **17:54:13** 整批 CAS 成功；schema v13→v14 只新增归档表、索引及不可变触发器，归档事务仅该表新增 5 行，其他正式表内容 hash 不变；幂等重放 `created=false`，五项新业务 guard 实际返回 `task_archived`。正常列表 **14→9**，保留 5 Revision/5 Run/57 Attempt/34 WorkItem/1228 checkpoint；原审计仍在线，未作物理删除。

| 归档 Task | 明确 H8 project_key |
| --- | --- |
| `48870b56460a446b8c048118347ecf64` | `h8-real-20261202-v1-a-normal` |
| `19f55878239046f0bb0f55840e5f456c` | `h8-real-20261202-v1-a-recovery` |
| `70321b2f91ee49d6bc888c432bf38d71` | `h8-real-20261202-v1-b-normal` |
| `8d2ca9d66b6040e38a00bf169f1c0ca4` | `h8-real-20261202-v1-c-normal` |
| `5c12cdb17f85453e941dd49e5d829a19` | `h8-real-20261202-v1-negative-material-gap` |

归档前已保存正式 DB 和 2674 个 H8 文件可恢复备份，路径/SHA 见下；归档后 **3842 个文件**（上述 2674＋父子依赖 1168）的 bytes/SHA 全部不变，integrity=`ok`、FK=[]。五份 H8 月预览完整响应、父子 detail/preview 及 cost status 均与归档前相同。其余七个非 H8 对象保留，其中 `364f…`、`7476…` 等被保留链 checkpoint/教训引用；不能为让列表只剩两项而删除无法证明属于 H8 或共享依赖的对象。

保留父 Task `5e937af667864824853264fdcc225cf1` / Revision `013e3f73727f448da3935494b6930a7a` / Run `e0cf4edc99304a66b822c965092ec5db`，来源会话 `f2139e9f29de4fe2b19b7ef0c9b98692` 和真人 confirmed 收据 `1c25e25cf7ca4df08efb4106dd8694f9`。父仍 awaiting_user/epoch14/owner 空/active 空，七课及已确认大纲保留。第一课 Task `7347bad9f5a64ac7b68f3975e3ff57a0` / Revision `f8caf8d459b94d31ae6e96003dbcf2ab` / Run `f6a973dbf9654365a92d34348dbfb3e0` 仍 `ready_to_preview`/epoch30/owner 空/active 空，236/360 模型次、5335.298544/9000 活动秒、预占 0；候选 SHA `0ba036000f97dca9b13104985bf6835fb1096d2b994bd7ec8dd3cb398cb36ab9`，原账 SHA `636781692430dbf0e4b6d1d9124c45948b1a896d2c08ae899f00b2a58c94675c` 未变。

归档后正常 Studio 完整刷新实际显示 9 任务、原父大纲已确认/第一课已生成，精确子课链接可读，其余六课未创建。独立预览在 **390×844** 实读 7 节/47 块/5 题/6 来源/3 Mermaid，展开身份为同 Revision/候选 SHA，完整刷新仍一致；document/body/innerWidth 均 390。结束后视口恢复 1280×720，document/body 均 1280。未打回/续行第一课或制造返修，未代真人确认/发布/切 active，未写学习记录或知识库。

证据均在 `.debug/cost-dev-20261207/`。前次 `ui-followup-*`、`ui-fix-api.json`、`legacy-month-api-followup.json`、`lock-followup-state.json`、`lock-process-state.json`、`sqlite-live-sample.txt`、`mypy-followup.txt` 保留原取证时间；本轮为 `final-followup-baseline.json`、`final-followup-inherited.patch`、`narrow-final-ui.json`、`mypy-final-audit.json`、`cash-final-audit.json`、`tool-route-final-check.json`、`final-followup-result.json`、`h8-cleanup-manifest.json`、`h8-cleanup-request.json`、`h8-cleanup-preexisting-delta.json`、`h8-cleanup-result.json` 与 `h8-cleanup-ui.json`。现金审计中的工具路由/请求次数上界缺口已补，其余工程缺项见 §10.3。

本次迁移与归档前备份 `classroom-before-h8-cleanup-v14.db` 为 **schema13**，4345856 bytes/SHA `a28b9fb7fa0df90c781337664c2bdd9843cd79661058348095b638a84d775d6e`；文件名 v14 表示 v14 前备份。`h8-task-files-before-cleanup.tar.gz` 为 58026905 bytes/SHA `bac2c423245e9b86255877a88f4bca20844ad0e2fa0137f7f9f3b23a641d342e`。二者均在上述证据目录，先备份后迁移，未覆盖；精确归档请求 hash `e63faf262d8d97e98de6cf1303d56bfccb07246daed29e8a1dac09bc6bcb7ce9`。v13 前备份 `classroom-before-v13.db` SHA `6b92227236f2ffec3a0e94d20b042bb94ec2631702c88237bf52e12ced1cf5df`、`migration-v13.json` 及 v8～v12 前备份继续保留，早期 v7 的迁移后备份偏差不抹去。提交只纳本片代码/文档，`harness_store` 仅纳归档 hunk，其继承 outline 字段 hunk 和其余五项继承编辑留在工作区；H8 清单 SHA `8f9399808d7a2bb638a8555a7c254a1823e3770d153aef57c4b7c95348279808` 保留。

#### 10.1.1 本轮重跑入口、历史覆盖 guard 与活动口径修复

本轮接手 HEAD `5b1dc5b`，沿原 main 和原服务继续；继承六项编辑的基线为 `.debug/cost-dev-20261207/rerun-prep-baseline.json` 与 `rerun-prep-inherited.patch`。未新建 worktree、账户、授权、Task、会话或数据库，未导入旧账、启用/政策交接、消费模型/工具、续行旧课或代确认/发布。

- **正常重跑身份**：新增 `GET/POST /api/v1/harness/tasks/{source_task_id}/outline-rerun` 和正常 Studio 表单；创建前精确绑定原 Revision、真人确认、有效 provenance、学习要求及冻结模型政策，事务重查、确定性身份与幂等收据防止同主题唯一冲突。若获批准，建立的是零授权、未启用、未派发的新 Task/Revision/DAG/Run，重新研究/编排/独立审查；不复制原 accepted、review、preview、授权或发送权，不允许把重跑链递归当新来源。原父子及确认保持不变。第一课正常入口省参默认 `cost-control-v1`，旧任务冻结政策不变；作者、裁判及估计共同读取冻结有效来源。POST 和实际创建均未执行。
- **共享账户旧源 guard**：`cost_history` 在同一准入 SQLite 事务发现旧 Harness Run/worker、非 Harness 定位请求及未绑定 COST 的历史业务记录。`legacy_coverage_pending` 表示已知来源未按精确原身份/hash 归账；`legacy_history_boundary_pending` 是独立首次接管 Gate，即使已知来源全部导入也不解除。二者接到 enable、reserve、一次发送权和 evaluate；新 scope 不能忽略同部署/用户的旧源。此 Gate 只阻止新派发，不自动清账或生成授权；当前没有实现可自行通过的 allow 开关或未经批准的历史边界收据。
- **业务证据不冒充消费**：历史 `turns`/`learning_grades` 只证明存在旧业务或未计量边界，不按记录数换算模型次数/秒。新答疑在业务写事务内将每条 turn 与精确 COST operation、session、scope、内容 hash 写入不可变事件；发现器验证事件 payload/hash 和同会话 tutor operation。批改按精确 grade id、成功 grade operation 与 course/page scope 关联。新受控产物不误触发旧历史，旧会话新增 operation 也不掩盖更早无绑定记录。只有新记录、没有任何旧来源的干净部署不会凭空被此 Gate 封死。源码只读窄审通过，未制造业务数据验证写分支。
- **定位旧源与周期**：新增正常 native 定位 preview/import 契约；LEFT JOIN 保留未达 provider 的本地失败，每个原请求分别记录未计量活动余项 `amount=null`，不假定为零。原 source hash 在日/月投影前计算，重复预览/导入不会因选择周期改变同源身份。导入 `grants={}`、不启用；会话起止包络只是 `approved=false` 的估算建议，不自动结案。精确请求集的组结案尚缺工程实现，需先批准 §10.2 语义。
- **活动秒与 SQLite 窄修**：新 active seconds 计入业务上下文/读取、provider 和工具等待、允许的网络退避、解析校验、来源处理和最终业务回调；同 channel 串行去重、并行相加、父等待暂停。终结先停 heartbeat/锁 channel，最后一次采样与业务 callback 同 writer，重放不重执行 callback；崩溃末片仍保留未知。`propose_lesson`、答疑 `save_assessment` 复用传入 writer，消除这两条已定位的嵌套 writer；评估观测移至成功提交后。最后采样不含后续账务 SQL、COMMIT/fsync；`load_course` 仍可能独立读连接/文件，不能称全部 callback 单连接。此为源码及静态修复，未以只读成功冒称并发写故障全部已修。
- **本轮验证**：25 个本片 Python 文件 Ruff、项目 strict 配置下的定向 mypy（`--follow-imports=silent`，准确 MYPYPATH）通过；正常 8100 OpenAPI 重建 TS，TS、2 TSX 定向 oxlint、Vite 通过。原 77 文件 strict 的 12 个外部 `frozen_replay.py` 错误和既有文本断言限制见 §10.1 第5项，未重复扩大测试、加 ignore 或修改 H8 凑绿。正常 API 的成本状态/历史、日月 coverage、重跑 GET、两 native 会话日月 preview、原父子 detail 及旧账月 preview 共 12 项均 200，前后 47 表完整 hash 相同，14 张 COST 表仍空；日/月均 18 个 Run/原请求观察项、0 导入。最新 guard 后于上海 **20:49:53** 复验同样12项200、47表不变，新增历史业务证据为293条turn/78条grade（不换算消费），见 `rerun-guard-readonly-api.json`。正常 Studio **390×844** 重跑表单实看留空、未勾选及创建禁用，无横溢；完整刷新仍 9 Task、同父大纲确认/第一课候选，视口已恢复。显式 0 的授权输入仍因无账户仅契约/静态通过，未为验收创建账户。

本片证据：`rerun-python-files.json`、`rerun-ruff.txt`、`rerun-mypy.txt`、`rerun-readonly-api-final.json`、`rerun-guard-readonly-api.json`、`rerun-ui-390.json/png`、`rerun-ui-refresh.json`（均在既有证据目录）。真实启用、首次接管收据、组估算结案、新版本创建和任何 provider 消费尚未执行；不能据此宣称所有入口/三写帽真实解除或完整全流程通过。

### 10.2 同主题完整重跑与首次接管：历史决策请求（已由后续决定取代）

本节记录的是2026-12-07当时提交给用户的A/B方案，不再是当前待决状态。用户随后明确选定“切换时刻新账从零起算、不结转旧记录”，并授权沿保留的ReAct主题真实重跑至第一课预览；实际接管收据、额度、Gate和运行进度以§10.4为准。下文推荐方案A及“450/12000尚待批准”的原文只作决策历史，不应再作为当前余额或启用条件。

**目标已明确**：以保留的 ReAct 原需求为唯一来源，沿正常重跑入口建立可追溯新链，实际重跑大纲研究→编排→独立审查→新大纲预览，再经准确新版本的真人 Gate，生成第一课研究→计划→正文→独立审查→正常预览。原大纲/第一课成果、确认、费用审计均保留，不沿旧课 236/360 剩余额度续写；其余六课不纳入。450 次/12000 活动秒只是推荐的**本次未来增量**，目前未获批准。固定 Run360 及作者/局部重复总帽在新政策代码中已替换为账户准入与软份额，但部署/用户/scope 已授权余额仍是硬边界；现金尚未具备可靠硬控，不能解释成所有额度无限或只按现金控制。

**三类历史必须分开**：

| 类别 | 已有证据与处理 | 是否可以据此解除 Gate |
| --- | --- | --- |
| ① 已知可导入消费 | 上海 2026-12 的 14 份原 Harness 账：1503 finished 模型次、34521.026817 活动秒，已含父 24/1263.164538 与子 236/5335.298544。两段原定位会话另有 5 次 finished provider attempt、SDK 下界 148.506426 秒；合计已记录 **1508 次/34669.533243 秒**。精确原请求/worker/hash 去重、按可证明原周期导入，`grants={}`；归档 H8 仍在内，不退款。 | 导入只解决来源覆盖，不证明未记录历史为零，也不自动授额/启用。 |
| ② 历史从未计量的部分 | 定位未计时的 context/schema/read、attempt 落证、parse/validation、provenance、纠错消息、业务落库不在旧 SDK 时间内。两段完整会话可核验保守包络为 12867+408=**13275 秒**，包含人工等待；若显式估算结案，仅补差 **13126.493574 秒**，不能再重复加 SDK。其余旧 note_writer/attribution/translation 等缺逐调用记录，既不能证明发生于本月，也不能证明为零或给出完整有限总上界。旧 turns/grades 本身不是 provider 消费证明。 | 有限会话包络可申请精确组估算结案；其余真正无记录历史需明确首次接管边界，不能要求用户寻找不存在的证明，也不能用新450池冲销。 |
| ③ 新机制下已发送但用量未知 | 请求已经取得一次发送权、流式中断/超时/崩溃末片后，对应维度沿**原有限预占、原账户/周期**保留 unknown；迟到证据或显式估算按净差结算，不能 TTL 自动退款。 | 不变成无界历史洞、不因首次接管边界清除，也不混入②。正常未知核账规则继续有效。 |

两定位会话为 `92a33572bfc5466fad630c7f5e6656c0`（UTC 12-03 02:20:57→05:55:23，3 attempts，SDK67.504368秒）及 `f2139e9f29de4fe2b19b7ef0c9b98692`（UTC 12-04 04:54:55→05:01:42，2 attempts，SDK81.002058秒）。包络若获批准，已知/显式估算历史合计为 **1508 次/47796.026817 秒**，仍不是完整 local/self 月基数。现存旧答疑为25会话/293turns、批改78条，时间在8月/11月，12月均0；它们只支持已查表的时间覆盖，不能据此推定没有其他未记录消费。12月 prep108/research19属于 Harness，不再加一次 trace。

**为何会具体挡住本次授权**：共享上层采用月累计，原设计不允许新scope绕开同部署/用户历史。①未归账时有明确缺口；①全导入、有限②结案后，真正无记录余项仍无可核验总上界。继续补旧源适配器无法恢复从未留下的事实，因此当前 guard 继续暂停新派发。批准450只表示未来额度，不能自行越过此边界。推荐下面A；不是把未知当0，而是请用户明确授权账务的首次适用边界。

| 首次接管选项 | 具体影响及设计状态 |
| --- | --- |
| **推荐A：承接已知历史＋明确未来计量起点** | 批准一次首次接管政策：以执行时固定的上海时间/DB及源清单快照、排除项、账户版本为收据；已知历史全部导入，有限定位包络显式估算结案；真正无记录部分保留披露，标明上层口径为“承接已知历史＋起点后计量”，不得标完整全月。起点后所有新消费进入统一账，旧已发送 unknown、原周期、归档审计及全部有效未来义务保留。**属于新增设计/政策决定，尚未实施**；批准后先补不可变CAS/幂等收据、受控边界检查和精确请求集组结案，再进行实际写入/启动。 |
| 替代B：继续要求完整历史可证 | 不改变既定月累计语义；保持历史 Gate 和真实消费暂停。可继续只读、代码工作；只有真实补得证据才逐项归账，没有资料的部分可能长期无法启用。不能建议编造总上界或清零来推进。 |
| 有依据的历史结转 | 仅在另有完整可信记录/有限总上界时，可提出逐来源显式结转；目前只有两会话包络具备这种证据，不能把该办法外推给全部缺失历史，故不是当前可执行的完整替代。 |

**推荐的一次额度方案（A获批并实现后）**：上海 `month`，部署`local`与可信用户`self`各只增加一次未来合计 **450 模型次/12000活动秒**，现金维度省略、币种留空，绝非显式零现金额度。参考原父子合计260次/6598.463082秒，推荐有约1.7～1.8倍空间但不保证完成；父60/1800、子390/10200仅是软计划，不写成阶段独立硬帽。用微秒存活动量，12000秒=`12000000000`。

设 `H`=导入确认/显式估算历史、`U`=仍有效未知占用、`I`=其他在途、`O`=全部有效未来收尾义务，`N=(450,12000秒)`。目标累计授权 `A_target=H+U+I+N`，`N` **已包含O**，普通探索最多 `N−O`；不能再写成 `H+U+I+O+N` 多授一份O。按实际账户版本计算本次增量 `D=A_target−A_current`；负差、O>N或既有day约束不满足时先报告，不静默改额度。旧未计量排除项不写成0或新unknown冲销；A的口径和披露由上述边界收据明确。当前0账户不代表历史0消费，收据生效前不得套用上述数额放行。

**正常请求顺序及防双授额**：

1. 依原父`5e937af…`的新鲜 `outline-rerun` GET 返回绑定，提交明确的新链授权收据，创建零额度新父；不复制旧accepted。正常`/cost/scopes/task/{new_parent}/configuration`选择month、currency=null，返回deployment/user/scope三账户。
2. 以返回`account_id`去重，local/self上层各仅一次受控增量；父scope独立上限450/12000。每账户使用固定幂等键、原payload/expected_version精确重放；新key不能冒充旧授权。当前无多账户原子授权，若中途失败，已成功收据保留、未满足前不得启用。
3. 已知旧源导入、批准的组结案/首次边界、全部有效义务与其他scope派发状态核对通过后，按fresh work_version启用新父。上层共享约束也覆盖其他启用scope，并非技术上专款绑定这两个任务；本次只启用验收链，其他既有范围不得绕账消费。
4. 新大纲到预览后，由真人审阅并确认**新版本**；第一课学习要求也须绑定新版本的正常确认/授权，不重放旧确认。再由正常首节点入口创建新子课，同month得到**原D/U＋新子scope**；不再次授权D/U。子scope也设450/12000，两个scope合计受共用上层450/12000未来池约束，不是900；无需transfer API。若已有day账户，它仍是额外硬边界，不因配置month失效。
5. 继续第一课至正常正文预览即停；不自动确认、发布、切active、生成其余六课或写学习记录/知识库。保留单步大小/超时、有限协议/传输补试、无进展、Gate、owner/epoch、内容权限；到期或新增缺口按统一CostDecision处理。

**用户可一次决定的请求**：“批准方案A：保留所有已知旧账/未知/未来义务及未计量历史披露，以执行时快照明确首次计量起点，已知原源按原周期导入、两定位会话按13275秒总包络显式估算结案且只补差；同意先实现并核验不可变接管收据和组结案。选择上海月周期，local/self上层各只授一次未来合计450次/12000活动秒（含全部有效收尾义务），父子各scope上限同额、软份额可调，现金省略。允许沿原ReAct需求建立可追溯新链重跑大纲至第一课预览；新大纲及单课要求Gate等新预览后由我决定，不续旧课、不出其余六课、不发布。”选择B则保持消费暂停。两方案均未默认采用。

真正剩余阻塞为：A/B政策决定及450/12000增量尚未批准；若选A，先完成接管收据/精确组结案工程、正常导入/授权/启用，再实际全链验收；流程中等待精确新版本真人Gate。现金未启用不阻止这条次数/活动秒路径；其工程与外部缺项见§10.3。自然并发耗尽、CAS、流式中断、跨周期活动片、崩溃/迟到及恢复重放仍待真实情境，不制造事件或付费任务凑覆盖。

### 10.3 现金已有能力、工程缺项与外部依据

| 分类 | 当前事实与下一步 |
| --- | --- |
| 已有接口和算法 | 不可变精确路由价目/合同、请求与 route hash 绑定、币种/版本/有效期和全部计费项校验、整数有理数估价、分维结算/unknown/迟到核账、可靠全部边际零费证明及未来保护的消费端、固定付款按原经济周期只记一次、非计费 `CashFactVerifier`/`EvidenceAdapter` 协议和 HTTP/schema/历史/核账接口。本轮补稳定工具路由与仅请求次数上界，未证明 token/cache 上界。 |
| 尚缺工程适配 | 具体供应商 `CashFactVerifier`/`EvidenceAdapter` 的实现、注册与可信事实预加载（两 registry 为空）；共享套餐额度的权威预占/结算/并发适配（`quota_*` 仍返回 `quota_authority_required`）；可支付 token/cache 上界生产者及调用接线；Research 必要收尾中独立 `web_search`/`extract` 的未来工具/现金义务；生产未来 `cash_route` 事实生成器（实际配置/凭据/选项绑定、有效期、过期重规划与派发核对）；逐路由真实报价→预占→消费→结算→核账。不能写成“只需供应商给资料即可启用”。 |
| 需真人或供应商提供 | 精确账户/最终路由、币种、价目版本及生效期；全部 input/output/cache/tool、最低费/舍入/税费/超额条款；全部计费项零边际且无自动超额的可靠合同证据；共享套餐权威余额、预占/结算协议和访问权限；真实付款身份、时间、周期和金额；可信合同/账单/结算核验来源与权限；支持可支付 token/cache 上界的供应商保证；实际现金额度、启用决定与合法验收目标。仅有 Hy4/Workbuddy/Magpie 名称不是免费或已付款证据。 |

现有冻结 model policy 只约束指定模型/primary/禁备用，不冻结跨进程 endpoint、凭据、所有 SDK options 或未来有效期；单动作 120 秒也不是路由有效期承诺。因此本轮没有从当前 settings 或缓存客户端编造未来 `cash_route`/零价事实，没有新增核验权限、依赖或供应商消费。资料与路线边界明确后可沿最终客户端路由 resolver 补具体适配；当前正价或潜在超额且上界未知仍保留现金占用，只有可靠全部计费项边际为零的契约才适用 usage 未知时不额外冻结现金的例外。

### 10.4 零起点接管后的 ReAct 历史快照（后续现状见§10.5）

本节保留当时的实施事实，取代 §10.2 的历史 A/B 推荐请求；后续用户已更换目标，当前执行事实见 §10.5。当前工作区沿 `main` 接续；代码、OpenAPI 生成类型与本节状态将按本片 Conventional Commit 记录。H/O/H8 原验收结论不变。

- **接管与资源边界**：用户决定从不可变切换点重新起算，不结转旧费用数据。计量世代 `7bb145cce8014c9ab0e9fcd0f0884587`，切换点 `2026-12-07T13:35:00.942379Z`；旧记录和旧 unknown 不进入本世代有效余额，离线备份及旧只读审计保留，ReAct 父子课程、内容、人工确认和历史费用审计未删除。上海月账户本周期从该切换点起算，不称完整自然月实测。部署 `local` 与可信用户 `self` 各仅一次授权 450 模型请求/12000 活动秒，属于同一共享上层池；父/子 scope 不叠加额度，子 scope 实际为 `lifetime`。父 60/1800 与子 390/10200 是可调软计划。现金维度省略，不代表零价或现金硬控。接管前备份 `.debug/cost-dev-20261207/fresh-start-drained.sqlite3` SHA256 `aa1529b149f3fa59d54b19c2840b9eea6cf9349ffa94d88a5a8b70e5d24be3df`。
- **新链与代理 Gate**：父 Task `bbab9aa161da4600a3da826638f7ef21` / Revision `63a530ad54b24ef7b68ec7f88f8b0772` 基于保留的原 ReAct 学习需求正常重跑。新大纲代理决定 `4ae6de35168e42eca8204e47432aace4`，绑定 preview `d1055bb16f5856c2a5fe6438c5cfc2702ec0301e159be6b75365746596486b8c` 与 outline hash `a570d1a87d0d3196a2c6d1f3d381483b31e2723cb71de4883feebbf39fabad56`；独立研究/大纲审查各 22/22 supported、无 findings，7/7 契约映射完成。唯一首课 Task `34fb7e230e244d24bdd0fbf9420e9380` / Revision `8ae01a4715794c8da0238796bf682ec7` / Run `f79e197d54ca453197ed5c76a09f2cec`，契约 hash `33bc630ffcec8ee776fdf55830a225487e45e9dcd042433291d390afe123a965`；课程契约 `confirmed_by=Codex 代理（获用户授权）`，服务器时间 `2026-12-07T15:59:02.030079Z`，无独立 approval ID。仅 ReAct 单次任务循环；先修未知，排除任务后复盘、跨任务记忆及隐藏推理。旧 arXiv `2304.03442` 正确归属 Park 等《Generative Agents》，不是 CoALA。
- **已发生的精确活动审查与一次接续**：同一首课链此前六条尾片风险例外仍只覆盖其 allowlist。c926 的 partial `bound-partial:c926784464544c08b9e9b629f6555845:active_microseconds:16761662`（hash `6db6b8df3d6488f0fa9927381cadd0e467231ef4fd20f8b58b380a1a56c6fcab`）与 final `bound:c926784464544c08b9e9b629f6555845:active_microseconds:30248751`（hash `cb8b6fc1624a6394ac13eae7d63e3f80a51ec31226fb0254b26f9046d55507da`）仅经明确代理授权后，分别于服务器时间 `2026-12-08T00:26:02Z`、`00:26:03Z` 写入审核收据；保留实际 final 30.248751 秒（partial 包含其中）、原周期、unknown 与原额度。正常 reconcile 后于 `00:33:03Z` 的 evaluate 为 allow、blockers 为空，虽 `evaluation_complete=false`（旧六尾片风险未变）；随后同一 child/Revision/Run 正常创建并启动 Attempt `6aab24cffca34fefbb56de67cba145e6`，owner epoch 13。
- **当前未授权的新事件**：同链 Attempt `6aab24cffca34fefbb56de67cba145e6` 的活动请求 `204a9fbc3d3547dd875def410d0f2b8f` / version 8，scope `task:34fb7e230e244d24bdd0fbf9420e9380`，owner epoch 13，logical channel `933995b028f64be79f568c82234cd109` / sequence 3。该片冻结预占 15 秒，可信结算为 15.197235 秒。仅有两个同一累计值的待审事件：partial key `bound-partial:204a9fbc3d3547dd875def410d0f2b8f:active_microseconds:15197235` / hash `175cf821a238ae2147fa1c231cdc2bf25ec50f26d03525dc4767cc09f4745d50`；final key `bound:204a9fbc3d3547dd875def410d0f2b8f:active_microseconds:15197235` / hash `f286a069e2f9907f43064f4e9998d73cc3ec17e9aa9b20e7f3f4c79e5d3d0f1d`。partial 与 final 不是两笔消费。两事件尚未审核；c926 审批不覆盖它们，也不授权未来任何活动片。
- **当前暂停与下一决定**：正常只读 API 最新快照 `2026-12-08T01:37:48Z`（上海 09:37:48）保存在 `.debug/cost-dev-20261207/activity-v7-current-{task,scope,request}.json`。Task blocked、Research 停止、Plan pending、preview null、没有 running Attempt；scope `work=177 / plan=729 / plan_valid=false`。最新计划成本评估于 `01:37:46Z` 为 deny，阻塞 `completion_plan_stale` 与 `upper_bound_invalid`；三层 protection 均不新鲜，available 为 null。scope 显示模型 21 confirmed/3 unknown，活动秒 1203.834131 confirmed/39.226447 unknown；共享部署/用户账户显示 33 confirmed/5 unknown、活动秒 1941.512818 confirmed/48.130287 unknown，另有有效保护量。上述是状态快照，不用其名义算术余额放行。现金仍未知/未启用。
- **本片修复与检查**：v7 将活动心跳从每秒 SQLite 写改为持久化单调时钟 partial，恢复时校验原 request/channel/owner/renewal 绑定，按最高有效 partial 增加 confirmed 并保留独立尾部未知。只读源码复审发现续片边界 B 仍先进入待提交 SQLite 事务，故在 `_renew` 冻结 boundary 与 started 后、上界判断和 `settle_request` 前增加耐久 partial(B)；不提前写 final，事务失败时旧片仍按实际退出计量。此精确边界修复已复审；`cost_runtime.py` Ruff 与定向 strict mypy 通过，正常 OpenAPI 重建与 TS build 已完成。该新增代码尚未真实触发续片验证，不宣称消除 COMMIT 延迟根因或建立 15 秒实测硬上界。
- **需用户决定的精确下一步**：如要继续同链，需先明确批准只对上述 204a partial/final 两个 hash 写 `durable-activity-partial-v7` 正常审核收据，绑定本节列出的 Task/Revision/Run/Attempt、request version 8、scope work/plan 177/729 和当时三层账户版本（部署/用户 1989/1414/1408；child 1054/906/900）。批准只承认该片 15.197235 秒确认为同一实际累计值，保留所有已有 unknown、原周期与 450/12000 池，不退款、不加额、不清 unknown、不把 15 秒写成硬上界、不覆盖未来事件。落库后才按正常流程 reconcile、重建 completion plan、刷新三层保护并 evaluate；只有新的 fresh allow、无在途 worker 且 owner/epoch 有效，才能继续同一 child/Revision/Run。版本变化则重新只读取证，不套用旧快照。准备材料保存在 `.debug/cost-dev-20261207/activity-v7-review-204a-pending.json`。未获批准前不写审核收据、不消费。

### 10.5 二分查找当前链与精确尾片闭环（2026-12-08）

本节接续现有二分查找 Task `b35ee351128e49c2aab1e29ac3001718` / Revision `2ba7c981b437424a907c47bc3564a70b` / BudgetRun `e1feb026498345d992d23c0893780e3c`，并从正常已确认大纲派生唯一第一课。未重建父身份、清理数据或增加共享上层授权。当前世代 `5a9b42d68fb94ab4aa66f3e605866e0a`，切换点 `2026-12-08T05:08:07.087278Z`，Shanghai月从切换点计量，不称完整自然月实测；local/self同一个共享450模型请求/12000活动秒池，现金硬控未启用。

- **缺口及最小修复**：旧尾片审核把已结束的特定child身份、六ID及包络校正链写死。当前是根级`system_outline`，无课程handoff，且恢复按正常`task-recovery`直接将未封口活动片保留为unknown。因此改为当前Revision/唯一active Run与显式唯一request清单；根级类型由已有不可变manifest识别，只有真实课程child才验证已确认父handoff。保留旧收据兼容；直接恢复链核对完整settle原始payload hash、tail内source_hash=digest(settle.evidence)、request binding hash、stopped proof及原周期三账户，不伪造correction/handoff或过滤事件。parent字段显式为null并从正常OpenAPI生成TS类型。
- **精确一次性代理决定**：仅request `4b2fdf1417fa4cfc9412c2c176bef77b` v2，Attempt `51894a2c12e441b4ae94fa6af94910ec`/epoch4。worker已停止，Attempt blocked/usage_complete=false，无可信完整final。正常GET得到snapshot hash `7d95c1db4134f6927f9587054d701bcb93f95c6bc9031a60417f79ff91832561`，绑定work63/plan540、三层account v433/obligation603/protection603、原周期及完整request/Attempt/event hash。以用户既有“可根据情况代替人工授权但明确记录”授权，仅对此尾片写正常CAS收据 `activity-tail-risk:e1feb026498345d992d23c0893780e3c:binary-search-tail-4b2fdf14-v2-20261208`，actor=`Codex 代理（获用户授权）`，服务器时间`2026-12-08T06:53:19.074903Z`（上海14:53:19）。15秒只是保留预占，不是实测上界；决定明确接受此单事件缺失final风险，保留activity confirmed810.677581秒/unknown15秒、model confirmed13/unknown1与所有其他unknown、原周期及450/12000，不退款/改额/伪造final，不覆盖未来事件。迟到可信证据仍按原账户原周期差额结算。
- **正常真实接续与大纲Gate**：收据后reconcile HTTP200/created=false，保护刷新200，fresh recovery为ready_to_continue/cost allow/blockers=[]，随后continue200。GET实证Attempt `67d2576af84f4214acaba4c5f6365e86`/epoch5实际编排，作者首次submit的来源引用错误由真实反馈后修正；独立审查Attempt `178a01b0fc484bf7aedc724df586ca9b`/epoch6完成14/14 supported、findings/issues为空，Research为21/21 supported，4/4契约映射complete。outline hash `b7c637c32511118933577033b312b5f339ebc4ac6ddbd7afcb9aa32eabc7a68b`，candidate `38e65167dab32ce77a999105b3e0242603941e28312a1d03869b236f7e704da0`，正常preview `d7f50ae9fd00855feb29d59a8a0d49e5024bd95d67a06436ea6fdeb95af39157`。以`Codex 代理（获用户授权）`于06:59:12Z写大纲决定`5a09e34433da4db386eee237841aaab3`，正常Studio已实看身份/时间/理由。原样尾片收据重放created=false；完成的父收尾steps=[]。
- **首课精确Gate与唯一子链**：node `bs-intuition`《直觉与前提：为什么能排除一半》，contract hash `a0731e1625c9d9bd647396b0367b2f8afedd3394a08edd446accefbc921eac05`，handoff `c1ce4e0dd48f8c93a8f2787146554cf02423dd5b5aa1e8267ed3a2960a16bf44`，authorized_changes=[]。代理批准时间06:59:51.888470Z，confirmed_by明确为Codex代理，无独立approval ID。child Task `b6d98014d00c4dc8b6d4b51dbac50d48` / Revision `e2be58c4ff8b4b2186918a91a6762e69` / Run `1e142e3c2d864bf2ad9132c85e7e4824`；scope lifetime本地上界450/12000，复用同一部署/user账户，不重复授上层。初始必要收尾10次/660秒。仅对父同一4b2f尾片另取真实handoff/四账户/父子计划快照，07:01:01.106955Z写子链适用收据`activity-tail-risk:1e142e3c2d864bf2ad9132c85e7e4824:binary-search-first-course-parent-tail-4b2f-v1`，保留15秒unknown及模型1次unknown，不套用父批准或放行新尾片。fresh allow后GET实证Research Attempt `32b6324b52a64216b0918061fb530fe7`/epoch1启动。
- **首课真实缺口与修复接续**：前两Attempt保留31点/5个有效来源和全部无进展观察；原工具连续重复已无关键词内容的范围，触content_no_progress，两次均usage_complete=true且活动正常结算，无新活动尾片。新政策prompt丢失has_saved_points/structure_deficits，通用下一动作遮住来源不足及快照指令，现补回这些投影和save_failures，不改Gate、来源下限、历史计数、额度或无进展规则。精确实现兼容收据hash `819ec7bb223d751ad8e3c3b6b15b90046c661d2c82ff9627e87b4c365192fb34`，07:11:48.553360Z，绑定checkpoint3424/state hash，grants={}；保留完整旧source/policy证据。正常reconcile→refresh→fresh allow后GET实证Attempt `3b1f832f997b44ac9a6e1e2894c4109a`/epoch3 running。此次派发前共享31模型confirmed/1unknown、1259.312452活动秒confirmed/15unknown、inflight0；首课仍未preview，不称全链完成。
- **停止诊断与新精确超界**：epoch3仍无进展而停止，未反复派发。发现record_turn先抛停止再写tool_calls会丢失最后动作，现仅调换trace写入顺序；checkpoint3427精确兼容hash `b40378cd13fed59443ae9e4e99352db28f160b9c52e26ba920b3b6008f54fd41`，07:15:27.218896Z，grants={}。fresh allow后一次有界实跑Attempt `0cf69c7d90c149709911c1f342f74308`/epoch4实读Oracle新范围3345–7345并保存新excerpt，真实工具回填完整记录；随后因活动片上界停止而非no_progress。request `79f5f1100d3d4c35ab43c9dc07495d65` v2只有final事件`bound:79f5f1100d3d4c35ab43c9dc07495d65:active_microseconds:16157965`，hash `9fb7abbf8cf26cdda6373eda33a94755455bb640e47a28af65002c83e9f5d9b2`；confirmed16.157965秒超过15秒预占1.157965秒，无partial。正常reconcile和worker-stopped/canonical hash核对后，仅对此final独立作代理决定，07:19:14Z由正常CAS写`bound-ack:`收据；完整绑定work136/plan336、scope账户311/472/465、user/deployment841/1222/1215与原周期，保留实值和全部unknown/原450/12000，不作为未来上界保证。之后reconcile→protection-refresh→fresh allow→continue，GET实证Attempt `bb4c3ee6b9694089b0775109bc996a5a`/epoch5 running。审核前共享33模型confirmed/1unknown、1317.418413秒confirmed/15unknown，inflight0；首课尚未preview。
- **逐轮无进展取证（后续现状）**：epoch6 Attempt `80e3acd0e8c54e4db35a4c008bb1e15b` 的main20读Oracle、main21读MIT，两次均为旧范围第三次读取，返回executed=false且当时没有原摘录ID；这是补恢复首轮提示之前，31点/5有效来源与指纹`ab6839ebca14…`未变。epoch7 Attempt `f2edd8c6cdd34834a4c5588d8a4de3bb` 的main22仅重复MIT，拒绝回填已补原摘录ID，但该轮随即按原规则停止，模型没有下一轮使用它；尚未补首轮source_gap_excerpts。MIT已存内容实际是PDF二进制误解码，不能当可读方法正文。epoch8 Attempt `9d676f9ae08144cd96519c5ef7b7bff5` 的main23已含新首轮提示，但provider发送0，在`progress.persist→checkpoint guard`附近因活动片超界停止，不能算模型再次无进展。epoch9 Attempt `112cc6674a744659ab45462ec93dc810` 的main24真实发送1次：从checkpoint3453与实际trace重建入模，hash `eb5a8699fe206c63b963291d9b34f492b28d6efc073d840e325f8b81043c56e2`与账本精确一致，确含8条Oracle已有excerpt_id及原文、来源无保存点状态和明确保存下一动作；模型仍只读Oracle3345–7345旧范围，already_read=true，无新excerpt或save_material_points，31点/5源/指纹均未变。这轮是真实无进展，不是进度漏记。完整证据`per-attempt-no-progress-evidence.json`、`epoch9-exact-model-input.json`及原trace/检查点。
- **续片耗时与最小性能修复**：真实必要收尾投影profile总3.628773秒，3524次`normalized_body`累计2.977秒；原恢复为每个摘录重复规范化/hash整页。现仅在一次restore内按来源计算一次长度/hash，保留逐摘录原ID/hash/边界校验，不引入跨恢复缓存或省略兼容链。单次真实restore由0.385493降到0.055213秒，实际necessary_steps由3.628773降到1.458300秒；线程采样另见SQLite COMMIT等读约3.4秒，日志有3.86秒COMMIT。以上是已证实耗时，不推定为全部超界根因。增加活动partial持久化/check/renew分步耗时日志，不增15秒片或改SQLite模式/timeout；修复后epoch9真实1次provider发送，无新增活动超界。性能证据`real-completion-profile.pstats`、`attempt80e3-thread-sample.txt`。
- **本轮两个独立已测活动事件审核**：epoch5 request `3e722f1032464d7e8618ff53c8414550` v2只有final `bound:3e722f1032464d7e8618ff53c8414550:active_microseconds:16330601`，hash `74727a5bdaf5389af7db5d13e09b888f63c0ce4528bb5b47b35fe7d48818329e`，confirmed16.330601秒，超15秒预占1.330601秒；正常reconcile/stopped proof核对后于07:29:15Z独立CAS写`bound-ack:`收据。epoch8 request `9db0f75ffe014bd9bc2a3751fdc9eddb` v2只有final `bound:9db0f75ffe014bd9bc2a3751fdc9eddb:active_microseconds:19680972`，hash `fa9062572f460a6b23cecfef2747afd8eddf531363ef9b7fe4b7401f2d07884b`，confirmed19.680972秒，超预占4.680972秒；同样精确核对后07:44:25Z独立CAS写`bound-ack:`收据。两者actor均Codex代理，correction=`durable-activity-partial-v7`，明确不满足15秒保证，保留实值、全部unknown、原周期、450/12000，不放宽其他/未来事件。其后fresh allow才执行epoch9。
- **恢复预检缺口已修，停止派发**：原`record_turn`按权威`cost_action_progress.research_material.stagnant≥2`停止，恢复`author_decision`却只看软份额与旧evidence_refs，未查这一状态，因此可能在停止后重新放行。现恢复与作者发送前共用原阈值判定；checkpoint3456保留stagnant=4及所有observations，精确实现兼容收据`973828a457b770eeb086ebc6e01ec918cf35f40300bc29c82b37ae50d542196e`于07:48:44.669408Z落库，grants={}。前述摘录回填、首轮提示、性能修复各有独立兼容收据`94bef5cb…`、`7a1723f6…`、`cbbea4c7…`，不改旧source/policy/检查点字节。正常reconcile→protection-refresh→recovery-plan：Task blocked/owner epoch9、Research blocked/content_no_progress、Plan blocked/work_item_dependency_not_accepted，根reason=no_dispatchable_work_item，capabilities仅cancel，reconcile_attempt=null，无running Attempt、inflight=0、preview=null。未再POST continue。
- **当前账务与正常页面**：child work180/plan439有效，三层protection_fresh=true；cost decision=allow（仍携精确尾片风险收据，evaluation_complete=false，不把它扩大为全维核清），内容准入仍blocked。deployment/local与user/self是同一消费池的两层约束，不相加：各授权450次/12000秒；model confirmed39、unknown1、inflight0、必要收尾10、普通可用400；activity confirmed1520.290536秒、unknown15秒、inflight0、必要收尾660秒、普通可用9804.709464秒。child confirmed23次/490.311154秒、unknown0、同保护10次/660秒、本地可用417次/10849.688846秒，实际仍受上层约束。正常`http://[::1]:5273/studio?task=b6d98014d00c4dc8b6d4b51dbac50d48#harness-tasks`完整刷新后无继续/预览入口，仅取消/刷新；显示5有效URL缺1来源，成本表/保护与API相符。界面资料总数7为抓取快照数，不等于5个已保存有效要点来源。技术暂停原因仍是通用attempt_blocked，精确停止见API，不宣称界面已逐字显示content_no_progress。证据`no-progress-final-*.json`、`no-progress-page-*.json`、`no-progress-page-observation.json`。
- **严格下一合法动作与最小解锁条件**：内容上尚有不同有效步骤：现存Oracle `excerpt-21d537481385dbc473e1c505`只支持“Collections.binarySearch使用二分算法在列表搜索目标”这个窄事实，可用真实excerpt_id保存后再独立审查；不能据此扩写未读的排序前提/边界/复杂度细节，更不能用MIT乱码凑第6源。原政策内不同关键词/来源检索本来也合法，但当前Work已触连续无进展停止，现有恢复/工具入口不能派发这些动作；不手工补点、重建Work或清计数绕过。此前提出绑定checkpoint3456/具体不同动作的一次受限恢复政策及正常CAS收据实现，完整保留历史、原Gate与共享池，失败仍停止；该指定动作现已获代理批准，实际核验与接口缺口见下一项，不再列为等待重复批准。大纲预览已通过，首课Research尚未通过，Plan/正文/终审/首课预览均未完成。
- **历史快照：指定动作已获批准、当时正式接口缺失而未执行**：协调窗口依据用户此前代理授权，明确只批准使用Oracle `excerpt-21d537481385dbc473e1c505`保存“Collections.binarySearch用二分算法搜索目标”并正常独立审查，不准搜索/重读新来源、清stagnant、重建Task/Work、增额或扩未来重试；且明确要求“若接口无法精确限制一次指定动作，不绕过或直接改DB，停下报告”。正常API核实同一Task/Revision/Run、epoch9与阻塞状态未变；权威最新checkpoint仍3456，artifact hash `37cbebe00bc8a11ff3a11d43f535235d68ffa67e47ca09a5ff592dc61d546ffa`，只读核对登记值和文件SHA256一致，stagnant=4；目标摘录仍绑定Oracle原文3566–4162、source hash `7fb59caacaa94d80eced012741826f26df935501529100d5fedb44975650b21c`。work180/plan439及三层保护仍有效，正常cost allow，全部确认/unknown/保护/可用数值与上项一致。当前正式OpenAPI中`POST /harness/tasks/{id}/continue`只接收`plan`与`idempotency_key`，会调度整个Work，无法绑定actor/reason、精确checkpoint/hash、摘录/claim、一次保存与review-only范围；reconcile只处理旧Attempt，cost operation recovery只处理成本操作，尾片/越界审核不能代替内容许可。内部`record_research_author_continuation`为旧16→20轮专用，不能用于本次动作限制，未调用。因此按本次明确停止条件保持blocked：没有正式决定收据、没有保存/独立审查或新消费，没有修改数据库或绕过护栏；本地证据文件仅是核验记录，不冒充应用收据。剩余是指定动作的一次性CAS授权/消费及审查执行接口缺口，不是额度或重复开始许可。证据`oracle-restricted-resume-{task,recovery,scope,checkpoint}.json`。
- **指定Oracle动作正式接口与真实完成（后续现状）**：正常 `GET/POST /api/v1/harness/tasks/{task_id}/research-evidence-recovery` 及仅补尚未发送审查的 `POST .../research-evidence-recovery/review` 已实现并实际执行；只覆盖本首课 Task `b6d98014d00c4dc8b6d4b51dbac50d48` / Revision `e2be58c4ff8b4b2186918a91a6762e69` / Run `1e142e3c2d864bf2ad9132c85e7e4824` / Research Work `4d987d94566844099fea4643fd28d558`。Pydantic生成OpenAPI/TS，CAS绑定权威checkpoint/artifact、指定Oracle excerpt/窄事实、manifest/政策/实现hash、owner epoch、scope work/plan和三层账户版本/周期/保留值。actor=`Codex 代理（获用户授权）`、reason/idempotency追加不可变cost_events，与领取Attempt同事务消费；Work固定键防换key重复保存。只保存指定要点并独立审这一点，不装配作者/搜索/重读或其它工具，不改Gate/额度。正常审查的发送前checkpoint回调把此许可实际provider限制为1次，失败不自动发第二次；该失败分支仅静态核对，未造模拟验收。
- **真实首次失败与最小补线**：保存收据 `research-evidence-recovery:4d987d94566844099fea4643fd28d558` 于服务器 `2026-12-08T08:17:51.574864Z`（上海16:17:51）落库，Attempt `5ff82d6c2e804e14b73c58b9df7a4892` / epoch10从cp3456保存为cp3459/hash `521cfddbbc67bd14f802e43342b27f3680203c0ff5229e67c140dcea8945fbe4`，新增 `point-0a1fab1b93febec70b6e`，31→32点、5→6有效来源。随后provider前被 `completion_step_stale` 停止，model0；不是模型无进展或独立审查拒绝。初版遗漏CostControlStop继承BaseException，结果未回填，但原Attempt终态/结算均保留。现显式处理并保持blocked，正常必要收尾投影把指定点单独成请求、从其它批次剔除，保护其余未来义务而不双储备。根据用户再次明确批准，仅对已保存、从未有model cost request的剩余审查重取cp3459/hash和fresh账户快照；正常审查CAS收据 `research-evidence-recovery:4d987d94566844099fea4643fd28d558:review` 于 `08:24:05.233575Z`（上海16:24:05）绑定Attempt `11fc205ba49f40d6862bdc45df4b1dbb` / epoch11。没有重复保存或作者重试；仅1真实模型请求、1243 input/952 output，supported/findings=[]，完整claim/prompt/request/response proof，活动13.403323秒、usage_complete=true。
- **新检查点与CAS/幂等实证**：最后cp3462/hash `0e9e28116d6455f2f4f19795ebdb7a7b11d9a02ceaf64c94bb8d25beb252d888`，32点/6源、stagnant仍4。原cp3456的budget、cost_action_progress、cost_continuation、pages、excerpts、phase逐值相等，原31点完整前缀保留。错误binding hash正常POST为409；成功审查请求原样重放为200/created=false，收据/Attempt/结果/账户版本完全相同，无重复消费。正常Task详情把留存“来源只有5”标为历史诊断并显示当前6源，数量不代替完整审查。7个Python文件分批Ruff/strict mypy、正常OpenAPI生成及TS通过；只做必要快速检查和真实API验证，没有新增模拟矩阵，旧77文件外部限制不变。
- **实际成本与严格下一步**：本片共新增1模型次/15.547386活动秒（保存/本地预检2.144063秒＋独立审查13.403323秒），无新unknown或活动超界。正常保护刷新后child work194/plan461有效，三层成本fresh allow、inflight0（仍带原精确父尾片风险收据，evaluation_complete=false，不称全部核清）；上层同一450次/12000秒池各层confirmed40次/1535.837922秒，unknown仍1次/15秒，收尾11次/720秒，普通可用398次/9729.162078秒。child confirmed24次/505.858540秒、unknown0，仍受上层共享限制；无新授权/退款/清unknown/世代变更，现金仍未启用。正常恢复仍 `blocked/no_dispatchable_work_item`，Research `content_no_progress`、Plan依赖未接受、preview=null、owner空。单点supported不等于全32点Research/覆盖审查接受；phase=repair和stagnant4未清，此许可已耗尽，未POST泛用continue。下一最小内容决定是针对cp3462精确候选只做完整Research覆盖与其余要点独立审查，保留作者停止与后续Gate，审查拒绝/缺证仍blocked；不能静默把此范围扩成作者续行。本课未预览，不称全流程完成。权威为正常应用收据/checkpoint/成本账；本地证据 `restricted-recovery-{preview,stale-cas,checkpoint-proof,idempotency,final-task,final-recovery,final-scope,final-view}.json` 和 `restricted-review-{approval,result}.json` 仅作验收索引。
- **完整候选review-only正式入口（本轮最新，已授权并真实执行）**：用户于2026-12-08明确“可以，按照这个修改，再看看当前工作窗口”，批准保留作者无进展历史、仅对cp3462/hash `0e9e28116d6455f2f4f19795ebdb7a7b11d9a02ceaf64c94bb8d25beb252d888`的32点/6有效来源候选做完整覆盖与独立证据审查。现接通正常 `GET/POST /api/v1/harness/tasks/{task_id}/research-candidate-review`，Pydantic/OpenAPI生成TS。CAS绑定原Task/Revision/Run/Work、checkpoint/artifact/context/manifest/input、研究与审核策略hash、scope work/plan、三层账户版本/周期/保留值；与领取Attempt同事务追加不可变决定收据，固定Work许可键防换key重领。只调用正常 `_assemble_material` 覆盖/证据审查与 `accept_reviewed_research_material` 接受门槛，不调用作者循环、搜索、回读或保存新点。Oracle `g6p1`的claim/prompt/policy/response proof精确匹配，可复用；其余31点只在正常覆盖通过后送独立审查。所有旧budget/cost_action_progress/pages/excerpts/points/source_candidates逐值保留，cost_continuation旧review前缀保留，stagnant仍4、grants={}。未通过或中断的已耗许可不能回到泛用作者continue；recovery source hashes显式绑定该许可。
- **真实收据、运行与内容拒绝**：正常错误binding POST为409，随后精确代理请求HTTP200。收据 `research-evidence-recovery:4d987d94566844099fea4643fd28d558:candidate-review` 于服务器 `2026-12-08T09:35:22.928385Z`（上海17:35:22）落库，actor=`Codex 代理（获用户授权）`，reason明确引用用户本轮同意、审查范围、保留计数/450/12000/unknown与失败停止；绑定work194/plan461及三账户实际版本。Attempt `77990b21206c48afb93e4075adf094d6`/epoch12已由正常GET实证running，09:37:17Z真实结束blocked/usage_complete=true。新增1模型请求，13033 input/16046 output，102.732333活动秒，无新unknown或超界。覆盖响应完整，status=blocked、两项covered/三项未满足，原始response hash `2e604b7506ca4f3a789678b85c7d4fa2e450327c0bed1f14873f3a327ac3cf25`。三条findings分别为：`missing-left-exclusion-example`（左侧排除与无序反例不足）、`missing-learner-intuition-evidence`（把学习者实际口头/纸面作答记录列为缺失）、`boundary-out-of-scope-language-lower-bound`（g3p3 C++ lower_bound/g6p1 Java例子与范围冲突，并要求先修核验）。按用户“发现问题保持blocked”的边界未送其余31点、未接受Research、未启动Plan/正文。不能把Oracle单点supported或来源数达标写成完整Research通过。
- **收尾重复检查点缺陷与验证范围**：真实覆盖拒绝后出现CheckpointCommitError；只读对照最终本地状态规范化字节，恰好等于已登记cp3464/hash `e92856fde136cf6a1f10c26711fd8ee7b116e2ba495dcd0168b33412e552d085`。原因是正常feedback/finally对同一内容重复保存，新适配器却总要求artifact不存在。现按既有标准检查字节相等后允许正常save_checkpoint幂等；异字节仍冲突，不修改既有文件/检查点/结果收据。该修正Ruff/strict mypy通过，但因已有真实内容拒绝没有再消费重跑以凑分支验证，原错误事实保留。正常成功请求精确重放200/created=false，收据/Attempt/结果相同，三账户版本及余额相同（仅oldest_unknown_seconds随真实时间增加），没有重复消费。证据`checkpoint-duplicate-proof.json`、`review-history-idempotency-proof.json`。
- **最终正常状态与成本实证**：正常reconcile200/created=false、保护刷新后work200/plan512有效，三层protection_fresh=true、cost fresh allow，无在途；仍携原单尾片风险收据，evaluation_complete=false，不称unknown已核清。上层同一个450次/12000秒池confirmed41次/1638.570255秒，unknown仍1次/15秒，必要收尾10次/660秒，普通可用398次/9686.429745秒；child confirmed25次/608.590873秒、unknown0，实际受上层共享限制。未增额/退款/清unknown/换世代，现金未启用。当前Task blocked、Research retry_wait，恢复精确reason=`research_candidate_coverage_blocked`，Plan=`work_item_dependency_not_accepted`，preview=null；作者stagnant4及原停止仍保留。正常Studio精确选中该首课，实看32点/7抓取快照、3项新覆盖缺口、成本三层余额和原未知占用；完整刷新同Task，只有取消/刷新，没有继续或预览。页面7份是抓取快照，6源是保存有效点来源，口径分开。首课未预览，不称全链通过。
- **上一片review-only边界（后续实际见下条）**：完整候选审查许可已消耗且给出内容拒绝，没有扩成作者返修。逐条核对批准契约发现`er-intuition`描述学习者作答，source_types=`source_fact`，applicability明确“实际作答尚未产生，掌握证据需后续取证”；原覆盖投影未区分材料支撑教学与学员已经作答，不能据此要求用户提前补学习记录。6文件Ruff/strict mypy、OpenAPI生成/TS及正常页面、错误CAS、成功幂等通过；完整31点审查、Research接受和下游自然未覆盖。该片证据`.debug/cost-dev-20261208/binary-search-review-only/`保留。
- **新增正式受控修订入口（本片代码已实现）**：用户随后明确批准“审查发现问题→正式受控Agent Loop修改→独立复审”。新增正常`GET/POST /api/v1/harness/tasks/{id}/research-review-repair`及Pydantic/OpenAPI契约；同一Research Work内稳定`repair_work_id=20e956e6e306a10947154ab0b8cee5cbd0133fea145c7af5ffd34304fa76b40e`绑定原完整拒绝收据，不建Task/Revision/Run/替代Work。代理收据在正常owner CAS事务中追加，绑定当前checkpoint/hash、原审查/三finding、前后政策、明确语义交接、三账户版本/原周期/保留余额、actor/reason/idempotency；旧review-only不可重放为作者许可。复用现有Research作者循环、工具回填、候选checkpoint与正常覆盖/独立原文审查，工具仅现有`read_snapshot`和具名点的`save_material_points`，不开放外搜/新抓取；新修订轮次/动作观察另记，原main24轮/stagnant4/无进展历史不改，新修订连续两次无进展仍停。普通continue始终不替代该受限入口，只有正常Research接受才能解除Plan依赖。新增调用点补入既有trace观测器；此次已结束作者Attempt先于该观测补线，不能补造其逐工具回复trace。
- **三条finding的职责澄清与真实政策交接**：批准的LearningContract/hash原字节不变。Research覆盖v3显式检查材料是否能支撑后续教学、练习和判分，学习者作答/先修验证仍在教学/学习环节取证，不能由source_fact冒充已掌握；这是阶段投影修正，不删除旧拒绝或改判它通过。左侧排除与无序反例可从实际一般规则作明确标记的教学推导，不当成原文相同数字或实测；语言API来源不自动等于越界，只排除契约限定的深入重复边界语义、工程实现及性能基准。当前修订许可明确采用新政策，未伪装成“旧新政策相同”的实现兼容。
- **正常真实接线失败及修复（均保留）**：三次模型前失败分别为`fdb5947b89c74883aca63f75083b8369`/epoch13（10:17:24.341028Z、0模型/0秒，收尾估计错误先查旧实现兼容收据）、`56d656faa6fc427e8004f1fe79126d09`/epoch14（10:23:47.564837Z、0模型/0.306591秒，修订stage未进checkpoint轮次白名单）、`b5a8e4635cb744b4b29fbae195761e61`/epoch15（10:30:13.966970Z、0模型/0.748421秒，已有未来审查批次却漏投影实际作者completion step）。按各自真实异常最小修复：只读收尾估计按已验证旧候选预测新审查，不授执行权；正式新修订收据验证取代旧兼容路径；注册独立修订stage；作者请求与未来审查分别保护。未清失败/计数、伪造final或增额，亦非又一次15秒活动片超界。
- **真实作者Loop已跑，新的内容停止未越过**：正常CAS代理修订收据`research-review-repair:4d987d94566844099fea4643fd28d558:52e7ab16b8cdcd6ad6cfd87a16a0ed0853e92de7948d64ec607371f8b76e432a`，actor=`Codex 代理（获用户授权）`，服务器时间`2026-12-08T10:33:23.845391Z`（上海18:33:23），精确绑定cp3467及当前政策/账户。Attempt `b9e9b7ea9ff64dfe84c3c2cdd61e153a`/epoch16真实6模型请求、71.457612活动秒，usage完整。checkpoint3468～3494显示：实际作者前3轮新增已有快照摘录，仍32点/6源；第4轮保存左侧排除/无序教学推导等，变34点，同时把C++点`point-a689be0839291567f5d8`和Oracle点`point-0a1fab1b93febec70b6e`改挂Wikipedia，引文也未必支持新的API表述，有效来源降至4；第5、6轮点/摘录/read_snapshot计数均不变，独立repair观察为4次changed后2次unchanged，按`content_no_progress`停止。最后两轮的完整模型回复/工具返回未由新服务首版trace保存，不能只凭指纹把具体工具调用说成已证实。原stagnant4、新repair stagnant2均保留；最新cp3494/hash`ae949741dc2294596c5a3e23a9e54ca8e4915ff8a3953e4e49af220da98bfd0f`。新候选未过6来源结构Gate，**新覆盖与31点独立复审未发送**，未接受Research，未派Plan/正文；不能宣称完整修订闭环或首课预览已通过。
- **本片最终API/成本与合法边界**：正常reconcile200/created=false；刷新后三层保护fresh、work246/plan594有效、cost allow，保留原尾片风险且`evaluation_complete=false`。同一个上层450/12000池confirmed47模型/1711.082879活动秒、unknown仍1模型/15秒、inflight0；必要保护10模型/660秒，普通可用392模型/9613.917121秒。四次新增合计6模型/72.512624秒，无新unknown、无授额/退款/换世代，现金仍未启用。Task blocked/owner空，Research恢复明确`research_review_repair_no_progress`、作者allowed=false，Plan依赖未接受，preview=null。原成功payload重放200/created=false、收据/Attempt/结果相同；最新正常GET显示原无进展停止，换新key的POST409且未新建Attempt。若继续需另行精确处理两个来源点的证据归属/断言并说明其越过本次内容停止的受限决定；不能把原三finding批准当清零、普通continue或再试一次的许可。当前不要求补额度或提前制造学习者作答，也不自动恢复候选或改审查结论。
- **本片验证与证据**：11个Python文件Ruff/定向strict mypy通过，正常OpenAPI生成与TypeScript通过，diff检查通过；正常API已实证收据/新作者Loop/检查点/逐请求结算/停止/幂等和状态对齐。新政策下独立复审通过、Research接受、Plan、正文和首课预览仍未覆盖；trace观测补线只静态通过，不消费凑验证。证据`.debug/cost-dev-20261208/binary-search-review-repair/`中的`execution-summary.json`、`checkpoint-round-evidence.json`、`final-recovery.json`、`final-repair-view.json`与原始请求/结果。保留继承dirty及另一窗口UI提交，不发布/设active/写学习库或知识库/远程推送。
- **历史检查与持续限制**：前片4个Python文件Ruff/定向strict mypy及diff检查通过；前片正常OpenAPI生成/TS、CostPanel定向oxlint无error/3项既有effect警告保留。不新增模拟矩阵。旧完整77文件外部frozen_replay类型问题仍按§10.1披露。4b2f尾片真实final缺失的原始原因和所有15秒超界根因仍未完全证实，不宣称建立15秒绝对上界或所有崩溃分支通过。旧证据位于`.debug/cost-dev-20261208/binary-search-tail/`。保留所有继承dirty，不发布/设active/写知识库/远程推送。

### 10.6 Agent Loop 停止/准入/恢复判定收敛（2026-12-08）

- **实现范围**：保留 Research、Prep、Outline 各自循环。Research 的 `curriculum_decision()` 同时供 provider 前与 Harness recovery 使用，分开报告重复报告、作者无进展和独立审查无净改善；经 `_restore_state()` 验证的 ReAct/审查修正收据只放行其绑定的一次纠正动作，不增加原轮数、不绕过独立审查或账户准入。Outline 有效停滞读取当前 provenance 边界，旧累计计数继续留作审计。Prep 在 provider 前与恢复投影共用 `prep_decision_for_state()`；本地成本投影不再漏掉两次动作无进展，常规不可达的 `_grant_plan_turn()` COST_CONTROL 分支已删除，旧非成本路径保留。
- **Research 材料一次性诊断**：票据在检查点持久化并绑定具名缺口、来源 URL、摘录及（可定位时）稳定要点 ID。领取前为 `available`，开始 Attempt 前耐久置 `consumed`；单次 `save_material_points` 严格限一要点并先持久化 calls=1。真实进展写 `completed` 并恢复普通工具；无进展写 `failed` 并停止；恢复遇到 `consumed` 不重发。缺口无法绑定精确原文时持久失败并保持停止。未消费模型验证该分支。
- **稳定原因/API/UI**：复用 `_reason_category()` 和现有 `HarnessWorkDecision`、`HarnessRecoveryPlan`、`HarnessWorkView`。已知 content、账户/局部资源、Gate/dependency、execution/protocol reason 显式分类；未知码归 execution/protocol。Recovery item 保留 checkpoint、历史内容、成本、Gate、dependency、execution 与 Attempt terminal 原因；顶层无可派发原因指向实质阻塞项。API TaskDetail 在有停止码时展示整体分类与原 stop_code；阶段明细展示自身分类。
- **真实链路边界**：没有触发 provider、模型或工具消费，没有派发/恢复首课或写数据库。正常只读 GET 首课 `b6d98014…` 返回 blocked / `research_checkpoint_policy_changed` / execution-protocol，Research 明细保留历史 `research_review_repair_no_progress`、Attempt `review_repair_blocked`；Plan 依赖 Gate 为 `work_item_dependency_not_accepted`，capabilities 只有 cancel。实际原因是该 repair receipt 绑定旧 `research_policy_hash`，当前 `verify_checkpoint_authority()` 抛 `Research repair checkpoint authorization changed`；未加兼容组合或伪造收据。故新 no-progress/一次性诊断行为和继续后的完整下游闭环没有在这门课真实执行验证。
- **检查**：前片 12 个相关 Python 文件 Ruff 与 strict mypy、25 个稳定码分类断言通过；分类补正后定向 Ruff 与新增 `test_reason_category_separates_review_protocol_from_review_gates` unittest 通过。将测试文件纳入 strict mypy 时报告 4 条既有 `app.agent.tools.urllib` 属性错误，修改模块 `harness_runtime.py` 自身 strict mypy 通过。正常 OpenAPI 类型生成与工作区类型一致，前端 lint/CSL 类型检查、TypeScript/Vite build 与 `git diff --check` 通过；保留既存 React lint 警告与 Vite 大 chunk 提示。没有新增模拟测试矩阵。
- **交付限制**：保留其他窗口继承修改，不触碰 H8 运行清单；没有清空数据库、创建任务/预算、改额度、发布或远程推送。首课仍因 policy receipt mismatch blocked；本节不宣称全链通过。

## 11. 执行窗口派发约定

一个用户可见的新执行窗口承接全部切片并作为业务代码主写者，工作位置为原项目。可使用只读子代理补漏/复审，但不要让多个窗口同时写 `harness_store`、`harness_runtime`、`call_budget`、Agent 循环及生成类型。

- 首先阅读本仓库 AGENTS.md、设计和本文，核实工作区/服务/政策/继承 diff；基线检查以足以动手为准，不重复开展一轮泛化调研。成熟实现参考沿设计 §15 的 LiteLLM 预占/核对和 SQLite 官方约束，借鉴组织方式，不引入其依赖或未知费用默认值。
- 从 J1 开始实际改代码，逐片做必要静态检查、正常链路验证、写回本表及本地 Conventional Commit；仅 stage 自己的改动，不远程推送。完成一片自主进入下一依赖片，不每片等用户再次说“开始”。
- 持续给出可见进度，说明正在接哪条链、已得到什么真实结果、下一片和具体阻塞。遇到已有授权内普通 bug 直接修；涉及新额度/权限/实际运行目标等关键缺失，提出具体可评审事项，继续不依赖该事项的工作。
- 最终回报完成的切片与真实能力范围、提交、实际验证和未覆盖/外部条件；不能在只完成账本/J1 后宣称三写限制已解除，也不能在 J3/J4 之前宣称全系统/现金已封顶。

本文形成阶段只落盘计划并派发，不修改业务代码、正式 DB、任务、授权或服务，不发模型请求。实施结果由执行窗口按实际证据更新 §10。
