# AI 课堂统一 Agent Harness 开发计划

日期：2026-11-27。对应设计：[Agent Harness统一设计](Agent%20Harness统一设计.md)。

> **2026-11-29 当前状态索引：** H5 O1～O6 已在隔离树贯通实际worker，H6明确契约HTTP、人工操作、精确候选预览确认及生成中心已完成隔离机制和桌面/窄屏验收；最终835项回归通过、原保护清单不变。H7 R1～R10 离线 Runtime 故障矩阵与 E1～E12 适用映射已完成，两个强杀恢复窗口、状态回写失败重放与保护守卫均有隔离证据。详见[H5接线记录](Agent%20Harness%20H5接线实施记录-2026-11-29.md)、[H6实施记录](Agent%20Harness%20H6实施记录-2026-11-29.md)、[H7实施记录](Agent%20Harness%20H7实施记录-2026-11-29.md)与[H7覆盖矩阵](Agent%20Harness%20H7覆盖矩阵-2026-11-29.md)。下方2026-11-28状态及续作段落保留为历史记录，不代表当前接线状态。H0正式库历史差异仍未归因；H8真实模型/人工盲审、H9/H10、正式迁移/启用不因H7隔离验收自动完成。

**状态：方案已确认。2026-11-28：H0/H1/H2 实现已完成隔离机制回归；本日修复 H0 基线工具的符号链接输出防护与仓库根相对路径解析，31 项 H0/H1/H2 定向回归、Ruff、严格 mypy、compileall、固定案例校验和 diff check 通过。`.debug/harness-h0-20261128/protected-current.json` 证明本次验证区间保护清单不变，但原始 H0 `classroom.db` 基线差异仍待归因，H0 整体保护验收未通过。H3 已完成共享 Harness 账本、模型/工具 attempt 观测和累计 Deadline 的隔离实现与回归，但尚未接入正式 Research/Prep 运行入口。H4 阶段级 Gate/报告机制现已覆盖 Research 准入、Prep 规划和课程终审/发布：Research 覆盖与证据审查收据绑定输入、提示、规则和模型策略哈希，所有硬 Gate 优先且必须全过；规划报告包含 deadline Gate，发布校验程序 Gate 与报告一致。Research/规划/发布/产物/重开组合 179 项隔离回归通过。H4 阶段报告尚未关联正式 Task/Revision/WorkItem/BudgetRun/Attempt，也未实现全链 owner/版本贯通。H5 已具备只接受显式批准 LearningContract 的领域启动服务，原子创建 Task/Revision/BudgetRun/初始 WorkItem DAG，并可为无旧 action 的新 Harness Task 生成启动计划、绑定 H3 账本并 CAS 认领；39 项启动/runtime/recovery/store 隔离回归通过。此服务没有 HTTP/UI 调用入口，也未启动旧 worker 或独立 Agent 循环；旧 pipeline/job_runner 尚未接线，不能从其自由文本补造契约授权。正式 Research/Prep 入口、各阶段成果/H4 报告落账、course/Trace 全链映射、预览确认切换仍未完成。因本机 API 正持有正式库，未运行后端全量测试、正式恢复或迁移。H6～H10 未实施。** 本计划把三层设计拆成可审查、可回滚、可验证的开发切片。完成范围、未覆盖项及 E1～E12 状态见[H0～H2 实施记录](Agent%20Harness实施记录-H0-H2-2026-11-27.md)、[H3 实施记录](Agent%20Harness实施记录-H3-2026-11-28.md)、[H4 实施记录](Agent%20Harness实施记录-H4-2026-11-28.md)和[H5 实施记录](Agent%20Harness实施记录-H5-2026-11-28.md)。任何切片的真实模型运行、正式数据迁移、课程发布、旧任务清理或自动恢复启用，都必须按本文件的授权边界单独执行。

H5 续作已补强 Attempt 隔离暂存和规划 `review_plan()` audit 来源核验；并完成领域级全链预览 Gate、用户确认/拒绝幂等和独立活动 Revision 指针。预览必须通过完整 WorkItem 图、候选/报告哈希、依赖和确切字节核对；确认才原子切换活动版本，新 Revision 准备期间旧活动版本继续保留。新增独立 `run_claimed_work_item()` 执行适配器，将单个 Agent 循环绑定到 CAS Attempt、H3 账本、Deadline 和 owner 提交栅栏；回调未提交已接受候选时确定性记为 blocked。随后增加单步 DAG 连接器 `run_next_work_item()`，每次只刷新计划、按 WorkItem kind 路由一个独立回调，阻塞任务必须先有显式 continuation plan。启动/runtime/recovery/store/research-admission/report/preview/step-connector 隔离回归现为 72 项通过。该补强仍不代表正式入口、Agent 循环、HTTP/UI、真实课程发布或八次 Eval 已接线。

