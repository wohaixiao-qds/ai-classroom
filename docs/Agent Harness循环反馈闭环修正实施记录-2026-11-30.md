# HARNESS-LOOP-FIX 实施与验证记录

## 2026-12-01 15:35 正常 main：上游返修与完整课程已通过待预览

本节取代下方15:05等历史“仍在运行”快照。执行仍是原项目main、正常8100/5273、真实WorkBuddy Hy4；没有实验服务、输入回放或隔离测试。

- **终态**：Task `31c40595f9024c8fbccf68f8f3d9ba02` / Revision `89789f74a2d941b1ba8bae357931a33e` 于北京时间2026-12-01 15:35:42进入Store `ready_to_preview`。Research、Plan、7节、final_review、publication_preview共11项accepted。候选SHA-256 `deda00575306bade5f3d94aac2b596d45cf2dec3597eb6a4c368e5a02f2d4431`；7节/50块/7道学习检查，50块及course:goals均supported，结构/证据链接/原文快照/规划交付/deadline五项Gate均passed。正常页面实际打开完整候选，未点击确认或拒绝。
- **真实回修链**：先前s4反例由section→Plan修正。此后整课终审发现s3冻结题目把原文“约第12次”写成精确次数；以真实final owner、原报告与旧Plan/section哈希回交规划，原作者只修具名题目/目标及必要证据，重新通过原Plan Gate；下游依赖重绑定后未变正文复核保留，s3按新题返修。另一处s1来源称谓partial由final→section精确回交，作者收窄后通过。最后终审实际重审9块，同claim/审查政策下复用41项已记录结论，并另做整课学习目标审查。没有把partial重新审到翻转，旧失败报告均保留。
- **有限资源**：全程保留同一BudgetRun `38dd0f31e81d40e483ab87166b0d2c21`，9000秒授权未增，实际5595.799763秒（93.26分钟），算术余3404.200237秒，预占0。Plan上游反例使用既有最多2个追加槽中的1个；为已用写入额度的s3和已知终审返修的s1分别显式记录+1写/+1作者轮，按现有continuation记录旧状态、依赖与源码，未清旧消耗。补齐continuation识别同一小节后续显式增量、保留前次grant；未修改全局默认额度。准备凭据在Ruff长行修正前后各留一份，前份移到resource-drafts，不冒充已派发记录。
- **模型与用量**：220模型logical/attempt全部finished、usage完整，metadata均为`workbuddy/hy4flash-free`；已知input1,206,070/output786,037/cache-read119,872/cache-create0。HTTP工具2次失败的未知用量仍在账，因此UI仍提示余额待核验；模型unknown为0，不据工具unknown捏造模型失败，也不将全部237个底层请求误叫模型请求。积分/现金无可信完整累计，不填0。
- **实现位置**：新增`services/harness_plan_feedback.py`，复用现有owner/WorkItem/checkpoint、Prep patch作者与审查；Store增加精确上游返修与下游依赖重绑定。Runtime自动回交具名终审问题、复用经原报告指纹核验的相同claim结论；section receipt按Plan身份另存，原收据不覆盖。`job_runner`记录异常类型与有限源码位置；`harness_api`在真实候选待预览时不再显示已解决的历史停止码。没有新Agent、核心实体或依赖。
- **验证**：直接沿原Task正常HTTP continue真实执行，未跑隔离/Mock/副本回归。相关Python语法、Ruff、git diff检查通过；strict mypy所选模块仍因未修改的`evidence_review.py:378 prior`缺类型注解报1项，其他本次Runtime返回/回调类型问题已修。真实worker PID37427已退出，最后final Attempt `734d5fd6a41a4ec89c4dee5b521eb608`、preview Attempt `0248f21e961b4c6f8f54834e6f034f65`均succeeded；owner为空，active_revision为空。核心证据为`.debug/main-full-run-20261201-01/upstream-plan-repair-01/final-result.json`及原Harness ledger/报告，不再新封包。
- **启动/恢复**：正常后端本轮通过进程环境显式指定Hy4及`hy4-calibration-v1`，没有改secrets.env。重启若要保持同政策，在`apps/api`运行`LLM_MODEL=workbuddy/hy4flash-free EVIDENCE_REVIEW_MODEL=workbuddy/hy4flash-free HARNESS_RESOURCE_POLICY=hy4-calibration-v1 ZHIPU_API_KEY_BACKUP='' uv run uvicorn app.main:app --host 127.0.0.1 --port 8100 --reload --no-access-log`；前端沿既有5273。GET `/api/v1/harness/tasks/31c40595f9024c8fbccf68f8f3d9ba02`应为ready_to_preview，preview GET应返回相同SHA。运行失败先看详情与对应Attempt日志，不新建任务或清账。代码回退须在无worker时回退本次提交并保留数据与历史；旧政策不保证读取新handoff，不可强改旧指纹硬续。
- **限制**：这是带开发修复和显式有限资源调整的首次main完整真实运行，不证明从零无人干预稳定率；调研材料不足仍需明确停稿，未新增自动回调研。H8、真人学习效果与课程深度的人工验收未据此判通过。页面仅有阶段级状态及成果清单，没有完整逐调用时间线。本轮未确认/发布/切活动版本或推送远程。

## 2026-12-01 正常 main：章节反例回交已接受规划（MAIN-UPSTREAM-PLAN-REPAIR）

本节是用户“那加一下”批准后的最新追加，执行范围为原项目 main、正常 8100/5273、真实 Hy4。下文历史隔离树、混合模型及已结束任务的边界保留供追溯，不覆盖本节。

- 原Task `31c40595f9024c8fbccf68f8f3d9ba02`、Revision `89789f74a2d941b1ba8bae357931a33e`、BudgetRun `38dd0f31e81d40e483ab87166b0d2c21` 保持；完整契约/质量Gate/owner与unknown规则不变。
- 真实反例：s4-no-progress-loop的冻结题目与判分排除模型因素，超出所分配材料。旧Runtime已能发现却只有accepted_plan_revision_required停止码，不能退回规划。
- 当前实现：section审查owner绑定确切候选、独立报告与旧accepted Plan，事务内回交Plan；使用现有Prep规划patch工具、完整契约与原有限调用余额修具名目标/考核并追加必要原文。保持节ID/顺序/标题/难度，covers只由既有证据映射函数派生。原Plan及下游原状态/收据另存内容寻址反馈，不改旧字节。
- 新Plan重新经过原规划Gate/覆盖/事实支持审查后，实际Plan owner事务性更新现有图的输入，失效下游接受指针；保留正文与已用计数，以明确跨阶段handoff checkpoint记录系统依赖重绑定，不冒充section作者执行。旧checkpoint留存。现有逐项审查仅按相同claim/input/模型规则复用，依赖变化产生新路径收据，旧收据不覆盖。未变正文离线复核，变化内容重审。
- 真跑已证：原审查意见进入真实Hy4规划请求，1次作者修订与3次独立审查后新Plan通过；3节先前accepted正文hash均与修前一致、未调用作者重写。s4随后两次真实正文修订/重审后accepted；15:05采样正文5/7 accepted，整体仍在执行，终审与ready_to_preview尚未证明。
- 本轮失败保留：首次使用作者守卫检查review_only候选，0模型HarnessOwnerLost；修为现有review-owner守卫。新Plan通过后covers因追加证据由程序自动映射，曾被新增字段白名单误挡；明确同源派生规则并从已保存审查结果离线接受，没有重发规划。为后续真实诊断，job_runner仅记录异常类型和源码位置，不输出owner能力、请求正文、异常参数或局部变量。
- 静态验证：修改模块语法、相关Ruff通过；新feedback/section_review/checkpoint三模块strict mypy通过。Store保留基线一处E501，Runtime保留原有mypy诊断，不声称全库通过。没有新增/运行隔离测试，也未以此作为真跑前置。
- 正常查看：启动入口/环境不新增配置，仍沿当前全Hy4/资源政策进程配置；访问`http://localhost:5273/studio`，点击上方“契约生成任务”的本课目标展开详情，5秒刷新阶段/资源/停止原因。下方“生成任务”是旧列表，本Task不写入其中。GET与刷新不发模型。未确认发布，不切活动版本。
- 回滚边界：返修是新代码能力；旧字节与失败留存，已改变依赖的任务不可直接退旧代码硬续，应保留停止并检查相容性。未执行远程推送、课程确认或学习数据清理。证据同原运行目录`upstream-plan-repair-01/`；最终状态将在真实终态后补记。


**第一执行纪律（真人批准，持续有效）**：改完直接真实跑，不做无谓的隔离测试；不以Mock、副本矩阵、重复回归或封包作为前置。首次完整真实流程现已成功，本次仅更新既有记录，不再发起worker、模型请求或测试。正式数据隔离、owner／unknown／Gate与显式资源记账边界保持。

**当前最终结果（2026-12-01 02:45:33 +0800）**：同Task `22663c2a03e4452f84e2d0753160a764`／Revision `ca5f03d599b0485a810d56f287ccccc3` 已实际到达Store `ready_to_preview`，Research→Plan→6节→终审→预览共10项全部accepted。课程6节43块；43块及课程目标／考核对齐审查全supported，5项程序Gate passed。最终只重审修订后的s4:4及此前未完成的s6:1，其余41项完全兼容结论复用。最终Attempt `579c881a49d3442a975b3044c7b747b2`／PID65402已exit0，运行期源码不变。累计218个真实模型logical／218attempt、5828.945347活动秒（约97.15分钟），其中2次Deadline失败usage未知，费用无可信累计。owner为空、active_revision为空、预览确认0条，未发布。候选、最终凭据与资源明细见13.10；下方“正在／未preview／待决”均是保留的历史状态，不再表示当前阻塞。

**2026-12-01 最新授权与当前真实接续（最高优先）**：改完直接真实跑，不新增隔离测试或封包前置。协调窗口已明确授权原Task22663c2a03e4452f84e2d0753160a764／Revisionca5f03d599b0485a810d56f287ccccc3的终审精确返修：保留41项兼容结论，将s4:4原文partial交作者收窄，s6:1补足资源审查；允许同Task显式有限追加BudgetRun及局部资源，旧62.967988秒余额不暗中叠加、全部历史计数和unknown保留。新增final owner→确切accepted小节needs_revision仅供本次原诊断依法返修，受影响候选及依赖重新接受，质量Gate不降。正在完成必要兼容后直接Hy4真实续作；下方23:48的“待批准／无返修入口”属于历史，已被最新授权覆盖。未确认发布或切活动版本。

**当前真实终态与唯一接续边界（2026-11-30 23:48 +0800，下方在途为历史）**：`completion-final-review-01` 的Attempt75639b5f23184086ba4da7099daea7f3／PID81791已退出1，当前无worker；Research、Plan、六节accepted保持，尚未ready_to_preview。实际course.checkpoint.json为41 supported／1 partial／1 unreviewed，error=deadline_exhausted，绑定哈希与Hy4审查者完整。partial为`s4-context-state:4`中的“历史快塞满时压缩旧内容”超出g4p1摘录，需要作者收窄；未审为`s6-failure-attribution:1`。最后请求仅余共享预占3.414407秒、实际3.434699秒，非240秒供应商超时。当前BudgetRun累计3537.032012/3600秒，余62.967988秒；与旧预算2190.889722秒累计5727.921734秒，unknown不清。publication.py现区分诊断绑定与结论完整性，避免把有41项有效结论的未完成收据误报review_binding_invalid；完整准入及partial/unreviewed阻断不变，Ruff／AST通过，尚未真实续验。当前Store没有由final owner将已accepted s4合法回交作者的入口；已向协调窗口提交仅绑定确切终审报告／旧accepted hash的needs_revision转换建议，未改accepted字节或手改状态，未新建Task／预算／模型请求或测试。资源追加已有授权，状态／版本转换取舍尚待明确后直接原Task真跑，不以重复审查同一partial碰运气。

**当前真实续作（2026-11-30 23:08 +0800，之前当前状态均为历史）**：Research、Plan、六个小节全部accepted，尚未完成终审／preview。上一真实run `completion-review-cache-01` 的10个Hy4请求完成，s1剩余表述及s6归因图修订后supported，s3／s5精确复用未变claim有效收据后接受。当前BudgetRun e809e13e166f420883e23cfdca69c483 已用2727.578143/3600秒、余872.421857秒；终审projection需41 logical／41 attempt／1,839,795单位，原余39／58／3,100,963，故唯一阻塞为local_logical_calls_exhausted。依本次真人首次完整流程自主资源授权，通过既有CallBudget canonical路径CAS将logical上限160→165（+5，补缺2及保留原格式池最多3次纠正），attempt180／单位800万／格式池／终审保留和历史条目均不变，不新Task／BudgetRun，不改业务源码或Gate。实际run `loopfix-hy4-completion-final-review-01`，Attempt75639b5f23184086ba4da7099daea7f3／PID81791已派发，final_review=running；manifest SHA c49d1a411f263e084cf6dce04c850981a4b4ec1c4b44e6a74e8c66bb526f1ee8。旧预算2190.889722秒／76完成model attempts保留，跨预算活动4918.467865秒。未跑任何测试，不发布／不切活动版本。

**当前真实续作（2026-11-30 22:34）**：首节diagram已补实际证据并supported；剩余天气函数示意、职责归因两项partial。修复section修订入口漏task_id及attempt_failed遮蔽持久partial反馈，projection与执行共用原诊断；旧6节checkpoint与原兼容凭据精确绑定，仅3服务文件变更，无资源／Gate变化。原Task／Revision／当前BudgetRun e809e13e166f420883e23cfdca69c483，Attempt eb09cf4d73f242a0981e283ea0774dc9／PID67131，run `loopfix-hy4-completion-section-feedback-01`；manifest SHA f21fca7b11af62a9436a9c41f4e18c8e44beaba82ec4259dc7c86f57d439f5ef。首个真实Hy4作者请求已确证包含两项原文诊断及旧稿；作者41.0秒完成并write_section，逐块审查在途。三模块Ruff／AST通过，无隔离测试；源码冻结，不发布，整体尚未通过。

**当前真实运行（2026-11-30 21:19，首节修复后原Task续作）**：首节前两次write_section被单节入口误用整课目标题要求拒绝，第三请求150秒deadline结束（usage未知保留）；这是接线实现缺陷及单节时间不足，非模型内容判失败。去掉单节校验的整课learning_goal参数，全课Gate保留。按自主资源授权，本Task Prep1800→5400秒、写作allocation1052.9980936250067→4200秒，原算法中等节150→600／复杂225→900秒；writes／turns／max_tokens未改，s1已用2write／3call不清。checkpoint256精确资源兼容绑定原字节、契约、Research／Plan accepted及源码；run `loopfix-hy4-completion-sections-01`，Attempt `f8e6c9f20616457796162d22e243f079`／PID37667，原Task／Revision／BudgetRun `e809e13e166f420883e23cfdca69c483`。manifest SHA `dcf997334f3f0e970c8bdaa6d004c43f768b8d6fe3b7fe191a489d2391f0991e`。跨预算已完成90次＋1未知、活动2719.902186秒；当前真实Hy4首节续作在途。必要三文件Ruff／AST通过，无隔离测试，不发布。

**最新真人授权／当前目标（2026-11-30，最高优先续接）**：用户允许本次为首次完整真实出课自主追加必要时间、调用及作者修订轮次，可高于原预算；沿原Task22663c2a03e4452f84e2d0753160a764／Revisionca5f03d599b0485a810d56f287ccccc3保留Research accepted，完成Plan→全部小节→终审→ready_to_preview。允许既有显式新BudgetRun，不清原76次完成attempt及2190.889722秒，不另开重复Task；逐项记录资源增量与跨预算累计。仅Hy4、Gate不降、不正式确认发布；改完直接真实跑，无隔离测试前置。下方第四稿／资源待决为历史，已被本次授权覆盖。官方goal工具无objective编辑或active设置能力，本端不伪称已同步。

**第一执行纪律（2026-11-30，真人批准，续接先读）**：改完直接跑，不要做无谓的隔离测试。在已授权范围内最小修复后，直接沿合法原Task／原BudgetRun真实运行；不新增／重跑隔离测试、MockTransport／任务副本矩阵、重复回归、保护演练或封包作为前置。仅做必要快速语法／静态检查；真实问题据实际日志诊断修复，同因无新证据不机械付费重试。正式数据隔离、owner／unknown／Gate及预算边界不变；仅新增额度／轮次或实质设计变化需带证据上报。

