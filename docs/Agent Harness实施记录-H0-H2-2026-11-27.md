# 统一 Agent Harness 实施记录：H0～H2

日期：2026-11-27。状态：**H0/H1/H2 代码与隔离机制回归完成；正式数据保护复核发现一项待归因差异，因此 H0 整体验收仍待处理。未接入正式运行入口，不代表全链功能或内容质量已验收。** 对应权威设计与开发计划见[统一设计](Agent%20Harness统一设计.md)和[开发计划](Agent%20Harness开发计划.md)。

## 范围与基线

本切片完成开发计划中最早未完成的 H0、H1、H2：冻结现有工作区/输入/正式数据保护边界，固定用例；新增经确认后生效的学习契约；新增独立的 SQLite Harness 索引和临时库回归。没有修改 `apps/api/app/agent/`、旧 `job_store`、API 路由或前端，因此没有改变任何 Research、Prep、Tutor 的运行行为，也没有开始 H3 的全链调用账本与 Deadline 接线。

开工 HEAD 为 `aab6593f7ad86df9b5d49d5a667df6b02de5e900`。开始时记录了 785 条已有脏工作区条目及文件哈希，记录在 `.debug/harness-h0-20261127-1115/working-tree-before.json`；正式数据及知识库共记录 2,186 个路径项，指纹在 `.debug/harness-h0-20261127-1115/protected-before.json`。改动遵循只追加本切片文件、不清理或覆盖原有未提交工作。最终原工作区复核中，与基线不同的既有文件只有本轮获准追加状态记录的 `AGENTS.md` 和更新状态说明的 `docs/Agent Harness开发计划.md`；没有基线文件缺失，其他基线文件哈希相同。保护数据复核在最终全量测试后发现 `apps/api/data/classroom.db` 哈希变化，具体情况见“最终复核与待处理项”。

## H0：基线、固定案例和保护清单

- `apps/api/evals/harness_cases.v1.json` 冻结三个本地学习主题的契约草案、输入材料与既有参考文件 SHA-256，共八个固定案例：每个主题分别有正常与受控恢复用例，另有材料缺口、范围冲突两个负向阻塞用例。正向产物只能到隔离预览，不模拟用户确认。
- `apps/api/evals/README.md` 与 `apps/api/evals/cases.json` 的字节哈希纳入 v1 清单。现有 Eval 只证明既有规则检查器行为，不作为全链内容质量结果。
- 活动时间政策冻结为 2700 秒；全链 logical call、底层 request attempt、usage 上限继续留空，等待 H3 接线和后续 Eval 校准。
- Seed C 的工具接口材料没有原始来源快照，清单标为质量评测阻塞；三个草案都仍需人确认，固定用例状态也明确为未授权真实 Eval。
- `apps/api/evals/protected_paths.v1.json` 清单保护课程源/发布副本、Trace、正式 SQLite、任务/调研/归档/候选等运行目录、配置秘密文件哈希及只读学习知识库。`harness_baseline.py` 提供只读指纹、快照和比较命令；快照输出仅允许写入 `.debug/`，不会覆盖已有快照。

## H1：学习契约

`apps/api/app/schemas/harness.py` 定义冻结 Pydantic 契约字段：目标、包含/排除范围、学习操作、通过标准、深度、先修、证据需求、适用条件和确认记录。范围使用 NFKC 与大小写归一后检查重复/冲突；契约哈希使用现有 `trace.digest`，不受输入 JSON 键顺序影响，并排除确认元数据。确认绑定契约哈希及时区明确的时间；未确认或哈希不匹配不能通过 `require_approved_contract`。已确认目标/内容变化由 `requires_new_revision` 判为新 Revision。

本阶段只实现领域 schema/函数和离线验证；契约尚未进入 Research/Prep/review/API/Eval 的真实调用路径，没有改 OpenAPI 或手写前端类型。

## H2：Task/Revision/WorkItem/BudgetRun/Attempt 索引

`apps/api/app/core/harness_store.py` 提供明确调用的增量 SQLite 初始化函数和读写边界。它不在启动时执行，不自动导入旧任务，也不曾对正式数据库运行。测试只在临时目录建库，并以旧表夹具证明原表和行保持不变。

存储不变式包括：

