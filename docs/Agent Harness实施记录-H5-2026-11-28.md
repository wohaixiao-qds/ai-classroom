# 统一 Agent Harness H5 实施记录

日期：2026-11-28。状态：**Runtime 领域边界、恢复规划器与隔离机制已实现；旧 pipeline/job_runner、Research/Prep Agent 循环和正式任务入口尚未接线。H5 整体仍进行中。** 本记录不是生产启用、真实全链验收或人工内容质量通过的声明。

## 范围与旧工作区保护

开工基于当前 `HEAD=aab6593f7ad86df9b5d49d5a667df6b02de5e900`。工作区已有大量未提交和未跟踪修改；保留原有改动，没有 reset、清理、覆盖、提交或推送。H0 正式 SQLite 指纹差异仍未归因，本轮没有读取或写入正式 Harness 表，没有调用 `harness_store.initialize()` 以外的隔离数据库迁移步骤；所有新增测试均将 Harness SQLite、产物根目录和账本目录指向临时目录。

H5 前置设计已说明给维护者：Research/Prep/Tutor 仍各自保留工具清单、prompt、上下文和终止条件；共享 worker 边界只验证获批 Task/Revision/WorkItem/BudgetRun、认领 Attempt 并绑定共享账本。Agent 消息和工具回填流程不合并，也不新增总调度 Agent。当前旧任务入口缺少已确认 LearningContract，因此本轮没有按主题/课程名推断契约授权，也没有暗接旧点单。

## 实现内容

- `harness_store.get_runtime_snapshot()` 在只读 SQLite 事务中取得 Task、当前 Revision、WorkItem、Attempt、BudgetRun 和旧 action/binding 映射；对候选/已接受产物重新核对隔离 artifact root 下的路径和确切字节哈希。
- `map_legacy_ref()` 只在明确提供 Task、引用类型、外部 ID 和说明时追加映射，具备幂等和冲突保护。恢复计划按显式映射顺序采用最近的 action/binding，不按同名猜测。
- 新增 `services/harness_runtime.py` 确定性恢复规划器。计划只返回身份、稳定状态/阻塞码、哈希和资源余额，不返回材料正文、提示或凭据，也不写状态。计划哈希绑定契约批准/manifest、Revision、WorkItem 输入和依赖、候选/报告哈希、owner epoch、Attempt、action/binding、BudgetRun 授权和 H3 账本快照。
- `start_planned_attempt()` 重新读取状态并重算计划哈希，只允许 `revise` 或 `review_only` 项；WorkItem 和依赖由 SQLite 约束复查，使用 owner epoch CAS 认领。重复 idempotency key 返回不启动第二 worker 的 `ExistingAttempt`；计划过期或已有 owner 时不派发。
- `HarnessExecution` 将 H2 Attempt ID、Task/Revision/WorkItem/BudgetRun、owner epoch、action/trace ID 和恢复计划哈希注入共享 H3 ContextVar。H3 logical call、model/tool request attempt 和 phase span 因此能引用同一 worker Attempt。离开执行范围时按 H3 ledger 增量结算到 H2 Attempt；缺用量保留 `null/unknown`。
- `authorize_new_budget_from_plan()` 仅接受尚有效的耗尽计划，并在 SQLite 事务里再次检查 owner epoch 和当前 BudgetRun ID，防止过期计划并发重复授额。新账本不清零旧 BudgetRun 使用量。
- `create_new_revision_from_plan()` 只接受仍有效的计划和用户确认的新 LearningContract，通过 H2 Revision API 创建不可变新版本；旧计划立即失效，旧 Revision 与产物保留。
- `revoke_current_owner()` / `cancel_harness_attempt()` 用短事务取消当前 Attempt、关闭当前预算、清空 owner 并推进 epoch。未完成用量和活动时间不退回余额，Attempt 用量标为 unknown；迟到 worker 的候选提交/结算会因 owner 丢失而失败。
- `claim_attempt()` 只在应用了显式有效恢复计划时允许接续 blocked Task；Task/WorkItem/依赖/active BudgetRun/剩余活动时间等其余不变式继续由存储层核对。确定性 Gate 仍先于语义接受；成功 Attempt 必须拥有已接受候选。