**当前已批准切片结果（2026-11-30 19:37）**：并发时间暂时预占等待、结算释放后status刷新、共享预占拒绝时本地未派发attempt结算已最小修正，并经checkpoint187精确兼容在原Task／原BudgetRun真实续审。Attempt `3ea926918c074a19b6a2fc72eb3379ff`／PID92656已退出；两项新审查均supported，遗留s6题设／判分仍partial，未获第四稿。原Task22663c2a03e4452f84e2d0753160a764／Revisionca5f03d599b0485a810d56f287ccccc3／BudgetRun22aba99f5fdc4431bdb7112eba9f9853及全部历史保留；Research20/20、格式1/1和2700秒不变。仅Hy4，不新Task／预算／发布，不新增隔离测试。精确结果及停止条件见13.9。

**最新真实终态（2026-11-30 19:37:03 +08:00，续接先读）**：预算修复后原Task已真实续审，checkpoint192／Task blocked／owner=None。`s6-failure-attribution:revision`及`plan:coverage`两项均supported；旧第三稿`s6-failure-attribution:plan`仍partial，不自动用另两项通过覆盖。共享76个模型attempt均finished／usage完整，累计active2190.889722/2700秒、余509.110278秒；ledger及DB BudgetRun均active，旧status不一致不再阻断本轮恢复。此次具体停止条件为继承的规划追加修订时间保留：正文390秒＋规划追加240秒要求planning deadline余量至少630秒，另从final_deadline预留120秒终审，未满足，故三稿／grants=[]保持。通用stop_code=budget_exhausted不表示总2700秒用完；未自动加第四稿／预算／新请求。Research accepted保留，Plan／正文／终审／preview仍未通过；详13.9。下方17:46及更早状态均为历史。

**最新真人授权（2026-11-30，覆盖16→18待决）**：用户明确“加到20轮 再跑一遍”。仅原Task22663c2…／Revisionca5f03…／原BudgetRun22aba99…，从checkpoint123保留main已用16、上限显式16→20（最多再4作者轮）；格式仍1/1，总2700秒及工具／Prep B／Gate不变。仅追加精确兼容凭据，不改旧hash，不新Task／预算；修后直接真实跑，不跑隔离测试。官方goal工具仅支持status无objective编辑，本端不伪称已修改持久正文，以本条最新明确授权执行。

**最高优先执行纠偏（2026-11-30）**：用户明确“不要做防御性的隔离测试，改完问题直接真实跑遇到问题解决问题，不要隔离测试”。停止新增／重跑MockTransport、临时Store／副本回归、矩阵和保护演练。原Task字段／类型修复及old-task-02已通过，现在直接沿原Task／原BudgetRun完成已授权一次真实Hy4诊断格式纠正及后续链路；既有独立运行数据目录继续使用，不新Task／预算／放宽Gate，不以文档或静态收口拖延调用。

**2026-11-30 当前授权及真实接续结果**：Research 同 Task／Revision 全阶段总一次格式纠正已沿唯一旧 Task `22663c2a03e4452f84e2d0753160a764`／Revision `ca5f03d599b0485a810d56f287ccccc3`／原 BudgetRun `22aba99f5fdc4431bdb7112eba9f9853` 实际执行。显式兼容后 Attempt `264e2f2bf3c74800981f4e7876a2b9cc`／PID16586已退出：精确诊断引导的真实Hy4响应修为合法JSON，coverage通过，但内容最终34 supported／6 partial；main16/16、格式1/1，Research未accepted，未进入Prep／课程／preview。不得自动重派、补轮或新预算。真实工具反馈的原子回滚指令矛盾已最小修复；按最新要求仅回读源码，未再跑隔离测试或供应商请求。精确行为、分类和有限取舍见13.4–13.6；goal实读active（updatedAt1796029950），不假标整体完成。

**2026-11-30 最新全混元单批授权与终态（续接优先，覆盖下方旧模型分工）**：用户明确“要不就都换成混元模型 跑，混元是不是稳一点？”，批准最多1个新Task／Revision／2700秒初始BudgetRun，run `loopfix-b-hy4-only-01`。全部作者、Research coverage／逐点、Prep规划／逐节及终审均只用精确 `workbuddy/hy4flash-free`；禁GLM／DeepSeek／auto／应用备用key／自动跨渠道fallback。移除GLM thinking／effort／32768覆盖，覆盖与语义审查沿原生16384，作者调用点原额度不变；不承诺更稳。当前get_goal实读active／updatedAt1796025182，正文已为全Hy4。旧B-live终态、unknown及全部旧Task／H8保留，不与新批次混算；本批已停稿：23请求全HTTP200，9条局部修订保存后第三次coverage输出JSON无效，尚无Research接受／课程；准确结果见第12节，不自动重派。

**2026-11-30 最新真实单批终态（续接优先）**：用户已明确“跑”并要求“继续”，唯一新B批次 `loopfix-b-hy4-glm-01` 已实际执行并停稿：Task `6ccdcec35e9c4e819f4241a0101886b1`／BudgetRun `bb1e10efc18d4d0986e9176cb0fa5e37`，仅1次GLM coverage应用请求，240秒期限到达后worker退出，未进入Hy4／Prep。账本active240.235363秒／usage未知；没有课程候选或ready_to_preview。relay先报Z.ai上游unexpected EOF，继而换另一配置凭据尝试，后被应用取消；应用禁备用key未覆盖relay池，属于需对齐的跨层策略差异。实际证据、最小修正取舍与保护见第11节及 `b-live/PROBLEM-REPORT.md`。本批不再重派／补额／新Task，A/B隔离验收不等于真实全链通过。旧Task／H8及unknown保持，目标未假标完成。

**2026-11-30 方案 B 隔离交付时的授权与结果（历史，后续见第11节）**：用户已明确回复“可以”，批准 B 实施与隔离验证，批准原文快照 SHA256 `00a5d73f743a69d32760b6dc852c3fafb70ad51253822537ccc14e0942deff66` 保存在 `retry-b/before/docs/Agent Harness审查重试资源政策方案B-2026-11-30.md`。本轮 B 已完成最小实现和 103 项定向隔离回归；新增生产行为与兼容、故障分类、静态结果及限制见第 10 节。此前“A 交付时 B 待决”的文字是历史，不再代表当前授权。当前不授权新真实 Task／Revision／BudgetRun 或付费批次；下一单批建议见第 10.6 节，未启动。整体真实出课链路仍未通过，不把离线机制通过当完成。

**2026-11-30 最新替换授权（续接优先）**：用户要求移除 DeepSeek，后续本任务不再请求 `workbuddy/deepseek-v4.1-flash`，也不自动 fallback。唯一运行角色：`workbuddy/hy4flash-free` 负责 Research 作者／工具／补证／修订及 Prep 规划／逐节；`zai/glm-5.3-flash` 负责 coverage 和逐点／规划／终审语义审查。GLM 显式 `thinking.type=enabled`、`output_config.effort=max`，测试专用输出上限 32768（原审查 16384），不再自动加倍。仅本次必要一个新政策隔离 Task、2700秒初始 BudgetRun；受控起点沿同一已批准 A 契约／冻结30点7源，原局部计数保留、旧收据不继承。旧 GLM 准备目录未派发，无真实结果；开始前进程核对无本批 worker。原 DeepSeek Task 和 H8 不修改。持久 goal 曾因工具只能改status而滞后，现已由协调窗口经受支持UI替换正文并恢复active；本端get_goal读回确认当前Hy4＋GLM及故障分类目标，updatedAt=1796016882。未修改Codex内部存储。本节取代下方历史策略文字，未修改 Codex 内部存储。


日期：2026-11-30。实施位置：`/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom`。

## 当前执行目标与最新授权（续接先读）

**目标状态更新**：协调窗口通过受支持 UI 保存正文并恢复目标，本端收口时 `get_goal` 实读 `status=active`、`updatedAt=1796021621`，objective 已包含 Hy4 作者＋GLM 思考审查、实际全链、故障分类和“用户已批准方案 B 实施与隔离验证”。API 仍只支持改 status，未改内部存储，也未以假完成换目标。A 已独立验收，B 离线实施结果见第 10 节；本切片不派付费 worker／新真实 Task／新 BudgetRun。


故障分类是当前目标的显式完成条件，复用现有报告而不增框架：(1) 本地输入／schema／状态／变量／解析／适配为代码或测试runner缺陷；种子多传terminal元数据及续作缺inputs明确属于测试runner，各自零模型证据已保存。(2) relay／供应商链路必须记录request ID、精确模型、HTTP、错误body、转发／usage可见性，不能仅凭502叫“网关不稳”。(3) HTTP成功但空正文、截断、引文／内容错误或推理资源约束属于模型行为／资源，relay自报耗满不等于上游usage事实。每次失败分开写预期／实际、复现、已有／缺少证据、排除解释和下一动作；同请求两轮无新证据停止重复付费。



**上一轮新增授权（历史，现由本节最新Hy4＋GLM分工覆盖）**：用户已在 WorkBuddy 对照受阻后明确要求精确 `zai/glm-5.3-flash` 思考模式测试，并允许本隔离测试 coverage 输出临时设为 32768；保持思考开启，官方推荐 effort=max。此条覆盖下文对所有 GLM／token 增额的旧禁令，仅此精确型号和测试专用输出额度例外。其余 GLM／auto／自动换模、全局 Magpie 配置、2700 秒／工具轮数扩额仍禁。旧 Task／unknown／收据不迁移，允许本次新模型验证必要的唯一新 Task 初始2700秒；不自动重建。首测同一30点／7源、完整契约、原prompt，记录模型＋token／思考政策多变量，响应只保存思考观察元数据，不保存内部内容。现行目标仍是真实循环链路、发现实现问题最小修复、设计冲突先上报；旧持久 goal 无法编辑的工具限制未改变。

用户经协调窗口最新明确要求：“让他更新一下目标，要求用真实的模型跑 循环链路发现问题就改问题，遇到与设计不否的上报”（“不否”按上下文指“不符”）。旧goal正文重注入曾造成授权误读；现以连续明确的真实模型／Hy4＋GLM替换授权和方案7.2／T12～T14为准，不把旧objective当作真人新的撤销授权。

当前目标：在既有隔离工作树完成 HARNESS-LOOP-FIX，以指定混元／GLM真实模型运行现有 Research→Prep 规划→逐节写作→终审→ready_to_preview 循环链路，验证质量反馈→局部修订→重审→接受／准确停稿；发现 LF1～LF4 已授权范围内的实现缺陷直接最小修复并复验，保留每次失败和诊断证据；交付 LF5 门槛对照样例、本次归属 diff／回退与机制证据。遇到需改变既定契约、预算、恢复、版本、Gate 或核心架构语义的设计冲突，先报告具体证据和推荐取舍，暂停依赖该决策的修改，继续无冲突工作。真实全链路未达到或被阻断时如实标明，不以 Mock 或测试数量代替完成。

边界：唯一写入树仍为上列隔离树；Research作者／工具／补证／修订和Prep规划／逐节只用`workbuddy/hy4flash-free`，coverage及逐点／规划／终审只用`zai/glm-5.3-flash`，经现有本地Magpie。GLM思考enabled／effort=max，32768仅本测试审查请求；DeepSeek／其他GLM／auto／跨渠道fallback／备用key自动切换禁用。不充值购买、不自动新预算／Task、不放宽Gate；2700秒、原阶段／工具／补审次数、owner／unknown／恢复边界保留。原H8 paused／失败不变；不触正式DB、知识库、课程或原热重载目录，不切活动版、不正式发布、提交、推送、合入或回拷。真实链路及故障分类已授权直接做，设计冲突先报告。

历史工具限制（已由UI更新解决正文滞后）：此前 `get_goal` 曾读回blocked及最初旧正文，`update_goal`仅支持status，不能从本端编辑objective或恢复active。后来协调窗口经受支持UI完成替换／Resume，本端读回新正文和active（见本节首部）。保留此过程供追溯，未改内部存储、未以假完成换目标。

状态：LF1～LF4 机制修正已实现，旧快照310项、语义请求工厂101项、A阶段279项＋1项及B阶段103项分别有对应源码和隔离证据，不相加冒充当前全库回归。最新Hy4＋GLM真实批次已结束：Research精准反馈→只改一条→真实重审→Store接受；五节规划已接受；首节candidate_saved，7supported／1partial／1unreviewed，余四节／终审／ready_to_preview未到，**整链未通过**。30真实模型请求（Hy4 3、GLM 27），活动1611.171135秒，余1088.828865秒；旧Prep同Revision共享补审3／3耗尽，原账本／unknown／候选／accepted不变。测试观察器事后修正不当作上游EOF已修复。B已批准并完成隔离机制验证；新政策不迁移旧Task，下一真实单批尚未授权和启动。原H8及历史失败不重分类，整体目标未完成。

## 1. 授权与接手

- 任务方案最初 242 行，SHA256 `78fd3fcb42dd57ecb2896cbbf656c2bfaf35cf5c0f6296b9573c7b33719af53d`。
- 用户随后明确要求实际模型及至少一条现有获批契约的实际出课回归。协调窗口修订方案为 263 行，SHA256 `9c72a8de370acb4a1c769a50dd53cef409afb6e00a4507fb8a1db57af2c5a621`；已完整回读 T12～T14、7.1/7.2、8/9 节。真实测试授权覆盖最初“无新增真实调用”的限制，其余预算、隔离、版本及发布边界保留。
- 原 H8 会话只读确认 idle，未发消息唤醒、未恢复其 paused goal。原 H8 7 fail／1 mechanical pass、143 请求／165.99 可观察 credits 和人工 0 的结果不重分类。
- 接手 git、HEAD、155 源码／测试哈希、1,286 个 H8 文件哈希与继承 diff：`.debug/harness-loop-fix-20261130/takeover.json`、`git-before.diff`。暂存为空，主线程为唯一源码写入者；另有明确只读审计，没有让 Agent 代签人工标签。
- 正式保护快照 2,689 项／2,186 文件；只读正式任务状态检查没有 running 任务。原目录热重载源、正式服务、知识库均未修改。

## 2. 实现边界

1. LF1：`_assemble_material()` 将所有非 supported 内容结论回到现有作者循环；反馈包含稳定 point ID、具体 verdict、原始原因及局部修正方向。unreviewed 保持 review_incomplete，候选待审，不重新生成作者。只有支持性全部合格才写完成稿／ready。
2. LF2：共享 `material_review_claims()` 从实际重建的证据生成送审输入，增加 URL、标题、正文 SHA256、quote_start/end。Research 使用独立 material scope／prompt 与 v2-source-bound 政策；共享 `_PROMPT` 及 Prep／发布提示保持原样。新候选拒绝旧输入／旧提示收据，旧记录不原地迁移，活动课程读取仍走既有确认和字节链。
3. LF3：上下文包含完整已批准 LearningContract、引用和 hash。覆盖请求实际消费 operations、pass_criteria、depth、evidence_requirements、applicability；契约模式逐必需要求返回 ID、covered/missing/needs_revision、原因和实际材料点 ID。遗漏、错版、未批准、未知点 ID 不能以 gaps=[] 放行。覆盖收据小型扩展为契约模式 v2，legacy 非契约模式保留 v1 形状。
4. LF4：来源／要点结构缺口进入原有 gap 阶段；保存有限来源候选摘要与抓取状态，避免压缩后只能猜 URL。已读来源全有要点但仍缺来源时，连续无进展不再撤掉原额度内可用的补源工具；有未保存的已读页时仍先收敛保存。定点语义问题下，无关要点改动不重置无进展计数。
   后续红测证明“5 个有效来源＋1 个无关已抓页＋已知未抓候选”仍会撤掉 fetch，因此补入仅限已知未抓候选的例外；原额度和末三轮保护不变。owner 注册检查点原来过滤掉新增 source_candidates，已在同一原检查点 envelope 中保留该可选字段并按 48 条／摘要 240 字校验；恢复不把候选当作已抓来源，不迁移旧策略检查点。