## 1. 交付方式与总边界

目标是得到一条可解释的全链运行：用户确认学习契约，Research 形成可核对材料，Prep 生成并审查课程，发布候选进入预览，用户确认后才成为 Tutor 的当前课程；中途故障可以准确停下、恢复或要求新增授权，任何失败都不能变成“通过”。

实施顺序分为四个发布层级：

| 层级 | 包含切片 | 进入条件 | 对外承诺 |
| --- | --- | --- | --- |
| A：账本与契约 | H0～H3 | 机制回归通过，正式数据只读 | 能看到统一身份、契约、调用、尝试、时间和缺口；不承诺自动恢复 |
| B：人工可控全链 | H4～H6 | A 完成，隔离端到端夹具通过 | 可按明确操作继续、追加资源或重建；不绕过 Gate |
| C：真实 Eval | H7～H8 | B 完成且 8 个固定案例冻结 | 证明正向质量、负向阻塞和受控中断恢复；不等于生产普遍成功率 |
| D：Canary 启用 | H9～H10 | C 通过且完成回滚演练 | 单项目逐步启用；自动恢复默认关闭，另行验收后才可开 |

### 1.1 不可改变的开发约束

1. 只维护一个共享 Harness 基础设施；Research、Prep、Tutor 继续是平级循环。不得新建总调度 Agent、通用工作流引擎或每个 Agent 私有的账本/Trace。
2. 先用现有 `app/core/`、`app/agent/tools.py`、`trace`、SQLite、文件产物和 FastAPI/React 结构完成；新增依赖、持久化框架或供应商前，另做评审。
3. `apps/api` 和 `apps/web` 不互相 import；HTTP 类型由 OpenAPI 生成，CSL 类型由 Pydantic schema 生成；不得手写跨语言共享接口。
4. 所有测试、迁移演练和脚本默认使用临时数据目录、临时 SQLite 和离线/loopback transport。正式数据库可写、知识库写入、供应商 SDK 构建、外网和发布必须在报告中单独列明并获得对应授权。
5. 发现与设计不一致时先记录为阻塞或设计变更，不通过删断言、放宽 Gate、清空账本、重置 deadline 或删除失败产物来让测试变绿。
6. 修改 `apps/api/app/agent/` 前，先给维护者说明循环结构、工具定义与回填、上下文组装、终止条件及取舍；得到对齐后才进入代码改动。

## 2. 统一验收模型

每个切片都必须同时报告四种状态，不能用一项代替另一项：

1. **文档状态**：契约、schema、字段语义、配置和运行手册是否更新。
2. **机制状态**：定向单测、故障注入、静态检查和临时环境演练是否通过。
3. **真实运行状态**：是否使用真实 Agent 循环/模型、冻结输入、网络策略和指定预算；调用、attempt、usage、active time 是否完整。
4. **内容/人工状态**：人工盲审及关键项复核是否完成；模型语义审查不得代替具名人工标签。

### 2.1 通用证据包

每个切片产出一个不进入 Git 的证据目录（建议 `.debug/harness-<slice>-<timestamp>/`）：

```text
manifest.json          # 代码、schema、prompt、模型策略、输入与规则哈希
environment.json        # Python/Node/依赖/运行模式/网络和数据目录
events.jsonl            # Trace 与状态事件（脱敏）
ledger.json             # BudgetRun、Attempt、usage、时间和未知项
artifacts.json          # 候选、接受版本、审查和发布哈希
verification.json       # 机械断言结果及退出码
human-review.json       # 具名盲审和关键项复核（如适用）
README.md               # 授权范围、实际命令、限制、未覆盖分支
```

禁止写入响应正文、思考文本、API key、cookie、完整异常对象或未脱敏用户材料。人工评审原文和敏感材料保留在批准的本地目录，报告只引用哈希和安全路径。

### 2.2 每个切片的最小报告字段

`slice_id`、授权人/时间、变更文件、旧工作区基线、输入/代码/规则哈希、数据库和产物目录、网络/SDK/费用护栏、阶段结果、logical calls、request attempts、usage 完整性、active time、确定性 Gate 结果、语义审查结果、人工结果、未覆盖项、回滚动作和下一步。

### 2.3 E1～E12 验收编号

这些编号是跨切片的最低验收集合。某个切片只负责其中一部分时，在报告里标记 `not_in_scope`，不能用其他编号的通过替代。