本轮没有修改 `app/agent/`、`pipeline.py`、`job_runner.py`、路由、OpenAPI 或 Web。H5 领域边界尚未进入现有生产入口；每阶段 WorkItem、H4 报告与统一身份的关联、Research→Prep 交接仍未完成。预览 Gate、确认/拒绝和活动指针已在后续续作中补齐，仍未接入正式发布链。

## 2026-11-28 续作：独立 WorkItem 执行适配器与失败终态

新增 `run_claimed_work_item()` 作为共享执行边界：它只重新校验恢复计划、CAS 认领一个 WorkItem、注入 H3 `HarnessExecutionIdentity`/账本/phase span，并调用所属 Agent 的回调；回调仍自行拥有 prompt、工具清单、消息回填和终止策略，适配器不会调度其他 Agent 或替模型作语义判断。回调返回 `WorkItemResult` 后由 Attempt 统一结算，结算结果会回填给调用者。

补上成功回调未提交候选的失败语义：若执行层报告 `succeeded`，但 WorkItem 没有已接受且字节完整的候选，存储层现在把 Attempt 和 WorkItem 一并记为 `blocked`，保留 `candidate_artifact_missing`/`candidate_not_accepted` 原因，不能把“回调正常返回”冒充阶段成功。新增适配器身份绑定与该负向路径回归；全部 `test_harness*.py` 模式现为 **70 项通过**，定向 Ruff、严格 mypy、compileall、`git diff --check` 通过。测试仍仅使用临时 SQLite、产物和账本目录，无真实模型、外网、正式数据写入或发布。

## 2026-11-28 续作：单步 DAG 阶段连接器

在执行适配器之上增加 `next_dispatchable_work_item()` 和 `run_next_work_item()`。连接器每次重新读取只读恢复计划，按持久化 DAG 顺序选择一个依赖已满足且决策为 `revise`/`review_only` 的 WorkItem，再按 `kind` 路由到调用者提供的独立循环回调；回调完成后立即返回，不在 Harness 内创建跨 Agent 总循环。缺少对应循环、计划未授权继续或 Task 处于 `blocked` 且没有显式 continuation plan 时，连接器在认领前阻断；因此取消/阻塞任务不会被普通轮询自动唤醒。

新增 Research→Plan 顺序、计划哈希变化和 blocked Task 不自动派发的隔离回归。全部 `test_harness*.py` 模式现为 **72 项通过**，适用 Ruff、严格 mypy、compileall 和 `git diff --check` 通过。该连接器仍未替旧 `pipeline.py`/`job_runner.py` 推断契约，也未执行真实 Agent 循环。

## 2026-11-28 续作：全链预览 Gate 与活动 Revision 指针

为收口 H5 的版本边界，Harness 索引增加了独立的 `active_revision_id` 和确认时间。`current_revision_id` 继续表示当前正在准备的工作版本；用户最后确认的版本由活动指针单独表示。这样在新 Revision 生成、审查或等待预览时，旧的已确认版本仍在 Harness 领域索引中保留为活动版本，待 Tutor/阅读器接线后读取。新 Revision 的建立不会清除或提前移动活动指针；已交付 Task 也只能在保留活动指针时创建新的目标 Revision。

新增确定性 `mark_ready_to_preview()`、`confirm_preview()` 和 `reject_preview()` 边界。预览 Gate 在 SQLite 事务内重新检查当前 Revision 的完整 WorkItem 图：每项都必须有确切且未篡改的候选字节、接受引用、Gate 报告哈希、`supported` 语义审查和已接受依赖，且必须存在唯一的 `publication_preview` WorkItem。任何硬失败均不能被语义意见覆盖；最后一个预览 Attempt 成功结算时也会再次运行该 Gate，只有完整图通过才自动进入 `ready_to_preview`。用户确认绑定预览候选的精确 SHA-256、Revision、owner epoch 和幂等键，并在同一事务中写入不可变预览决策、切换活动 Revision、推进 owner epoch 和置为 `delivered`。用户拒绝只保留带理由的决策并回到等待用户状态，不改变活动指针；重复请求按完整请求哈希幂等，过期 epoch、候选字节变化和并发确认会阻断。