5. 保持 16＋8＋8 阶段上限、8 搜索／15 新抓取 attempt、末三轮保存、2700 秒、CAS/owner/epoch、unknown、取消及迟到边界。失败 attempt 照记，不新建自动预算、不降低 24／6 Gate。无新数据库实体、框架、依赖、总 Agent 或裁判 Agent；无额外“思考调用”。

覆盖 v2 的 decisions_hash 现在绑定可重建的 `{status, decision_count, requirement_decisions}`，schema 重算验证；reason／status／point_ids 或 blocked→passed 变化但未更新 hash 均拒绝。v1 保持原哈希语义。新规则 ID 为 `research-coverage-review-v2-contract-source-decisions`，response contract 为 `gaps-and-required-items-v2-bound-decisions`。旧 v2 收据不能冒充本次政策，原记录不改。此缺口不能表述为“已接受产物可无痕篡改”：既有 immutable stage report 已绑定完整 receipt／material_hash。

涉及 7 个生产模块：`agent/research.py`，`services/research_progress.py`、`evidence_review.py`、`harness_runtime.py`、`harness_reports.py`、`harness_research_checkpoint.py`，`schemas/harness_reports.py`。测试夹具同步当前收据形状；旧 provenance 测试原来允许 partial 完成的断言改为 supported 正常路径，partial 反例由实际循环新测试覆盖。

## 3. 已取得的隔离行为证据

证据根均为 `.debug/harness-loop-fix-20261130/`。复用原适用 offline_guard／runner，不扩建保护框架；导入应用前隔离 DATA_DIR、courses、traces、KB、TMP 和单独的 web_public_courses，真实 SDK 只准 MockTransport／登记 loopback。

| 证据 | 观察与结果 |
| --- | --- |
| lf1-red-01 | 原缺陷：实际 Research 保存 partial 完成稿，随后 Harness 通用 semantic_review 拒绝。保留红测。 |
| lf1-green-01 | 新测试误用不存在的 load_runtime_snapshot；保留测试失败，不归因生产。 |
| lf1-green-02 | 第 4 次真实循环作者动作收到稳定 ID／partial／具体缺限定条件原因，修正单条，重审后 accepted；其余 23 条保持。1 项通过。 |
| lf123-smoke-01 | 14 项初期相邻回归通过，234 临时 SQLite，14 SDK 替身，禁止操作 0。 |
| loop-behavior-01／02 | 扩展测试曾错误解析末三轮 JSON 后的附加提示，并误用启动返回字段；两处测试修正后继续验证。失败均保留，无下调生产验收。 |
| loop-adjacent-01 | 236 项通过；10,988 临时 SQLite、498 SDK 替身、9 登记真实临时 worker；禁止操作 0、执行期源码不变、正式保护 unchanged。 |
| runtime-boundaries-01 | 69 项通过，覆盖已闭合／未闭合 worker 恢复、累计预算／unknown、deadline／SSE 和既有发布政策；675 临时 SQLite、6 登记 worker、25 SDK 替身，禁止操作 0、正式保护 unchanged。 |
| coverage-input-fix-01 | 实际模型发现送审输入遗漏后，23 项聚焦回归通过；实际请求必须带现有 quote/source，改引文同时改变 input_hash/request_hash；1,677 临时 SQLite、182 SDK 替身，禁止操作 0。 |
| final-directed-01 | 当时生产快照 237 项通过，正式保护 unchanged；不能代替后续源码的验证。 |
| closure-red-01 | 逐项 reason／status／point_ids／伪改 passed 保留旧 hash 仍通过的四个反例；已知未抓候选被撤 fetch 的实际循环也失败。原红测保留。 |
| closure-green-01 | 收据绑定／已知候选补源与相邻回归 78 项通过；1,679 临时 SQLite、193 SDK 替身，禁止操作 0。随后规则 hash 改动和检查点修复以最终快照复验。 |
| source-resume-red-01 | owner 注册检查点实际恢复后 source_candidates 缺失，KeyError；临时 SQLite，无网络，原失败保留。 |
| closure-directed-01 | 当时冻结生产快照 310 项通过，0 失败／错误／跳过；12,614 临时 SQLite、559 SDK 替身、18 登记真实临时 worker，禁止操作 0；执行期间源码不变，正式保护 unchanged。 |

closure快照静态结果：`ruff-closure-01.log`（7 生产模块＋8 测试文件）通过；`mypy-closure-01.log`（7 生产模块 strict、follow-imports=silent）通过；`csl-types-closure-01.log` 通过。命令、耗时及退出码见 `closure-checks-01.json`。没有宣称全库 Ruff／mypy 或 840 项全量重新通过；本轮无对外 HTTP 字段变化，CSL 仍由原 schema 生成。

最新生产快照另有`hy4-glm-final-checks.json`：15文件Ruff、7生产模块strict mypy（follow-imports=silent）、CSL漂移均通过；`compile-hy4-glm-01.json`为15生产／测试文件无导入编译。上述均非全库静态或840全量声明。

以上为特定源码快照的机制证据，不等同课程质量、人审或学习效果。

## 4. 真实 WorkBuddy 独立批次

以下live01～03为历史批次当时的角色／限制，后续已由最新Hy4＋GLM政策替换。仅经现有 Magpie relay；当时Research／Prep／coverage 为 `workbuddy/deepseek-v4.1-flash`，语义审查为 `workbuddy/hy4flash-free`。备用 key 为空，客户端关闭 SDK 自动重试和重定向，固定 endpoint／model allowlist，不请求 auto／GLM／跨渠道 fallback。冻结来源仍本地回放，模型响应是真实请求。请求证据剔除 thinking/redacted_thinking；不保存思维链。已有 route/usage 用于核对请求和可观察 credits，不把历史余额 4500 当实时余额或消费目标。

### loopfix-a-full-01：真实输入缺陷，取消保留

沿用已获批 A 契约 `dcc8649bbc084fbe083f7ee939d71264ee390903aff3bec87ad3e0908b3d90aa` 和原冻结语料。独立 manifest `a8e3b27cf36d57711670b56268924a8fe7e53dfb30641bf8840b9eb696bc8019`，独立 Task `59628f0d8fcf436baa45171db67e5169`。

真实作者产出 30 点／8 来源，完整契约覆盖审查返回 7 项逐项决定。实际审查以“缺原文证据／来源类型”拒绝 claims-grounded。核对请求可见：虽已送完整契约，却只送 point.text／来源号，漏送已保存 quote 和 URL/title。另有失败归因可核对判例不足等实质缺口，不把全部拒绝归为误报。

修正前通过现有 `executor.cancel_harness_task()` 对本隔离 Task CAS 撤权后 SIGTERM，防止错误输入上反复付费；没有停止正式服务。状态 cancelled，exit=-15，7 模型 attempt，6 完成＋1 取消（relay 499）。已知 6 条 credits 合计 14.09，取消一条 credits 未知，**总费用未知**；ledger usage_complete=false，unknown／预占不清零。code_unchanged_during_case=true。未进入 Prep，T13 不通过。

报告：`live/runs/loopfix-a-full-01/evidence/case-report.json`、`input-defect-stop.json`、`coverage-001.json`。原报告不覆盖。

输入修正：coverage 的实际 point 记录及 input_hash 使用同一 builder，包含 quote、来源 URL/title；提示区分“契约给定边界”与“需要外部证据的事实”，不要求作者将来源字段抄进正文。规则标记 `research-coverage-review-v2-contract-source`。不改变目标或放宽语义结论。

### loopfix-a-full-02：覆盖服务 502，候选保留，未进入 Prep

新 manifest `4d5d746335da083ca70d8b00b4805a1e3a51bb34526bf00c7b16d51230750f78`，同一批准契约和冻结来源；独立 Task `5a9b059afa4b45acb1aa52062bc67765`、BudgetRun `77667bbef60f407f99555e084590cde3`。实际作者保存 24 点／8 来源。coverage 请求包含完整契约、quote 和来源，prompt 共 25,969 字符，max_tokens 仍为原有 16384。

2026-11-30 10:50:22（+08:00）以 exit=1／Task blocked 结束，Research retry_wait、Plan pending。6 次模型 attempt（5 完成＋1 失败），累计 active 141.940505 秒；失败请求 ID `b5ddd9597cae71d7c23da66bcedd8f73`，约 94.7 秒后 502。route 自报 empty reply／output spent on reasoning，建议提高 limit；这不是完整上游 usage 证明，本轮没有据此提高 token 或预算。已知 5 条 credits 合计 6.93，失败条缺 credits，**总费用未知**；usage_complete=false，unknown 原样保存。未进入 Prep，不算 T12／T13 通过。

证据：`live2/runs/loopfix-a-full-02/evidence/case-report.json`、`coverage-001.json`、原请求和日志。原 worker 已结束，生产代码在该运行中未变化。后来代码修正后，只读 `compatibility-closure-01.json` 记录剩余 2558.059495 秒、Research `inspect/research_checkpoint_policy_changed`；这是既有政策兼容守卫，不能在新源码下复用旧检查点。未改 hash、重绑定、清计数或补额。

### loopfix-a-full-03：仅 1 个新隔离 Task 的明确取舍

协调窗口已明确授权在新快照下**仅 1 个**新隔离验证 Task 使用原设计的 2700 秒初始 BudgetRun；不是旧 Task 补额，不恢复 H8，失败不自动再建 Task。沿用现有 runner／隔离和同一获批 A 契约、原冻结语料，不注入旧候选、旧审查、参考课程或人审答案。原始错误响应增加诊断留存；未替换模型输出或领域成功函数。

run `loopfix-a-full-03`，Task `c2ea77edf74f466d880b1cbad4990e1c`，BudgetRun `73e9c7d5853141ce9f25f1f1a9a25975`，初始 2700 秒；Research Attempt `94b746e2501b4114b3e7804fde77736c`。manifest SHA256 `6997a8d009b6172fada95515b02ffa55452f551857cde3e22351e56e1561d857`。入口 `live3/run_case.py`，源码／runner 快照、身份及隔离根见 `live3/runs/loopfix-a-full-03/evidence/run-start.json`；运行期生产源码／政策冻结。只到 ready_to_preview，不确认、不正式发布。结果以独立 case-report 为准，运行中不提前记通过。

实际结果：首稿 28 点／6 来源，真实 coverage 返回全部 7 项必需要求的决定，4 项 needs_revision；包括失败归因案例不足、状态职责表述及 g5p3／g6p3／g2p2 引文未覆盖扩展断言。作者随后抓取两个新冻结来源，尝试以稳定 ID 修订被点名 3 条，但首次使用未读取的 excerpt_id，第二次批次又含两条无效新引文，现有事务规则将整个修订批次拒绝。定向 read_snapshot 后最终新增两条有效定位证据。

精确检查点比较为 **原 28 条未改动、增加 2 条、删除 0、契约及原来源正文不变**，不是“旧断言已改正”。`real-feedback-trace-01.json` 保存稳定 ID、前后 owner 检查点引用及 SHA；不能因为数量增加而宣称内容修订完成。原尝试／拒绝结果可从 request-77360-009／010 的 tool_result 核对。

第 12 次模型调用对 30 点／7 来源重审，约 96.2 秒后 502；Task blocked、Research retry_wait、Plan pending，exit=1。初次 Attempt 12 模型请求／383.292114 活动秒，11 完成＋1 unknown；已知 credits 25.66，总费用未知。

### 同一 Task／BudgetRun 的一次显式补审

`compatibility-after-coverage-01.json` 实际读回 ready_to_continue、原预算剩余 2316.707886 秒；本次源码政策未变、根 phase 已闭合。按用户优先合法检查点的授权，通过现有 executor 显式继续同一 Task，不新建 Task／Revision／BudgetRun、不初始化 DB。Attempt `f9a1b8463446477cbcb7ecac83c1a114` 从注册的 8 页／30 点恢复，首个动作就是 coverage，没有重新运行作者；原局部轮数、抓取次数和 unknown 全保留。

补审仍约 100.9 秒后 502。原失败的 case-report 不覆盖；新增 `continue-01-start.json`／`continue-01-report.json` 及独立前缀请求／错误文件。两次 30 点重审的原始请求 SHA 均为 `1ab6f4fa14289e1fd4093b6c013e9aa0ee27e1381a230182259baef83a20daa8`，错误正文也相同。累计 **13 模型 attempt（11 完成／2 unknown）、484.311363 活动秒、剩余 2215.688637 秒**；已知 credits 下界仍 25.66，未知两条不作零，累计费用未知。两次运行源码前后不变；两个 owned worker 均结束，不停止正式服务。

本 Task 未调用 Hy4 点审，未进入 Prep、逐节、终审或 ready_to_preview。存在可读材料／检查点，**没有可用 CSL 课程预览候选**。真实观察仅证明完整契约→具体反馈→作者修订尝试／工具拒绝→补证→真实重审服务失败时准确待审；不能证明原质量问题已修好、语义通过或真人学会。


### loopfix-a-hy4-glm-01：最新模型替换、受控起点、唯一新政策 Task

在未派发的 `glm-compare/` 准备目录之外建立 `hy4-glm/`，旧准备物保留，未伪造旧GLM结果。新模型角色只允许混元作者／工具／Prep与GLM覆盖／语义审查，DeepSeek已从实际env、HTTP请求allowlist和角色policy移除。开始前ps未发现本批worker，无需撤销在途DeepSeek；旧正式服务未触碰。

实际源码增加 `_review_request_policy()`，默认仍返回16384；material收据规则和语义实际请求复用它。隔离测试adapter显式设32768／thinking enabled／effort max，coverage实际请求及绑定共用同一工厂；语义prompt只加政策标识、评分要求不变，以防新政策收据冒充旧政策。Research／Plan检查点均绑定adapter SHA；其他生产默认prompt、默认输出额度不变。没有修改全局Magpie配置。

冻结 manifest：`66dc2f3f927a8505fb32a44ba4b4032d6c101b251bbda67303b4fc8be1dac0cb`。同一原A批准契约／原冻结来源；受控登记原30点／7有效源／8抓取页，保留main10、search4、fetch8等原局部计数，不重做初始生成、不复制旧收据。新Task `2e0eac4a153d4ab993c36622355c63a4`、BudgetRun `7f9e244aa72e4784877ebfd2dbcb7f9e`初始2700秒。

测试runner第一次在seed完成传了白名单之外的provider_requests／semantic_result，被现有complete校验拒绝。seed检查点已登记；Attempt `133880ec99be49ada767a2ecabe0d9e6` failed，模型请求0，活动0.059573秒。`continue_seeded.py`第一次缺inputs，在派发调用前NameError、仍0模型。保留两份错误，再用显式F821检查后的 `continue_seeded_02.py` 从同Task／同BudgetRun合法恢复；不改旧checkpoint指纹，不清计数，不建第二Task。续作脚本和旧runner的hash均进入run-start，初始manifest不覆盖。

真实worker Attempt `3e4995e33e1142a6b0c02aaf218476ce`、PID10629已运行；第一请求实际model=`zai/glm-5.3-flash`、max_tokens32768、thinking enabled、effort max，原30092字符prompt，raw SHA=`4aa68fdd10d7e321d10d975d0e4866e968ebfe26e2723bf75ca2c1e3e0700e82`。首轮117.8秒返回完整7要求covered，逐点29supported／1unsupported；真实观察thinking块，未存正文。请求内容相同，模型＋输出／思考政策不同，不能宣称单变量对照或Magpie整体故障。

验证文件：`hy4-glm/sdk-wire-policy.json`、`hy4-glm/policy_preflight.py`（5 SDK离线请求，0真实调用）、`hy4-glm-semantic-factory-01.json`（101通过／3395临时SQLite／220 SDK替身／禁止操作0／正式保护unchanged）。实际证据在 `hy4-glm/runs/loopfix-a-hy4-glm-01/evidence/`。后续真实逐点反馈命中g4p1（稳定ID `point-90497d9428f84bc83c9a`）：保存引文未支持compaction／不耗尽上下文的强断言，判unsupported。混元实际编辑只收窄这一条为跨会话状态挑战；其余29条原样，0新增／删除，`real-feedback-diff-01.json`可复核。GLM第二次coverage233.4秒通过，重审只调用改动的一条14.9秒，最终30supported；实际Store／Gate接受Research，accepted_hash `e973146f7ad1f3df77179751525a78f971f3676b5d7d3196a02ba9254620afa4`。这证明真实内容问题→精确回填→局部修订→真实重审→接受；不是网关错误，也不代表课程整链已通过。混元Prep规划已实际开始（#13），仍待逐节／终审／待预览。

