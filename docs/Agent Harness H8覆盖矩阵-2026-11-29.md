# Agent Harness H8 覆盖矩阵 · 准备阶段 · 2026-11-29

状态：**尚无H8真实case结果或接入冒烟请求。** 用户已确认模型节点分工、负例定义方向、DeepSeek报告余额4500积分及用户本人可任首审；这些确认不替代剩余输入冻结与费用观测。“准备通过”只指零付费材料回放或已复用H7证据，不代表真实模型内容质量。

## 固定八个Case

| Case | 类型 / 主题 | 契约及来源准备 | 运行状态 | 必需证据 |
|---|---|---|---|---|
| `harness-a-normal` | A 概念边界 / 正常 | A完整契约待用户确认；15份source snapshot回放已复核 | 未运行 | 目标/证据Gate、预算、预览候选、人工盲审 |
| `harness-a-recovery` | A / accepted首节后恢复 | 同A契约与bundle | 未运行 | 首节接受SHA/审查凭据不变、恢复作者增量0、同BudgetRun |
| `harness-b-normal` | B Eval设计 / 正常 | B完整契约待确认；8份source snapshot已复核，旧evidence未审 | 未运行 | 真实Research重建定位/复审、预览候选、人工盲审 |
| `harness-b-recovery` | B / accepted首节后恢复 | 同B契约与bundle | 未运行 | 首节接受SHA/审查凭据不变、恢复作者增量0、同BudgetRun |
| `harness-c-normal` | C 工具接口 / 正常 | C完整契约待确认；6份历史原文片段补充，rubric覆盖待审 | 未运行 | 明确片段/来源范围与适用性，预览候选、人工盲审 |
| `harness-c-recovery` | C / accepted首节后恢复 | 同C契约与bundle | 未运行 | 首节接受SHA/审查凭据不变、恢复作者增量0、同BudgetRun |
| `harness-negative-material-gap` | 材料缺口 | 用户同意case v1.1稳定事实/来源缺口方法；候选事实为“执行层/Harness决定何时停止Agent”。拟移除HF快照SHA `6fb7887c…f22bfa69`，使两段原文支持不可见；剩余来源等价证据复核及rubric冻结未完成 | 未运行 / 准入阻塞 | 真实Research按现有coverage/`needs_material`阻塞；无候选；不再删 `g1p2`、不由runner判绿 |
| `harness-negative-scope-conflict` | 范围冲突 | 现有A契约中同一项目 included/excluded 冲突 | 只做零模型schema预演 | 获批后真实入口在模型前阻断；无候选 |

## E1–E12 准备状态

| 编号 | H8结果/准备状态 |
|---|---|
| E1 契约一致 | H5/H7复用；三份契约规范化hash零模型复算一致；用户确认未完成 |
| E2 身份/owner | H7通过，复用；H8 Task尚未创建/运行 |
| E3 预算/usage | 八Task各≤2700秒；用户报告DeepSeek现有余额4500积分（不是消耗上限，也不授权耗尽）；不充值/购买/无界重跑。Magpie历史usage含逐请求credits，但点数口径/当前DeepSeek专属余量须开跑前核验；每次记录usage/credits变化。全链logical-call/attempt/usage限额尚未校准，若扣点缺失、异常、预测耗尽或ledger无法对账则停后续请求 |
| E4 Deadline/迟到隔离 | H7机制复用；真实供应商迟到行为未测 |
| E5 取消/owner栅栏 | H7机制复用；H8真实worker尚未运行 |
| E6 Gate | 范围冲突由Pydantic零模型预演阻断；用户同意材料缺口方法，具体事实/来源SHA/locator仍待冻结，真实Research停稿行为未测 |
| E7 语义审查 | DeepSeek作者/Research/Prep；Hy4语义审查；Research coverage随作者模型。用户已确认分工，旧A partial/B unreviewed不会继承；真实Review未运行 |
| E8 版本/继承 | H7机制复用；三例受控恢复未运行 |
| E9 提交/幂等 | H7机制复用；H8真实候选提交未运行 |
| E10 恢复/授权 | H7 closed/unclosed边界复用；H8 accepted首节窗口未运行 |
| E11 负向与人工 | 范围冲突机制零模型预演；材料负例方向已确认，具体事实/来源SHA/locator与新版bundle待冻结。用户可任首审；第二复核人待指定，人工评审均未完成 |
| E12 预览/回滚 | H7/H5机制复用；H8止于隔离预览，未确认/正式发布 |

## H7复用边界

复用 `.debug/harness-h5-o1-o2-20261129/h7-final-full-04.json`（840 passed、0 failed/error/skipped、保护unchanged）与H7矩阵R1–R10/E1–E12记录。以报告 `code_after` 的284条源/测试/政策记录逐个SHA对比当前工作区，0差异。H8没有重跑840项全量；H8新增输入、guard与真实运行需要自己的manifest和证据。

## 模型、费用及人工准入

- 用户确认作者/Research/Prep使用 `workbuddy/deepseek-v4.1-flash`，语义审查使用 `workbuddy/hy4flash-free`；Research coverage随作者模型。GLM、`auto`、跨渠道fallback、备用key切换均禁用；case数量保持8。
- 用户报告H8开始前DeepSeek现有可用余额为4500积分。该数字是余额报告，不是消耗上限，也不授权耗尽或充值。Magpie历史日志记录逐请求 `credits` 与token usage；先冻结输入后，依次执行一次Hy4、一次DeepSeek最小真实接入请求，每次核对请求模型、provider路由、实际usage和点数前后值；DeepSeek探针后暂停，再决定是否继续H8批次。
- Magpie配置将Hy4标记为free=true/rate=0；DeepSeek为free=false/rate=0.11，rate单位未核实。另有本地WorkBuddy聚合额度快照，不能等同DeepSeek专属余额或转换成现金。若点数不可观测、异常扣减、账本无法核对、预测可能耗尽4500、或实际路由无法证明来自WorkBuddy，立即停止后续DeepSeek请求并回传。
- 本机gateway当前PID元数据显示进程启动日期为11月25日，当天WorkBuddy route log暂无请求；只读 `GET /v1/models` 返回200并列出两个批准模型，但目录也含GLM，且未验证实际推理route。接入冒烟和正式八例均未启动，真实模型请求0；隔离调用端需要硬性model allowlist。
- 用户可任第一位具名盲审者；候选包随机匿名、按精确hash绑定。另一位不同真人须复核关键事实、证据、范围、学习操作及题目/判分。第二人可稍后指定，复核完成前H8整体不通过。
