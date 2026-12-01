# 统一 Agent Harness 实施记录：H4 发布与规划 Gate/复审报告（阶段性）

日期：2026-11-28（分次增量）。状态：**Research、Prep 规划、课程终审/发布均已有阶段级版本化 Gate/语义报告机制；全链 Task/Revision/WorkItem/BudgetRun/Attempt 绑定及 Harness owner/epoch 接入留到 H5。** 阶段报告不代表全链验收或内容质量通过。H0 正式数据库保护基线差异仍未归因；本轮未触碰该数据库。

## 后续增量：Research→Prep 准入接线（2026-11-28）

覆盖审查现在将结果保存为 `ResearchCoverageReceipt`：明确记录 required/status、Research 上下文与材料哈希、覆盖审查实际输入/提示/请求哈希、规则哈希、模型策略、决策数及决策哈希。跳过覆盖审查必须有 `not_required` 收据；需要审查时无收据、`failed/blocked`、输入或上下文不符、当前提示/规则/模型策略变化都会令收据 Gate 阻断。SDK 选项中的 240 秒超时及关闭自动重试也纳入规则身份。

新增 Research 阶段报告由当前已保存材料重建，报告含五项确定性 Gate：来源快照完整性、材料结构、原文证据链接、Research 上下文绑定、覆盖审查收据。证据语义审查绑定真实 claim 输入哈希、提示哈希、规则/模型策略哈希和逐项决策哈希；仅完整且每项 verdict 都是 `supported` 时语义状态才为 `passed`。`partial`、`uncertain`、`unsupported`、`unreviewed`、缺项、无理由项、审查策略变化或服务失败均阻断。任一 Gate 失败先定为 blocked，不会被语义结果覆写。报告只含哈希、稳定 Gate code 和摘要状态，不复制来源正文或引文文本；以 `<stage>-<report_hash>.json` 内容寻址保存，发生不同内容同路径冲突时拒绝覆盖。

`require_reviewed_material()` 是共享准入守卫，现由交互管线、后台大纲备课/样课先行任务、以及显式重开/材料补充入口调用，校验报告后才继续 Prep。笔记备课没有走 Research，保持既有单独材料路径。Prep 规划报告和课程终审/发布报告沿用已有独立阶段实现，没有合并成新 Agent 或总循环。

组合回归验证通过有效/失败收据、精确序列化请求哈希、缺失/过期/错绑收据、覆盖缺口、快照哈希损坏、上下文变化、逐条 `partial/uncertain/unsupported/unreviewed`、语义项缺失、审查者模型变化、内容寻址报告、管线阻断，以及既有规划/发布/产物安全/任务重开用例；最终 179 项通过。Ruff、4个生产模块严格 mypy、6个文件 compileall、`git diff --check` 通过。用例只写临时目录/SQLite，模型 SDK 请求均由替身拦截；未调用真实模型/外网，未写正式 DB/知识库、未迁移或发布，也未跑可能接触正式 SQLite 的全量测试。命令日志与验证摘要见 `.debug/harness-h4-20261128/research-*final.log` 及 `research-verification.json`。

## 实施范围

本次增量补上了既有服务层 `review_plan()` 规划报告的 deadline Gate，并增加审查前到期与审查返回时到期的阻断回归。规划报告的 schema、哈希校验、内容寻址保存及 `review_plan()` 接入已存在于当前工作区。没有修改 `apps/api/app/agent/`、Research/Prep/Tutor 循环、提示词、工具清单、终止条件或运行入口；没有迁移、接正式 Task/BudgetRun、真实模型调用、外网、正式数据/知识库写入或发布。

报告 schema 位于 `apps/api/app/schemas/harness_reports.py`，摘要/哈希与一致性校验位于 `apps/api/app/services/harness_reports.py`。课程终审 v3 报告包含五个确定性 Gate：课程结构、证据链接、来源快照、规划交付/证据范围和运行 deadline。Prep 规划报告包含五个 Gate：材料绑定、证据分配、目标考核 schema、规划结构和规划 deadline。每条 Gate 记录稳定 code、输入 SHA-256、`passed/blocked` 结果和安全阻塞码；语义结果分开保存，任一确定性 Gate 失败时不准入。规划报告按内容哈希写入 `data/research/harness-reports/`，不覆盖同路径的不同内容。