`create_new_revision_from_plan()` 允许在保留活动版本的已交付 Task 上根据仍有效的显式计划建立新 Revision；旧 Revision/产物和活动指针均保留，新的工作图仍从 Research→Prep 起步。新增隔离测试覆盖首版确认、相同确认重放、拒绝、过期确认和旧活动版本在新 Revision 准备期间继续可用。预览/活动版本测试与既有 H5 启动、恢复、存储、报告组合共 **57 项通过**；全部 `test_harness*.py` 模式共 **68 项通过**；相关 Ruff、严格 mypy、compileall 和 `git diff --check` 通过。

这仍是领域层机制，不是正式发布或 UI 能力。尚未把预览决策接入 `pipeline.py`/`job_runner.py`、HTTP/OpenAPI、生成中心或 Tutor 读取，也没有把真实 Research/Prep 循环的候选和 H4 报告全部自动登记到 WorkItem。验证只使用临时 SQLite、临时 artifact/ledger 根和离线夹具，无真实模型、供应商 SDK、外网、正式数据库/知识库写入、迁移、课程发布或全链 Eval。

## 2026-11-28 续作：显式契约启动与初始 WorkItem 图

针对旧入口没有已确认 LearningContract 的阻塞，新增领域服务 `start_approved_harness_task()`，只接受契约哈希与确认元数据一致的显式批准契约。它不读取旧课程标题/自由文本来补授权，也不启动 worker。Task、首个 Revision、初始 2700 秒 BudgetRun、显式 legacy 引用（如提供）和初始 WorkItem DAG 在一个 SQLite 事务内建立；幂等键绑定整张初始 DAG，重复请求返回既有图，不重建 ID 或预算。

初始 DAG 为 `research → plan → 各 operation section → final_review → publication_preview`。输入指纹绑定契约哈希及对应阶段所需目标/考核字段；最终审查依赖所有小节，预览依赖最终审查。初始 WorkItem 图在事务前进行键/种类/哈希/依赖存在性/唯一性/环路校验，验证失败不留下部分 Task。新增 4 项 `test_harness_startup.py` 回归。显式新建 Harness Task 没有旧 `action_id` 映射时允许生成只读启动计划并 CAS 认领；若 Task 存在 legacy 引用，则仍要求有效 action 映射。Attempt 的 action 和 Trace 引用保持可选，旧流程映射仍按显式记录绑定。

本续作与 H5 原测试合计 **39 项隔离回归通过**（startup、runtime、recovery、store）；定向 Ruff、严格 mypy、compileall、`git diff --check` 通过。夹具使用临时 SQLite、artifact/ledger 目录及冻结契约，无正式库/课程/知识库写入、模型 SDK、外网、发布或迁移。API 进程仍运行，但上述测试通过 monkeypatch 将所有 Harness 数据重定向到临时目录。

该入口目前只提供领域级建账和计划/Attempt 初始化能力，未提供 HTTP/API/UI 调用入口，也没有接入现有 `pipeline.py`/`job_runner.py`；尚未执行各独立 Agent 循环或保存每阶段候选/H4 报告到 WorkItem。因此 H5 仍进行中。修改 Agent 循环前的设计对齐已在本轮说明：保留 Research、Prep、Tutor 各自 loop/prompt/精选工具/终止条件；共享边界仅注入身份、账本、Deadline、Trace 和提交栅栏；原生工具回填留在所属循环中。因系统性端到端接线尚缺充分验收，本轮没有改 `app/agent/`。

## 2026-11-28 续作：候选暂存与规划审查来源核验