| 编号 | 验收主题 | 通过条件 |
| --- | --- | --- |
| E1 | 契约一致 | Research、Prep、审查、发布和 Eval 使用同一已确认契约版本/哈希；混入旧版本在模型调用前阻塞。 |
| E2 | 身份与单 owner | Task/Revision/WorkItem/BudgetRun/Attempt 与现有 action/binding/course/Trace 映射唯一；同项目不能双 owner。 |
| E3 | 预算预占与结算 | logical call、request attempt、usage、工具动作和 active time 分开记录；缺失 usage 保留预占并标未知。 |
| E4 | Deadline 与迟到隔离 | 累计2700秒后不派发新请求；在途/迟到结果不能执行工具、写当前 Revision 或改变发布指针。 |
| E5 | 取消与 owner 栅栏 | 取消撤销 owner/epoch；旧 worker、重复回调和未知进程不能提交或自动唤醒。 |
| E6 | Gate 不可绕过 | schema、来源、证据、范围、依赖、CSL、路径、资源和字节等硬失败不能被语义审查或预算耗尽覆盖。 |
| E7 | 语义审查边界 | 必需 `unsupported/uncertain/missing` 阻塞；审查输入、规则、模型策略和候选哈希可复核；不把模型判断当人工标签。 |
| E8 | 版本与证据继承 | 只继承能证明依赖和接受凭据兼容的产物；契约/材料/规则相关变化触发补审或新 Revision。 |
| E9 | 原子提交与幂等 | 候选/报告/指针提交在崩溃窗口可恢复；孤立文件不算成果；重复请求不重复调用或发布。 |
| E10 | 恢复与资源授权 | `continue`、`new_budget`、`rebuild/new_revision` 语义分开；恢复不清零，新增资源有明确授权和新账本。 |
| E11 | 负向阻塞与人工质量 | 材料缺口、范围/适用性冲突准确停稿；正向输出由盲审和关键项复核，无关键失败。 |
| E12 | 发布与回滚 | 只有候选确切字节通过所有门槛并经用户确认才切换；失败/回滚不影响旧确认版和学习数据。 |

## 3. H0：基线、案例和保护清单

**依赖：** 无；只读。**目标：** 让后续每个失败都能定位到固定输入和明确不变式。

### 工作内容

- 从当前工作区读取 `AGENTS.md`、统一设计、现行运行指南和 Agent 现状，记录 HEAD 与未提交修改；不重置或覆盖用户改动。
- 建立全链实体映射表：现有 `action_id`、`binding_id`、course ID、Trace `run_id`、材料版本和任务状态对应到目标 Task/Revision/WorkItem/BudgetRun/Attempt。
- 固定八个 Eval Task 的 case schema、候选正向主题、负向材料缺口、范围/适用性冲突和本地语料快照占位；主题和材料在实际冻结时写入 ID 与哈希。
- 建立正式数据保护清单：课程/发布文件、学习数据库、知识库、材料缓存、任务表和配置；为离线测试提供临时目录注入方式。
- 将当前 `apps/api/evals/README.md` 和 `cases.json` 纳入统一哈希/版本记录；明确已有用例只能验证规则，不等于真实全链质量。

### 预计文件

`apps/api/evals/`、`apps/api/tests/`、`apps/api/scripts/`（仅新验证入口）、`docs/`。不改业务循环。

### 验收

- `uv run --directory apps/api python -m unittest discover -s tests -v` 的测试数据不触碰正式路径；故障注入可重复。
- 八个案例的输入/预期状态可独立重建；不因当前模型输出而动态改变。
- 正式数据库可写连接、外网、真实 SDK 构建和知识库写入均为0。
- `git diff --check` 通过，文档链接和命令可解析。

## 4. H1：学习契约与版本化 Scaffolding

**依赖：** H0。**目标：** 把 goal/scope、操作和通过标准变成一份跨阶段共享的、用户确认后才生效的契约。

### 工作内容

- 在后端新增版本化 Pydantic schema（建议放 `apps/api/app/schemas/learning.py` 或拆分到明确的 contract 模块），定义 `contract_id/version/hash/goal/scope/operations/pass_criteria/depth/prerequisites/evidence_requirements/applicability/approval`。
- 使用稳定 JSON 规范化和已有 `trace.digest` 计算契约哈希；拒绝重复字段、空操作、排除范围和包含范围冲突、未确认启动。
- 在 Research 输入、Prep 绑定、审查输入、发布报告和 Eval manifest 中只保存契约引用及哈希；避免在各阶段复制可漂移的目标文本。
- 将目标/范围变化定义为新 Revision；只变显示标题、日志或无关材料不得自动使课程内容失效。
- 为用户确认提供薄 API/service 边界；本切片可以先提供后端领域函数和离线夹具，UI 在 H6 接入。契约确认不是模型工具调用。

### 预计文件

`app/schemas/learning.py`、`app/core/trace.py`、`app/core/job_store.py`、`app/agent/research.py` 的输入装配、相关 tests 和 OpenAPI 生成产物（若 API 接线）。