GLM首覆盖响应实际thinking块1、计数42070字符、text1964字符，input8713／output12101、end_turn。只留块／字符计数与usage，不保存思维链正文。此处仅观察到模型返回的thinking内容类型，不以模型目录能力声明替代真实观察。原30点prompt保持30092字符，模型及token／思考政策共同改变，不能单变量归因。

## 5. LF5、原 H8 负例与未覆盖项

具体政策对照及 24 条定义性规则、单教材／六 URL 缺操作反例、goal_check 与答案见 `Agent Harness循环质量门槛对照样例-2026-11-30.md`。全部人工格均未填写；本轮不实施数量政策变更。

只读核对发现原 H8 A 契约确有停止职责（operation explain-boundary、criterion boundary）；但 manifest 中更强的绝对句不能自动新增为产品要求。缺源包仍有模型选择下一步／用户中断等不同语境，不能用删一页或关键词扫描证明全库缺证。原负例 blocked 不等于准确命中，保留原失败及人工待审。

H0 正式数据库历史指纹差异仍未归因。原 H8 暂停时的匿名包、最终保护复核和文档收口不是本轮已完成事项。新机制或真实模型输出不能证明真人学会，仍需具名审阅及独立作答／迁移任务。

## 6. 归属和回退

本轮不提交、不推送、不合入、不回拷原目录。回退仅按接手 before 字节与本轮逐段 diff 撤销自己的差异，先核对当前 hash／后续编辑；禁止整文件 restore/reset。新测试、方案样例可独立移出，但失败、账本和原 H8 证据保留。新收据不能冒充旧政策通过凭据。

本次归属输出 `implementation-attribution.json`：11个生产Python模块、8个测试文件、1份OpenAPI生成的HTTP类型、隔离树AGENTS共21个文件；另加本实施记录、LF5样例及经授权的方案最新模型／A范围说明，共24个交付文件。`implementation-only.patch` 包含前21个，`lf-fix.patch` 包含全部24个，以接手 before 字节或明确新增文件为左侧，仅含本轮差异；所有有接手哈希的 baseline 均核对一致。两份 patch 的 `git apply --reverse --check` 均通过，仅检查、未执行回退。正式恢复前先重核文件当前 SHA 和后续变更，再逐段撤销本轮 patch，保留 H5～H8 和其他写入者内容。方案diff以协调窗口已核验的9c72版本为基线，包含本窗口后加的GLM／Hy4最新授权和A范围说明；协调窗口此前的真实模型验收条款不归成本轮新增。

编译：`compile-closure-01.json`，15 个生产／测试文件均通过，无应用导入／字节码写入。原 H8 接手的全部 1,286 个文件逐字节哈希未变，见 `h8-preservation-closure-01.json`；这不代做原 H8 缺失的匿名包、人审及历史 H0 归因。

精确生产／政策哈希在 `policy-closure-01.json`：coverage rules `3ed2de7b6411fd8adfa64a5355f6346a74ba395bf70c57ef8da8b7d812c9abf8`；material prompt `c7916d6f1f25f33537da93644b82dbc8d4d6364cce4258ac239e29dac020609c`、rules `fa73b3d68add334a9211835efb995a5be699e40af263651d55e34513e1752dd2`；Research checkpoint policy `fa2d4200d41d5e2576394f23f841ab824ddf6f13439ef37196aaa7ddfd0522ee`。Prep／发布共享 prompt 仍为 `f99e6ed8f2417bac663060018df27b4828c4df443ea1c127dcd2628ac80bb3d3`。新运行快照见 live3 的 run-start／case-report；文档与证据哈希汇总见 `delivery-manifest.json`，不因有 manifest 而宣称全部退出条件满足。

真实运行及同预算补审结束后的 `protected-final-01.json` 复核正式保护 unchanged；`h8-preservation-final-01.json` 确认原 H8 1,286 文件全部未变。接手 155 文件清单中，本轮归属之外新增变化为 0；暂存仍为空，无提交／推送。上述都是相对本次接手快照，不能替代 H0 的历史指纹归因。

接手后复验：使用现有虚拟环境与证据根的 `run_guarded_tests.py`，完整命令已保存 `closure-checks-01.json`，先在此隔离树查看该文件再执行。每次复验选择未用过的 label，保留旧红测／日志；不要直接运行未隔离的全库测试。当前不需要安装依赖、数据迁移、改部署配置或重启正式服务。回退前使用同文件中的 SHA 清单和 patch reverse check 确认，不把测试记录或运行数据回滚掉。

## 7. T1～T14 证据矩阵

| 项目 | 当前证明范围及证据 | 限制 |
| --- | --- | --- |
| T1 | actual loop＋SDK MockTransport 的 partial→稳定 ID／原原因回填→只改一条→真实函数重审→Store accepted；不修则原主阶段结束带问题停止。`test_research_feedback_loop`、lf1-red/green、closure-directed。 | 替身领域判断不代表真实语义正确；真实结果另列。 |
| T2 | partial／uncertain／unsupported 不 ready；503 审查保留 pending_review，按现有共享审查补试池结束，不重跑作者。 | 没有扩大补试；服务失败的 unknown 不伪零。 |
| T3 | 修订后其余 23 条保持；契约不改。worker recovery／active 回归保留 accepted 小节及旧活动版。 | 不能据此推断真实教材质量。 |
| T4 | SDK 捕获的实际 coverage 请求完整契约／required ID；遗漏、未批准、错 version／hash 在调用前拒绝。真实 live3 coverage-001 也逐项回应 7 要求。 | 实际逐项回应仍须核对推断是否恰当。 |
| T5 | source URL/title/SHA/quote offsets 实际送审；元数据改动及旧 review input／prompt 不可重用；v2 决定改动未更新 hash 拒绝；旧活动版读取相邻回归通过。 | URL／标题不是内容支持的替代；旧 stage report 的完整绑定从未被移除。 |
| T6 | 5 来源进入原 gap reserve；无关已抓页＋已知未抓候选仍可主阶段 fetch；只回读不消缺口；末三轮／9 次主抓取限制保持。 | 候选可尝试不等于可作证据。 |
| T7 | incremental／local_budget／checkpoint_recovery／worker_budget 覆盖 16＋8＋8、attempt、unknown、同预算累计、显式新预算不清局部计数；source_candidates 同 owner 检查点恢复。 | 本任务不校准或增加调用／usage 总上限。 |
| T8 | runtime、worker recovery、deadline／SSE、API actual worker 覆盖 cancel／owner／迟到／未闭合 phase inspect；旧策略检查点被实际恢复计划拒绝。 | 不承诺任意时点自动恢复。 |
| T9 | 1,286 个原 H8 文件哈希保持；原 143 请求／165.99 credits、7 fail／1 mechanical pass、人审 0 不重分类。 | 原 H8 自己未完成的收口仍未完成。 |
| T10 | 实际 HTTP scope 冲突 422／零新 Task 与模型；缺要求／错 point ID／假 hash 在准入拒绝。 | 原 H8 缺源包不因 blocked 改判命中，人审及等价证据核对不足仍未通过。 |
| T11 | A当前生产快照279项定向回归＋补充child attach漂移1项通过，精确projection／预检／HTTP／恢复详见第9节；closure旧快照310项；新增语义工厂后101项相邻隔离回归通过，3395临时SQLite／220 SDK替身／禁止0。新工厂5个实际SDK序列化检查通过；观察器空体红绿及有效thinking fixture验证，均0真实调用。定向静态／CSL证据另列。 | 不是当前全量310／840或全库静态全绿声明。 |
| T12 | 新hy4-glm批次：GLM29supported／1unsupported→混元只改稳定ID一条／其余29不变→GLM覆盖复审及一条语义重审→30supported→实际Store Research accepted。coverage实际含完整契约／quote／source。证据point-review-001/002-output、real-feedback-diff-01、Stage report及Store。旧live3失败保持。 | 真实unsupported内容修订闭环已证明；partial／uncertain的机制仍为隔离替身证据。不冒称真人教学效果。 |
| T13 | 新Hy4＋GLM实际Research accepted、五节Plan accepted、首节candidate_saved；首节7supported／1partial／1unreviewed，精确停为review_unavailable。其余四节、终审与preview未到。 | **未通过**；有原字节首节候选供查看，没有完整课程／待预览候选，不发布。 |
| T14 | LF5 给出完整单教材与 6 来源／24 条原文的缺操作反例；原 H8 负例不足不掩盖。真实缺证结果以具体契约／quote 核对。 | 定义性 LF5 样例未获人工真值；没有另开负例 Task；不能把一般 blocked 判真阳性。 |

## 8. 当前真实阻塞的问题报告与待决范围

### 8.1 本轮实际终态与保护

最新Task `2e0eac4a153d4ab993c36622355c63a4`／BudgetRun `7f9e244aa72e4784877ebfd2dbcb7f9e` blocked，worker10629 exit1且已回收；未再派worker或新Task。Research accepted哈希 `e973146f7ad1f3df77179751525a78f971f3676b5d7d3196a02ba9254620afa4`，Plan accepted哈希 `310aae589141c4213a9ed8d5a953dc3147a9a0c4ddb4e61a32a3b091814543dc`。首节候选哈希 `508d111b519a349c7a4d86e5eed61b16d84621a4f49979a3213a49a7c5beca52`，原字节副本 `hy4-glm/runs/loopfix-a-hy4-glm-01/private-candidates/section-s1.candidate.json`；只含首节9块，绝非整课或发布版。原生结构／来源／证据分配／考核约定／deadline六项Gate均通过，语义仍阻断。其余4节、终审、待预览未到，真人教学效果未验证。

完整原始结果 `evidence/case-report.json`，`code_unchanged_during_case=true`。原H8的1286文件hash保持，正式保护重新用正确原目录基线核对unchanged；最初保护CLI误用隔离树根造成的验证错误单独保存，不伪称正式路径曾被改动。

### 8.2 代码／测试runner缺陷

- seed在`complete`传provider_requests／semantic_result等不允许字段，预期登记后正常停，实际ValueError；原守卫正确。保留seed检查点和失败Attempt，0模型、活动0.059573秒；同Task／同BudgetRun继续，未删失败或重建。
- 第一续作脚本缺inputs，实际在派发前NameError，0模型；保留错误，用补齐上下文且经F821检查的`continue_seeded_02.py`实际派发。两者是测试runner，不是模型或Gate缺陷。
- 旧测试响应观察器对HTTP成功体直接`.json()`，空／非JSON体会被SDK包装为APIConnectionError／JSONDecodeError，混淆传输与解析。`observer-red-01.json`用真实SDK+MockTransport空体复现；worker结束后最小修正：非JSON只保存HTTP／长度／hash等元数据，交SDK正常解析；有效响应只保存final_text和thinking计数／usage，不保存思维链。`observer-green-01.json`确认错误现在来自SDK解析而非hook的连接包装，并保存空体诊断；`observer-green-valid-01.json`确认正常响应不变且合成思维sentinel未泄露。均0真实调用。不能据此宣称原上游空体来源已查明，原第16调用的原始体仍缺。

### 8.3 relay／供应商链路证据

Plan首轮4批有两批HTTP502，原始body均为 `Z.ai: Post https://api.z.ai/api/anthropic/v1/messages: EOF`（原文含JSON转义）。请求SHA `fe1aeaa79ccbb03b33b6cb364aac628ed58fd8ae67058f1d24c00e66cd0beaa9`、`5d51703ba467704dca57c27f4d93ab84fec756386fd78219fa0f62fc4e5cd0f9`；relay route IDs1796009303656／3659，无request-id及可用上游usage。证明relay报告上游POST连接结束，不是应用拿到完整JSON后Gate拒绝；尚不能断言Magpie整体网络不稳定或确定Z.ai内部根因。另一次route1796009303658自报HTTP200、in/out0、无response_id/down_bytes，与观察器JSONDecodeError相符，但实际body未保存，不能把relay0填成完整模型usage0。这3次unknown保留，随后按原共享3次池补审成功，Plan最终接受。

旧DeepSeek两次empty-reply／reasoning耗尽只有relay自报；本次GLM首coverage成功的模型＋token／思考政策同时变化，不是单变量实验，也不反证旧失败或证明唯一根因。

### 8.4 模型内容、输出格式与局部资源

首节block8为未标注exemplary的日志／排障建议；GLM判partial，指出核心定义有据但这些建议未由引文支撑，推荐删除或明确为自拟建议。此为模型内容审查信号，不冒充人工真值，也未修改冻结Plan／手工改候选绕过作者。

block9（goal_check应用题与pass_rule）实际调用#30返回HTTP成功、end_turn，text418字符，input4463／output1674，thinking块1／6327字符计数；不是max_tokens截断、未耗尽32768。`parse_json_reply`记录invalid_json；原观察器未保留该最终文本，因此具体格式错误还是解析边界缺陷**未定**，不能空口修解析器、宣称有效JSON被拒绝或归因网关。原始claim／policy／usage／hash均保留，修正后的观察器会留最终文本，过去的缺失不补造。

原Prep局部预算在同Revision跨Plan／逐节／终审共享`review_retries=3`；Plan上述3个失败已经用满3／3。总2700秒还余1088.828865秒，不能据此认为审查次数也有余量。只读恢复计划`post-run-recovery-plan-01.json`仍给首节review_only／ready_to_continue，但不会增加局部额度。`retry-quota-repro-01.json`复制真实预算和真实不完整收据，调用实际`review_claims`，0供应商调用就返回budget_exhausted、block9待审；原预算字节及计数未改。新BudgetRun也不清同Revision局部次数，所以单纯加时间或重开Attempt不能合法完成。

### 8.5 推荐与备选、当前停止边界

推荐先保留本次未通过与原配额，单独对齐GLM结构化输出／解析诊断政策及服务失败如何分配全链有限补审。需明确是否改变继承的Prep局部资源实现政策“同Revision所有阶段共享3次”、总次数边界及新政策下候选／收据兼容办法，再决定后续明确授权批次。不能为了通过把缺失审查当supported，不能退回DeepSeek，不能清掉本次3次、给旧Task多建预算或另开Task跳过结论。仅增加token也没有当前block9的截断证据支持。

备选保持原政策，将本次作为准确停稿的失败链路交付，待服务／格式条件明确后另行决定；不要求用户现在放宽内容Gate。代码／观察器可修部分已经修复并离线验证；设计／资源取舍依赖分支停止，目标不假标complete，也未擅自pause用户goal。

30次真实请求=Hy4作者3＋GLM审查27，27个SDK finished＋3 failed／unknown，active1611.171135秒；全部27个GLM请求实际payload都显式thinking enabled／effort max／32768，24个完整响应观察thinking，其余3个不可观测。按agent=Anthropic、精确model/req、运行时间和唯一usage对排除其他窗口web_search后，relay恰有30条，可唯一对应27条完成usage；粗窗口原case-report中的32 route rows不能当本任务费用。`usage-attribution-01.json`保存安全元数据，Hy4可观察credits合计0，Z.ai无可见账单金额，**总货币费用未知**，ledger usage_complete=false未填零。

精确当前角色／请求／检查点政策、原运行observer hash及事后诊断修复hash见`evidence/policy-active-01.json`。旧冻结manifest66dc不改，原observer已另存`observer-before/frozen_replay.py`；事后诊断修复不伪报发生在运行前或改变旧收据。前两次终态回传因协调窗口Compact未送达，保留`evidence/coordination-undelivered-01.json`；第三次完整终态／决策报告已由工具返回精确threadId确认送达，另记`evidence/coordination-final-delivered-01.json`。

## 9. 方案A：动作级恢复资源预检与指纹（机制已验证，真实全链未完成）

### 9.1 已对齐的范围与政策来源

协调窗口明确授权A及Prep纯请求组装提取：在现有恢复计划／CAS认领／child attach入口检查当前具体下一动作的资源，把必要输入和局部预算身份／字节状态纳入计划。独立Prep循环、精选TOOLS、messages／tool_result、上下文、终止、模型、Gate、所有额度及恢复语义不变；不调用run_prep／工具／模型取得projection，不增加dry_run分支或实体。本切片没有真实供应商调用，也没有给真实Task新建BudgetRun或重置3／3。隔离回归中的临时SQLite、SDK MockTransport及受登记fixture子进程单独计数。

