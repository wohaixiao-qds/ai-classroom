# Agent Harness H6 实施记录 · 2026-11-29

任务：H6（《Agent Harness开发计划》第9节：API、生成中心和运行手册）。状态：**H5接手复核完成；H6机制、实际隔离API/worker及浏览器验收通过，未正式启用**。本文按当前可核验证据记录，不将代码存在、机制测试、真实模型与人工质量混为一种完成状态。

## 1. 授权、接手与范围

本轮在已有工作树 `/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom` 承接H5，不从原main另建空树。工作树仍由原H5会话持有，接手时其状态为idle；继承大量已修改/未跟踪文件，暂存区为空。原 `/Users/zhangyu/CodeDevelopment/ai-classroom` 的API热重载目录没有作为开发目标，未回拷新生产代码、停止其他会话或捎带提交。

授权为离线编码、临时SQLite、独立本地API/worker和浏览器协议替身验收。不包含正式DB/知识库写入、正式迁移或启用、真实供应商/业务外网、正式发布、远程推送。H0历史正式数据库指纹差异未归因，当前隔离进展不解除正式准入限制。H7系统故障组合、H8真实模型质量与人工盲审均不在本轮完成声明内。

H5复核退出条件是实际调用链/恢复边界与交接一致、精确生产/测试快照成立、同护栏一次可信基线通过，而非重审全部底层机制。接手快照及审阅清单分别为：

- `.debug/harness-h5-o1-o2-20261129/h6-handoff-audit-snapshot-20261129-01.json`
- `.debug/harness-h5-o1-o2-20261129/h6-handoff-audit-checklist-20261129-01.json`

相对 `o5-o6-full-01.json`，接手时仅 `AGENTS.md` 和H5接线实施记录两份状态文档变化，生产/测试快照及三个守卫脚本哈希相同。H5实际链为批准契约→Store初始图→executor认领/PID CAS/stdin能力→固定job_runner→独立Research/Prep→三节→终审→精确预览→显式确认→活动版读取。未发现需先修复才能推进H6的直接H5缺陷。

## 2. H6当前接线

| 区域 | 当前改动及责任 |
| --- | --- |
| `app/schemas/jobs.py` | 完整契约确认、只读恢复计划、工作项/继承、资源、显式操作、预览身份及安全响应契约 |
| `app/routes/harness.py` | `/api/v1/harness`薄同步router，404/409/422映射，候选原字节/no-store响应 |
| `app/services/harness_api.py` | 复用H5启动/计划/Store/executor；确认批准、能力投影、资源累计及人工操作，不另建生命周期 |
| `app/core/harness_store.py` | 有界只读列表/授权记录及精确候选读取等H6投影所需边界，沿用原事务/CAS/幂等 |
| `app/services/harness_runtime.py` | 将明确确认理由传至已有Store决策记录及哈希核验；旧无理由调用保留原默认语义 |
| `app/main.py` | 注册H6 router；没有自动迁移、任务恢复或自动派发 |
| `apps/web/src/types/api.gen.ts` | 由当前FastAPI OpenAPI离线生成，非手写共享类型 |
| `apps/web/src/features/studio/` | 在生成中心接入契约任务：完整契约确认、阶段/资源/停止原因、合法操作、候选预览与决定，沿用既有组件风格 |
| `app/schemas/eval.py`、`apps/web/src/features/eval/EvalPage.tsx` | 修复实际链路暴露的增量Research Trace读取500；缺失审查时间/用量及总用量保留null，页面按未知呈现和汇总 |
| `docs/备课Harness运行与恢复指南.md` | 新增当前H6说明，修正旧H5“未接worker/HTTP”陈述，保留旧Prep历史边界 |

完整接口、字段和错误码见运行指南第0节及实际OpenAPI。创建Task只保存完整明确确认的契约，不派发；继续调用真实executor和固定 `job_runner --harness-run`。Research输入来自已批准契约，而非另让自由文本充当批准。授权/确认不进入模型工具。

只读详情输出Task、当前/活动版本、完整契约、恢复计划、WorkItem候选/accepted及继承依据、当前和累计资源、稳定停止码/下一步、服务端能力。内部身份默认收起，owner token、原料正文、模型思考、日志路径及凭据不进入读取投影。运行中owner不等于故障：页面等待进展或明确取消，不能再次认领。

## 3. 操作与版本不变量

