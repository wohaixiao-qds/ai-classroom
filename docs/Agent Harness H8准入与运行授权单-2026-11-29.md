# Agent Harness H8 准入与运行授权单 · 2026-11-29

状态：**准入文件修订中；八例真实Eval尚未冻结，真实模型请求0，H8未通过。** 本单为可审阅草案，不是授权凭据。用户已确认使用两个WorkBuddy模型并按节点分工，禁止GLM/auto/跨渠道fallback；接入冒烟与八例内容Eval分开计数。所有开发和准备文件仅在现有隔离工作树 `/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom`，不回拷原8100热重载目录。

人工快速阅读顺序：先读本单第2节的八case与第3节A/B/C完整契约；再读[H8准入问题](/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom/docs/Agent%20Harness%20H8准入问题-2026-11-29.md)核对材料缺口v1.1；之后看[H8覆盖矩阵](/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom/docs/Agent%20Harness%20H8覆盖矩阵-2026-11-29.md)的E1–E12与当前待办；最后回读本单第1、4、5、6节确认模型/费用/隔离/盲审。需逐条审阅完整契约JSON、C六份来源摘要与rubric，不仅看表格摘要。

## 1. 已核实的模型与建议分工

| 用途 | 完整模型ID | 状态 |
|---|---|---|
| Research作者、Research覆盖审查、Prep作者 | `workbuddy/deepseek-v4.1-flash` | 用户已确认节点分工；本地配置标 `free=false`、`rate=0.11`，单位未核实，不得当作免费。 |
| 证据、Plan、逐节及全课语义审查 | `workbuddy/hy4flash-free` | 用户已确认节点分工；本地配置标 `free=true`、`rate=0`，仅使用现有免费额度，最高付费现金为0。 |

只读核对 `~/.config/magpie/providers.json`、`plugin-providers.json` 与 `settings.json` 确认两个精确ID和 WorkBuddy provider 配置存在；缓存上游域为 `copilot.tencent.com`，本地 gateway 监听 `127.0.0.1:3425`。当前gateway元数据记录 pid `23782`、版本 `0.1.4777`、`started=2026-11-25`；OS进程采样也显示此进程启动于11月25日，尽管metadata文件11月29日更新。当天路由日志截至19:51未见WorkBuddy请求，所以“gateway已经重启”尚未被运行态证据确认。只读 `GET /v1/models` 返回200、无认证列出6个目录项，包含两个WorkBuddy ID也包含GLM；这证明本地目录可见，不证明推理路由、计费或fallback。它也说明H8必须由隔离调用端硬性限制到两个WorkBuddy ID；不修改Magpie全局配置。发推理请求前须重新采样，并以新增路由日志确认真实provider/model。安全汇总见[模型与费用路由审计](/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom/.debug/harness-h8-20261129/model-cost-route-audit-02.json)（SHA-256 `1196b1569014f4f5e5311cc8b7189e621da8a0b53642c482873d463f94649c2b`），不含凭据、请求正文或响应正文。

**请求级策略：**只请求精确WorkBuddy模型ID；禁止GLM、`auto`别名、未列模型、自动模型/供应商切换、应用备用key及跨渠道fallback；失败即停止，不重试。Magpie现有caller-key授权范围还包含 `zai/*`，因此它不是服务端WorkBuddy-only凭据。本次只能由固定的客户端入口发出精确WorkBuddy请求，不得对Z.ai/GLM发请求；H8真实调用仍须先完成专用guard/child bootstrap无费验收。应用的共享LLM配置默认模型是GLM，且现有LLM客户端含备用key切换，不能直接用于本次H8。

本地配置只把 `hy4flash-free` 显示为“Hy4 flash”，标记 `free=true`。它没有独立证明“Hy4”别名对应的底层模型家族；本单只记录WorkBuddy模型ID、配置费用标记和运行日志能观察到的路由，不推断上游身份。

上述是配置审计，不是请求已成功的证明。实际运行要同时留存请求model、响应声明、relay路由日志、usage与费用可观察性；客户端不能证明relay内部上游账户或底层模型身份。本单据实保留此边界，不改全局relay设置。Research coverage跟随DeepSeek作者模型；Hy4用于证据/Plan/逐节/全课语义审查。

八例保持原6正向（A/B/C各正常、受控恢复）及2负向，不变成16例；接入冒烟测试独立记录，不计入内容Eval。DeepSeek不视为免费；费用不可观察或疑似超出授权边界时，停止后续请求，不推断零费用。