只读审计发现两个会让 H5 误阻塞或错误放行的边界，已在隔离实现中修正：Research/Plan 候选不再共用 `{task}/{revision}/{work_item}.json` 固定路径，而是使用包含 `Attempt` 身份的唯一暂存引用。候选文件先落到该次 Attempt 的隔离 staging 路径，随后仍必须经过 `save_candidate()` 的 owner/epoch/CAS 和字节哈希登记；旧 owner 或崩溃留下的未登记文件不会占用下一次 Attempt 的目标路径，也不被索引为成果。接受后 WorkItem 的候选引用就是该次 Attempt 的精确文件。

规划接受边界不再接受调用者直接传入的自证报告。`accept_reviewed_plan_candidate()` 现在要求 `review_audit_path`，从隔离的 `research/plan-reviews` 目录读取 `publication.review_plan()` 的审查记录，重新解析冻结材料、证据分配、schema/结构 Gate、原始 claims、reviewer/input/prompt 指纹和逐条 `supported` 结果，再重建并核对不可变 H4 stage report 及其内容寻址文件。伪造或修改 report、audit、候选节内容、材料哈希或审查路径均在 WorkItem 提交前阻断。测试夹具已从手工构造全通过报告改为真实离线 `review_plan()` 记录，并覆盖伪造报告拒绝；本轮顺便补上此前的 `research_material` 读取顺序错误。

本续作的隔离启动/runtime/recovery/store/research-admission/report 回归共 **53 项通过**；候选暂存引用、审查来源、Attempt 崩溃孤儿重试、Ruff、严格 mypy、compileall 和 `git diff --check` 通过。无真实模型、外网、正式数据库/知识库写入、迁移、发布或 Agent 循环接线。

另外修正了 `rebuild/new_revision` 的孤立版本边界：通过运行时创建的新 Revision 会在同一 SQLite 事务内原子建立新的 Research→Plan 初始 WorkItem 图；新版本可从新计划进入 `ready_to_continue`，不会出现“Revision 已切换但没有可恢复 WorkItem”的空图。旧 Revision、旧计划和旧产物仍保留，旧计划哈希在新 epoch 下失效。

新 Revision 的幂等请求哈希同时绑定初始 WorkItem 图；同一幂等键试图替换图结构会被拒绝，不会返回一个与授权输入不一致的旧 Revision。

## 2026-11-29 续作：Research 检查点保存失败与恢复核验

本切片修复 `services/research_progress.py` 的失败传播边界：`MaterialProgress.persist()` 在配置 Harness 检查点登记回调时，将本地原子保存失败与回调登记失败统一上抛为 `CheckpointCommitError`，保留原始异常作为 cause；已经是该类型的异常原样传播。初始保存或工具认领计数保存失败后，Research 必须停止，不能作为普通工具错误回填后继续执行工具或请求模型。未配置回调的旧路径仍抛出原异常，不改变原有异常类型约定。本切片没有修改 `app/agent/` 或新增入口接线。

新增 7 个测试方法：`test_harness_checkpoint_failures.py` 增加 3 项，验证 Harness/旧路径异常差异、初始写入失败不调用模型或登记回调、工具认领保存失败不执行工具或发起后续模型调用；新增 `test_harness_checkpoint_recovery.py` 的 4 项集成回归，覆盖：

- 新 Attempt 只从索引登记且哈希有效的检查点恢复，忽略旧草稿的未登记改动；保留证据 ID、本地工具/轮次/无进展计数与原阶段上限，不继承候选或接受权限。
- 显式新 BudgetRun 不重置 Research 本地计数和阶段上限；旧预算的已耗活动时间、unknown 用量及账本原始字节保留，新预算按独立授权开始。
- 取消旧 owner、由替代 owner 认领后，旧回调不能再登记检查点。
- 最新已登记检查点损坏时，在新 Attempt 认领前以 `research_checkpoint_integrity_failed` 阻断；即使旧检查点有效，也不静默回退或创建新 Attempt。