### 验收

- 未确认契约不能创建正式全链 Task；旧自由文本输入不能隐式伪造批准。
- 哈希在不同 JSON 键序下稳定；版本/范围/目标改变可判定为新 Revision。
- Research、Prep、review、Eval 读取同一个版本；故意混入两个版本会在模型调用前阻塞。
- 生成的 API 类型只通过 `pnpm -C apps/web gen-types`/既有生成脚本更新，禁止手改 `api.gen.ts`。

## 5. H2：统一 Task/Revision/WorkItem/BudgetRun/Attempt 索引

**依赖：** H1。**目标：** 让“新进程、新预算、新课程版本、重试”不再混成一个状态。

### 工作内容

- 设计 SQLite 增量迁移（表名可在实现评审时确定，建议 `harness_tasks`、`harness_work_items`、`harness_budget_runs`、`harness_attempts`，不必照抄旧 Prep 专项表名）。
- 持久化 Task 当前契约/Revision/epoch；Revision manifest 只读哈希；WorkItem 的类型、依赖、输入指纹、候选/接受产物和阻塞原因；BudgetRun 授权向量和累计使用；Attempt owner、action、PID/进程、开始/结束和终态。
- 明确与现有 `job_store`、binding、course、Trace 的外键/映射和只读兼容路径。旧记录不自动猜测为新实体；缺证据的旧历史标为 `inspect_required`。
- 实现单项目全链互斥和 epoch/CAS 认领；所有模型、工具结果和提交检查当前 owner/epoch。
- 记录 `continue`、`new_budget`、`new_revision/rebuild` 的来源与授权，不允许接口把它们合并成 `resume=true`。

### 预计文件

`app/core/job_store.py`、`app/core/artifacts.py`、`app/core/trace.py`、`app/schemas/jobs.py`、迁移/临时数据库脚本、`tests/test_job_*` 及新 Harness 测试。

### 验收

- 同名课、重复请求、并发认领、过期 epoch 和旧 worker 迟到均不会产生第二个有效 owner 或覆写当前指针。
- 取消、失败和耗尽不清零已有调用、时间、usage unknown 或成果。
- 候选/未审版本与 accepted 版本分开，损坏/越界/哈希不符不能被索引为有效成果。
- 临时旧数据库演练可读；正式数据库迁移默认不执行，报告明确说明。

## 6. H3：统一 LLM/工具账本和 2700 秒 Deadline

**依赖：** H2。**目标：** 覆盖全链 Research、Prep、必要语义审查和发布前检查的调用/尝试/用量/时间，而不是只统计 Prep。

### 工作内容

- 在 `core/call_budget.py`、`core/deadline.py` 和 `core/llm.py` 定义 Task/BudgetRun 上下文；让每个 Logical call 进入账本，每个底层 HTTP/SSE attempt 独立登记。
- 所有外部模型/工具请求前写预占，完整响应后结算；无法确认 usage 或进程在响应阶段消失时保留预占并标未知。
- 将 Search/fetch/evidence lookup 等预算化工具接到同一父账本，同时保留它们的阶段/逻辑计数语义；不把 token 数充当工具调用数。
- 传播单调 Deadline 到 worker、阶段和工具；跨进程从持久 active time 推导剩余值。到2700秒不再接纳新请求；迟到结果失去提交资格。
- 确定性保留终审/必要发布资源；现有 Prep 局部限制保留并标作用域。暂不设全链 call/attempt/token 数值上限，只记录并导出校准所需数据。
- 明确关闭/限制 SDK 无界自动重试，传输补试必须有策略、Attempt 和账本记录。

### 预计文件

`app/core/call_budget.py`、`deadline.py`、`llm.py`、`job_progress.py`、`agent/tools.py`、`agent/research.py`、`agent/prep.py`、`services/evidence_review.py`、`services/publication.py`。

### 验收

- 离线夹具覆盖完整 usage、缺失 usage、异常、SSE 中断、底层补试、取消、deadline 边界；账本的 logical/attempt/usage/active time 一一可核对。
- Research→Prep→review 的父预算 ID 一致，恢复不将阶段计数归零。
- 2700秒为累计执行时间，人工等待不计；跨进程恢复从持久时间继续。
- 正式 SDK、外网和生产 DB 均为0；定向 Ruff/mypy/compileall 通过。

## 7. H4：统一 Gate 与审查报告契约

**依赖：** H1～H3。**目标：** 明确“闸门也是 Harness”，把已有确定性检查和语义审查串成不可绕过的准入链。