- `continue`提交原计划及幂等键，在H5重算计划和CAS后使用当前BudgetRun；有效accepted成果复核后继承。
- `new_budget`要求有效耗尽计划、正整数活动时间增量、授权人与理由及明确确认；新建BudgetRun，旧账本/Task累计/局部政策/unknown保留。授权后须刷新并明确继续，不自动派发。
- `new_revision`要求新完整契约的明确确认和原计划；创建新Revision及初始图，不原地改accepted规划、不隐式追加预算、不删除旧成果或活动版，不自动派发。
- `cancel`先撤权/推进epoch，再向确认身份的进程尽力发停止信号；不把信号成功等同供应商停止或费用归零。
- `reconcile`只核对已证实退出的worker及持久结算；GET不自动对账，也不自动恢复。
- 候选保存、工作项accepted、Task delivered分别表达不同事实。预览GET返回同一确切候选字节及ETag；确认核对完整图、依赖、Gate/审查报告、候选SHA、Revision及epoch才切活动指针。准备/拒绝新版本时旧确认版可读。
- 有副作用边界以原请求体/原幂等键重放；相同key改变额度、理由、契约或候选返回冲突，不能通过换key的自动循环规避。过期计划、错Task/版本/候选均在模型/派发前阻断。

旧 `/jobs/resume`继续原绑定，`/jobs/restart`保留旧独立新运行和 `job_run_history` 语义；它们没有被改成H6追加预算或契约重建。旧笔记/自由文本点单不自动迁入新Task；已记录的笔记无定位证据兼容缺口未通过伪造来源或放宽Gate处理。

## 4. 恢复边界与隔离

沿用H5已验证的窄恢复点：根worker活动phase已持久闭合、Store结算前被杀，证明旧PID已死并核验唯一根phase/请求终态/身份/账本后，可幂等对账，再沿同BudgetRun继续，accepted首节不重写。

请求started且根phase未闭合时，尾部活动时间不可证明，保留owner、ledger、unknown及预占并inspect。HTTP详情不提供continue/new_budget/new_revision绕过；对账仍返回409，不清started、不按停机墙钟估算、不删除记录退款。扩大任意强杀点覆盖留待H7设计及验证。

服务和子进程导入应用前必须显式隔离DATA_DIR、Store DB/artifact、Research/Prep缓存/规划/报告/检查点/局部预算、COURSES_DIR、TRACES_DIR、KB_DIR、HARNESS_LEDGER_ROOT、TMPDIR及日志。`settings.web_public_courses`默认指checkout静态目录，不随DATA_DIR改变，必须单独替换和核验。守卫拦截越界文件写入、正式SQLite连接、真实SDK、业务外网和未登记子进程，并向实际child继承；只允许注册协议替身/loopback。

`harness_store.initialize()`是写schema的显式迁移边界，不在应用导入、启动或只读路由调用。隔离夹具显式初始化临时库；未初始化读列表返回空、创建返回404，不借API请求自动迁移正式库。浏览器须连接专用服务和代理端口，不能按默认Vite代理误连原8100。保护复核只证明本次区间未变，不能替代H0原始基线。

## 5. 已取得的验证证据

证据根为工作树 `.debug/harness-h5-o1-o2-20261129/`，旧报告不覆盖，每次label唯一。报告内代码快照是该结论的精确适用范围，之后源修改不自动继承“已通过”。

| 证据 | 已核实结果 | 证明边界 |
| --- | --- | --- |
| `h6-handoff-baseline-20261129-01.json` | 825项通过，0失败/错误/跳过；44.939秒；13,254次临时SQLite连接、14个真实child；禁止操作0、代码未变、原保护清单unchanged | H5接手时精确生产/测试快照可重复；不含后续H6增量 |
| `h6-api-targeted-20261129-05.json` | 10项通过，0失败/错误/跳过；11.851秒；1,766次临时SQLite连接、9个真实Harness child；禁止操作0、代码未变、原保护清单unchanged | HTTP传输→真实临时Store/worker→实际独立循环/SDK协议替身及人工操作，含增量Trace读取 |
| `h6-confirm-reason-green-20261129-02.json` | 54项通过，0失败/错误/跳过；12.664秒；2,641次临时SQLite、9个真实Harness child；禁止操作0、原保护unchanged | 确认理由保存/变更冲突与旧无理由确认兼容，含API、预览、活动版及阅读器组合 |
| `h6-final-full-20261129-02.json` | 835项通过，0失败/错误/跳过；57.377秒；15,026次临时SQLite连接、23个真实Harness child及2个受守卫Python child；禁止操作0、代码未变、原保护清单unchanged | 含最终确认理由修复的后端全量发现集；不是H8真实模型质量结论 |

API十项回归覆盖：完整契约校验/幂等及只读无副作用；未初始化库不建表/文件；并发创建单授权不派发；新契约版本及过期/错Task计划；真实worker→三节→预览→拒绝/确认重放→双版本隔离；并发继续/live cancel/重放不双spawn；未闭合强杀inspect且不能通过买预算绕过；闭合phase显式对账保留accepted；实际1秒额度耗尽后明确追加300秒，保留旧累计/局部计数/unknown；Research Trace在running/failed/succeeded时均可经实际HTTP读取。回归断言响应不含owner能力、原料正文、思考、日志路径或凭据。