三次补审是**继承的Prep局部资源实现政策**，不是统一设计规定的全链总上限。溯源：`备课Harness修复实施与验证-2026-11-26.md`第35／37行、恢复指南第192／202行记录原局部额度；H5接线记录第48行将原账本绑定Task／Revision且Attempt／新BudgetRun不清零。统一设计§4.5第167行要求逻辑与传输计数分开，第169行明确不可把Prep本地数值宣称全链上限，并须保留终审资源。保留此证据和原3／3；方案B的分配、迁移及后续真实复验仍待真人取舍。

`ready_to_continue`只表示按当前已知状态／策略／资源至少存在一个具体下一请求或离线操作可认领／派发，不保证整个随机Agent循环、阶段或远端成功。未生成正文的后续审查输入不可预知，不声称其资源已精确投影。作者恰好够的边界例只证明首个作者请求可发，之后审查仍可能合法停稿；不是整课资源充分的承诺。无法无副作用确定下一请求时给`inspect/local_author_request_unavailable`。

### 9.2 最小实现及接线

- `core/call_budget.py`复用原路径`harness-prep-local-v1`；原请求UTF-8 JSON字节数＋max_tokens算法提取为`model_request_units()`，actual attempt及只读预检共用；`remaining()`只读原logical／attempt／单位／补审余量，终审使用原保留额度。单位不是供应商实际token或账单。
- `evidence_review.py`提取既有缓存与分批规则，实际review和资源需求共用。完整凭据重放需求为0，不因3／3或普通调用耗尽误挡；历史不完整审查的补审需求准确消耗继承池。
- `agent/prep.py`只提取prompt／工具schema／消息到既有请求字典的纯组装点。真实drive与`project_harness_author_request()`共用；不运行循环／工具求投影。提取时误移的`@observed("prep")`曾使投影写trace，红测保留，已移回真实run_prep（`@budgeted()`保持原叠放关系）。
- `harness_runtime.py`检查当前候选、完整凭据、冻结Plan／材料、具体请求及资源；根与逐项响应同时提供`local_budget`／`local_resources`。首节补审耗尽准确`blocked/local_review_retry_exhausted`，合法独立项仍能按原顺序执行；没有合法项时根blocked给local原因。默认executor复用原选择函数跳过受阻项，没有新调度器。
- 预算字节／身份、确切请求hash及必要原保留需求参与plan hash；认领时持原artifact_lock到SQLite CAS并复核，child attach再查预算和所选请求。漂移不能靠旧计划认领／执行。没有改变owner、取消、unknown或旧凭据。
- `harness_plan_checkpoint.py`只提取既有“显式授权新BudgetRun后释放旧全局stop”的纯状态投影，真实初始化和预检共用；不改变elapsed／unknown／本地计数／授权条件。此处是修正预检漏投影，未给当前真实任务添加资源。
- 相邻实际HTTP测试发现schema遗漏，已同步`schemas/jobs.py`，并从隔离导出的生产OpenAPI生成`api.gen.ts`（仅增加两字段）。逐项`local_resources`统一为null或对象，保证浏览器JSON往返与计划hash一致；没有手写跨语言类型。

### 9.3 红绿、实际失败副本与边界

| 证据 | 具体行为及结果 |
| --- | --- |
| recovery-a-red-01 | 原首节补审3／3仍可认领及局部预算漂移未改变计划的两个红测，保留。 |
| recovery-a-author-bound-probe-01 | 原最小估算40960判可继续，实际可用41060仍因请求输入字节超额而0供应商停稿；这是成功复现缺陷，不是产品通过。 |
| recovery-a-projection-green-02 | 24项仅1项失败：纯projection写trace；完整红测及日志保留。 |
| recovery-a-projection-green-03 | 24项通过；Plan／逐节的model、messages、tools、max_tokens及已有字段与实际SDK捕获一致；collector既有stream=True在本地预占后添加，单独断言。投影前后所有文件hash相等；41060精确拒绝且0新Attempt／0供应商，实际算法恰够／差1边界通过。 |
| recovery-a-adjacent-01 | 218项中1失败／7错误：HTTP schema未同步，以及新BudgetRun的既有stop释放未进入projection；准确归类本次实现遗漏，均已修复，没有改变旧测试预期。 |
| recovery-a-http-budget-green-01 | 上述两个实际入口11项通过，包括HTTP／浏览器JSON往返及显式增时不清unknown／局部计数；只在临时fixture发生。 |
| recovery-a-final-directed-01 | 当前生产快照279项定向／相邻回归全通过，14640临时SQLite、614 SDK替身、23登记隔离fixture子进程；禁止操作0、执行期源码不变、正式保护unchanged。不是840全量或真实供应商通过声明。 |
| recovery-a-child-drift-01 | 补充实际Store认领／PID绑定后的child attach入口反例：预算漂移立即拒绝，owner／Attempt未再改变，0新增provider／child。只增测试，生产快照与279项一致。 |
| recovery_a_real_fixture | 复制真实失败SQLite、预算和ledger，原产物／Plan绝对审查路径只读；实际恢复＋claim证明首节精确补审耗尽、其他独立项可选；unknown预占改变使旧计划失效。逐文件前后hash确认原run data不变，未改旧凭据迁就测试。 |

`test_harness_vertical`还覆盖：local logical／attempt／unknown单位不足分别给精确local原因，直接claim及默认executor均在spawn／供应商前拒绝；首节blocked不阻止合法新首审；完整收据在调用／补审耗尽时离线接受；终审可用原保留12次；预算在preview后、claim锁窗口、claim后attach三个边界漂移都拒绝。未伪称预测未知未来工具／修订。

### 9.4 检查、复验与交付边界

`recovery-a/checks-final-01.json`记录11个生产模块strict mypy、19个Python文件内存编译、Ruff、TS `tsc -b --noEmit`、web lint／CSL漂移及diff check均通过；web有9条存量warning，未作无关修正。补充child测试后的测试文件Ruff／编译另记`checks-supplement-02.json`。无需装依赖、迁移、改部署配置或重启正式服务。

复验使用现有虚拟环境和守卫（在隔离树执行、选未使用label）：`apps/api/.venv/bin/python -B .debug/harness-loop-fix-20261130/run_guarded_tests.py --label <新标签> test_harness_vertical recovery_a_input_probe recovery_a_real_fixture`。完整279项命令在同名报告，静态命令在checks-final。禁止直接跑未隔离全库。A接手before、全部中间失败、预算probe和旧投影反例都保留，不能把diagnostic successful误作准入通过。

本次A前的8份交付／builder文件已归档`recovery-a/pre-a-delivery/`。当前源码与策略hash见`recovery-a/policy-current-01.json`、`implementation-attribution.json`和`delivery-manifest.json`；编译／正式保护／H8复核在`recovery-a/*-current-02.json`。两份逐段patch仍只撤本任务差异，须先核对当前hash及后续编辑，再`git apply --reverse --check`；这里只检查，不执行回退。新增生成类型的接手基线用HEAD＋原git-before.diff精确重建并核对，见frontend-baseline-proof-02；不丢继承修改。

当前A机制已收口，但当前源码／检查点policy与原真实批次不同，不能将新收据回填旧Task或隐改旧指纹以继续；旧accepted字节／原3／3／unknown／原H8均保留。B仍待确认，没有新增真实请求／Task／BudgetRun；原真实候选仍是首节，其他四节、终审、ready_to_preview和真人学习效果未验证，整体目标保持active且未完成。

## 10. 方案 B：分类补试与显式兼容（隔离机制通过，真实全链未通过）

### 10.1 批准、目标及循环边界

2026-11-30 用户明确回复“可以”，批准同 logical 安全连接补试最多一次（合计最多 2 attempts）、Prep 格式修复总 3／非终审最多 2／终审可用实际剩余，以及内容问题回原作者有限修订。批准原文完整快照与 SHA 见本记录首部。协调窗口确认 canonical 路径不变，以新 Revision manifest 和预算显式 B 标记选择新规则；旧无标记保持旧规则和字节，不迁移。这是本次最小兼容方案，不是仍待批准的设计。

学习区的已对齐边界：Research／Prep／Tutor 独立循环及原节拍不变；精选 TOOLS、messages／tool_result、上下文、作者修订上限和终止条件不变。只在已有请求／审查／账本边界区分有限补救，`agent/prep.py` 一行从同源 `remaining()` 读取补审余量。没有新增总 Agent、裁判、依赖、实体或 dry_run 循环；不保存思维链。Research 没有 Prep CallBudget，继续原循环和额度，不因 B 增加其补试。

本轮只做实现和隔离验收，没有新增真实供应商调用／Task／Revision／BudgetRun，没有派付费 worker。临时 Store、SDK MockTransport 和登记 fixture 子进程只是离线验收；不能写成真实出课成功。

### 10.2 实际接线与兼容身份

| 模块 | 本次最小变化 |
| --- | --- |
| `core/call_budget.py` | canonical `_PREP_LOCAL_POLICY=harness-prep-local-v1` 保持；新增显式 `review_retry_policy=prep-review-retries-v2`、格式总／非终审计数。纯 `review_admission()` 与实际 `review_logical()` 共用身份／分类／配额；request hash、review stage、WorkItem 绑定同一逻辑请求。原 100 logical／112 attempts／400万单位及终审 12／16／40万保留不变。 |
| `core/llm.py` | 实际 SDK boundary 同 logical 最多 2 attempts；第一失败已闭合且有安全暂时传输证据才补一次，复用 shared ledger logical。停稿标记阻止作者外层再补第三次；B 不走备用 key fallback。记录原错误与分类，不把 HTTP 状态代替原因。 |
| `services/evidence_review.py` | B 仅在已标记 Prep budget 生效；审查内队列只修复格式，内容 verdict 原样回作者。实际请求与预检共用组装／缓存／分批／资源判断；收据绑定 retry policy 与 WorkItem。保留最终文本、格式反馈、logical／request hash 和必要响应元数据，不留 thinking 正文；max_tokens 即使片段像有效 items 也不接受。 |
| `core/harness_store.py` | 未来明确授权的新 Task／Revision manifest 显式写 B 标记；旧 manifest 不重写。已确认活动产物验证同时支持确切 legacy／B 形状。未新增表或迁移。 |
| `services/harness_runtime.py` | A 预检使用同源 B admission／余量，并将 marker 和预算字节纳入原计划指纹；claim／child 原守卫继续。进入实际 execution 再核对当前 Revision／所选项政策。旧标记缺失不会 default 成 B。 |
| `services/harness_plan_checkpoint.py` | 检查点 source policy 增加 `core/call_budget.py` 指纹；源码／政策变化不能硬续旧作者状态。原 accepted 产物读取与完整凭据离线接受不因作者 checkpoint 失配而被重写。 |
| `agent/prep.py` | 仅将 legacy counter 直接相减替换为 `budget.remaining()["review_retries"]`；原请求组装／工具／上下文／循环与内容修订不改。 |

新收据兼容检查包含模型／prompt、retry policy、WorkItem 和逐 claim hash。原 partial 合法保留，作者收窄后只重审变化项；同一课终审和逐节即使 payload 相同，也不能误用不同 WorkItem 的失败历史。完整旧活动凭据仍沿旧读取链；新 B 收据不回填旧 Task。CallBudget、manifest 或执行 context 一侧缺标记／不匹配，准确拒绝而不另换 budget 路径。旧 `review_retries=3/3` 字节没有转成新格式池的 0。

shared ledger 新 attempt 记当前 `parent_phase_id`，用于同一 logical 跨恢复复用时将真实 request time 归到当前 phase，避免被再次算作未归属时间。旧无该字段的记录按原逻辑读取；没有退款、清空 unknown 或改总 deadline。

### 10.3 红绿证据与问题分类

以下路径均相对 `.debug/harness-loop-fix-20261130/`，所有中间失败保留。

| 证据 | 预期／实际与结论 |
| --- | --- |
| `retry-b-red-01.json` | 4 项、3 个预期红测：旧 EOF 发 4 次、格式发 4 次、鉴权发 5 次。由实际 SDK MockTransport／现有 review 入口复现，不是 mock 领域成功函数。 |
| `retry-b-adjacent-01.json` | 38 项有 2 integration errors；本次代码误用不存在的 `get_revision()`，改用现有 `get_current_revision()`，不归因模型或网关。 |
| `retry-b-green-02.json` | 49 项中一条旧 startup 夹具断言失败；其余行为记录保留，不宣称该批全绿。 |
| `retry-b-integration-01.json` | 23 项有 2 final 错误：相同 payload 的不同 WorkItem 被当作旧请求。补 WorkItem 身份绑定后 `retry-b-integration-02.json` 23 项全过。 |
| `retry-b-directed-01.json` | 82 项有一处 fixture 在 B Revision 下初始化 legacy budget；修为显式读取 manifest，不放宽生产 mismatch 守卫。 |
| `retry-b-final-directed-01.json` | 103 项全过，failures／errors／skipped 均空；12,070 临时 SQLite／617 SDK替身／15 登记隔离fixture进程，禁止操作0，执行期源码不变、正式保护unchanged。`retry-b/final-run-wrapper-01.json` 另封存新增测试文件等9文件的前后hash。 |
| `retry-b/checks-final-01.json` → `checks-closeout-02.json` | 首次 strict mypy 一处字典可空 WorkItem ID 类型推断失败，补 `dict[str, Any]` 注解后7模块strict通过。103项后只有该注解变化；去注解字节hash等于原已测hash，未借机改行为或无变化重跑整批。 |
| `retry-b-baseline-startup-04.json` | 1项溯源probe通过：取封存pre-B A资源函数＋legacy manifest运行原旧startup用例，缺少登记的Plan资源checkpoint仍是`local_review_inputs_invalid`／0!=3。probe自身捕获实际snapshot原因，不依赖临时断言文案。 |

`retry-b-baseline-startup-01/02/03` 也保留：第一版probe混用B manifest与旧函数；第二版成功但依赖后来撤回的临时诊断断言；第三次命令只给模块名，unittest额外收集其导入的5条旧startup测试，包含同一预期存量失败。最终04仅选`baseline_startup_probe.BaselineStartupProbe`，1项successful，60临时SQLite、0provider、0worker。没有修改原startup断言或生产准入来凑绿；其当前hash与B接手相同。这条存量夹具不在A279中，不宣称所有startup／全库测试通过。

### 10.4 可验证行为矩阵与故障边界

新增 `test_prep_review_retry_policy.py` 21项，配合实际垂直／恢复／HTTP相邻入口验证：

- EOF／明确SDK TransportError：同 logical 首次失败后最多一个补试，第二次失败停；resume 不发第三次，原 unknown／预占保留。闭合第一失败可在恢复后沿同 logical 仅发第二次；未闭合 started 请求阻断。内外层共用上限，实际Prep作者入口也不发外层第三次。
- 格式：HTTP成功无效JSON／缺失项只消耗格式池；非终审2次后停，终审余1，未用时终审可用全部3。线程争用／reload不增池；资源不足先拒绝，不白扣格式次数。
- 内容：合法partial只返回作者，不把内容反复丢给审查者改判；收窄变化项重审，兼容未变项复用。B专项是隔离行为证据；真实“unsupported→作者只改一条→重审30supported”来自原Hy4＋GLM批次，不伪称B已真实验证。
- 分类：鉴权／配置不重试；未分类502停为service_unclassified；relay自报empty-reply／reasoning耗尽为output_resource且明确不是已验证usage；本地观察器TypeError为code；max_tokens截断不进入格式补试或接受不完整结论。正向传输判断使用已出现的EOF／连接异常等证据，不将所有5xx混作网络。
- A相邻：真实Store／恢复／claim入口使格式耗尽首节准确blocked，合法独立项可执行，预算状态漂移使旧计划失效；完整收据离线接受及终审首审保留；相邻worker recovery维持owner／deadline／unknown和child漂移拒绝。保持projection同源／无副作用及API严格schema；本轮HTTP字段未变，无需新增生成类型。