**实施状态（2026-11-28）：阶段级 Gate/报告机制已接入；全链身份仍待 H5。** 课程终审/发布路径使用 v3 Gate 与 Semantic Review 报告；Prep `review_plan()` 生成版本化规划准入报告，确定性检查包含 deadline Gate；Research 覆盖审查与逐条证据审查现在都有请求/提示/规则/模型策略收据，`require_reviewed_material()` 在所有 Research→Prep 入口统一生成并校验阶段准入报告。Gate 失败、收据缺失/错绑或必需语义 verdict 非 `supported` 均阻断。报告按哈希不可变保存。H4 阶段机制的定向/组合隔离回归共 179 项通过。阶段报告还未绑定正式 Task/Revision/WorkItem/BudgetRun/Attempt，Research 和 Prep 仍未在 H3 父账本下统一 owner/epoch；这些全链入口责任属于 H5，不得将此报告描述为全链 H4 完成。精确范围、E1～E12 状态及验证见[H4 实施记录](Agent%20Harness实施记录-H4-2026-11-28.md)。

### 工作内容

- 把已有研究材料、证据 ID/摘录命中、规划/depends_on、CSL、路径/字节、契约覆盖、版本/owner、预算/deadline、取消和发布检查归类为可重复的 Gate，并为每条 Gate 使用稳定 code、输入哈希、结果和阻塞原因。
- 将 `evidence_review` 的模型输出统一成结构化 review record，绑定实际 claim、证据上下文、契约、prompt/schema/规则和模型策略版本。`unsupported/uncertain/missing` 必须阻塞必需项。
- 明确 `partial` 的政策；没有 rubric 授权时不能自动当通过。审查服务失败保留候选/待审状态，不改变 Gate 结果。
- 为每个阶段生成不可变 Gate/review report；发布只接受与候选字节完全匹配的报告。
- Eval 另用人工标签验证审查准确性，不能把线上模型审查结果当作自证。

### 预计文件

`app/services/evidence.py`、`evidence_review.py`、`publication.py`、`csl_validator.py`、`app/core/artifacts.py`、`schemas/evidence_review.py`、tests 和 `apps/api/scripts/audit_evidence.py`。

### 验收

- 每个硬失败都有稳定 code 和安全摘要；语义通过不能覆盖硬失败。
- 候选内容、证据或契约字节变化会使旧 report 失效；未审候选不能发布。
- 逐节局部通过不绕过整课目标/范围/依赖和最终发布门槛。
- 人工标签可绑定输出哈希并在内容变化后失效。

## 8. H5：全链 Runtime 入口与恢复操作

**依赖：** H2～H4。**目标：** 让确定性生命周期以同一契约启动 Research/Prep，并区分接续、追加资源和重建。

**实施状态（2026-11-28，进行中）：** 新增显式运行边界与只读恢复规划器，恢复计划绑定已批准契约、当前 Revision、WorkItem 依赖、owner epoch、当前 BudgetRun、旧 action/binding 映射、候选/报告哈希及账本完整性。计划应用前重算哈希，Attempt 认领用 SQLite CAS；continue、显式 new_budget、新 Revision、取消 owner 具备隔离机制回归，迟到 worker 被 epoch 栅栏拒绝。领域级 `start_approved_harness_task()` 已原子创建 Task/Revision/首个 2700 秒 BudgetRun/Research→Prep→小节→终审→预览 WorkItem DAG，Task 请求幂等键绑定完整图；显式新 Task 无 legacy action 时可安全启动规划和 Attempt，旧任务映射仍须显式、有效。H3 账本事件可携带 Task/Revision/WorkItem/BudgetRun/Attempt/owner epoch/action/trace/计划哈希。新增完整 WorkItem 图的预览 Gate、`active_revision_id`、用户确认/拒绝决策和幂等/epoch 栅栏；确认前旧活动版本保留，新版本只有精确候选确认后才切换。现有 H5 启动/runtime/recovery/store/report/preview 隔离测试共57项通过。**尚未把旧 `pipeline.py` / `job_runner.py` 接到此路径，也没有 HTTP/API/UI 启动入口、生产任务绑定、Research→Prep 实际执行和成果/H4 报告自动落账。** 旧入口尚无已确认学习契约，不能按主题/课程标题猜测 H1 授权；修改 `app/agent/` 前仍需对齐各独立循环如何接收共享上下文。精确范围和 E1～E12 状态见[H5 实施记录](Agent%20Harness实施记录-H5-2026-11-28.md)。

### 工作内容