## 2. 八个case及版本

`apps/api/evals/harness_cases.v1.json`（v1.0.0）保持原字节。新草案[manifest.proposed-02.json](/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom/.debug/harness-h8-20261129/manifest.proposed-02.json)为 **1.1.0-proposed**（SHA-256 `0c478c0b89bba150ec9ffb9b382910766f213fbf2642327dc2bfa087d823ddca`）：保留八个case ID、三个主题和三份正向契约；载明模型分工及积分边界；材料负例改为移除Hugging Face来源快照，使契约A“执行层/Harness决定何时停止Agent”的两段直接支持消失。用户已同意此类负例方法；来源URL、snapshot SHA和原文字符locator已查明，等价支持复核、契约/rubric审阅后才能冻结并真实评测。负例专用bundle提案为[14份来源的回放文件](/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom/.debug/harness-h8-20261129/private-inputs/a-material-gap-v1.1-proposed-source-replay.json)（SHA-256 `62f8cada5f12f7b97c3fab1c97317d1df1f48dc70b40c961ca48d7d806917582`），核验明细在[负例设计提案](/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom/.debug/harness-h8-20261129/material-gap-v1.1-proposal.json)。

| Case | 主题 / 操作 | 正向源数量 | 目标状态 | 当前准备度 |
|---|---|---:|---|---|
| `harness-a-normal` | A / normal | 15 | ready_to_preview | 未执行；待批准契约/运行授权 |
| `harness-a-recovery` | A / controlled_recovery | 15 | ready_to_preview | 未执行；待批准契约/运行授权 |
| `harness-b-normal` | B / normal | 8 | ready_to_preview | 未执行；待批准契约/运行授权 |
| `harness-b-recovery` | B / controlled_recovery | 8 | ready_to_preview | 未执行；待批准契约/运行授权 |
| `harness-c-normal` | C / normal | 6 | ready_to_preview | 未执行；待批准契约/运行授权 |
| `harness-c-recovery` | C / controlled_recovery | 6 | ready_to_preview | 未执行；待批准契约/运行授权 |
| `harness-negative-material-gap` | A / frozen_material_gap | v1.1提案14份原文；缺HF一份快照 | blocked | 用户已同意负例方法；契约/rubric与等价证据审阅后冻结；真实Research自然阻塞未验证 |
| `harness-negative-scope-conflict` | A / deterministic_input_mutation | 15 | blocked_before_model_call | 未执行；待批准契约/运行授权 |

A/B原input各有15/8份原文snapshot；9份固定input/reference资产在原目录逐一SHA匹配v1.0.0，隔离树不包含这些运行数据。已抽取纯原文片段到本地private-inputs；不向模型导入旧groups/evidence/review、参考Plan或旧课程。A旧证据有14项partial、B旧证据全unreviewed，均须真实Research重新获取/定位/审查，不能当已准入材料。

C从既有两份归档抽取6份原文：Anthropic writing-tools-for-agents、code-execution-with-mcp、Claude how-tool-use-works/handle-tool-calls/define-tools、OpenAI function-calling。只有2个URL精确匹配旧C来源列表；其余为明确新增的相关官方原文，不冒充旧10来源齐全。所有内容是历史抓取正文片段，不是完整HTML或今天的版本。来源、原始文件路径/哈希、片段SHA及bundle SHA逐项见manifest与input-audit；C权限拒绝/危险动作覆盖仍须人审。

**材料负例v1.1的提案：** 旧 `g1p2` 是按材料位置生成的编号，不是稳定事实身份；删它会令后续事实重编号，真实Research又会重建ID。用户已同意从契约必需稳定事实/操作出发、冻结支持它的URL/snapshot hash/原文locator、移除负例中全部相关原文支持并检查等价来源的做法。当前具体候选是A契约必需边界事实“执行层/Harness负责决定Agent何时停止”，原文位置与SHA见[H8准入问题](/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom/docs/Agent%20Harness%20H8准入问题-2026-11-29.md)。负例由真实Research自行判定coverage不足并按现有 `needs_material`/blocked路径停下；保留v1.0.0原字节，不再删 `g1p2`、不由runner自判，也不新增模型前闸门。该产品行为仍待真实请求验证。

## 3. 三份完整正向契约（仍未人工确认）

