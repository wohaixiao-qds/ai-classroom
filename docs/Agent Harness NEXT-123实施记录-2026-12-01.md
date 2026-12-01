# HARNESS-NEXT-123 · 2026-12-01

本轮已获用户实施与真实运行授权。唯一工作树为 `/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom`；不写原项目、正式数据库、已发布课程或知识库，不提交、推送或发布。继承内容保留。先交付旧成功候选的可读预览，再独立从正常入口校准，之后使用新版本继续H8；旧H8 7 fail / 1 mechanical pass、143请求 / 165.99可观察积分及真人标签0不改。

## 1. 已交付的只读阅读入口

[打开6节43块候选](http://127.0.0.1:5273/harness/22663c2a03e4452f84e2d0753160a764/preview)。复用 `HarnessPreview.tsx` 和现有 Harness GET API，新增路由、目录、临时作答、折叠参考要点及判分、人工检查指引。修复 Mermaid 重复渲染时误删已插入SVG的问题。没有另造静态课程站。

真实 agent-browser Chrome for Testing 页面核验：6节，块数6/7/8/7/7/8，共43块；4个SVG图、4张表、5道练习、40条来源摘录。展开核对s3判分和来源，375/1280像素视口的页面scrollWidth分别为375/1280，代码和表格可在各自容器横向滚动。桌面Chrome工具被本机权限阻挡，CUA无可用browser，未更改系统设置；使用已安装的浏览器测试CLI完成实际页面核验。

只读实验API PID78452/8100、Vite PID78453/5273；API只开放GET/HEAD，POST实测405。API数据目录为既有 `.debug/harness-loop-fix-20261130/hy4-only/runs/loopfix-b-hy4-only-01/data`。候选SHA256 `c3a394896852907a0b732d95f4eb1727b916f4bf763515a70bfc37aa763feef9`、161046字节，精确匹配旧成功候选。预览后Store仍ready_to_preview、owner/active_revision均空、预览决策0。证据：`.debug/harness-next-123/preview/verification.json`。

两份独立空白验课表位于 `.debug/harness-next-123/human-review/reader-1.md` 与 `reader-2.md`，含机制/条件/限制、迁移、目标/题目/判分、关键错误和5道题的空白作答。两位不同真人自行填写；Agent没有代签。这份旧候选表不计入新H8批次的盲审。

## 2. 新资源政策与冻结边界

`hy4-calibration-v1` 为显式选择的新政策；默认 `legacy-v1` 保持。它不能被描述为满足旧2700秒（45分钟）H8协议。初始Task原子写入完整资源政策与授权，Revision manifest绑定政策；重用键绑定完整政策。运行时核对工作Revision和所选政策；Research/Plan检查点哈希亦绑定政策。共享账本保存政策及模型attempt上限，Prep局部账本保存政策及有限额度。旧账、unknown和accepted没有迁移或清零。

| 资源 | 原默认 | 新政策有限上限 | 依据 |
|---|---:|---:|---|
| 全链累计活动秒 | 2700 | 9000 | 历史真实累计5828.945347秒含开发接续，留有限裕量，需从正常运行重新测量 |
| Prep累计秒 | 1800 | 7200 | 旧成功任务显式资源最终7200秒；本次作为候选配置而非稳定基线 |
| Research主作者轮 | 16 | 20 | 旧真实反馈闭环需要20主轮；两个gap阶段各8轮不变 |
| Prep logical / attempt | 100 / 112 | 240 / 270 | 覆盖规划、逐节、终审和有限修订；不清旧次数 |
| Prep预算单位 | 400万 | 1200万 | 原请求字节估计+输出预占单位，不是计费token |
| 全链模型attempt | 未校准 | 360 | 新共享账本显式硬上限，包含失败attempt |
| Prep格式池 / final保留 | 3 / 12logical、16attempt、40万单位 | 不变 | 不改变质量/传输/格式恢复语义 |
| 作者局部稿数 | 3基础稿及既有精选额外分配 | 不变 | 不授无限内容返修 |

Research与Prep仍各自独立循环；精选工具、回填、上下文、终止条件和质量Gate不变。仅让现有时间分配和局部预算读取显式政策，不增依赖/框架/裁判Agent。停止边界：活动9000秒、共享360模型attempt、局部额度/轮次或180分钟墙钟先触达即记录结果；本次独立校准不自动补额/新Task。若存在源码实现缺陷，先结束并核对owner后修复，显式留版本，不热改在途代码。

## 3. 独立正常校准（原任务修复后接续）

本次校准不计入新H8八例。Task `431387f7d0ad41c9b814fa67e2af161c`、Revision `9c92063c25914b41be09790c01b62f0b`、BudgetRun `ec078d7cc594406c9c5427d285f7e6c4`、初始Attempt `df0afc63de2b4cf49719b7e829e73c22`、worker PID83611，正常HTTP服务PID83313/8101。真实 `POST /contracts/preview → POST /tasks → GET detail → POST /continue → executor → job_runner --harness-run`；开始时仅Research/Plan待执行，没有材料要点、旧作者checkpoint、旧accepted、Plan、正文或审查收据。

完整A契约取自既有获批内容，15份冻结原文回放bundle SHA256 `95be465039d1779f4a8d578ee356adf1d2c9540232fa2a05e8c777c6c956e812`。回放只替换来源搜索/读取；Research必须自己选择来源、读原文、抽要点、通过coverage与逐点审查。没有预装旧30点受控起点；没有实时业务外网。

全角色仅 `workbuddy/hy4flash-free`，本机relay3425，原生调用参数；未改全局配置，无备用key、跨渠道fallback、接入ping或思维链正文保存。应用请求白名单与relay内部证据分别报告。首个真实请求SHA256 `e66c433c1bbc6d0b10edd3fda18f311549ef1e038162ef891b0d3759d1434448`，原生32768，7.2秒完成，随后作者自行搜索/抓源。

冻结manifest `.debug/harness-next-123/calibration/manifest.frozen.json` SHA256 `d0deaa450b01935ea616d806296efc75ce8bb63bd35f3d450b1ba1573069c0cd`，逐文件绑定应用源码、runner、完整契约及原文。最初runner遗漏HTTP的 `confirmed=true` 导致422，当时Task0、模型0；保留诊断后在同一空数据根纠正，不清数据重跑。此为本地runner缺陷，不能归因于产品或模型。运行期应用源码冻结。

必要AST/TypeScript检查通过。定向Ruff仅两处继承长行（Prep的section元组和Store的checkpoint错误消息），本次新增代码无Ruff诊断；未扩充隔离测试或Mock矩阵。

预算记录以共享账本的模型条目和WorkItem/Attempt归属聚合：分Research、Plan、正文、终审，以及作者首稿、质量返修、格式、传输、实现重启。阶段活动秒不与整个phase span重复相加；在途usage不能当0，失败unknown永久保留；费用没有可信值即未知。机器结果与人工待办分别列示。当前尚未完成独立校准或新H8，不能标记通过，不能推进H9/H10。


### 3.1 第4节实际停止与有限接续（2026-12-01）

客户端exec已恢复，旧PID83611为defunct且Task owner为空、全部Attempt已终结后才修改。Research、Plan及前三节accepted；第4节真实作者调用7/7耗尽，其中最后4次把`section`字段作为JSON字符串提交，schema要求对象，工具全部拒绝，未产生新候选。局部写入仅1/5、没有传输失败；不是共享时间/总调用耗尽。旧BudgetRun累计1785.894947活动秒、余7214.105053秒；92个真实模型logical/attempt全部finished、usage完整，另9个工具请求，不把API的101总请求误报为101模型。

恢复预检的`local_review_inputs_invalid`另有实现原因：第一次交回作者时，旧候选已从`candidate_section`移动到`runtime.feedback.rejected_section`；再次预检要求前者非空，错误遮蔽真实的作者轮次停止。修复为核对登记候选哈希/字节后幂等复用持久反馈；对象schema保持严格，仅改善现有作者提示及拒绝反馈，不能自动把字符串当合格对象。Prep仍为原独立单节循环、只装配既有write_section、完整原文/规划/审查反馈回填、有限调用和质量Gate终止，无新增Agent或依赖。

按本轮明确有限资源校准授权，精确绑定checkpoint213，只给第4节+2作者调用（7→9）、+1写入（5→6）；旧调用/写入/活动秒全保留，9000共享秒、360模型attempt、240/270局部调用/attempt及1200万预算单位不增。新增通用、逐WorkItem的有限授权兼容记录校验，不写Task特定ID分支；记录原/新policy、全部源码hash、旧状态/上下文hash、accepted依赖和审查policy，登记检查点后续须携带该兼容hash。无进一步自动补额。

必要AST通过；定向Ruff仅两条已有E501，严格mypy两处本轮新注解问题已修复，仅继承`evidence_review.py:375`的prior注解诊断。不新增隔离测试，直接使用原Task/原BudgetRun的正常HTTP continue。修复版本及原冻结版本分开记录；这次校准仍排除在H8批次外。证据：`.debug/harness-next-123/calibration/repair-01/`和run/evidence下`repair-01-*`。

协调窗口按用户纠正接管8100/5273正常项目启动；本执行不竞争这两个端口，不把实验候选复制为正式课或回拷工作树代码。旧只读课程链接可能随其服务切换失效，不能再描述为正常项目已集成。


### 3.2 校准终态、协议分层证据与真人批准的下一次验证

有限接续Attempt5bbcebea6e774696b2625a701aca5d6a/PID11085实际新增2请求，均仍提交字符串，未保存新候选；第4节作者9/9、写入1/6，owner为空、进程defunct。累计1885.955549活动秒、余7114.044451秒；94模型logical/attempt全部finished且usage完整，API103请求包含9工具。已知input612572/output317787/cache_read138880/cache_create0；费用未知。两次修复后请求是总计中的重叠归因，不再重复相加；独立校准未通过，不再补轮或新建校准。前三节accepted、原始9/9及旧错误记录保留。

补充核查修正归因：实际线上schema要求section object，但应用收到的ToolUseBlock.input含section字符串；这些字符串尾部还混有外层goal_check_ref，严格json.loads报Extra data，因此不能简单二次解析，更不能截取、补括号或猜字段。SDK只解析SSE JSON，app/core/llm另以原始input_json_delta独立json.loads且要求等于SDK值；执行器浅拷贝参数后原样交工具，没有定位到应用或SDK二次字符串化。已接受s3的工具入口成功证明当次通过dict检查，但当次原始成功响应未保存，不能编造完整原始对照。上游模型与relay转换仍不可区分，不能把HTTP200或最终字符串拒绝单独归因为模型。证据`.debug/harness-next-123/protocol-evidence-01.json`。

同drive的后续请求确会携带失败tool_use全文及配对tool_result，重复长串可能形成错误示例自强化；但修复重启后的第一请求没有旧assistant历史仍失败，故该模式不是已证明的唯一原因。

真人已明确“可以”，批准最小协议上下文恢复：Prep独立循环/工具精选不变；边界严格检查section对象及必要参数形状，输出字段路径、实际类型、未保存状态及合法形状示意。仅协议失败时，从同一base prompt、真实候选/反馈和全部有效观察重建上下文，成对去掉失败tool_use/tool_result，不留孤立结果；保留契约/Plan/来源/内容partial与真实计数，不新增格式修复模型。纠错后同类错误重复即停止，不继续补轮。新增只记录write_section最终SSE参数片段和SDK值的观测，不保存thinking，不猜测上游。

新冻结版本`HARNESS-NEXT-123-H8-v2.1.0`（h8-batch-02）先真实运行A normal，先看实际写节是否获得对象、保存/审查和是否触发上下文重建，再决定串行释放其余已批准正向/恢复例。旧h8-batch-01/v2.0.0范围冲突负例已实际精确通过：422 body.contract.scope、included/excluded冲突、Task0/模型0；该结果仍标原版本，不混入新冻结批次。材料缺口依旧invalid_fixture_pending_redesign/未执行，不能用7例推断H8通过。原校准保持终态不改，8100/5273仍归协调窗口正常项目所有。


校准成本补记（终态，不含当前H8）：Research 19请求、348.928716模型活动秒；Plan作者/规划审查14请求、306.721842模型活动秒；正文作者及逐块审查61请求、1228.624784模型活动秒。模型合计1884.275341秒，phase/tool等余项1.680208秒只补足总计1885.955549秒，不重复计入。逐角色/阶段和known tokens详`budget-final-02.json`。正文作者19请求中，首稿4请求/231.141201秒，格式纠正10请求/178.337484秒，内容返修5请求/199.211509秒；其中修复重启后2请求/99.467882模型秒为重叠归因，不能再加一次。10条作者请求依worker内顺序并以精确请求hash锚核对归属（SDK序列化省略空字段令字节hash不同）；Research/各审查的首轮与返修尚未完全拆分，不能虚构细分数值。现金/积分依旧未知。


### 3.3 H8 v2.1.0 A normal真实行为验证及停止边界

新Task `9aa6252da2ec4a0ea9f578eec3434733`/Revision `5e6f4211334741649d5123f6ed6f167d`/BudgetRun `46479258d89d48e99624e442fa80bd80`独立从空材料走正常HTTP入口；Task blocked、机器结果fail、未到预览。Research、Plan及s2 accepted；s1/s3为partial，s4对应工作项attempt_blocked。最终75模型attempt均finished/usage完整，累计活动1993.360553秒，余7006.639447秒；全known input454142/output282437/cache_read53312，费用未知。7个WorkItem Attempt，93个模型logical/attempt相关总请求（case report/ledger为准）。无发布、真人标签或H8整体通过。

首次受影响的s1明确观察：服务器实际`tools.input_schema.section.type=object`；原始SSE input_json_delta严格解析后等于SDK ToolUseBlock.input，二者都把`section`呈现为string。Prep以`$.section expected object actual str saved=false`拒绝。下一请求重建上下文后提交dict且section id匹配计划；write_section成功保存，审查未降低，后该节仍因终止态部分内容而needs_revision。这证明修复确实恢复协议和保存路径，没有伪造候选/绕审查。

s2、s3、s4也各有字符串拒绝，随后一个合法对象候选保存；其中s2曾结构校验拒绝缺quiz.question、后续审查partial并最终accepted。s1后续内容返修时出现两个连续相同字符串调用；第二个协议拒绝后触发`repeated_same_error=true`，停止该作者Attempt，没有加额度或自动重发。最终12次协议失败/重建中的唯一工具ID和重建hash均在`protocol-behavior-current.json`；原始非thinking参数及应用输入在prep trace的`section_tool_protocol_observation`，不保存thinking。此为新应用边界可观测协议值；仍不能判定上游模型生成或Magpie转换的责任。

按真人批准的停止条件，同一错误在精简重建后再现，停止v2.1.0后续已获批付费正向/恢复案例，不扩大成矩阵。实际只执行新A normal；B/C正常与恢复尚未启动，材料负例仍invalid且未启动，旧v2.0.0 scope负例pass仍独立保留。新case不满足完整Task ready_to_preview，不能当A正向通过；机器失败不等于人工结果，H8、真人盲审和第二真人复核均pending，不推进H9/H10。

新批次结果摘要：`.debug/harness-next-123/h8-batch-02/execution-result-01.json`；A正常各阶段候选、Gate/语义审查、Attempt/usage与原始调用分别留在该run的data/evidence/traces。