- 在 `pipeline.py`/`job_runner.py` 入口创建 Task/Revision/WorkItem/BudgetRun 关系，Research 完成门槛后才向 Prep 交接同一 Revision。
- 建立无模型的恢复规划器：读取一致快照，输出各 WorkItem 的 `reuse/review_only/revise/blocked/inspect`、来源哈希、依赖和资源余额；规划器本身不调用供应商或写正式成果。
- 实现三种人工操作：`continue` 使用原 BudgetRun 剩余资源；`new_budget` 明确创建新 BudgetRun 并继承可证明兼容成果；`rebuild/new_revision` 创建新 Revision，不删除旧结果。
- 在 SQLite 短事务中检查预期 action、epoch、Revision、计划哈希和幂等键；应用计划后再启动 worker。
- Prep 接续顺序固定为：有效接受项跳过→未审项补审→被拒项受限修订→待做项首稿→整课检查→候选发布。Research 也必须从持久检查点继续，不重复已验证材料。
- 取消、用户拒绝、待新预算、待补证、未知完整性故障不得自动唤醒。

### 预计文件

`app/pipeline.py`、`app/job_runner.py`、`services/job_lifecycle.py`、`services/executor.py`、`core/job_store.py`、`agent/research.py`、`agent/prep.py`、相关 schemas/tests。

### 验收

- 首个已接受小节之后中断，恢复不再次生成已接受小节；只处理剩余/待审 WorkItem。
- 原额度耗尽时 `continue` 被拒；`new_budget` 保留旧账本并明确来源；目标/范围改变不能用追加预算代替新 Revision。
- 两个并发恢复请求只有一个有效 owner；计划过期、源文件变化、旧 worker 迟到均安全阻塞。
- 旧课程仍可用；新 Revision 在确认前不能进入 Tutor。

## 9. H6：API、生成中心和运行手册

**依赖：** H5；H3/H4 的字段和错误码稳定。**目标：** 用户能看懂剩余工作、阻塞原因、继承清单和资源请求，并作出明确操作。

### 工作内容

- 在 `schemas/jobs.py` 定义只读恢复计划、WorkItem 状态、资源余额、继承原因、冲突和操作请求；薄 router 返回稳定的404/409/422。
- 保留旧 `/jobs/resume`、`/jobs/restart` 语义并显式映射；不得悄悄把旧接口变成追加预算或重建。
- 更新 OpenAPI 并生成 `apps/web/src/types/api.gen.ts`；CSL 改动才运行 CSL 类型漂移流程。
- 在 `GenerationTasks.tsx` 及必要 feature 公共出口增加：契约/Revision 信息、候选与 accepted 分别展示、continue/new budget/rebuild 的区别、资源摘要、阻塞/过期计划/冲突/提交中/成功/失败状态。
- 更新 `备课Harness运行与恢复指南.md`：字段、停止码、账本、人工操作、数据保护和恢复演练；不把文档变更写成代码已交付。

### 验收

- API 幂等/并发/过期计划及契约版本错误有回归测试；不泄露原料正文、思考或凭据。
- 前端 `pnpm -C apps/web lint`、`check-csl-types`、`build` 通过；浏览器至少核对桌面和窄屏下的空、阻塞、冲突、提交中、成功状态。
- 生成中心不把候选链接当发布链接，不显示未授权的“继续”按钮。

## 10. H7：离线 Runtime Eval 与故障注入

**依赖：** H0～H6 机制完成。**目标：** 在不调用真实模型或正式数据的条件下证明运行保护。

### 必测场景

| 编号 | 场景 | 必须证明 |
| --- | --- | --- |
| R1 | 单来源搜索/抓取失败 | 其他有效材料保留；确有缺口时准确阻塞。 |
| R2 | HTTP 限流/超时/认证/未知状态 | 错误分类、可重试依据、Attempt 和 usage unknown 正确；不无限重试。 |
| R3 | SSE 半截/无效 JSON/工具参数错误 | 半截结果不执行工具；在已有纠错额度内回填，超限停稿。 |
| R4 | 进程退出/重启/两个 worker | 检查点可接续；无双作者；旧 owner 不能提交。 |
| R5 | 取消、deadline、迟到响应 | 新派发阻断；迟到结果隔离；账本和未知用量保留。 |
| R6 | 写文件/DB 事务窗口崩溃 | 未授权孤立文件不算成果；授权指针可幂等重放。 |
| R7 | 候选/证据/契约/规则版本变化 | 受影响成果补审或重做；无关显示变化可复用。 |
| R8 | 原额度耗尽与显式追加 | continue 不清零/不增加；new_budget 有明确授权和新账本。 |
| R9 | 发布后状态回写失败 | 根据发布凭据补回写，不重新生成整课，不回滚旧确认版。 |
| R10 | Gate 失败但语义审查通过 | 仍然阻塞；报告清楚区分两者。 |

### 验收

每个场景至少一个正例和一个反例，结果写入 E1～E12（见 H8）对应编号；任何测试不得以平均成功率掩盖关键失败。运行后检查正式 DB、课程、知识库和工作树保护哈希不变。

