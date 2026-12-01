# AI Agent Harness H7 实施与验收记录 · 2026-11-29

## 结论

H7 的 R1–R10 离线 Runtime 正反例达到计划第10节的隔离验证层级。最重要的恢复结论保持两条边界：根 worker phase 已持久闭合而 Store 尚未结算时，确认旧 PID 已退出后可以幂等记账并沿同一 BudgetRun 接续；请求仍 started 且根 phase 未闭合时，账本保留预占/unknown 与旧 owner，必须 inspect，不对账、不续跑、不追加预算、不 spawn。没有把前者推广成“任意强杀点可恢复”。E1–E10、E12 的适用离线机制有映射证据；E11 的确定性负向阻塞通过，人工盲审和关键项第二人复核属于 H8，尚未执行。

完整场景、每个正反例、证据定位、E1–E12 映射和限制见[H7覆盖矩阵](Agent%20Harness%20H7覆盖矩阵-2026-11-29.md)。

## 交接与边界

- 使用现有隔离树 `/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom`；没有从 main/HEAD 新建树、回拷至 `/Users/zhangyu/CodeDevelopment/ai-classroom`、提交、推送或合并。
- 交接快照 `.debug/harness-h7-20261129/handoff-snapshot.json` 记录 HEAD、接手 Git 状态摘要、H6 八份报告/补丁的 SHA-256 与大小、248 项当前应用/测试/UI/文档源快照，以及 8100 正式 API 进程仍在原 checkout 运行的只读观察。H5/H6 会话均 idle；无未登记专用 Harness worker。H6 最终 835 项证据源与报告一致，原继承修改及 H6 诊断报告均保留。
- 验证只使用既有 guarded runner、临时 SQLite/产物/ledger/发布目录、Anthropic SDK `MockTransport` 和显式 loopback fixture；没有真实供应商、业务外网或正式数据库/课程/知识库写入。原正式库 H0 历史哈希变化仍未归因，H7 新快照不替代它。
- 本轮没有修改生产 Python、Agent 循环、HTTP/OpenAPI、前端、核心实体或依赖。H7 测试源码为 `apps/api/tests/test_harness_h7_publication_reconcile.py` 与 `apps/api/tests/test_harness_h7_protocol_repair.py`；并在既有 guarded runner 的 `run-inventory.json` 注册两个文件，让守卫采集源码执行前后哈希。变更归属与安全回退见覆盖矩阵末节。

## 可复核验证

1. `.debug/harness-h5-o1-o2-20261129/h7-runtime-risk-suite-01.json`：风险专项 175 项通过、失败/错误/跳过均0；20 个真实 Harness worker child，3,980 次临时 SQLite 连接。包括已闭合/未闭合两种 SIGKILL、取消、迟到响应、预算追加、Research 缺口、SSE/工具输入、提交窗口、硬 Gate 和版本隔离。
2. `.debug/harness-h5-o1-o2-20261129/h7-protocol-research-recovery-03.json`：Research/协议/旧 Prep 补充 135 项通过、失败/错误/跳过均0；343 次临时 SQLite 连接，覆盖 HTTP 错误分类/单次 attempt/usage unknown、fallback 双 attempt、边界修复与预算耗尽停稿。首轮多出一请求的 401 测试未关闭可选备用凭据回退；该失败 `.debug/harness-h5-o1-o2-20261129/h7-protocol-research-recovery-02.json` 保留，原因经生产代码证实为 fallback 测试环境未隔离，修正后的 `-03` 限定分类策略并把原有 fallback 记账用例纳入。
3. `.debug/harness-h5-o1-o2-20261129/h7-publication-writeback-08.json`：H7 R9 实际旧入口测试与 provider 分类 3 项通过，失败/错误/跳过均0；384 次临时 SQLite 连接，13 个 SDK MockTransport fixtures。真实旧 Prep/发布入口在精确候选通过并写入临时发布目录后，注入第一次 `done` 状态回写失败；第二次运行读取原绑定/已审课程，SDK 与作者调用数不增加，课程及发布字节不变，动作状态回写为完成，先前发布课程保持原字节。更早 `-01` 至 `-07` 的 R9 失败报告/日志保留，仅作夹具诊断，不算通过。
4. `.debug/harness-h5-o1-o2-20261129/h7-r3-prep-protocol-03.json`：R3 新增组合回归 2 项通过，失败/错误/跳过均0；运行真实 `run_prep(planning_only=True)`、Anthropic SDK `MockTransport`、临时检查点和 review HTTP 协议替身。正例在完整工具名/参数之后截断 SSE，核验 `incomplete_stream`、无候选/无工具执行，再通过已有一次传输补试将规划提交并接受；检查点提示、作者与审查请求上界、失败 Attempt 的已知 token 与 `usage_complete=false` 均断言。反例连续两个截断，正好两次作者请求后停稿；没有候选、审查请求或无限重试，两个 Attempt 保留 known tokens 和 unknown usage。第一次 `-01` 的 review fixture 未按当前 claim IDs 回答导致测试失败，报告和日志原样保留；修正的是测试替身协议内容，不是产品代码或门禁。

5. `.debug/harness-h5-o1-o2-20261129/h7-final-full-03.json`：最终 guarded discover 840 项通过，失败/错误/跳过均0；23 个真实 Harness worker child、15,410 次临时 SQLite 连接、516 次 SDK MockTransport，禁止/越界操作均0；`code_unchanged=true`、保护路径 `unchanged=true`。报告的 `matches_handoff_snapshot=false` 仅因交接快照早于本轮新增测试及继承源更新，当前报告自身执行前后快照一致。

以上专项报告运行时源快照均 `code_unchanged=true`，保护路径 `unchanged=true`；最终全量与静态复核结果已在第5项记录。不能把 H6 的 835 项旧快照当作包含 H7 测试的最终结论。

## 明确限制

- R3 已新增实际 Prep 循环＋SDK 协议替身的截断恢复/停稿组合，不改变生产循环与额度。该新增用例在当前进程中运行，不是单独的 Prep 子进程；进程级退出及双 worker 仍由 R4 的 Harness worker 故障测试覆盖。实际供应商的 SSE 行为和真实内容质量不在 H7 离线范围。
- R4 只恢复有持久闭合证据的事务窗口；未闭合 phase 永久保留 unknown/预占并 inspect 是安全要求，不是待修的测试失败。跨文件与 SQLite 无原子事务，凭据和字节仍需重验。
- E11 人工盲审、真实模型输出质量和第二人关键项复核尚未执行。正式迁移、启用、发布、H9/H10 与真实自动恢复均未授权，也未执行。笔记无定位材料与旧入口未迁移的兼容缺口仍存在。

## 回退

可只移除 H7 两个测试、H7 两份文档及 AGENTS/计划/指南中的 H7 状态行，再从 guarded runner inventory 移除两个测试路径；保留 `.debug/harness-h7-20261129/`、全部正反例/早期失败报告、H5/H6 和既有业务修改。不要 `git reset`、整文件恢复、清理证据、清库、停止原服务、覆盖正式数据库、提交或回拷工作树。