本轮没有新真实网络／供应商失败可用于定位线上根因。旧两个Z.ai上游EOF仍是relay报告证据，旧block9最终文本缺失仍未定；B测试不能反证旧网关／模型问题已解决，也不能以“又多几个兼容分支”代替诊断。

### 10.5 静态、差异、复验及回退

`retry-b/checks-closeout-02.json`记录：7生产模块strict mypy exit0；Ruff覆盖除Store外6生产模块＋2测试exit0；9个Python文件内存编译成功；git diff --check exit0。Store只有接手前同一条E501（103>100，行1565移至1578），baseline/current诊断一致，不作无关格式化。HTTP `schemas/jobs.py` 与 `api.gen.ts` 均和B接手hash一致；B没有API schema／CSL／前端变更，未重跑无变化前端构建。部署入口、依赖、全局配置无变化，不需安装、迁移或重启服务。

B归属共7生产模块、2测试文件及本记录／B方案／AGENTS三份文档。`test_harness_startup.py`未改。逐文件基线／当前SHA、函数／规则SHA、保留的失败／日志／观察产物见 `retry-b/implementation-attribution.json`、`policy-current-01.json` 和 `delivery-manifest.json`；前一A交付manifest／patch不覆写。

仅在隔离树用现有虚拟环境复验；完整103项命令在 `retry-b/final-run-wrapper-01.json`，按需选定向入口并使用未用label，例如：

```sh
PYTHONPATH="$PWD/.debug/harness-loop-fix-20261130:$PWD/apps/api:$PWD/apps/api/tests" \
apps/api/.venv/bin/python -B .debug/harness-loop-fix-20261130/run_guarded_tests.py \
  --label <未使用标签> test_prep_review_retry_policy
```

溯源probe另加`retry-b`到PYTHONPATH，只指定`baseline_startup_probe.BaselineStartupProbe`，不要误收集整个导入模块。不得不隔离直接跑全库或付费runner。

`retry-b/implementation-b-only.patch`与`implementation-b-with-docs.patch`从B接手before生成；只逆向撤B，不包含继承H5～H8／先前LF／A差异。先核对当前SHA及后续用户改动，再`git apply --reverse --check <patch>`；本轮只检查，未应用。回退代码不会清除B运行数据／标记，也不能让B候选在旧程序下自动兼容；未来一旦有新B运行，停止相应worker后需单独评估，禁止删账本／翻标记配合回退。原始before不是整文件覆盖指令。

### 10.6 上次交付时的真实单批建议（后已获授权，实际见第11节）

建议另行明确授权**最多1个**B政策隔离验证Task，初始2700秒，不补旧Task额度、不自动失败再建。起点仍为获批A契约（normalized hash `dcc8649bbc084fbe083f7ee939d71264ee390903aff3bec87ad3e0908b3d90aa`）及冻结A来源回放（SHA `95be465039d1779f4a8d578ee356adf1d2c9540232fa2a05e8c777c6c956e812`）。为避免重复抓取／付费探针，推荐受控30点7源原始未审候选，来源 `hy4-glm/seed-coverage.json` SHA `035492590341ac3115b60d93fc13314a41ba28441f9f8587322bc214cc088be2`；只作为待审原料，不复制旧accepted、语义／coverage收据、Plan、正文或作者checkpoint。明确该起点不验证从零搜索／抓取生成，旧预算／计数留在旧Task，绝不伪称同预算续作。

执行授权后先冻结本次代码／B政策／新manifest／契约／语料／模型工厂和隔离路径；新manifest必须显式B标记，原canonical局部budget含同标记。Research原额度保持，Prep用本节B有限规则；模型仍仅Hy4作者＋精确GLM coverage／语义、thinking enabled／effort=max／测试32768，未授权换模、升输出或自动fallback。DATA_DIR、SQLite、artifact、ledger、courses、trace及单独web_public_courses全部隔离，来源本地回放，KB只读。

可见验收为实际Research审查和必要局部修订→Store accepted→新Prep规划→全部逐节写作／审查→终审→ready_to_preview，并保留候选供查看，不确认／正式发布。核对讲解回应目标、例子与边界、goal_check和答案对齐；这仍不等于真人学习效果。场景未自然触发的B网络／格式分支如实未覆盖，不制造供应商故障或凑调用。失败保留精确model／request／HTTP／最终文本／usage完整性和分类；需要改源码则先停相应owner、保留unknown，不能运行时改政策／重绑checkpoint。两轮无新诊断或45分钟无链路进展停机械重试；单批终态先报告，不自行新建Task／BudgetRun。

旧真实Task `2e0eac4a153d4ab993c36622355c63a4`、Revision `1f34db061d4349c88220e9fee23d82ae`、BudgetRun `7f9e244aa72e4784877ebfd2dbcb7f9e`保持legacy／3of3／unknown／原accepted字节；剩余1088.828865秒不代表B兼容，也不能因源码hash变化硬续。原H8暂停及7fail／1机械pass、H0历史指纹差异、人审0、LF5仅提案均保留。**整体HARNESS-LOOP-FIX目标仍未完成。**

## 11. B政策唯一真实批次：coverage期限与relay换凭据差异（未通过）

### 11.1 新授权、实际身份与冻结范围

用户听清单任务／最多45分钟／Hy4写＋GLM审／原料重新做课／不发布／失败停报后明确“跑”并要求“继续”。按第10.6节创建且只创建1个新Task／Revision／2700秒初始BudgetRun。A契约normalized hash `dcc8649bbc084fbe083f7ee939d71264ee390903aff3bec87ad3e0908b3d90aa`、冻结replay `95be465039d1779f4a8d578ee356adf1d2c9540232fa2a05e8c777c6c956e812` 和30点7源未审原料 `035492590341ac3115b60d93fc13314a41ba28441f9f8587322bc214cc088be2` 均核对。原料经当前import_material重新登记，不继承旧accepted／收据／Plan／正文／作者checkpoint。

本批目录 `.debug/harness-loop-fix-20261130/b-live/`；run `loopfix-b-hy4-glm-01`，Task `6ccdcec35e9c4e819f4241a0101886b1`，Revision `7f7651d713f0475ba93eec84d65048cb`，BudgetRun `bb1e10efc18d4d0986e9176cb0fa5e37`。新Revision显式 `prep-review-retries-v2`；尚未进入Prep，未生成Prep局部budget，不能声称真实耗用了B格式池。业务源码／Hy4作者＋精确GLM思考审查工厂冻结，原manifest SHA `8d36e49a86f01d936ae03f5741ecb3835dc2cbada0b12c91d46c09eab5d0b165` 保留；准备续作代码单独记 `continuation-01.frozen.json`，不重绑manifest／checkpoint hash。

### 11.2 准备错误与同Task合法续作

首个runner F821变量作用域问题在Task创建前截获，0模型。raw import按首次出现顺序重建来源数字ID，因此旧原料与新candidate不保证字节相同；逐条heading／text／quote／URL身份相同，未手工修改内容以求通过。最初preflight把来源ID重排当不相等，已纠正测试断言并留诊断。观察器文件按PID／sequence避免B重试同payload覆盖旧响应；最小SDK替身检查证明重复响应均留必要元数据、无思维正文。

Task创建后的第一个seed Attempt `bc8eba2b462d48c7a1177f7d6d426d34` 因直接add_page未先占fetch槽，被既有checkpoint“来源与抓取预算不一致”正确拒绝；0供应商／active0.004745秒／owner释放。这是runner初始化缺陷，不是业务Gate或网关错误。经协调明确继续同Task，在seed Attempt `61d248e008134194999279d2486cc641` 先用既有claim_tool为7个raw来源计7槽再登记，来源实际网络0；没有减少旧次数或建立第二预算。严格状态恢复与duplicate observer检查单独记录preflight02；其间旧preflight的跨进程文件总数断言错误也保留，不将准备替身调用算真实模型。原脚本／manifest未覆盖，失败及续作原因可追溯。

### 11.3 实际请求、终态及可查看内容

实际worker PID39213／Attempt `3c81ed3a9c51435aba80374233de19bb`。首派发身份、PID和manifest及时回传；get_goal实读active，正文已包含本批明确授权。实际请求是GLM coverage，thinking enabled／effort max／max_tokens32768。`actual-request-contract-proof-01.json`确认SDK payload与coverage记录完全一致，7个required IDs、30条引文与URL实际进入prompt；没有完整响应，所以只证明请求启用思考，未观察本次thinking。

2026-11-30 15:24:47（Asia/Shanghai）worker exit1且已回收，Task blocked／Research retry_wait，owner=None。应用1个model attempt，active240.235363秒，原2700秒余2459.764637；usage_complete=false，token／费用未知，relay自报in/out0不填成完整usage零。未调用Hy4、未进入Plan／逐节／终审／ready_to_preview，没有课程或待预览候选。B的Prep传输／格式分流本批未触发；原任务的真实局部修订证据不拼接成本批通过。

报告 `b-live/runs/loopfix-b-hy4-glm-01/evidence/case-report.json`，原始失败草稿／checkpoint／ledger均保存。可查看的是 `private-candidates/README.md` 与 `raw-material.unreviewed.json`，明确为未审原料而非课程。没有确认／正式发布／切活动版。

### 11.4 两项收敛诊断与明确待决差异

1. **relay内部凭据轮换已证实。** 唯一时间／模型／时长匹配route `1796009304267` 首try `zai#4b65c0c9b3` 的131505ms结果为上游POST unexpected EOF；第二try `zai#57bb6638c3` 108510ms被应用取消，route499。两ID分别精确匹配当前zai配置 `keys.0.key` 与 `key` 的SHA256前10，未打印／保存密钥。故应用backup为空只约束应用可切key，不能钉住relay上游凭据；本批没有跨供应商／换模型证据，但“禁备用key”全层边界未满足。Magpie0.1.4916二进制／配置hash与本地符号出处在 `relay-credential-path-01.json`；没有假称获得完整relay源码或通用重试上限。
2. **240秒为继承的单coverage请求规则。** `research.py:_coverage_review_binding`的request_policy=240／max_retries0参与receipt rules hash，`review_material_coverage`实际with_options使用；`llm.make_call`预占240并以active_attempt_deadline／call_before_deadline执行。它不是统一设计的2700全链上限。relay内部第一次EOF后补试占用同一个240秒窗口，应用无法分别收到／计数内层尝试。本次没有模型最终文本，不能归为格式／内容／推理耗尽；也不能由EOF推出Magpie整体不稳。

推荐保持模型／32768／240／2700和应用B规则，**应用负责可审计有限重试，relay对本隔离调用固定一份批准凭据且每应用attempt只转发一次**。需先核实受支持的调用级禁内重试／钉凭据能力；本轮只读资料尚无受支持接口，不猜header或改全局配置。如没有，则需明确最小relay适配／隔离配置授权，不能只改应用环境变量就宣称全链禁fallback。备选由relay拥有补试、取消应用B额外补试会改变B职责／审计／恢复语义，不自行实施。单纯加240到480或换模型无法修正换凭据差异，也没有保证产出证据。完整问题报告、已有／缺失证据、推荐和备选见 `b-live/PROBLEM-REPORT.md`。

本批终态已先回传；后续只读诊断按协调指定两点收敛，没有新增付费请求／Task／BudgetRun、清unknown或放宽Gate。依赖上述新取舍的分支停止，整体目标未完成。

### 11.5 保护、检查与归属

`protection-closeout-01.json`：实际SQLite计数1 Task／1 Revision／1 BudgetRun；worker不存在；全部运行源码hash不变；原Hy4＋GLM真实Task全部data字节与B收口快照相同；原H8 1286文件及正式保护路径不变。未写知识库／正式DB／课程／原热重载目录，未改Magpie全局配置／账户／密钥。

本批生产源码0改动，不重复A/B已验收回归。只对新runner作F821检查／内存编译及启动必要的raw状态、实际SDK MockTransport观察器检查；真实模型1次与替身调用分开。更新本记录、B方案实际结果及AGENTS；本批对B封存文档的追加差异有before与归属patch，原B交付manifest／证据／patch全部不覆盖。新manifest及只读核验见 `b-live/delivery-manifest.json`，原失败／中间诊断保留。此轮没有提交／推送／合入／回拷。

## 12. 全Hy4唯一真实对照批次（2026-11-30）

### 12.1 授权、首切片与冻结

用户经协调明确“要不就都换成混元模型 跑，混元是不是稳一点？”，直接批准最多一个新的全Hy4真实批次，不等待Z.ai诊断或relay适配，不重复模型／费用／派发确认。本批run `loopfix-b-hy4-only-01`，目录`.debug/harness-loop-fix-20261130/hy4-only/`；初始2700秒及既有B／Research工具／Prep100logical、112attempt、400万单位、终审保留／Gate／owner／unknown不变。旧B-live、旧3of3、全部收据与H8不迁移、不覆盖、不清计数。

同获批A契约hash`dcc8649bbc084fbe083f7ee939d71264ee390903aff3bec87ad3e0908b3d90aa`、来源replay`95be465039d1779f4a8d578ee356adf1d2c9540232fa2a05e8c777c6c956e812`、30点7源raw`035492590341ac3115b60d93fc13314a41ba28441f9f8587322bc214cc088be2`。复用正确claim_tool先占7fetch槽再add_page/import，实际来源网络0；不恢复旧author checkpoint／accepted／coverage／语义／Plan／正文。当前导入重建来源ID，保留30条text／quote／URL身份，不能冒称旧请求字节完全相同。

仅精确`workbuddy/hy4flash-free`负责所有作者／工具／coverage／语义／Prep／终审；工厂只作新政策身份绑定，原生coverage和语义max_tokens16384，作者各调用点原值不变，不传GLM专属thinking或output_config，也不猜Hy4开关。与上一GLM批次有模型和输出政策两变量，不能据此声称严格单变量因果或预定更稳。应用backup为空／SDK0自动重试，不伪称relay全层凭据固定；实际route tries另记。

零真实请求preflight通过：raw30／7、fetch7／round0、当前checkpoint状态可读、2条实际SDK MockTransport观察记录、思维哨兵正文未保存、允许模型仅Hy4、无GLM参数、Task0／provider0。新runner F821及内存编译通过，未重复A279／B103。manifest SHA256`d7089f5579dd5141f84f5fa2b5d937f52ee5d3c6f6d7b1f450d6578e2ffab67b`；授权与工厂／84源码／runner／输入快照显式冻结。生产源码未改；运行中不热改工厂／政策／源码。DATA_DIR／DB／artifact／ledger／trace／courses／独立web_public_courses全隔离，KB只读、来源本地回放，不发布。首次派发后立即回传实际Task／BudgetRun／PID／首请求。单批终态先停报，不自动第二Task／补额／额外付费重试。

### 12.2 实际派发与质量反馈

实际Task `22663c2a03e4452f84e2d0753160a764`／Revision `ca5f03d599b0485a810d56f287ccccc3`／BudgetRun `22aba99f5fdc4431bdb7112eba9f9853`／worker61831／Attempt `7a7ed9b6d6484eb1be06b3fc51d1ca9f`。首派发及首实际coverage请求已回传，所有角色实际只用Hy4。`actual-request-contract-proof-01.json`确认首请求messages／system与上一B-live真实请求相同，完整契约／原始引文／来源实际进入请求；模型和审查额度两变量明确。

首coverage4covered／3needs_revision；作者查4份冻结snapshot并增10点至40／7源，第二coverage真实passed。首轮逐点40项为31supported／8partial／1unsupported，指出could强化、compaction缺证、限定条件与归属泛化；具体稳定ID和reason进入原作者循环。两次修订因未读excerpt ID事务拒绝，saved_ids均空，第二批已修正一项；再读后最终保存只改变9个此前非supported位置，31个supported点逐字不变、7source相同。不是所有问题都误判，也没有人审真值。

### 12.3 最终格式停稿与准确复盘

2026-11-30 16:01:24父runner收集终态，worker exit1已回收。最终coverage003返回HTTP200／end_turn、1383字正文，3处`"reason=`导致JSON无效；stdlib原文解析`Expecting ':' delimiter`@column875。产品保留failed coverage／待审草稿并以coverage_review_incomplete→ResearchInterrupted停稿，Task blocked／Research retry_wait。主阶段10／16、read_snapshot14、已有raw fetch7，不是次数或总时间耗尽；不能把剩余资源当终态后续派授权。未到修后有效语义重审／Research accepted／Prep／逐节／终审／ready_to_preview，B Prep真实分流未达。没有课程。