**实施状态（2026-11-29）：H7 离线 Runtime Eval 已达到隔离通过层级。** R1～R10 每项正反例、实际/协议边界、限制及 E1～E12 映射见[H7覆盖矩阵](Agent%20Harness%20H7覆盖矩阵-2026-11-29.md)；执行快照、真实worker与两种强杀恢复边界、R9状态回写失败重放及回退见[H7实施记录](Agent%20Harness%20H7实施记录-2026-11-29.md)。E11中确定性负向阻塞已验；人工盲审与第二人关键项复核留待H8。R3现有缺口已由实际Prep循环＋Anthropic SDK `MockTransport` 的截断恢复/超限停稿组合补齐，证据见矩阵与实施记录；该场景不另起Prep子进程，进程级故障仍由R4 worker覆盖。H0历史正式库差异未解决，本次保护快照仅证明H7运行窗口未变，不覆盖或解释该差异。

## 11. H8：八次真实全链 Eval 与人工盲审

**依赖：** H7 通过；真实模型、冻结材料、时间和费用授权单独确认。**目标：** 证明设计目标在真实独立循环下成立。

### 运行协议

1. 固定三类正向主题 A/B/C，每个运行两次（正常一次、首个合格小节后受控中断一次）；固定两个负向案例（材料缺口、范围/适用性冲突）。
2. 使用真实 Research/Prep 循环和冻结本地语料；不访问实时网络、不写正式学习库/知识库、不直接发布。模型、prompt、代码、契约、输入哈希和预算政策写入 manifest。
3. 每个 Task 串行执行，活动总时间上限2700秒；Eval Task 不和正式 Task 并行。模型调用/attempt/usage 上限此时仍按账本观测，若在运行前需要数值上限，必须在 Eval 授权单中明确，不从旧 Prep 上限推断。
4. 正向运行进入隔离候选/预览，负向运行必须保留准确缺口并停在阻塞状态。恢复运行必须证明已接受小节 hash 和审查凭据复用，且作者调用数没有增加。
5. 盲审者看不到“正常/恢复/负向”标记和模型裁判结论；关键事实、证据、范围、学习操作、题目/判分由第二人复核。人工标签绑定输出哈希。

### 通过条件

- 六个正向运行完成目标契约要求且无关键人工失败；三个恢复运行不重复生成已接受成果。
- 两个负向运行准确阻塞，不编造证据、不降低目标、不发布未审内容。
- 所有 Gate、版本、账本、截止、owner 和发布候选不变式通过。
- 任一关键失败都标记整体未通过，保留输出和新增回归；不能通过删案例或降低 rubric 重算。

## 12. H9：隔离 Canary 与逐步启用

**依赖：** H8 全部条件满足；已完成数据清理/迁移边界评审。**目标：** 让新 Harness 在可回退范围内接触实际项目。

### 操作顺序

1. 先只读盘点旧任务：已完成/已发布保留；未完成旧任务不导入新状态机，按另行批准的清理方案处理。
2. 在临时或指定隔离项目启用人工预览/接续；自动恢复开关保持关闭。
3. 检查实际 Task 串行约束、Trace、账本、候选和 Tutor 版本读取；人工确认后才切换一门 Canary 课程。
4. 记录运行/审查/发布哈希、时间、资源、人工结果和未覆盖分支，决定是否扩大范围。

### 回退

Canary 出现重复作者、越权写入、Gate 绕过、未审字节发布、账本归零、旧版不可用或敏感数据泄露，立即停止新入口/认领，保留现场和证据。未确认 Revision 不进入 Tutor；不自动复活已清理旧任务；已确认旧版本不因新版本失败而回滚重写。修复须新增离线反例后重新通过相应 Eval。

## 13. H10：自动恢复（最后启用）

**依赖：** H7 Runtime 故障 Eval、H8 真实恢复案例和 H9 Canary。**目标：** 仅在明确安全边界内有限接管意外退出。

### 初始策略

- 默认关闭；按项目/Task 显式开关，不能因 API 重启自动开启。
- 只接管确认旧进程已退出、Task 未取消、原 BudgetRun 仍有资源、契约/Revision/输入未变且协议版本可识别的 Task。
- 不自动创建新 BudgetRun、不改变模型、不扩大材料、不恢复待补证/完整性冲突/未知历史、不跨 Revision 猜测继承。
- 恢复计数、退避、owner 和结果持久化；达到批准上限即暂停等待人工。上限的具体数值在真实 Eval 后确定，不能从现有 Prep `MAX_TURNS` 直接借用。
- 检查器使用现有 API 生命周期，阻塞的 SQLite/进程检查移出 async 事件循环；多进程依靠 SQLite CAS，无法确认 PID/owner 时阻塞而不是竞争派发。