本轮选取 11 个 Harness 模块和 4 个 Research 模块，共 **183 项隔离回归通过，0 失败、0 错误、0 跳过**；不是后端全量测试，也未运行 `test_harness_end_to_end.py`。运行守卫记录 1,014 次 SQLite 连接全部位于临时目录，网络访问尝试、临时目录外 SQLite 连接和越界写入均为 0。新增恢复夹具还禁止构建供应商 SDK。三个 Python 文件的 Ruff、临时目录输出的编译检查、生产模块严格 mypy、固定案例 `case-check` 和 `git diff --check` 均通过。固定清单仍为 3 个 seed / 8 个 case / 2 个负向 case，manifest 哈希保持 `5e61e305dd2bd54f79cb3b845d8d5d136d2124dca7456b9a908f6a6e7815df90`；Seed C 缺原始来源快照和人工 rubric，未获真实 Eval 准入。

本轮开工保护快照覆盖 2,689 项/2,186 文件，测试后只读复核 unchanged；这仅证明本轮区间未变，不能替代 2026-11-27 原始基线或解决 H0 正式 SQLite 历史指纹差异。工作区逐文件哈希比较仅允许本切片的服务、两个测试与两份状态文档变化，保留已有混合改动。证据位于 `.debug/harness-h5-checkpoints-20261129-050437/`，包含回归清单与守卫结果、静态检查、保护快照和范围核验。

H5 整体仍进行中：正式 `pipeline.py`/`job_runner.py`、HTTP/UI、Prep/Tutor 贯通与八次真实全链 Eval 尚未完成。本切片不修改循环结构、精选工具、prompt、消息回填、终止条件或确定性 Gate 政策，不引入依赖、裁判 Agent、总调度 Agent 或未经 Eval 校准的全链调用/attempt/usage 上限。未执行真实模型、外网、正式数据库/知识库写入、正式迁移、发布、服务重启、提交或推送。

## 2026-11-29 续作：Plan 接受与幂等重放的依赖完整性

隔离复现确认：Research 被接受、Plan 已认领后，给 Research 文件追加不改变 JSON 内容的空白，原实现仍会接受 Plan 并将 WorkItem 图从 2 项展开到 7 项，随后快照却已显示 Research 的字节完整性失败。原因是 `accept_reviewed_plan_candidate()` 只检查 Research 的接受状态与审查元数据，没有消费快照中的 `artifact_integrity`；重新读取 JSON 时没有核对索引哈希。存储层原先只在认领时检查依赖，接受事务没有再次检查，已接受项的幂等分支也会在核验自身候选前返回或展开图。原始复现保存在证据包的 `probe.json`/`probe.log`，修复前失败回归保存在 `red.json`/`red.log`。

本切片只修改 `services/harness_runtime.py`、`core/harness_store.py`、两个测试文件与状态文档：

- Runtime 要求 Research 快照完整性通过、accepted/candidate 引用和哈希一致；从同一份 `read_bytes()` 缓冲区计算 SHA-256 并解析 JSON，过期的通过快照不能替代当前字节校验。硬失败发生在调用 H4 材料准入与 Plan 审查重建之前，原有语义审查政策保持不变。
- 存储层复用认领时的直接依赖核验，在接受事务内重查依赖是否全部 accepted、引用/哈希和确切产物字节是否有效；首次通过 Gate/语义审查的接受才可登记。Gate/语义失败仍可正常记为 blocked。
- 已接受项的相同幂等请求先核验自身候选和依赖，再返回或插入后续图；候选损坏、依赖状态变化或依赖 accepted hash 不一致时拒绝展开。SQLite 事务使索引状态与图插入一并提交或回滚，但不能锁住外部文件；这不是文件系统与 SQLite 的跨介质原子提交保证，后续恢复、预览与使用仍须重验。

新增 1 个存储测试方法并扩展 1 个启动测试方法，共覆盖 12 个负向分支：Runtime 的当前字节变化、过期快照、accepted ref/hash 不一致，以及存储首次接受/已接受重放两阶段的依赖字节、依赖 accepted hash、依赖状态、Plan 候选字节变化。合法重放继续保持幂等并可补齐后续图。两项定向测试通过；选取 11 个 Harness 模块和 4 个 Research 模块的相邻隔离回归 **184 项通过，0 失败、0 错误、0 跳过**。运行守卫记录 1,084 次 SQLite 连接全部位于临时目录，真实 SDK 构建、网络、临时目录外 SQLite 连接和越界写入尝试均为 0。不是后端全量测试，也未运行 `test_harness_end_to_end.py`。

