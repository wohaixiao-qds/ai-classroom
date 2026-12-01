# Agent Harness H8 准入问题 · 2026-11-29

状态：**负例定义方向已获用户确认；新版事实/来源清单待冻结，未修改产品代码。** 本问题单区分案例夹具不匹配与真实 Research 内容质量，不把旧案例名/预期码当产品已实现的行为。

## 问题

v1.0.0 的 `harness-negative-material-gap` 旧做法要求删掉 `g1p2`。白话说，`g1p2` 像“材料列表里第二条”的临时序号，不是某个固定事实的名字；删掉第二条后，原第三条会补成第二条，所以程序可能看起来仍然有一个 `g1p2`，但它已经代表别的内容。真实Research还会重新整理材料并重新编号，因此这个编号无法可靠表示“契约需要的事实缺证”。

更关键的是，当前产品没有一个按稳定契约证据ID在模型前返回 `required_evidence_missing` 的Gate。旧编号消失、旧审查收据失配或测试脚本自己看到某ID不见了，都不能证明真实材料不足。

因此固定输入变异可能得到完整性/旧审查收据不匹配，而不是学习目标缺少原文支持；只删旧 ID 可能令另一个事实重新占据该 ID。运行脚本自行断言“缺了ID”也不能代表真实产品的缺口闸门。

## 最小复现与证据

使用三个有不同原文摘录的合成 point：`g1p1=A, g1p2=B, g1p3=C`。移除第二个 point 再运行真实 `locate_material()`，编号变为 `g1p1=A, g1p2=C`。因此旧 `g1p2` 缺失断言失去语义。H8 的零付费预演记录该行为及契约绑定缺少 `evidence_requirements` 的事实：`.debug/harness-h8-20261129/sandbox-preflight-03/verification.json`。源码路径为 `apps/api/app/services/evidence.py`、`apps/api/app/services/harness_runtime.py`、`apps/api/app/agent/research.py` 与 `apps/api/app/services/harness_reports.py`；审计未改这些文件，也未调用真实模型。

排除解释：H7离线门禁已通过不能证明H8内容负例语义；候选或旧审查收据被改动造成的 integrity failure 是完整性反例，不是“目标必需事实没有原文支持”。真实 Research 会按冻结原文重新生成 point 和 evidence，不能继承旧材料的定位标签。

## 推荐处理与取舍

**推荐：定义材料缺口 case v1.1。用户已同意这项做法。** 先由人工从已确认契约选一条必须教会/核验的稳定事实或操作，冻结它的事实描述、来源URL、snapshot hash与原文locator；再从负例本次可见的固定材料包中移除所有支持该事实的原文片段，由人逐份检查没有其它来源仍提供等价证据。之后运行真实Research，让它按现有coverage/`needs_material`行为自己判断材料不足并停稿。保留v1.0.0原件与历史结果，不再删 `g1p2`，不由runner自判“负向通过”。

已完成一个更窄、可定位的v1.1候选：契约A的必需边界事实“执行层/Harness负责决定Agent何时停止”。A的冻结材料中，Hugging Face 的 `Harness, Scaffold, and the AI Agent Terms Worth Getting Right` 快照包含两处直接原文支持：快照SHA-256 `6fb7887c24e919b3275819dd7b67fee50a63f8971f071059523c8bb0f22bfa69`，URL `https://huggingface.co/blog/agent-glossary`，plain-text locator字符偏移 `[6180,6283)` 和 `[6424,6590)`。建议在负例专用A材料包中移除该来源快照（不改原快照、不删 `g1p2`），使两处及该来源其他相关原文均不可见。对剩余14份A材料的关键词扫描只找到两处近似但不等价内容：OpenAI文档中“humans stop maintaining”说的是人停止维护文档，Claude文档中的 `stop_reason` 是模型协议状态；它们不是“Harness决定何时停止Agent”的直接支持。此扫描用于定位，不替代人工rubric复核等价证据。

负例预期仍由真实Research依据冻结输入自行处理；没有模型请求前不能宣称它一定会触发coverage/`needs_material`。离线准备只可验证新bundle恰好少一份指定来源、其它14份字节SHA不变、无参考课程/旧evidence污染。该事实与locator列入 `manifest.proposed-02.json`，须与完整A/B/C契约及rubric一同审阅后才成为冻结case v1.1。

如果未来要求模型请求前确定性返回 `required_evidence_missing`，须另行设计稳定证据身份和冻结语料预检；这不是当前确认的H8负例实现。本轮不加产品闸门、不放宽Gate、不跳过负例。

## Relay 可见边界

用户已确认仅用两个WorkBuddy模型并按节点分工：DeepSeek作者/Research/Prep，Hy4语义审查，Research coverage随作者模型；禁止GLM、auto、跨渠道fallback，不扩成16例。隔离子进程禁用备用key、冻结SDK请求模型、固定本地relay endpoint，再结合Magpie路由日志可证明客户端请求的model与relay记录的provider/model；仍无法证明relay内部上游账户或底层模型身份。按用户要求记录这一可观测边界，不改全局代理设置。

## 影响

截至本单：用户已确认新的材料缺口负例方向、WorkBuddy两模型及节点分工、DeepSeek报告余额4500（不是消费上限），并可担任第一位盲审者；范围冲突负例的契约结构Gate已在真实Pydantic validator的零模型检查中阻断。材料缺口事实/原文位置已形成case v1.1提案，仍需契约/rubric与等价来源人工复核，并验证新bundle完整性。八例真实运行、两模型接入冒烟、盲审和第二人复核均未开始。另需确认A/B/C完整契约、Seed C来源与rubric，完成专用guard/child bootstrap；冻结后先做一条Hy4探针，再做一条DeepSeek探针并逐项对账usage/余额，再决定批次是否可安全继续。若扣点不可观察、预测可能耗尽余额或WorkBuddy路由无法核验则暂停。第二位不同真人可稍后安排，但完成前不能判H8整体通过。
