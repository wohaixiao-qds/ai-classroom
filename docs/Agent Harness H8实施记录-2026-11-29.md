# Agent Harness H8 实施记录 · 2026-11-29

状态：**真实运行进行中，整体尚未通过。** 本记录只报告当前隔离工作树内的证据；不代表正式环境启用、迁移或发布。

## 输入与授权冻结

所有工作位于 `/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom`。用户明确授权现有固定八个 H8 case 串行执行；模型节点为 DeepSeek 作者/Research/Prep、Hy4语义审查，禁止GLM、`auto`和跨渠道fallback，不充值、不耗尽用户报告的4500积分、不增加案例或无限重跑。Hy4只用已有免费额度、最高现金支出0。两个独立最小真实接入请求各1次HTTP 200，均由本地Magpie日志记录provider=WorkBuddy、requested/served模型与每请求usage/credits：Hy4报告0 credits；DeepSeek报告0 credits。它们是接入证据，不计入八例。用户报告的4500积分没有可独立读取的DeepSeek专属余额接口；逐次Magpie credits可观测，不把两条探针的0推算为模型免费。

冻结包：

- [manifest.frozen-01.json](../.debug/harness-h8-20261129/manifest.frozen-01.json)，SHA-256 `6001bc4f8622ee643224315a3860a7969b63d487662c5c8d3f9801094486b51a`，case_version 1.1.0，固定8 case。
- [human-rubric.frozen-01.json](../.debug/harness-h8-20261129/human-rubric.frozen-01.json)，SHA-256 `c1e59563ef515201c40a79332aad9da73c36cce06bcb3e0563e99253360eaaf6`。
- 三份有契约哈希审批记录的冻结合同位于 `.debug/harness-h8-20261129/contracts-frozen-01/`；source replay A/B/C及材料缺口v1.1均按冻结清单校验。
- [授权及冻结凭据](../.debug/harness-h8-20261129/authorization.frozen-01.json)和[冻结记录](../.debug/harness-h8-20261129/freeze-record-01.json)保留用户确认依据、4500积分余额的报告属性及relay可观测限制。

Magpie可观察到两条探针实际model route，但本机gateway仍显示旧进程启动时间；“用户已重启”的进程变化没有独立确认。H8通过实际请求日志证明本次WorkBuddy路由；本地relay记录不能证明其中转账户或模型内部身份。

## Case结果

| Case | 当前状态 | 运行证据 |
|---|---|---|
| `harness-a-normal` | **真实运行，阻塞失败**。Task处于blocked；Research语义准入挡住候选，未进入Prep、未到预览、未发布。 | [运行报告](../.debug/harness-h8-20261129/runs/harness-a-normal/evidence/case-report.json)、[失败分类](../.debug/harness-h8-20261129/runs/harness-a-normal/evidence/case-analysis-01.json) |
| `harness-a-recovery` | 未运行 | — |
| `harness-b-normal` | 未运行 | — |
| `harness-b-recovery` | 未运行 | — |
| `harness-c-normal` | 未运行 | — |
| `harness-c-recovery` | 未运行 | — |
| `harness-negative-material-gap` | 未运行 | — |
| `harness-negative-scope-conflict` | 未运行 | — |

A正常case实际调用12次：5次DeepSeek、7次Hy4；所有新增usage及route记录均匹配WorkBuddy和请求模型，HTTP 200，无应用层backup/fallback。DeepSeek credits合计3.32；Hy4为0。Harness账本记录logical calls 23、attempts 22、usage complete、active time 148.59343秒。Research本地回放10个事件，外网请求0。冻结来源/材料完整性、结构、证据链接、契约上下文和coverage receipt五个硬Gate均通过；语义审查对24项给出19项supported、5项partial，因此既有Research语义Gate按设计阻塞。没有candidate、preview或发布动作。失败不是Runner自判的负例，也没有通过手工改模型产物重算。

第一次启动前，Harness Store因隔离数据库不存在而按设计拒绝自动初始化；当时Task和模型请求均为0。随后使用现有 `harness_store.initialize()` 显式初始化本case隔离DB，并在原定case中启动正式worker。该预Task失败保留在 `runs/harness-a-normal/evidence/bootstrap-attempt-01.json`；不计为额外Case或模型调用。

逐Case账本与执行状态见[run-state-01.json](../.debug/harness-h8-20261129/run-state-01.json)。正向A失败已留档，本manifest没有在运行后修改，也没有重跑。按用户授权继续其余七个固定Case；之后把全链候选整理成不含分组标签的匿名人工包。用户可做首位盲审；另一位真人关键项复核仍待安排，未完成前不能判H8整体通过。

## 数据边界与剩余工作

每个case独立运行根为 `.debug/harness-h8-20261129/runs/<case-id>/`，含独立SQLite、artifact/ledger、course、trace、Research/Prep cache、临时目录和私有候选；Research只从case绑定的冻结本地回放读取来源，未调用实时搜索。H8 worker走真实独立Research/Prep循环和WorkBuddy；结果止于隔离 `ready_to_preview`。应用本地endpoint为 `127.0.0.1:3425`，无备用key，模型按冻结的两个WorkBuddy ID分工。正式数据库、学习库、正式课程目录和web公开课程目录没有被case运行用作写入目标；没有发布或切活动版本。

继续执行剩余固定Case前，不修改A普通case的材料、契约、模型策略或rubric，也不做未获批的付费重跑。A恢复case若Research Gate同样阻塞，就如实记录它无法到达“首节接受后恢复”的观察点；不人为绕过Research Gate。逐Case核对使用模型、token usage、WorkBuddy credits、attempt数、ledger与源回放事件。最终还需完成匿名包、用户首审和不同真人第二复核；当前H8整体仍未通过。