Semantic Review 记录绑定当前候选内容哈希、规划/目标快照哈希、材料哈希、实际 claim 输入哈希、提示哈希、规则版本哈希、模型选择策略及 verdict 集合哈希。发布门槛验证 Gate 集合完整且全通过、语义输入/提示指纹齐全、结果为通过、报告哈希与不可变历史副本一致，并再次校验候选与规划当前哈希。语义审查不得覆盖任一硬 Gate。

v3 成为新的发布校验格式。旧 v2 报告不能为新的发布/重发布授权；仍符合原版内容、规划和报告摘要绑定的历史 v2 课件继续作为已审内容显示，避免因报告升级被错误隐藏。发布复核会比较每条程序 Gate 与 Gate 报告的 id/code/input hash/result/blocking code，并确认必需的目标 review claim 集合完整。没有批量重写旧报告、课程文件或数据库。

## 验证

- 课程发布、产物安全和 Harness SQLite 隔离回归原先 59 项通过；本轮规划/报告/发布定向组合新增 deadline 回归后 62 项通过。相关发布和 Harness SQLite 夹具均使用临时目录/数据库。
- 本轮覆盖的六个 Python 文件 Ruff 通过；三个生产模块严格 mypy 通过，六个文件 `compileall` 通过。
- H4 机制用例覆盖确定性 Gate 先于模型、Gate 失败不被语义结果重分类、语义指纹缺失阻断、候选/报告历史哈希绑定、规划变化失效、旧 v2 显示兼容、Gate/程序检查一致、目标 review ID 完整，以及规划期限过期/迟到时阻断。
- 证据目录：`.debug/harness-h4-20261128/`。

没有运行后端全量 unittest、会调用既有正式 SQLite 路径的 E2E 测试、OpenAPI 生成或前端构建。原因是 H0 正式数据库指纹差异仍无可证实归因，且 Harness 正式 Task/Revision/WorkItem 尚未接线；离线机制测试不足以代替这些验收。没有真实模型、外网、生产数据库写连接、知识库写入、数据迁移或发布。

## E1～E12 覆盖

| 编号 | 本阶段状态 | 证据与缺口 |
|---|---|---|
| E1 | 部分机制 | 发布报告绑定当前规划快照；Prep 规划报告绑定目标与材料哈希；学习契约仍未贯穿 Research、Prep、review、Eval。 |
| E2 | 未覆盖 | Gate 报告未关联正式 Task/Revision/WorkItem/BudgetRun/Attempt/owner。 |
| E3 | 不在本阶段 | 账本/预占/结算由 H3 实现基础，尚无正式入口父账本贯通。 |
| E4 | 部分机制 | 终审和规划报告在阶段期限到达时阻断；尚未验证全链2700秒累计 Gate。 |
| E5 | 不在本阶段 | 取消 owner/epoch 与各阶段 Gate 尚未统一接入。 |
| E6 | 阶段机制 | Research 五项、规划五项、课程终审五项确定性 Gate 先行；Task owner/epoch、全链 budget 和所有入口绑定仍留 H5。 |
| E7 | 阶段机制 | Research 覆盖及逐点语义审查、规划和课程审查均绑定输入/候选与当前提示/规则/model policy 哈希；所有必需 Research 证据项非 `supported` 均阻断。审查结论仍不是人工标签。 |
| E8 | 部分机制 | Research 材料/上下文/收据、规划或课程内容变化会生成不同报告并不能沿用旧准入；跨 Revision 继承/补审未接入。 |
| E9 | 阶段机制 | Research/规划/终审报告按哈希不可覆盖并校验历史内容；全链 DB/产物崩溃窗口未验收。 |
| E10 | 不在本阶段 | continue/new_budget/rebuild 尚未接入全链入口。 |
| E11 | 未完成 | 固定负向/正向真实 Eval 和人工盲审未运行。 |
| E12 | 部分机制 | 发布仍要求当前版本 Gate/语义通过；候选预览、用户确认和 Revision 指针切换未接 Harness。 |

## 后续

H4 的阶段级 Gate/报告机制已覆盖 Research、规划与课程终审/发布；正式报告尚无 Harness Task/Revision/WorkItem/BudgetRun/Attempt 身份，Research/Prep 也未在 H3 父账本和 owner/epoch 下全链接线，进入 H5。E1 同一已确认学习契约尚未端到端贯穿，人工质量标签、跨 Revision 继承和全链崩溃/恢复也未在本切片验收。H0 正式数据保护差异仍按既有记录待处理；未恢复、覆盖或停止数据库服务。当前无提交、无推送。