两轮ID反例的输入／此前read可见性／准确错误／真实候选diff见`hy4-only/runs/loopfix-b-hy4-only-01/evidence/tool-correction-witness-01.json`。第一次bad ID a9b…与3ff…均未实际读到，index／稳定point ID／为何无效／next_action清楚；下一批改用实际返回23e…后只余3ff…，错误2→1及后续9处保存属于实质进展，不能机械“两次失败即取消”。正确9ed…于后续完整回读实际可见，最终quote与其相同。最后独立save结果未进入下一作者请求，不能伪造saved_ids；候选9变／31不变有确切字节hash。模型工具参数行为是当前分类，ACI／上下文压缩影响未排除；反馈缺失提交excerpt ID回显、url为空及缺就近可用ID是具体可用性缺口，未因此放宽引文。最后阻塞为输出协议格式，不是网关／EOF／推理耗尽。

### 12.4 用量、可查看内容、保护与边界

23应用attempt均finished，usage_complete=true；in272691／out76560／cache-read16640。`usage-attribution-01.json`确认23组唯一token/cache签名与relay23条一一匹配，23route均单try／200、try label仅workbuddy，不能证明底层所有凭据细节。日志可观察credits合计0，现金费用未独立审计；active624.270151秒／余2075.729849，不把并发调用累计量称为7.5分钟墙钟。没有新增复盘调用、补额或重开Task。

`private-candidates/material.pending-review.json`从实际draft原字节复制，附README标明40点7源研究材料待审，非课程／preview；旧语义结论不冒充修改后全通过。问题报告`hy4-only/PROBLEM-REPORT.md`保留两次工具ID反例和最后JSON反例，准确区分格式、内容、工具参数、链路及未排除ACI问题。建议下一最小改进是有界反馈与精确format诊断；要给Research自动格式补审须另对齐与Prep B池不同的政策，不自动移植／新增调用。本轮只改隔离runner／观察工厂及实施记录／AGENTS，生产源码0改；新封包／doc-only逆向检查不覆盖之前B-live封包。保护终核与交付manifest见`hy4-only/`，不发布／提交／推送／合入／回拷，整体目标仍未完成。

## 13. Research 单次格式恢复：获批后的未完成切片与根因纠偏

### 13.1 已落地与当前验证

真人批准后，前切片新增 `research-format-repair-v1` 计数／失败状态与 coverage 包装分支；修改仅在 Research 和 MaterialProgress，保留接手副本于 `research-format/before/`。这是新增有界恢复政策，不把原 coverage003 按旧政策准确停稿改写成 bug。

`research-format-counter-02.json` 在当前源码下执行现有5项测试并全部通过：本地恢复后一次不重领、同一对象两线程只能一方成功、非格式／未完整响应不消费、输入变化或零时间纯拒绝、legacy无隐式机会。禁止操作0、执行期源码不变、正式保护 unchanged。原 counter-01 证据不覆盖；新报告不是 SDK／实际循环或跨 owner CAS 的验收。测试文件 SHA256 `b97d41cc58b918982110506719e2ddd6d1ce9c4f7455a058c2b661bed66d99b0`。完整当前来源 hash 与原失败定位在 `research-format/format-diagnosis-01.json`，SHA256 `73e6535ee136f761e6583ccef92b3e326802065f67cc860f69a370b52063108c`。

### 13.2 格式为什么错：已证与未知

原 response023：精确 Hy4，`end_turn`，正文1383字符，usage in11608／out9406；三处键分隔符写成 `"reason=`，stdlib 首报 `Expecting ':' delimiter`，position874／column875。独立解析相同原文字节复现；没有把合法JSON误拒绝的证据，也不是EOF、空文本或max_tokens截断。当前统一解析器只返回None，coverage原异常又概括为ValueError，丢失了能指导纠正的定位。原请求仅model／messages／max_tokens，没有API结构化输出约束；原prompt不含错误的reason键写法，但文字格式示例含省略占位，不是可执行schema。这些是可见脆弱点，尚不能据一次输出证明模型内部为什么生成错；实际Hy4路由的schema／工具约束支持由协调窗口另作只读核验，不猜参数。

### 13.3 当时尚未闭合的实现差异（历史，已由后续真实接续更新）

- coverage补审仍原样重发，未将JSON位置／错误片段／缺失字段反馈给模型；现状只是有限补次数，不能称修复闭环。
- review_failure仅保存scope／input_hash／category／complete；具体诊断未保留。
- 逐点 `review_claims` 尚未接Research全阶段共用的一次机会，仍有legacy审查池；不得当作已满足新政策。
- checkpoint清理投影未保留review_failure／material_review_receipt；同对象RLock不证明跨恢复／owner并发正确。
- 显式授权标记、资源预检及旧检查点兼容尚未接线；旧源码hash不一致守卫仍有效，不可派发。

最新用户要求先闭合“预防→严格校验→精确反馈→唯一一次恢复→原Gate”。因此暂停扩大兼容实现并保留现有修改；本切片零真实调用、零新Task／Revision／BudgetRun，不改旧候选／账本／失败／unknown。不进行正则修坏JSON后直接信任，也不因HTTP200或补审机会存在而接受9条修订材料。下一步应先把共同收敛的准确诊断与同次恢复行为做实际SDK／循环红绿，再做必要持久CAS和兼容核验；未证明真实全链或真人效果，goal保持active。


### 13.4 原任务真实格式纠正及内容闭环（已执行，未出课）

不再新增测试后，直接派发 `loopfix-hy4-research-format-01`。数据仍在原hy4-only运行目录；原checkpoint75、manifest、失败收据原字节不改，另存显式兼容凭据（hash `2117ba4c64a14e7d514510f32b2812c0d8b72a27941ac2528503811361d55033`）。manifest SHA `fb2adb6704df635b3b56d976b304c7fac9a98318d5cbca96acf2f1d64f105d93`，冻结全Hy4原工厂与本次源码；诊断明确导入旧捕获response023，不伪称旧产品本来存有最终文本。兼容记录的ledger身份误读 `attempt_id` 已改成真实 `worker_attempt_id`，加载字典加显式类型；派发前最后一次已完成的old-task-02通过，之后遵照用户纠偏未再增加测试。

实际首请求携 `Expecting ':' delimiter`／column875及不可信旧最终文本，原生max_tokens16384；返回end_turn／1530字符合法JSON，7项要求、gaps=[]。唯一机会在provider前持久扣1，有claim nonce；未本地修JSON后直接接受。随后真实逐点审查33 supported／7 partial，反馈交原有限作者循环。最终仅g6p1一项新修改通过，34 supported／6 partial；保留pending-review／ResearchInterrupted，原main16/16、格式1/1，Plan仍pending，accepted／课程／preview为0。旧9项修订没有被冒充全通过。

本接续新增19个真实model attempts，全部finished／usage完整；in184989、out64361、cache0。原BudgetRun active从624.270151增至1077.43874秒，本次453.168589秒，剩1622.56126秒不等于获得新作者轮次。观察窗口19个WorkBuddy记录均200／可见单try，逐条时间、model及usage与应用相符，可观察credits合计0；现金费用未审计，应用禁backup不等于证明relay全部内部层均固定key。运行期code_unchanged=true，worker16586已回收／owner=None；未新Task／Revision／BudgetRun，无GLM／DeepSeek／发布。证据位于原run下 `format-recovery-01/{manifest.frozen.json,compatibility.json,result.json,diagnosis.json,evidence/}`，无覆盖旧文件。

### 13.5 此次真实停止的紧凑根因与最小反馈修复

主轮次10→16的实际动作：11（request012）提交7项修改，5项quote错，原子批0保存；12（request013）重交7项，只剩g6p1 quote错，仍整批0保存；13（request014）定向回读OpenAI；14（request015）仅提交g6p1并成功，coverage/request016通过，变化项request017重审supported；15（request018）只输出“7项均已落地”的错误总结；16（request019）再次文字声称将保存，没有有效候选变化，原轮次耗尽停止。旧40点中仅 `point-6a3c55e70e5092804ddf` 改变，其余39点和来源页未变。

两个失败批次的真实tool_result都明确 `transactional=true,batch_saved=false,accepted=[],saved_ids=[],removed_ids=[]`；但每行 `next_action` 和下一轮进度指示却只要求“仅修正本条”，没有明确其余通过行也未生效、须重交全批。因此这是确认的ACI反馈缺陷，不只归责模型。模型也忽略了0保存和仍可见的6项诊断，实际response018误称上一transaction已保存；6项不是修改后仍partial，而是修改从未落地。request014的4个改用excerpt_id均在当时recent_excerpts可见，不能说正确ID全被截断。最终request019仍含全部6项原文诊断。

终态后的最小代码改动仅在 `research_progress.py:save_points/next_action` 和 `research.py` 保存反馈：原子回滚tool_result新增明确instruction，每个rejected.next_action及下一轮save_errors/next_action均强调全批0保存、修正错误后重交全部points/remove_ids；不能只重交错误项。失败批quote_status不再误称matched；日志和进度区分“本批0条保存”与当前总要点数；ValueError整批未执行分支也明确其他修改未生效。保持原子事务、候选写入、计数、工具权限、轮次和Gate不变。已直接回读实际修改；按用户最新要求未跑任何新隔离测试。此反馈修复尚无新的真实行为复验，不能算已证明模型会正确重交。

最终6项稳定ID／未支撑边界（原文与完整原因见diagnosis.json）：

- g2p3 `point-4c333a88076c88fe5ca5`：从框架抽象遮蔽推到错误假设的方向性因果推断，原文只列并列风险；已写“据此”，仍需区分事实与教学推断。
- g3p10 `point-0754e8015301f7ca3d06`：工具定义／tool_use示例可见，但“模型据此知晓及构造参数”的机制解释超出该摘录直接陈述。
- g5p5 `point-f0ccd41a4ac6a2de425a`：默认harness／SDK条件下的失败观察被定性为模型侧归因，不能排除环境条件。
- g5p7 `point-aeab8c18844d97da9670`：当前选定摘录未含initializer／init.sh／claude-progress.txt／初始commit等具体细节。
- g5p8 `point-9414788ca002da337ce6`：当前选定摘录未含passes=false字段／只许改passes／禁止删测试，200+也限定claude.ai示例。
- g5p9 `point-c83a26b6ea0a2e7fd04b`：提示条件与端到端测试观察有依据，教学“第三条归因判据”和二者交互诊断是额外解释；不能装成受控因果证明。

原coverage001曾要求把可观察失败映射为责任归属的步骤／示范，随后事实Gate又拒绝部分原文外归因。这是有证据的跨Gate边界张力，尤其g2p3／g5p9；不据此一概免责6项，也不放宽事实／因果Gate。推荐将来源事实与明确标注的教学诊断推断分层，后者留Prep并引用前者、说明不确定性；本切片不实施这一政策变更或扩审计。

### 13.6 当时的精确续作边界与有限推荐（历史，16→18未执行，后获批20轮见13.7）

已无合法自动作者动作：主阶段16/16，Research格式1/1；coverage_gaps=[]，现有gap阶段不是可随意借用的内容补修轮次。剩余1622.56126活动秒不能自动变成作者轮次。反馈源码修复又改变当前Research source policy；旧兼容凭据的to_policy绑定的是本次真实运行前快照，不能重绑旧hash／凭据以硬续。

保守选项为保留当前blocked及未审材料，零新增请求。若用户选择真实复验，推荐最窄差异为：仅此同Task／同BudgetRun，对这6个稳定ID给一次最多2作者轮的重交窗口（main limit16→18），不搜索／抓新源，不增格式机会／2700秒／Prep池；按新反馈全批正确重交后仍执行原coverage和语义Gate，失败即停。需显式批准这一有限轮次变更，并为最新checkpoint123另存精确兼容依据，绑定本次feedback源码差异及轮次上限变化，保留原main16计数／旧凭据。此建议未实现、未派发，不换policy路径／新Task绕开；完整Research→Prep→终审→preview和真人学习效果仍未验证。

### 13.7 真人批准20轮后的同任务真实续作（Research接受，Plan未通过）

用户随后明确“加到20轮 再跑一遍”，批准仅原Task `22663c2a03e4452f84e2d0753160a764`／Revision `ca5f03d599b0485a810d56f287ccccc3`／原BudgetRun `22aba99f5fdc4431bdb7112eba9f9853` 的Research主作者上限16→20；保留main已用16、格式1/1和原2700秒，不新任务／预算。原checkpoint123／manifest／失败原字节保留，另存精确兼容依据。运行记录为原run下 `author-rounds20-01/`，manifest SHA256 `ad37e73c4f0031dbd6ff24d6d6e9cc1be865ad95bebd254a1db6545cfa1c21dc`，兼容hash `fd16096915127a36bec8ff68444013173342bcbb4a715c1b5a030f8311291602`。

PID27373先执行Research Attempt `743c0f79751342d79d8e900209d1d969`，再进入Plan Attempt `198917e5ec03498ebe1ee7ae2a173300`，不是另开Task。main17提交6项但quote错误，原子整批0保存；main18回读来源；main19按修后反馈重交全部6项并保存6项，重审38 supported／2 partial；main20收窄并保存这2项，最终40/40 supported，Research实际accepted。接受候选hash `b8ab5ffa888bd9a236d136ce8b066d510958330bb57fa82a9065fecbd6b93f4a`。这证明本次“整批0保存→准确反馈→全批重交→有限局部修订→重审接受”路径真实生效，不回写过去失败为成功。

Prep生成3稿Plan，第三稿审查中以budget_exhausted停止；Plan WorkItem `19977c6a17f5407c8ded99107945d649` 为retry_wait，无accepted Plan／正文小节／终审／preview。checkpoint187 hash `30bc63f5d7e18f0de9e75a1ae146365972531ad8546ab4293631c8ff9ca5324c`，第三稿hash `310d9c9a0344f3004f644e403a869071b0a43a8d1262cab6ee18568951689e60`。最后的 `s6-failure-attribution:plan` 仍partial：题设“工具、指令与上下文都齐备”超出来源可证明的条件，“反复失败”也强于原文；`s6-failure-attribution:revision` 和 `plan:coverage` 未发请求，不能说已判内容失败。作者已有3稿、两次严格进展均false、grants=[]，修复预算不自动授予第四稿。

本次续作32个真实请求（Research10／Prep22），精确Hy4／原endpoint；relay32条均可见HTTP200，usage与应用匹配：input298725、output160458、cache_read10624、cache_write0，可观察credits合计0仅为日志事实，不等于现金费用审计或relay全层固定key证明。日志#33本地拒绝、#34仅开始提示，均不计provider请求；observation29条因作者工具走另一捕获路径，不代替实际请求数。新增active1069.648483秒，累计2147.087223秒，usage完整／unknown worker attempts=0。result.finished_at为2026-11-30T17:46:49.440978+08:00，exit1／owner=None，运行期code_unchanged=true；未发布、确认、提交、推送、回拷或触正式数据。证据：`author-rounds20-01/{dispatch.json,result.json,relay-route-window.json,relay-usage-window.json,evidence/}`及原run的 `data/harness-logs/22663c2a03e4452f84e2d0753160a764/743c0f79751342d79d8e900209d1d969.log`。

### 13.8 本次停稿的紧凑问题报告与最小修正边界（仅诊断，未实施）

**共享时间预占／恢复问题（本地资源实现与恢复政策边界）**。预期是在途请求释放未用预占后，按实际已用时间及仍未闭合的预占重算下一动作；临时占满不等于实际用尽。实际最后3个并行请求#30–32分别预占240、240、168.612315秒，总648.612315秒，恰为当时2700−2051.387685；实际分别只用31.849474083、17.992652209、45.857412042秒。在它们在途时，`s6-failure-attribution:revision`（request hash `783de3b8dcca19d5128e103ee77a3efe578b1109aa9c70e8df2318d68fed8ca7`）及`plan:coverage`（`91b8d92cf7e8a1a6d7fc0d6fa064bed97fc66f8b32ea1de8cb3f71d02dfd3046`）在SDK/provider前被拒。`core/call_budget.py` 的remaining扣除started预占，余额为0时持久写exhausted，但finish／finish_phase_span释放未用预占后不恢复；`services/harness_runtime.py`约1760行又对exhausted且remaining>0返回inspect_required／budget_ledger_status_mismatch。因此不仅展示错误，还阻断恢复；账面余552.912777秒不是可直接续跑依据。共享74模型attempt全finished／usage完整，排除本次上游unknown或HTTP失败作为该阻塞原因；没有把父子phase重复计时作为结论。