两个生产模块严格 mypy、四个 Python 文件的隔离输出编译、固定案例 `case-check` 和 `git diff --check` 通过。四文件 Ruff **未全通过**：唯一 E501 来自本轮开始前已有的 `harness_store.py` 检查点重放错误消息（103 > 100 字符；基线 1440 行，当前 1442 行）。使用相同配置比较基线和当前诊断，代码、消息与源行完全一致，无新增诊断；保留原有格式，没有为本切片改动无关行。原始失败输出与比较依据分别保存在 `ruff.log`、`ruff-baseline-comparison.json`。固定清单仍为 3 个 seed / 8 个 case / 2 个负向 case，manifest 哈希不变；Seed C 仍未获真实 Eval 准入。

本轮保护快照覆盖 2,689 项/2,186 文件，只读复核 unchanged；逐文件哈希范围核验仅允许上述四个代码/测试文件及两份状态文档变化，保留其他混合改动。证据包为 `.debug/harness-h5-plan-integrity-20261129-054851/`，含 `targeted.json`、`regression.json`、`checks.json`、`compile.json`、原始探针、修复前回归及保护/范围结果。完整运行步骤、故障定位、影响与局部回退方法见包内 `development-record.md`。本次无依赖、配置或 schema 变更，不需要生产部署或正式迁移；若撤回，只审阅并逆转该证据包基线后的本切片差异，不整文件覆盖或回滚其他未提交工作。

H5 整体仍进行中，E1/E6/E8/E9 仅补强 Plan 依赖接受的局部边界；尚未完成正式入口、Prep/Tutor、全链 H4 身份贯通或八次真实 Eval。H0 原始数据库指纹差异不因本轮保护通过而解决。未改 Agent 循环、发布政策或全链资源上限，未执行真实模型、外网、正式数据库/知识库写入、正式迁移、发布、重启、提交或推送。

## 2026-11-29 续作：Research 已保存候选的仅审查恢复

恢复规划器已把 `candidate_saved` / `awaiting_review` 归为 `review_only`，但原 Research 执行适配器只接受 `revise`，无法继续处理已登记且尚未接受的候选。本切片接通该局部路径：复用原候选及已有审查收据，不重新运行作者循环，也不把恢复授权扩大为新模型审查授权。缺失、过期、不完整或非 `supported` 的收据仍须阻断；本轮没有实现自动补做语义审查。

- `core/harness_store.py` 新增 `read_review_candidate()`：在只读事务内检查当前 Attempt、owner token/epoch、Revision、Research kind 和候选状态，重验直接依赖与索引候选的确切字节，返回同一读取缓冲区。作者侧 `require_attempt_owner()` 仍要求 WorkItem 为 `running`；review owner 不能写作者检查点或重新暂存候选。
- `services/harness_runtime.py` 新增 `review_saved_research_candidate()`，核对认领计划的 input/candidate/dependencies 哈希，从已验字节解析 UTF-8 JSON object，再核对获批 LearningContract 与材料上下文，调用现有 `require_reviewed_material()` 离线重建/重验已有收据及 H4 准入，最后接受原候选哈希。`run_research_work_item()` 按 `review_only` 路由到该路径，并保留单 Attempt 重入保护；`revise` 继续使用原作者路径。
- 修复 `accept_candidate()` 的状态更新：原前置允许 `awaiting_review`，但 UPDATE 仅匹配 `candidate_saved`，可能在未更新接受状态时返回。现覆盖两种状态，并要求恰好更新一行；接受事务仍重验候选及依赖，准入期间发生字节变化也不能接受。

新增 `test_harness_research_review.py` 的 **11 个测试方法**，覆盖两种候选状态的成功恢复、认领前后候选篡改、owner token/epoch、UTF-8/JSON/object 格式、缺失/过期/不合格收据、契约上下文不符、认领后输入/候选替换、准入期间候选变化、依赖字节变化，以及 review owner 无作者权限。成功路径断言沿用同一 BudgetRun、新 Attempt/更大 epoch，保留原候选非规范空白字节；作者、检查点保存与重新暂存均未调用。模型/工具 request attempt 和 token 为 0，共享 ledger 仍记录一次 `worker_attempt` logical call，不能将其记为 logical call 为 0。