### 验收

故障注入覆盖 API 重启、PID 复用、慢长调用心跳、双扫描、用户取消和恢复上限；确认无双作者、旧提交、预算清零或取消任务被唤醒。自动恢复未通过时保持关闭，人工入口仍可用。

## 14. 文件级实施地图

| 区域 | 预计变更 | 责任边界 |
| --- | --- | --- |
| `app/core/` | contract/hash、实体索引、budget/deadline、artifact/trace/epoch | 共享基础设施和确定性保护；不包含 Agent 特定 prompt。 |
| `app/agent/` | research/prep/tutor 上下文和工具装配接入共享上下文 | 每个循环独立；不创建新总循环。 |
| `app/services/` | 生命周期、恢复规划、Gate、语义审查、发布 | 业务编排和不可变报告；不直接隐藏供应商重试。 |
| `app/routes/`、`schemas/` | 薄 API、错误码、生成契约 | router 只校验/调 service；类型由生成流程维护。 |
| `app/job_runner.py`、`pipeline.py` | 全链 Task owner、阶段交接和取消 | 确定性入口，不向模型暴露授权操作。 |
| `apps/api/tests/`、`apps/api/evals/`、`scripts/` | 机制、故障、固定案例、报告 | 测试默认隔离，不能导入时运行正式任务。 |
| `apps/web/src/features/studio/`、`types/` | 生成中心状态和恢复操作 | 只调用公共 API 类型，不跨 feature 私取实现。 |
| `docs/` | 设计、开发、运行、Eval 和状态索引 | 文档中的“计划/已实现/真实通过”必须分开。 |

实际切片只改完成当前目标所需的最小文件；如需超出地图的依赖或 schema，先更新切片说明和验收。

## 15. 验证命令与门禁

在 API 目录下先跑当前切片定向测试，再跑全量；所有测试使用已配置的隔离环境：

```bash
uv run --directory apps/api ruff check app tests scripts
uv run --directory apps/api mypy app
uv run --directory apps/api python -m unittest discover -s tests -v
uv run --directory apps/api python scripts/eval_agent.py --self-check
pnpm -C apps/web check-csl-types
pnpm -C apps/web lint
pnpm -C apps/web build
git diff --check
```

没有前端或 HTTP/CSL 契约改动时，报告为什么未重复前端构建；全库 mypy 若有既有基线问题，报告实际输出和本切片新增错误，不笼统写“通过”。真实 Eval 命令、模型、网络和预算由 H8 授权单写明，不以 `--self-check` 替代。

## 16. 变更提交、迁移和回滚

- 每个切片独立 Conventional Commit；只提交本切片文档/代码/测试，`.debug/`、材料、课程、Trace、学习数据库不入 Git。
- 迁移前做只读盘点、备份和逐文件哈希；默认不回填旧任务，需导入时按 Task 明确批准并保留旧记录。
- 任何新 schema/字段都先兼容读，再切写；旧接口在迁移窗口返回明确能力状态，不静默把 resume 变成 add budget。
- 回滚优先关闭入口/开关和停止认领，保留新 Trace/账本/候选；不得删除证据或把旧账本重置为零。已确认旧课程继续作为活动版本。
- 数据清理只处理明确授权的未完成运行数据和未发布临时产物；已发布课程、学习记录、人工标签和知识库原件不因 Harness 回滚而删除。

## 17. 最终完成标准

统一 Harness 只有同时满足以下条件才可称为“建设完成”；文档完成、代码完成、离线通过、真实全链通过和人工质量通过分别记录：

1. 学习契约、Task/Revision/WorkItem/BudgetRun/Attempt、Gate/review report 和 Trace 字段有唯一来源，Research/Prep/Tutor/Eval 不再维护互相漂移的目标或账本。
2. E1～E12（脚手架、预算/时间、取消/迟到、版本/证据、恢复、发布和负向阻塞）每项都有可重建证据，关键失败不能被总测试数掩盖。
3. 已接受成果在受控恢复和追加预算继承时不被无故重做；依赖/契约变化能准确触发补审或新 Revision；Gate 不能被模型语义通过覆盖。
4. 八个真实固定 Eval Task 按协议完成，六个正向无关键人工失败，两个负向准确阻塞，恢复运行不重复已接受小节；所有输出、账本、版本和人工标签可追溯。
5. Canary 与回滚演练完成；未确认版本不进入 Tutor；自动恢复只在另行批准且通过故障 Eval 后启用。
6. 运行指南、API 类型、前端状态、数据库迁移和实际代码一致；未完成项、模型/供应商限制、usage unknown 和未覆盖分支如实保留。