**局部调用前残留（确认的本地账本接线缺陷）**。`core/llm.py`约365–430行先调用局部`budget.attempt()`，再调用共享`ledger.attempt()`，二者在响应结算try之前。共享预占拒绝时局部已落盘，留下attempt `c6db323b34ce49d79c41ffec0be28ec2`／logical `92b9a066cd914e57b050051298dd2aee`，started、reserved_units61545、input_bound_bytes45161、usage=null、usage_complete=false，但0SDK／0provider。Prep局部24logical／23attempt条目，对应真实请求22；这是调用前预占残留，不是上游unknown usage。不能删除条目、清计数、伪造零usage供应商收据；仅交换局部／共享分配顺序会把同类残留反向转移，不是充分修复。

**推荐的最小修正与取舍**：限定在现有预算／请求入口，先区分“仍有在途预占导致暂时无容量”和“实际消耗／未闭合unknown确已无容量”；前者等待当前在途结算后重算，不新增logical／HTTP重试、不轮询付费、不释放unknown，结算后状态与恢复预检消费同一真实可用量。另为局部已预占但共享拒绝、尚未派发的路径保存明确的调用前终结原因并释放未发生请求的预占，保留原条目／计数与原始失败；如需新增状态或改变request-attempt口径，须先明确最窄差异，不能冒充既有行为。2700秒、局部100／112／400万、终审保留、owner／Gate不变。统一设计§4.5规定实际请求与logical分开、预占持久化及unknown保留，未找到“临时预占占满即永久耗尽”的明确规定；在途等待和结算后恢复的精确行为应显式对齐，不手工改旧ledger.status或硬续。

保守备选为保留当前blocked、全部accepted／Plan候选／收据／账本原样，零新增请求。即使修复上述实现，Plan现存partial、两项未审及三稿无extra授权仍须分别处理；不能宣称修预算就具备全链完成条件，不能自动第四稿／新Task／BudgetRun／加时。源码变更将影响旧Plan checkpoint政策指纹，若后续批准真实接续，须单独证明精确兼容和具体合法动作，不改旧hash。当前仅完成真实证据诊断及记录回读；不新增测试／副本／封包／模型请求，不扩大Gate或推断政策审计，整体出课及真人学习效果仍未验证。

### 13.9 预算修复后的原任务真实续审（两项通过，规划时间保留阻止追加稿）

按后续明确授权完成13.8的三项最小实现修复：`core/call_budget.py`等待已知在途预占并在结算后刷新status，保留unknown阻断；`core/llm.py`在共享预占拒绝后将本地已建attempt明确结算为未派发，保留条目／计数；`evidence_review.py`恢复预算拒绝前的同一实际请求。原局部残留`c6db323b34ce49d79c41ffec0be28ec2`经可审计API记为failed／dispatched=False，usage未知及计数保留，不伪造上游零usage。`harness_plan_checkpoint.py`及`harness_runtime.py`只为原checkpoint187／第三稿／契约／材料／模型／语义绑定精确兼容及恢复指纹，不改旧checkpoint、hash或收据。必要快速Ruff通过；未新增或重跑隔离测试、Mock、副本、矩阵或封包。

原run下`budget-settlement-01/`保存本次派发及结果，独立续作标识`loopfix-hy4-plan-budget-settlement-01`；Task／Revision／BudgetRun沿本节首部原ID。Attempt `3ea926918c074a19b6a2fc72eb3379ff`／PID92656完成后退出，checkpoint192，Task blocked／owner=None，Plan retry_wait。两项此前未发的真实Hy4请求均end_turn、usage完整：

| 实际审查项 | 结论 | input／output tokens | 活动秒 |
| --- | --- | --- | --- |
| `s6-failure-attribution:revision` | supported：基线正确操作未被删减 | 10306／3541 | 24.188537 |
| `plan:coverage` | supported：职责边界、工具往返及失败归因操作已分配且可考查 | 11389／2793 | 19.613962 |

原第三稿`s6-failure-attribution:plan`仍partial：题设／判分的“工具、指令与上下文都齐备”超出来源条件，且“反复失败”强于原文。上述revision通过仅说明未删减基线操作，coverage通过仅说明目标分配完整，不能代替事实支持结论；旧收据未改。第三稿复审问题从前稿4个字段问题减少为同节2个，`planning_policy.reviews[-1].progress=true`，不是因无进展停稿。

**精确停止条件**：`agent/prep.py:_grant_plan_turn()`先通过本次logical／attempt／token资源检查，随后在时间检查拒绝。当前5个intermediate节各60秒、1个complex节90秒，`_planning_body_reserve()`得正文390秒；`PLAN_EXTENSION_SECONDS=240`，要求`remaining_seconds(state["deadline"]) >= 630`。该planning deadline另由final_deadline扣`FINALIZE_RESERVE_SECONDS=120`保留终审。当前共享剩余509.110278秒已小于630，未满足追加条件；`stage_calls.plan=3`、`grants=[]`，不能直接授第四稿。该数值是继承的Prep规划扩展／正文终审保留政策，不冒充统一设计规定的全链限额。

checkpoint192准确原因是“规划额度耗尽,保留规划缺口;保留正文与终审后时间不足以追加规划修订”，但沿用通用`stop_code=budget_exhausted`／`resume_policy=new_budget_required`。这不能转述为总2700秒耗尽，也不能据此自动新建BudgetRun；此处停止码粒度笼统，与已修的账本状态不一致缺陷分开。共享ledger及DB BudgetRun均active，76个实际模型attempt均finished／usage完整，active由2147.087223增至2190.889722，新增43.802499秒，余509.110278秒。本轮input21695／output6334、cache0；未提取可信现金费用，不虚报。`result.json.code_unchanged=true`。观察runner在worker退出后有`ledger_path` NameError，随后从原DB／ledger／checkpoint只读恢复结果，未重派；该错误不影响模型或业务结论。

实际业务终态时间为2026-11-30 19:37:03 +08:00，结果观察落盘19:37:51。证据为原run的`budget-settlement-01/{dispatch.json,manifest.dispatch3.json,compatibility.dispatch3.json,plan.actual-dispatch3.json,result.json,evidence/}`及`data/harness-logs/22663c2a03e4452f84e2d0753160a764/3ea926918c074a19b6a2fc72eb3379ff.log`。Research accepted保持；无accepted Plan／正文／终审／ready_to_preview，整体未通过，不能宣称真人学习效果。未加时间／第四稿／格式机会／Task／BudgetRun。继续生成需明确处理规划追加时间保留与内容修订机会的取舍；本轮仅报告该政策边界，不自行降低保留或重派。

### 13.10 首次真实完整流程完成：终审精确返修、兼容复用与Store待预览

本节为当前最终结果，13.9及此前的blocked／待资源结论保留为历史。依据真人随后明确的首次完整流程自主资源授权及2026-12-01精确终审返修派发，继续同一Task／Revision，没有新建Task、复制accepted或清计数。此前规划与逐节的实现问题按实际模型／工具反馈最小修复后直接真跑，最终Research、Plan、六节均已accepted；本段处理最后的41 supported／1 partial／1 unreviewed。

**最后最小修正及真实反馈闭环**：`publication.py`区分身份／输入／政策绑定失败和结果不完整／含error，保留通过绑定核验的逐项真实结论，但partial／unreviewed仍阻断准入。`harness_runtime.py`与Store的终审返修入口只按确切报告、旧accepted候选及owner身份将s4交回有写权限的作者，相关依赖失效后重新接受；不原地修改已接受字节，不把审查owner变为作者。作者收到s4:4原文诊断，收窄“历史快塞满时压缩旧内容”的无证时机表述，真实重审supported。s6:1原请求只有3.414407秒预占，旧Deadline失败和unknown保留；经本Task显式资源续审绑定执行新logical，未伪装为传输／格式重试。变化项和未完成项严格重审，claim／input／reviewer／policy完全兼容的原41项复用，未重跑整课41项。

本段必要快速Ruff／语法检查通过后直接真实运行，无新增隔离测试、Mock、副本回归或封包前置。run为`loopfix-hy4-completion-final-resource-01`，最终Attempt `579c881a49d3442a975b3044c7b747b2`／PID65402已exit0；`completion-final-resource-01/result.json`记录`worker_exit_code=0`、`code_unchanged=true`，观察完成时间2026-12-01T02:45:35.853912+08:00。运行manifest为该目录的`manifest.frozen.json`，SHA256 `580fe453b5cfa16627345ff885e51ed9cba664d0bc58af5b0d9fa6f585dc9dfd`。收口阶段只读既有证据并更新本记录与AGENTS，不再请求模型或测试。

#### Store、课程与最终凭据

独立运行数据根目录为`.debug/harness-loop-fix-20261130/hy4-only/runs/loopfix-b-hy4-only-01/`（以下路径以此为根）。对`data/classroom.db`的只读实查：Task `22663c2a03e4452f84e2d0753160a764`在2026-11-30T18:45:33+00:00（北京时间12月1日02:45:33）为`ready_to_preview`；owner_attempt_id与active_revision_id均为空，预览决策表0行。Research、Plan、6节、final_review、publication_preview共10项全部accepted，候选／accepted哈希逐项一致。没有确认预览、正式发布或切活动版本。

可查看的真实CSL v2候选（6节43块）为：

```text
/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom/.debug/harness-loop-fix-20261130/hy4-only/runs/loopfix-b-hy4-only-01/data/harness-artifacts/22663c2a03e4452f84e2d0753160a764/ca5f03d599b0485a810d56f287ccccc3/0ef281859ed849ef81ea71f00d2610fc/579c881a49d3442a975b3044c7b747b2.json
```

文件SHA256为`c3a394896852907a0b732d95f4eb1727b916f4bf763515a70bfc37aa763feef9`。标题为“模型与 Harness 的职责边界；工具调用与执行；上下文和状态管理；停止条件与失败归因”。六节依次覆盖职责边界、Agent／Workflow、工具调用往返、上下文状态、停止条件与失败模式、失败归因；块数分别6／7／8／7／7／8。此为真实候选JSON入口；未核实独立预览服务在运行，不以正式服务URL冒充该候选入口。

最终内容寻址报告位于同一产物目录的`reviews/course-141da85bf1b4cdce82f0dc401e3865e5a05e3c4d95167d27a12d2e9776ca631f`：

- `.checkpoint.json`：43项全部supported，本次新增block review attempts仅`s4-context-state:4`和`s6-failure-attribution:1`。
- `.goals.json`：`course:goals=supported`，覆盖目标讲解、工具往返、归因考核与答案／判分对齐。
- `.json`：`status=program_passed`、`program_status=passed`、`model_review_status=completed`、`semantic_review_status=passed`、`publication_status=allowed`，5项program_checks全passed，errors／model_diagnostics为空，reviewed_at为2026-11-30T18:45:32.118449+00:00。

content_hash为`141da85bf1b4cdce82f0dc401e3865e5a05e3c4d95167d27a12d2e9776ca631f`；canonical publication report_hash为`1f3bced4a874e8e88defe67b17510e60ea9045828f2931f2040514d59571f309`；实际报告文件SHA256为`1af7e9ccb1efcf5845a326f672d54c063fbbd11e985aac811b03fae93e4c4d41`，三者含义不同。无后缀`reviews/course.checkpoint.json`仍保留原41／1／1失败，不覆盖，也不作为最终结果。

#### 显式资源调整与实际消耗

同Task三份共享账本分别保留，旧余额未转入新BudgetRun：

| BudgetRun | 初始活动秒上限 | 实际活动秒 | 模型logical／attempt |
| --- | ---: | ---: | ---: |
| `22aba99f5fdc4431bdb7112eba9f9853` | 2700 | 2190.889722 | 76／76 |
| `e809e13e166f420883e23cfdca69c483` | 3600 | 3537.032012 | 137／137 |
| `5b8bea3dbff44f4ba1ecfa4f6b6fcdba` | 1800 | 101.023613 | 5／5 |
| 累计实际 | 各自记账，不叠旧余额 | **5828.945347** | **218／218** |

最后追加前，前两预算累计5727.921734秒，当前旧预算余62.967988秒。依据已授自主资源权限，显式建立同Task第三BudgetRun1800秒，不转旧余额；Prep累计秒上限5400→7200。最后101.023613秒完成，当前预算余1698.976387秒。不是把新预算已用101秒当整个Task成本。

canonical局部预算中`resource_adjustments`保留了以下授权／旧hash／已用／新值，全部历史条目与计数不变：

| 记录时间（+0800） | 原上限→新上限 | 调整时已用及触发原因 |
| --- | --- | --- |
| 11月30日22:14:45 | logical100→160；attempt112→180；预算单位400万→800万 | 已用81／82／3520436；s6余下首审预占187112高于非终审余79564，另有s1／s3／s5实际局部修订 |
| 11月30日23:05:59 | logical160→165；attempt180／单位800万不变 | 已用121／122／4899037；终审projection需41logical而只余39，补缺2并保留原最多3次格式池 |
| 12月1日02:32:21 | logical165→240；attempt180→270；单位800万→1200万；Prep5400→7200秒 | 终审41项有效结论保留，s4精确返修、s6完成及目标审查；同Task新BudgetRun1800秒，旧余额不转入 |
| 12月1日02:44:39 | 无额外时间／局部额度 | 当前新预算已用37.460806秒；一次s6资源续审logical显式绑定旧request／attempt／WorkItem／授权／新BudgetRun，原Deadline未知不变 |

各次局部调整都保留`final_calls=12`、`final_attempts=16`、`final_token_units=400000`、`review_retries=3`。最终局部`review_retries=0,format_retries=0,format_retries_nonfinal=0,usage_complete=false`；Research全阶段唯一格式恢复1/1仍保留，不混作Prep格式池。此前已授权规划／单节资源调整及原失败沿原记录保存，不因本节成功覆盖。

#### 全Task阶段用量与限制

以下为三个共享账本`attempt.request.model`模型条目聚合；所有218条的精确model均为`workbuddy/hy4flash-free`。252包含worker phase logical，不能作为模型请求数。218次模型attempt中216 finished、2次Deadline失败usage未知；worker attempts共34，usage_unknown_worker_attempts为2。

| 阶段 | 模型logical／attempt | finished | usage未知 | 已知input | 已知output | cache_read | 模型请求活动秒 | phase未分配活动秒 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Research | 52／52 | 52 | 0 | 563724 | 192480 | 27264 | 1434.731260 | 0.128301 |
| Plan | 36／36 | 36 | 0 | 358426 | 180429 | 0 | 1134.818816 | 0.088179 |
| 逐节 | 87／87 | 86 | 1 | 580651 | 344341 | 38208 | 2383.052327 | 2.874991 |
| 终审 | 43／43 | 42 | 1 | 223862 | 128158 | 48320 | 872.756675 | 0.234798 |
| preview | 0／0 | 0 | 0 | 0 | 0 | 0 | 0 | 0.260003 |

模型活动时间与phase未分配时间合计5828.945347秒（约97.15分钟），不再加整个phase span以免双计。已知usage累计input1726663、output845408、cache_read113792、cache_create0；因2次失败usage未知，这不是完整精确token总数。没有可信credits／现金费用累计，记未知，不填0。应用账本仅Hy4不等于证明relay所有内部层都固定同一key；不将其他客户端或旧GLM／DeepSeek批次的200／usage计入本Task，也不据此宣称Hy4普遍更稳。

本次完成的是获批契约下真实Research→Plan→逐节→终审→Store待预览及确切反馈修订链路。没有真人作答，不能证明学习效果；LF5新的深度／来源数量政策未因本次模型审查自动获批，H8原失败／暂停及历史unknown原样保留。正式DB／知识库／原热重载目录未写，不正式发布、确认、切活动版本、提交、推送或回拷。本节文档收口未再跑测试或供应商请求。