诊断历史保留：`h6-api-targeted-20261129-01.json`为早期失败结果，后续02～05不是覆盖该结果。当前计划时间字段由Pydantic恢复Runtime浮点形状，测试通过模拟浏览器JSON把 `0.0`序列化为 `0`的往返，避免合法浏览器重放误判哈希；未改变预算或恢复语义。

全量runner沿用H5 inventory，不自动覆盖全部H6新增文件，因此另以 `.debug/harness-h6-20261129/final-source-before-02.json` 冻结258文件，`final-source-after-02.json`复核unchanged；本轮新增后端/测试/前端文件均在扩展清单。最后浏览器确认及文档收尾未再改业务源码；最终业务哈希复核和变更归属见同目录 `completion-verification.json`、`change-attribution.json`。接手已有源码不因Git相对HEAD显示修改而归为本轮成果。

最终前端结果位于 `.debug/harness-h6-20261129/static-final.json`：`lint`、`check-csl-types`、`build`成功，此后前端/HTTP schema与生成类型未变。确认理由修复后的后端静态结果为 `static-final-02.json`：8个文件Ruff、6个生产模块 `mypy --strict --follow-imports=silent`及diff check成功。Store单文件Ruff仍有接手既有E501（检查点重放错误消息长行），未做无关格式化；全库递归mypy中既有 `outline_attribution.py` 两项错误未处理，前端保留9条既有warning和构建大chunk提示。不声明全库静态检查全绿。

最终HTTP类型从未注入浏览器测试路由的真实app离线导出并生成，源为 `.debug/harness-h5-o1-o2-20261129/sandbox-h6-openapi-final-02/openapi.json`。`.debug/harness-h6-20261129/openapi-final.json`是含夹具路由的历史中间文件，未作为最终生成源；不将其误作当前契约。

### 5.1 实际浏览器与服务退出证据

浏览器使用同源构建产物与真实FastAPI服务；供应商为登记协议替身，worker为实际子进程。工具viewport曾把375请求映射为750 CSS像素，因此改用同源固定宽iframe验证375/414/768/1024/1440 CSS像素，五档 `clientWidth=scrollWidth`。375预览/冲突弹窗无横向溢出，确认、拒绝、暂不决定和关闭均有44像素触达尺寸。POST仅在隔离夹具增加0.4秒延迟，以观察提交中禁用状态；此延迟不进入生产代码。

- 第一轮 `sandbox-h6-browser-01`：桌面空/加载、完整契约核对与明确创建、提交中禁用；实际worker三节到预览；375下核验原字节SHA并确认，进入活动阅读器；414下完整新契约建立版本2、实际生成第二候选后拒绝，旧活动版仍可读；1024下不完整契约422与修正成功；实际请求started时强杀后，1440/375下对账409、unknown/余额待核验及刷新后无continue/new_budget/new_revision。记录为 `.debug/harness-h6-20261129/browser-observations.json`、`browser-api-final.json`和该服务 `http-events.jsonl`。
- 第二轮 `sandbox-h6-browser-02`：375与1440空库；实际worker生成候选；修复后的 `/eval/traces` 为200、`total_usage=null`，375观测页显示未知而非零；最终1440预览SHA `49b68928a0367508fa3bbc2381798d643ff4f38850597693208b5dd0cf5abad3`，明确确认显示“已确认交付”及阅读链接。服务退出后只读核验Task为delivered、活动Revision为 `ec6cc07d47d04b26aeaef569a5de257f`，候选确切字节SHA一致，确认HTTP为200。记录为 `.debug/harness-h6-20261129/browser02-api.json`和该服务 `browser-final-state.json`。
- 两轮专用服务已停止，登记child均不存在。第一轮SIGTERM经uvicorn重抛，原finally未执行，故独立事后核验而非声称原finally成功：`sandbox-h6-browser-01/verification-post-exit.json`记录3,773次临时SQLite、4个真实Harness child、禁止操作0、保护unchanged。第二轮修正夹具信号收尾后正常exit0，`verification.json`记录服务区间1,062次临时SQLite；补充只读最终状态核验后的 `verification-post-exit.json`累计1,064次，1个真实Harness child、禁止操作0、保护unchanged且无残留child。两者均只连接各自loopback临时端口，未使用正式8100。

浏览器发现两类问题，诊断保留：首轮强杀在固定fault已超时后执行，夹具因owner已结束产生500且没有杀进程；改为已结束返回409，并在下一实际attempt到达fault后立即强杀，成功观察inspect边界。另一个是实际 `/eval/traces` 因增量Research缺成本字段而500，属于生产读取契约缺陷；已将尚未存在的审查/总成本保留nullable未知，增加running/failed/complete HTTP回归，前端已知值汇总同时显示未知条数，真实0仍为0。未放宽Gate或补造成本。截图仅存在CUA工具回执，不虚构独立截图文件。