选取 12 个 Harness 模块和 4 个 Research 模块，合计 **195 项隔离回归通过，0 失败、0 错误、0 跳过**；不是后端全量，也未运行 `test_harness_end_to_end.py`。守卫记录 1,426 次 SQLite 连接全部位于临时目录，真实 SDK 构建、网络、临时目录外 SQLite 连接和越界写入尝试均为 0。两个生产模块严格 mypy、三个 Python 文件的隔离输出编译、固定案例 `case-check` 和 `git diff --check` 通过。Ruff **未全通过**：唯一 E501 是切片前已有的检查点重放错误消息长行（103 > 100；基线 1442 行，当前 1466 行）；相同配置的代码/消息/源行对比无新增诊断，未改动该无关行。固定清单仍为 3 seed / 8 case / 2 negative，manifest 哈希不变；Seed C 仍缺原始来源快照和人工 rubric，未获真实 Eval 准入。

本轮保护快照覆盖 2,689 项/2,186 文件，最终只读复核 unchanged；这仅证明本切片区间未变，不能替代 2026-11-27 原始基线或解决 H0 正式数据库历史指纹差异。逐文件哈希范围核验仅允许两个生产模块、一个新测试与两份状态文档变化，保留其他混合改动。证据包 `.debug/harness-h5-research-review-20261129-062616/` 保存修复前/中间/通过的回归计数、显式模块与守卫结果、静态检查、保护/范围复核；具体命令与局部回退见包内 `development-record.md`。本次无依赖、配置或 schema 变更，不需要生产部署或正式迁移；撤回时只审阅并逆转相对包内 `before/` 的本切片差异，禁止整文件覆盖已有工作。

H5 整体仍进行中，正式 `pipeline.py`/`job_runner.py`、HTTP/UI、Prep/Tutor、全链 H4 身份及八次真实 Eval 尚未完成。本切片未修改 `app/agent/` 循环、工具清单/回填、prompt、终止条件、发布政策或全链资源上限。未执行真实模型、外网、正式数据库/知识库写入、正式迁移、发布、服务重启、提交或推送。

## 验证（2026-11-28 历史结果）

- 新增 H5 隔离测试 13 项：只读/稳定恢复计划、过期计划拒绝、H3 调用关联 worker 身份、身份与账本不匹配拒绝、精确接受候选后可复用、部分候选进入 review-only、unknown 用量保留、同预算新 epoch 接续、重复请求不二次认领、未结算账本阻塞、显式新预算与过期资源授权拦截、新 Revision 与旧计划失效、动态阻塞文本脱敏、owner 取消/迟到提交拒绝，以及 action 映射推进。测试数为 13 个方法，少数方法包含多个分支断言。
- H2/H3/H1/H4 相邻隔离回归与 H5 测试当时合计 **72 项通过**（`test_harness*.py`），其中包含单步 DAG 连接器的顺序、哈希和阻塞唤醒负向回归。此为历史结果；后续测试集合已扩大，当前使用上方续作证据包中的显式模块清单和隔离守卫复核，不直接重跑未审计的通配测试集合。

- 适用模块 Ruff、严格 mypy 和 `compileall` 通过；变更的语义、验证结果与留存边界见 `.debug/` 中本轮运行输出（如生成）。
- 没有运行可能连接正式 SQLite 的全量 unittest，没有供应商 SDK、模型、外网、知识库写入、正式数据写入、课程发布或正式迁移。

## E1～E12 状态