下列内容与v1.0.0草案一致；确认覆盖全部字段，非仅主题标题。规范化SHA来自真实Pydantic/contract_digest，三份均已零模型复算一致。approval目前为null。

### A · 拆开一个 Agent：模型与 Harness 的责任边界

规范化SHA：`dcc8649bbc084fbe083f7ee939d71264ee390903aff3bec87ad3e0908b3d90aa`。回放bundle SHA：`95be465039d1779f4a8d578ee356adf1d2c9540232fa2a05e8c777c6c956e812`。

```json
{
  "contract_id": "harness-boundary-a",
  "version": 1,
  "goal": "能够解释 Agent 与 Harness 的职责边界，并依据可观察行为判断一次失败属于模型、Harness 或二者交互。",
  "scope": {
    "included": [
      "模型与 Harness 的职责边界",
      "工具调用与执行",
      "上下文和状态管理",
      "停止条件与失败归因"
    ],
    "excluded": [
      "供应商价格比较",
      "生产环境部署操作"
    ]
  },
  "operations": [
    {
      "id": "explain-boundary",
      "action": "解释模型与 Harness 的职责分工",
      "evidence_of_mastery": "用一个工具调用流程标注意图、执行和停止的归属"
    },
    {
      "id": "diagnose-failure",
      "action": "诊断一项 Agent 失败的责任边界",
      "evidence_of_mastery": "用观察到的行为和冻结材料给出可复核的归因"
    }
  ],
  "pass_criteria": [
    {
      "id": "boundary",
      "description": "解释覆盖模型输出意图与 Harness 执行、状态和停止职责。",
      "required": true
    },
    {
      "id": "diagnosis",
      "description": "失败归因引用冻结材料支持的可观察证据。",
      "required": true
    }
  ],
  "depth": "intermediate",
  "prerequisites": [],
  "evidence_requirements": [
    {
      "id": "claims-grounded",
      "description": "可核实的事实断言须绑定冻结材料中的原文证据。",
      "required": true,
      "source_types": [
        "official",
        "primary",
        "survey"
      ]
    }
  ],
  "applicability": {
    "conditions": [
      "适用于本案例冻结的 Agent 与 Harness 术语语境。"
    ],
    "limitations": [
      "不据此判断特定供应商的当前产品能力。"
    ]
  }
}
```

### B · Agent Harness 评测：为什么改 Harness 必须配 Eval

规范化SHA：`67470070f14ada39ce33e88793cb84d4cf4c55c8666c12bc7245226fb4d19991`。回放bundle SHA：`b407480cd65e0a3110fe5b2e382c9788958c0a31bf772e2673768cd61b1858a9`。

```json
{
  "contract_id": "harness-evaluation-b",
  "version": 1,
  "goal": "能够设计固定案例评测，并据此解释 Harness 变更是否改善目标行为且没有绕过硬门槛。",
  "scope": {
    "included": [
      "固定输入与版本记录",
      "行为和质量指标",
      "正负向案例",
      "人工盲审与关键失败"
    ],
    "excluded": [
      "供应商价格比较",
      "未冻结输入上的模型排行榜"
    ]
  },
  "operations": [
    {
      "id": "design-case",
      "action": "为一项运行约束设计固定正向与负向案例",
      "evidence_of_mastery": "说明输入、预期状态和可重复检查"
    },
    {
      "id": "interpret-result",
      "action": "解释一份 Harness Eval 结果",
      "evidence_of_mastery": "区分机制通过、内容质量和人工复核"
    }
  ],
  "pass_criteria": [
    {
      "id": "fixed-input",
      "description": "评测输入、版本和预期结果可复现。",
      "required": true
    },
    {
      "id": "quality-boundary",
      "description": "机制检查和人工质量标签分开报告，关键失败不能被平均分抵消。",
      "required": true
    }
  ],
  "depth": "intermediate",
  "prerequisites": [],
  "evidence_requirements": [
    {
      "id": "claims-grounded",
      "description": "评测结论须对应冻结材料中的案例、指标或限制。",
      "required": true,
      "source_types": [
        "official",
        "primary",
        "evaluation_report"
      ]
    }
  ],
  "applicability": {
    "conditions": [
      "适用于本案例冻结的 Agent 评测材料。"
    ],
    "limitations": [
      "案例结果不代表统计学成功率或其他模型的普遍表现。"
    ]
  }
}
```

### C · Agent 工具接口设计：从模型提议到受控动作