- Task 创建必须有已确认契约；同一 `project_key` 的非终态 Task 有唯一索引；请求幂等键及参数哈希不匹配会冲突。
- Revision 有递增编号、契约/manifest 哈希和 current/superseded 状态；目标变化需明确授权且通过当前 revision/owner epoch 比较后切换。
- WorkItem 固定 Revision、输入指纹与依赖；依赖必须同属该 Revision 并已接受后才可认领。
- 初始 BudgetRun 为 2700 秒，调用/attempt/usage 上限留空。新增预算需独立显式授权和幂等键；任务累计 active time、worker attempts、usage unknown 计数不被新账本清零。
- Attempt 使用 SQLite 写事务、单 Task owner 与递增 epoch 做 CAS；过期 owner 不能保存候选、接受或结算。读取结果不暴露 owner token；缺失 usage 保留未知状态。
- 候选必须存在于 Harness 隔离产物根目录，拒绝绝对/越界/符号链接路径，并在保存、接受、读取及依赖派发时核对确切文件 SHA-256。确定性 Gate 失败不要求语义审查且必然阻塞；Gate 通过时还必须有绑定同一候选哈希的 `supported` 语义审查。

### 现有身份映射

这些字段提供显式链接能力，但本切片没有批量映射或接入旧执行入口；未证明的旧记录不得自动转换成新 Task。

| 现有标识 | H2 对应字段/表示 | 当前边界 |
| --- | --- | --- |
| `catalog_actions.id` / `action_id` | `harness_attempts.action_id`；历史关联可用 `harness_legacy_refs(ref_type='action')` | 必须由调用方显式传入；旧 status 不自动映射为 Task 终态。 |
| `job_bindings.id` / `binding_id` | `harness_legacy_refs(ref_type='binding')` | 当前只作明确关联记录，不回填旧绑定。 |
| `course_id` | `harness_legacy_refs(ref_type='course')` | 不以同名课程推断 Task/Revision，也不切活动课程指针。 |
| Trace `run_id` | `harness_attempts.trace_run_id` 或历史 ref `trace_run` | 有值时由执行入口显式传入；尚无 Harness Trace 写入接线。 |
| 材料版本/哈希 | `harness_legacy_refs(ref_type='material_version')`；WorkItem 输入指纹 | H2 不自动从材料目录推断版本或验证旧材料归属。 |
| 无法唯一证明的旧引用 | `record_unmapped_legacy_ref(...)` → `inspect_required` | 保留待检查，不猜测、不升级、不丢弃。 |

旧 action 的 `queued/running/done/failed/cancelled/blocked` 不会被自动等同为新 Task 状态。新状态仅由新 Harness API/生命周期接入后负责；用户确认版和课程发布指针不在本切片修改。

## E1～E12 覆盖情况

“部分机制”只表示本切片已实现相关基础，不表示开发计划中的端到端条件已经通过。

| 编号 | 状态 | 本切片证据与缺口 |
| --- | --- | --- |
| E1 | 部分机制 | 契约哈希、确认和 Revision 变化可机械验证；Research/Prep/review/publication/Eval 尚未共用该引用。 |
| E2 | 部分机制 | Task 唯一索引、Attempt epoch/CAS 和显式 legacy refs 已测；尚未接旧 binding/course/Trace 的实际入口或全链互斥。 |
| E3 | 部分机制 | worker Attempt 用量/时间及 unknown 可保留，新增 BudgetRun 不清累计；没有 logical call/request attempt/工具账本、资源预占和结算策略（属于 H3）。 |
| E4 | 未覆盖 | 没有统一 Deadline、2700 秒跨阶段累计或迟到模型结果隔离。 |
| E5 | 部分机制 | owner epoch 可阻挡过期 Attempt 写入；尚无统一取消/撤销入口、进程协调或未知 worker 管理。 |
| E6 | 部分机制 | Gate 失败不可被语义 verdict 覆盖；目前只在 H2 接受边界验证，其他 schema/source/evidence/CSL/resource/publication Gate 尚未接入。 |
| E7 | 部分机制 | review verdict 必须是 `supported` 且绑定候选 hash 才能接受；报告输入/规则/model 版本及人工标签管理未接入。 |
| E8 | 部分机制 | 契约变更建新 Revision，WorkItem 固定 Revision 和依赖；跨 Revision 产物兼容/继承与补审规则未实现。 |
| E9 | 部分机制 | Task/Revision/BudgetRun 幂等、数据库状态转换事务和候选字节校验已测；产物写入原子协议、崩溃恢复及发布指针尚未接 Harness。 |
| E10 | 部分机制 | 新 BudgetRun 与原累计分开并保留历史；continue/rebuild/revision lifecycle 还未接入现有 API，也未执行数据清理。 |
| E11 | 未完成质量验收 | 冻结了两个负向案例；没有真实全链运行、人工盲审或关键项复核。Seed C 仍有明确材料阻塞。 |
| E12 | 不在本切片 | 无候选预览确认、课程活动版本切换、发布或回滚接线。 |

## 验证与边界

定向验证结果：H0/H1/H2 unittest 27 项通过；相关三个生产模块严格 mypy、Ruff、compileall、案例校验和 `git diff --check` 通过。固定清单为 3 个 seed、8 个案例及 2 个负向用例；Seed C 的质量阻塞保留。后端全量 unittest 567 项通过。全量测试期间一个既有 deadline 后台线程输出 `ValueError: Semaphore released too many times`，触发它的测试仍标记通过；该逻辑不属于本切片，未改动。