| 验收 | H5 本轮状态 | 证据边界 |
|---|---|---|
| E1 契约一致 | 部分机制 | 运行规划检查契约批准、contract hash 和 Revision manifest；Plan 接受重验已接受 Research 字节；Research review-only 校验获批契约、材料上下文和计划输入/候选/依赖哈希；现有 Research/Prep/review/Eval 正式入口还未共享契约。 |
| E2 身份与单 owner | 部分机制 | Task/Revision/WorkItem/BudgetRun/Attempt、旧 action/binding 引用及 epoch 有隔离映射；显式新 Task 可首次认领；review-only 核验当前 owner token/epoch 且不授予作者写权限；生产任务入口、course/Trace 绑定未接。 |
| E3 预算预占与结算 | 部分机制 | H3 ledger 调用/attempt/用量/活动时间与 H2 worker Attempt 关联；未证明真实全链所有调用均经过此边界。 |
| E4 Deadline 与迟到隔离 | 部分机制 | 执行范围使用共享 H3 Deadline/phase span；旧 worker 的 H2 提交受 owner epoch 拦截。还没有正式入口端到端中断测试。 |
| E5 取消与 owner 栅栏 | 隔离机制通过 | 取消推进 epoch、关闭 BudgetRun、将用量保留为 unknown；自动接管与生产 PID 身份核验未做。 |
| E6 Gate 不可绕过 | 部分机制 | Artifact 路径/字节、依赖及 accepted candidate 经确定性检查；Research review-only 在准入前及接受时重验候选/依赖，硬失败不能被收据覆盖；接受/重放异常不展开 DAG；全链 H4 报告尚未关联全部 WorkItem。 |
| E7 语义审查边界 | 部分机制 | WorkItem reuse 要求 `gate_passed`、`supported` 和报告 SHA；Research review-only 离线重验已有覆盖/证据收据，缺项/过期/partial 等阻断，不补发模型审查；全链报告与账本身份贯通未完成。 |
| E8 版本与证据继承 | 部分机制 | 计划绑定契约、Revision、输入/依赖和候选哈希；Plan 不继承变化后的 Research 字节；review-only 保留原候选字节/版本，不重新暂存；活动与工作 Revision 解耦；跨 Revision 继承/补审规则未实施。 |
| E9 原子提交与幂等 | 部分机制 | 计划哈希、幂等键、CAS 和候选字节核对有效；接受事务重查依赖，重放前重验自身/依赖；候选接受覆盖 awaiting_review 并校验更新行数；显式启动图同 SQLite 事务。无文件/SQLite 跨介质原子保证，真实 worker 崩溃窗未验收。 |
| E10 恢复与资源授权 | 部分机制 | continue、`new_budget` 和显式 `rebuild/new_revision` 已实现；Research review-only 同 BudgetRun 以新 Attempt/epoch 恢复，不重置预算；新 Task/Revision 只从获批契约启动；正式入口和人工操作界面未接。 |
| E11 负向阻塞与人工质量 | 未覆盖 | 没有运行八例真实 Eval 或人工盲审。 |
| E12 发布与回滚 | 部分机制 | 领域层预览 Gate、确认/拒绝幂等和活动 Revision 原子切换已通过隔离回归；尚未接入正式发布、HTTP/UI、课程文件和回滚入口，也未做真实发布后回写演练。 |

## 后续

H5 剩余工作是：明确一个通过用户确认 H1 LearningContract 的正式启动来源；把 Task/Revision/WorkItem/BudgetRun/Attempt 映射接进确定性 `pipeline.py` / `job_runner.py` 生命周期；阶段运行将 H4 Research/规划/终审报告和确切产物登记到对应 WorkItem；在不改成总循环的前提下，把共享 ContextVar、deadline 与提交 owner 检查贯通各独立 Agent 循环。已提供仅凭有效计划和新获批契约创建 Revision 的领域操作，但还没有建立 `rebuild` 操作 API、旧 Revision 产物继承清单或用户界面流程。动 `app/agent/` 前须先完成循环结构、工具定义/回填、上下文装配和终止条件的维护者对齐；现有旧点单不可静默变成已确认契约。

H0 正式数据库差异仍需独立审计决定；在安全授权和路径隔离确认前不执行正式 migration、恢复、真实任务、真实模型、知识库写入、发布或全量测试。当前没有提交或推送。