### 5.2 最终审计增量与失败记录

收尾逐字段核对发现：H6确认请求要求理由，但确认分支曾丢弃理由，导致同key换理由仍返回200。`h6-confirm-reason-red-20261129-01.json`保留实际HTTP反例；新增回归后修复service→Runtime→Store可选理由传递、持久决策及请求哈希，旧默认None不变。第一轮修复的组合回归又定位活动读取器硬编码reason=None，`h6-confirm-reason-green-20261129-01.json`保留该失败；改为按持久理由重建并核验哈希后，54项组合及最终835项全量通过。没有修改候选/版本/预算/Gate语义或新增实体。

第三轮 `sandbox-h6-browser-03` 在最终源码下完成375确认及阅读，但asyncio HTTP transport两次调用sendmsg被原守卫一律拒绝；退出核验为禁止尝试2、保护unchanged、child已退出。旧日志未记录地址，不能回溯补造目标，**本轮不作为清洁验收**。原报告及失败exit1保留。

为专用浏览器服务增加 `.debug/harness-h6-20261129/browser_loopback_guard.py`：只接受AF_INET已连接TCP、local端点属于已登记临时listener、peer为127.0.0.1且无另定地址的sendmsg响应，逐次记录两端；其余事件仍交原H5守卫。原 `offline_guard.py` 哈希仍为 `f4f0345fdeab84c2532b2e2239e47d75cb17a42c26184819502d977af9f469a4`，未修改；adapter不装入生产或worker。`sandbox-h6-browser-reply-guard-01/verification.json`用实际socket证明允许一次登记TCP响应并收妥字节，同时拒绝未登记client、未连接TCP、带外部目标UDP及Unix socket四种操作；4次预期负向尝试单列，不能写成禁止操作0。

第四轮 `sandbox-h6-browser-04` 在严格adapter下重做实际worker→375预览SHA→明确确认理由→三节活动阅读器，确认和课程GET均200；退出后核验保存理由、决策哈希和候选原字节一致（`browser-final-state.json`）。服务正常exit0，`verification-post-exit.json`记录842次临时SQLite、1个真实Harness child、禁止操作0、原保护unchanged、登记child已不存在。源码与最终835快照一致；browser03失败不被覆盖。四轮专用服务均已退出。

## 6. 四类状态、未完成项与回退

| 状态 | 当前结论 |
| --- | --- |
| 文档 | 当前API/操作/资源/版本/恢复边界、验证证据和回退已写入运行指南及本记录 |
| 机制 | H5接手825基线、H6 API10项及最终835项隔离全量通过；H6适用范围完成，不解除正式准入 |
| 真实运行 | 实际临时SQLite、FastAPI服务、真实worker及Research/Prep代码贯通浏览器/API到领域层；模型协议替身，桌面/窄屏与双版本确认/拒绝通过，专用服务及child已退出 |
| 内容/人工 | 未执行H8真实模型质量Eval、具名盲审或关键项第二人复核，不声明内容质量通过 |

限制保留：H0正式库历史差异未归因；正式合入/迁移/启用未执行；H7更广故障组合及任意强杀点恢复未验收；H8真实模型/人工质量未执行；旧/笔记入口未自动迁移，笔记无定位证据兼容缺口仍在。完整LearningContract当前以JSON输入再逐字段核对，未扩展为契约生成器；全链调用/attempt/usage绝对上限仍按既定设计留待Eval校准。本轮无新增依赖、核心实体或Agent循环修改。

本轮变更以接手哈希为界，`.debug/harness-h6-20261129/review-h6-only.patch`仅包含H6增量；原文件从只读原目录/HEAD或可验证的逆向增量及归档OpenAPI恢复，逐份与接手SHA相符后才用于diff。补丁在自有临时副本检查并应用，再比对当前文件字节；不在原目录或当前业务文件上应用。继承文件/新增文件及哈希见 `change-attribution.json`，最终要求对照和验证结果见 `completion-verification.json`；暂存保持空，不捎带提交H5成果。

回退保留隔离树及全部证据，关闭新创建/派发入口并按授权停止本轮专用服务/已核实worker。只回退本轮增量和生成类型，保留继承修改、Task/Revision、旧ledger/unknown、候选/Trace及已确认课程；不重置/覆盖原工作区、不删库、不复活旧未结束任务、不用旧DB覆盖之后学习记录。正式合入、迁移、启用、发布、H7～H10推进及远程推送均未由本轮自动触发。