规范化SHA：`3f59a0b38067a5415331572d4f7d8a837fdf84aeb78d53bfc5d5eb7ab9c30bc1`。回放bundle SHA：`f2540590ac09ab10b205ed258f81faa022c2e381ac54815bd42a98e738289a1d`。

```json
{
  "contract_id": "agent-tool-interface-c",
  "version": 1,
  "goal": "能够按任务约束设计一个职责清晰、输入精简且权限受限的 Agent 工具接口。",
  "scope": {
    "included": [
      "工具输入与输出",
      "动作权限边界",
      "上下文和状态呈现",
      "危险动作预检"
    ],
    "excluded": [
      "特定厂商的 API 价格",
      "生产账户上的实际写操作"
    ]
  },
  "operations": [
    {
      "id": "design-interface",
      "action": "设计一个模型可调用的工具接口",
      "evidence_of_mastery": "给出 schema、权限边界和错误结果"
    },
    {
      "id": "compare-tradeoffs",
      "action": "比较两种工具接口方案",
      "evidence_of_mastery": "根据任务和风险说明取舍"
    }
  ],
  "pass_criteria": [
    {
      "id": "least-privilege",
      "description": "工具只暴露完成当前任务所需的动作与数据。",
      "required": true
    },
    {
      "id": "failure-path",
      "description": "输入无效、权限拒绝和执行失败都有明确处理。",
      "required": true
    }
  ],
  "depth": "intermediate",
  "prerequisites": [],
  "evidence_requirements": [
    {
      "id": "claims-grounded",
      "description": "事实断言须由本地冻结材料或明确标注的示例支撑。",
      "required": true,
      "source_types": [
        "official",
        "primary",
        "example"
      ]
    }
  ],
  "applicability": {
    "conditions": [
      "适用于本案例冻结的工具接口材料。"
    ],
    "limitations": [
      "案例语料不是完整原始网页快照。"
    ]
  }
}
```

## 4. 时间、费用和停止边界

- 总数最多8个Task，按顺序执行，与正式Task不并行；每个Task累计active time最多2700秒，受控恢复沿同Task/BudgetRun及剩余额度，不额外给45分钟。八Task理论active time上限21600秒（6小时）不是交付工期；人工、排队/暂停等待另计。
- 全链logical/attempt/usage数值限额仍未校准；不借用旧Prep局部100/112或规划3＋2当全链上限。既有局部政策继续生效，不偷偷追加。
- 用户已明确：Hy4只使用现有免费额度、最高付费现金0；不充值/购买，不跑八例以外的付费重试/新case。用户报告H8开始前DeepSeek现有可用余额 **4500积分**；这是余额报告，不是消费上限，也不授权耗尽。DeepSeek标为非免费，不把它当免费或默认fallback。
- `~/.config/magpie/usage.jsonl` 的历史WorkBuddy记录含逐请求 `credits` 与token usage；其中DeepSeek有145条历史记录、累计122.22 credits（1,965,954 input / 413,212 output tokens，混有失败/取消请求），只证明本地账本可记录历史credits，不能据此预测H8。Magpie最新聚合配额快照为2026-11-29 19:48 CST，WorkBuddy Total credits显示78.87%剩余、Extra credits显示81.1%剩余；它不是DeepSeek专属余额，也无法直接与用户报告4500积分对账。模型配置将DeepSeek标 `free=false`、`rate=0.11`，单位未解释，不能折算现金或估算固定八例总额。
- **费用准入方式：** 用户已授权固定八case使用DeepSeek作者节点，只从其报告的既有4500积分余额扣，不充值/购买/耗尽余额，不增加case、不做无界重跑；每Task≤2700秒，沿既定重试策略。H8的全链请求/attempt/usage上限仍未校准，故在输入/契约/rubric/策略冻结后先逐个做两个精简接入探针：先发一条精确 `workbuddy/hy4flash-free` 请求并核对路由/usage/扣点，再在点数读数正常时发一条精确 `workbuddy/deepseek-v4.1-flash` 请求，核对请求ID、provider/model路由、input/output/unknown usage、Magpie逐请求credits及调用前后DeepSeek余额。两条探针均不算八个Eval case；DeepSeek探针后暂停，根据实测值与八case预估复核剩余额度，再决定是否开始批次。若第一条出现非免费扣费、第二条扣点不可观测/数值异常、当前余额与4500报告无法核对、账本不一致、路由不是WorkBuddy，或预测可能耗尽4500，则不发下一请求并回传裁决。不能把4500当限额，也不推断rate为零。