未调用真实模型或真实供应商 endpoint；现有测试构造 mock SDK client，并使用 MockTransport 或本机 loopback SSE fixture。没有运行 Harness 正式迁移、知识库写入或课程发布。

### 最终复核与待处理项

全量测试后，保护指纹比较报告只有 `apps/api/data/classroom.db` 发生变化：基线 SHA-256 为 `5ecfc948a140b2ea80b87e1901cfbb42613df8962a7cad15601606366759654c`，复核时为 `b5d401243c72338486dc9ba003a433a2890691c968870343b39bc712a71ee0d9`；文件大小仍为 4,345,856 字节。SQLite 只读 `PRAGMA integrity_check` 返回 `ok`。这不足以证明业务行未变，也无法从哈希判断是测试进程还是并行运行的本机 API 进程造成；检查时本机 API 进程仍持有该文件连接。已枚举仓库 `.debug/` 与正式 archive/archives 下的 SQLite 文件，没有找到哈希与基线完全匹配的备份。没有尝试恢复、覆盖或停止服务。

因此，H0 的“保护数据未变”验收**未通过/待归因**。先暂停所有可能写正式数据库的测试、迁移和恢复操作；由维护者决定后续采用何种数据库备份/审计路径，再重做保护验证。不能把当前 SQLite 完整性通过等同于数据未发生变化。

### 2026-11-27 只读复核补充

继续任务时没有运行测试或执行任何数据库写入。正式库仍由本机 API 子进程持有；文件大小仍为 4,345,856 字节，但后续只读采样从前次 `b5d401...` 变为 `a4fa53...`，再变为 `ee3655...`（本次归档比较期间哈希稳定，修改时间为 22:15:13）。本次只读 `PRAGMA integrity_check` 仍为 `ok`；当前 `catalog_actions=2`、`job_bindings=0`、`job_events=0`，尚无 Harness 索引表。

将当前库与 `apps/api/data/archive/generation-history-clear-20261127-092546/classroom.before.db` 逐表只读比较，只有 `catalog_actions` 少 23 行、`job_bindings` 少 2 行、`job_events` 少 132 行；其他共有表的行多重集和 schema 相同。这与此前已记录的生成任务历史清理数量一致，但归档是清理前备份，不能证明当前字节等于 H0 开工基线，也不能确定此后 SQLite 文件变化的写入来源。未恢复、覆盖或停止服务，未重跑测试。

因此 H0 的精确字节保护验收仍未通过；当前证据只把业务行差异与此前已授权清理对上，不能消除基线哈希差异。正式库保持原样，后续测试继续只允许隔离数据；在确认本机服务/worker 生命周期及明确的基线审计策略前，不做正式库恢复或迁移。

### 2026-11-28 H0～H2 隔离验证续核

回读 H0～H2 代码和测试后，修正了 `scripts/harness_baseline.py` 的两项 H0 工具缺口：快照输出路径现在拒绝 `.debug` 根及其下任一符号链接，并以独占创建和 `fsync` 防止覆盖已有快照；`protect-verify` 与显式案例清单的相对路径统一按仓库根解析，不受 `uv --directory apps/api` 的工作目录影响。新增回归覆盖根/子目录符号链接、已有文件/悬空链接不覆盖，以及仓库根相对路径验证。

本次 H0/H1/H2 定向回归 **31 项通过**；相关 Ruff、严格 mypy、compileall、固定案例 `case-check` 和 `git diff --check` 通过。全量 unittest 未运行：本机 API/worker 进程仍持有正式 `classroom.db`，避免触发可能使用正式数据库的存量测试。H1/H2 测试 SQLite 与产物均使用临时目录。

验证前在 `.debug/harness-h0-20261128/protected-current.json` 保存当前保护路径指纹（2,689 个路径项、2,186 个文件）；31 项定向回归后用相同清单只读复核，结果 `unchanged=true`，无新增、缺失或变化路径。它是本轮的新当前态快照，并非 2026-11-27 原始 H0 基线，不能替代或抹去原始 `classroom.db` 哈希差异；H0 正式库基线归因与严格字节验收仍未完成，未恢复、覆盖或停止服务。

**尚未完成：** H0 正式数据差异归因；H3 全链账本与 Deadline；H4 统一 Gate/review 报告；H5/H6 生命周期、预览和 Tutor 版本接线；H7 故障 Eval；H8 八次全链真实 Eval/盲审；H9 Canary；H10 自动恢复。下一切片开始修改 `apps/api/app/agent/` 前，先按开发计划对维护者说明独立循环、工具定义/回填、上下文装配、终止条件与取舍，并取得对齐，再改循环代码。