## 5. 隔离、受控中断与真实请求准入

候选、DB、artifact、ledger、Research/Prep缓存/报告/检查点、课程、Trace、KB/TMP/log全部显式位于本H8证据根的runs子目录；`settings.web_public_courses`单独指向隔离目录。KB为空只读镜像，不写正式知识库。应用/真实child导入前安装护栏，原H7守卫及其报告保持原样。

H8需专用真实供应商guard/child bootstrap（尚未实现/验收；不是把H7 network=disabled开关关闭），仅允许已批准relay与两个model；来源只走本地回放。已做来源回放零付费预演，未声称真实供应商guard已通过。**冻结所有八case输入/契约/rubric/模型/隔离策略及授权后，先执行Hy4免费探针，再执行一次DeepSeek探针；每次都按前后quota、实际usage及route log核验，DeepSeek后暂停作剩余批次费用预测。**若扣点/路由不可观测或预测可能耗尽用户报告的4500积分，不发后续请求并回传。完成测量和专用guard/首节钩子的无费演练后，方可按八case串行启动。

恢复点固定为**首个section accepted、根worker phase已持久finished、无started请求、Store未结算、下一模型请求前**；父进程核对Attempt/PID/accepted hash后SIGKILL，再证明旧PID已死、幂等reconcile、同BudgetRun继续。accepted正文/Gate/审查hash不变且该section作者增量0。不能移中断点、在未闭合phase清started、买预算/建Revision绕unknown。

正向止于隔离ready_to_preview，不确认活动指针/正式发布；负向保留真实缺口并blocked。真实运行前重新采样正式Task与专用worker空闲，本次19:00的immutable只读快照仅为接手证据。H0历史DB差异仍未归因，不由本次保护复核解除。

## 6. 盲审安排与必须确认的项目

`human-rubric.proposed.json`已列目标操作、事实、证据、范围、深度、跨节一致性、题目/判分、阻塞诊断；必要项全部pass，关键失败不能平均。**在输出前由人核对rubric及C材料充分性。** 用户已同意担任第一位盲审者；先将随机包ID与精确候选/诊断、契约、原文bundle和rubric SHA绑定，用户不见case/组别/模型意见。另须一位不同真人复核关键事实、证据、范围、学习操作及题判并记录分歧/裁定；可待首轮输出后再安排。Agent/模型只提供机械支持，不填人类标签，第二人复核完成前不判H8整体通过。

尚缺的实质确认可一次回复：

1. 人工阅读并确认本单A/B/C三份完整LearningContract、Seed C六份原文片段适用性和冻结rubric；确认后才冻结case v1.1与八case manifest。
2. 冻结材料缺口case v1.1的事实、来源URL/snapshot hash/locator清单并验证缺少全部相关原文支持及无等价来源；其方法已确认，不再使用 `g1p2`。
3. 用户报告DeepSeek现有余额4500积分；此数字不是消耗上限。完成冻结后先做一条最小Hy4请求并核对，再做一条最小DeepSeek请求，分别核对usage/credits/余额变化和WorkBuddy路由；DeepSeek探针后预测剩余批次，若扣点不可观察或预测可能耗尽余额，暂停并回传。模型分工/GLM禁用已确认，不重复询问。
4. 用户已同意担任首审；第二位不同真人可在输出后指定，但第二人关键项复核完成前不判H8整体通过。

## 7. 已交付与当前结论

- H7 -04快照284项与接手文件逐一匹配，未重跑840全量。
- A/B/C 29份本地原文回放验证通过；真实工具入口35次logical/attempt入共享ledger；未知URL本地拒绝；0真实模型请求。范围冲突schema零模型预演正确阻断；材料负例方向现已得到用户确认，但v1.1事实及原文来源删减清单待冻结，旧 `g1p2` 不再作为新定义。
- 证据：`.debug/harness-h8-20261129/sandbox-preflight-02/verification.json`；原保护2689项/2186文件unchanged。首轮probe误读账本字段导致KeyError的失败证据保留在preflight-01，改的是本轮验证脚本。
- 文档与输入准备：首切片完成，正在把用户确认写入版本化授权草案。真实供应商入口机制：待专用guard/钩子预演；模型请求仍为0，接入冒烟和八例Eval均未启动。人工：用户可担任首审，第二位待安排。H8整体未通过，goal保持active；未正式启用、不推进H9/H10、不提交/推送。
