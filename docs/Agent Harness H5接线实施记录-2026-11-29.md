# H5 O1→O6 离线接线实施记录 · 2026-11-29

范围：依《Agent Harness H5优化与收口方案》按 O1→O6 接通实际独立循环。只授权离线开发与隔离验证。**O1～O6 已达到本方案的“隔离链路通过”层级，未正式启用或正式验收**；本文记录通过的切片及明确缺口，不代替真实模型质量 Eval。

## 交接、写入隔离与测试基线

原工作区 `/Users/zhangyu/CodeDevelopment/ai-classroom` 有大量继承的已修改/未跟踪文件。源代码、配置和文档的264项接手快照、Git状态与证据放在原目录 `.debug/harness-h5-o1-o2-20261129/`。未重置、清理或捎带提交。

原API的 uvicorn `--reload` 仍监听原 `apps/api`，为避免开发修改触发正式服务重载，新生产接线放在独立工作树 `/Users/zhangyu/.codex/worktrees/h5-offline-wiring/ai-classroom`，基点 `5019536e72c1682f24141d249778c4001742299d`，复制上述源文件快照，不复制正式数据或凭据。原目录只完成已记录的测试夹具修正。没有停止或重启该API。新接线尚未复制回原目录。

验证入口是隔离工作树 `.debug/harness-h5-o1-o2-20261129/run_guarded_tests.py`。运行前安装文件写入、SQLite、SDK、网络及子进程守卫；所有DB/artifact/ledger/Research/Prep输出均定向到每次运行的临时根。真实 SQL/事务执行，SDK仅允许显式MockTransport或已登记loopback协议夹具。H0冻结资产按原目录只读检查；当前保护快照不替代2026-11-27原始基线，也不解释H0历史库差异。

| 证据 | 结果 | 含义 |
| --- | --- | --- |
| 原目录 `full-baseline-01.json` | 682项，61失败、2错误 | 失败分布11个模块，不能宣称“全属Prep” |
| 原目录 `full-repaired-01.json` | 682项，681通过、1错误 | 修正失效证据/审查夹具及嵌套cleanup泄漏；剩余实际历史晋级范围缺陷 |
| 隔离树 `vertical-05.json` | 57项通过 | 实际Research→Plan、预算预占修复、发布范围与历史晋级组合 |
| 隔离树 `vertical-recovery-01.json` | 4项通过 | 实际Plan中断恢复、saved候选仅审、登记失败与损坏检查点阻断 |
| 隔离树 `o2-full-01.json` | **691项通过，0失败/错误/跳过** | 运行19.583秒；5,694次临时SQLite连接；正式保护路径未变；禁止操作0 |

`o2-full-01.json` 包含266项源快照和守卫脚本哈希，仅证明其记录的代码版本。后续O3源修改不属于这次全量通过结论。所有命令及逐项结果以JSON原始记录为准。

## O1：边界清单（隔离链路准备完成）

`.debug/harness-h5-o1-o2-20261129/o1-wiring-matrix.md` 对应必要动作、现有函数、共享身份、停止原因与证据。继续采用共享Harness和Research/Prep/Tutor独立循环，不新增总Agent、框架或核心实体。O1完成后已进入O2，不以增加schema代替接线。

## O2：Research→Plan（隔离链路通过）

入口：`start_approved_harness_task()` → `run_next_work_item()` → 实际Research循环 → H4准入/Store接受 → `run_plan_work_item()` → 实际Prep规划循环 → H4规划审查/Store接受与DAG展开。

Prep增加有限的 `planning_only` 返回边界，保留原prompt、精选工具、完整响应收集/回填和3＋2局部政策，在课程初始化前返回。新的登记检查点只恢复最新已登记状态，绑定Task/Revision/WorkItem/Attempt/owner/BudgetRun、批准契约、冻结材料及政策。保存或登记失败直接停止，不当普通工具反馈继续。

实际协议测试生成24条定位证据、6份来源快照及3节有效规划。两个成功Attempt共用一个BudgetRun/Revision；12个实际模型请求均入H3账本，Plan接受后生成3个待执行小节和下游图。没有创建课程文件或发布。恢复分别覆盖已审检查点与已存候选：前者保留规划作者计数、不重跑作者；后者只重验已存在H4收据、不调用模型、不重写候选。

两个已复现并修复的直接相关缺陷：

- LLM账本预占使用整个父余额，导致并行证据审查后续请求误耗尽。改用已经计算好的单请求超时预占；并发屏障回归证明两请求各自受超时上限约束。
- 历史晋级生成了完整目标审查，但发布接受仅按空磁盘Plan推断blocks范围而拒绝。接受范围现在包含持久契约要求和实际目标审查声明；删除、替换、partial、重复目标审查均不能放行。

静态检查：相关Ruff通过（Store继承的E501单独保留，不做无关格式化）。严格mypy发现一处新增局部变量缺注解，已补注解，复核结果待后续证据记录。

## O3：逐节执行（实际隔离链路通过）

只读审计见 `.debug/harness-h5-o1-o2-20261129/o3-section-audit/`。旧单节修订要求已有课程/磁盘Plan，可能原地修改goal_check，不能直接当作新WorkItem首稿入口。新链沿用已确认的不可变Plan语义：正文受限修订，若审查证明Plan本身错误，以明确原因阻断并要求新Revision。

复用Prep原作者循环和确定性检查，增加单节返回边界；注册草稿后由Runtime保存确切候选，再独立审查并接受。accepted不进入作者；candidate_saved补审没有作者权限。沿用现有 `needs_revision` 状态和owner/CAS，不新增生命周期实体。实际SDK协议替身链验证首节接受后退出、次节保存后中断、新Attempt只审原字节且作者不增加、三节完成；内容驳回时先完成其他节首稿，再在原额度内修订；冻结考核本身缺证则以 `accepted_plan_revision_required` 全局阻断，不能原地修改Plan。

预算审计确认旧Prep局部账本以材料+目标命名，可跨Task共用，现绑定Task/Revision；新BudgetRun/Attempt不清零，保留100/112/token等已批准局部政策。另修复同批WorkItem按哈希键排序导致s3先于s2派发：只读计划从已接受Plan确切字节派生教学顺序，不新增可写排序状态。

`o3-vertical-03.json`：53项定向通过。`o3-full-01.json`：**732项全量通过，0失败/错误/跳过**，19.675秒；7,412次SQLite连接全部在临时根，165个SDK MockTransport协议夹具、显式loopback测试守卫均正常，禁止操作0；原目录2,689项/2,186文件保护复核未变。9个生产模块严格mypy通过。该报告源快照包含O3完整实现，后续O4未包含。两条新增测试E501在此后仅换行修正，未改行为。

## O4：精确预览确认与活动版本读取（隔离链路通过）

入口：已接受章节 → `run_final_review_work_item()` 实际终审 → `run_publication_preview_work_item()` 复用同一产物引用/哈希/原字节 → `confirm_preview()` → Store活动指针 → `course_reader`/Tutor/阅读API。

终审使用显式冻结Plan/目标/材料及隔离报告路径；纯读取的发布校验重建Gate、claims、SDK审查收据和不可变报告，不调用模型、不写预算或报告。确认前重验完整accepted图及确切终审/预览字节，SQLite提交前再次核对文件指纹和Runtime快照；文件与SQLite没有跨介质原子事务，后续读取仍校验字节。来源损坏等失败稳定阻断，没有扩大owner或作者权限。

实际双版本链验证：第一版确认后，第二版从Research到预览的每一步仍可读取第一版；拒绝第二版保持原活动版，再明确确认第二版才切换。读取端按活动指针的精确确认时间匹配confirmed记录，历史rejected不使合法确认失效。Tutor上下文和引用索引使用同一已解析活动课程；阅读接口保留原JSON字节并禁止缓存。确认/拒绝/重复确认不增加作者或SDK调用。

前端相关读取接线通过tsc/Vite构建与oxlint（保留既有warning）。HTTP类型从实际FastAPI OpenAPI离线生成，CSL schema类型精确比对无漂移。H5不以完整H6生成中心UI作为收口前置；当前尚无创建/操作/候选预览的HTTP/UI入口。

## O5：真实子进程启动与attach（首切片隔离通过，整体进行中）

`executor.start_harness_step()` 在父进程按计划认领，pid留空；启动固定 `job_runner --harness-step`，Store一次CAS登记真实child PID后才经stdin交付有界owner能力和原计划。token不进入argv/env/日志/读接口。child先用stdlib校验显式目录和pipe，再导入应用，attach同一claim，不再次认领，也不进入legacy catalog生命周期。

真实Research child → Plan child使用实际独立循环/SDK协议替身/真实SQLite，身份、Gate及父账本连续；Plan接受后展开3节及下游7项图。原请求重放不再次spawn。空pipe及缺明确目录在SQLite/SDK前退出。目前每child仅执行一个WorkItem，完整后台链路推进与人工操作/停机恢复仍待完成。

`o5-first-worker-full-01.json`：**795项全量通过，0失败/错误/跳过**，29.15秒；10,835次SQLite连接均在隔离根，6个进程守卫、322个MockTransport客户端构造（包含H3每请求派生客户端），禁止操作0；测试期间代码未变，原2,689项/2,186文件保护复核未变。报告包含O4和O5首worker切片的精确源快照；不能据此宣称后续故障恢复修改已验证。相关Runtime/executor/job_runner/Store严格mypy通过；Store保留一条继承E501。

## O5：后台全链推进与显式操作（隔离链路通过）

新增同一固定后台入口的 `--harness-run` 分支，由 `executor.start_harness_step(..., run_to_preview=True)` 调用。父进程认领并登记PID后经stdin交付能力；child执行当前WorkItem、结算、刷新确定性DAG，再认领下一项。循环只推进持久依赖，不编排新的Agent推理：各Research/Prep作者/审查仍有独立prompt、工具、回填与终止条件。Revision/BudgetRun与首项固定一致；全局blocked/cancelled、待确认、身份或预算变化立即退出，普通轮询不恢复。单个真实child完成Research→Plan→3节→终审→精确预览，共7个独立Attempt；领域确认后读取与候选同SHA、同原字节。

人工操作分别验证：

- `continue`：使用当前只读恢复计划，经原BudgetRun和新epoch认领，不修改已接受成果。
- `new_budget`：原计划指纹及原BudgetRun/epoch进入授权依据，相同请求返回原BudgetRun，变更额度或理由不能借原key追加；旧ledger和局部unknown/计数原样保留。真实1秒临时BudgetRun由迟到SDK协议响应自然耗尽，continue拒绝；明确追加300秒后恢复到精确预览。生产初始2700秒政策未改变。
- `new_revision`：新的完整已批准契约才建立新图，原请求幂等；冻结考核错误或拒绝预览后可显式建新版本。旧accepted成果和活动版本不原地修改，准备/拒绝新版本时旧确认版仍可读。
- `cancel`：Store先事务撤销owner、推进epoch并关闭预算，再核对真实PID/进程组后尽力SIGTERM；实际在途请求取消、重复取消及旧token保存均验证。撤权是确定性事实，发信号不等于已经证明进程死亡；无法识别的PID不发信号。

强杀恢复有严格的证据边界：

1. 首节accepted、根worker活动phase已持久闭合、SQLite结算前 `SIGKILL`：确认旧PID已死，锁定原ledger，复核身份、唯一根phase、未决请求和快照；通过Store原结算事务幂等登记interrupted，重复操作不二扣。同BudgetRun继续s2/s3，s1确切字节及作者调用次数不变。
2. 请求started、根phase未闭合时 `SIGKILL`：保留旧owner、原ledger、unknown和预占，重复对账仍返回 `unclosed_worker_phase`，恢复计划为inspect且不spawn。不能事后推算本地尾部活动时间，不采用停机墙钟、不清started退款，也不以新预算掩盖完整性未知。

根phase未闭合的任意强杀点**尚不支持直接续跑**。只读反例与取舍见 `.debug/o5-audit/crash-accounting-analysis.md`。当前按既定“全局完整性未知→inspect”规则阻断，符合H5必要故障闭环；若要扩大可直接恢复的故障点，需要先审阅执行前保守覆盖的有限方案，留待H7，不以本次支持的闭合边界冒充任意点恢复。

本切片实际链路还发现并修复两项实现缺陷：新BudgetRun恢复仍沿用旧检查点 `budget_exhausted` halt，现只在已授权预算身份变化时解除该stop，保留所有局部用量；单节入口原先重复扣除终审120秒预留，现单节仅使用Plan已分配的写作deadline，终审仍由独立WorkItem受原额度约束。300秒追加案例中各节不足120秒仍完成，未通过提高测试额度掩盖重复预留。

## O6：一个权威生命周期与读取收口（隔离链路通过）

只读调用链审计见 `.debug/o5-audit/o6-authority-map.md`；O5集成独立审阅见 `.debug/o5-audit/o5-integration-review.md`。新child在应用导入前选择Harness分支，不进入legacy catalog生命周期，不调用旧静态publisher；真实全链验证旧生命周期表及课程静态目录未变。Store结算与中断对账复用同一事务helper，取消复用原撤权helper。

修复两个有证据的权威遗漏：已挂载的 `CourseDetailPage` 主课/先修改走活动课程API；catalog与outline仅对legacy课程惰性查询旧incomplete绑定，不能由旧草稿记录隐藏已确认Harness课程。新增回归证明纯Harness列表不查询旧生命周期、混合列表仍过滤旧草稿。旧worker、binding、Prep检查点与publisher仍有历史课程/笔记入口职责，没有整段删除或skip其测试。

| 能力链 | 唯一权威/入口 | 完成层级与证据 |
| --- | --- | --- |
| 启动与授权 | `start_approved_harness_task()`、Store原子初始图 | 隔离链路通过；`test_harness_startup`、实际vertical |
| Research→Plan | 各独立循环、H3父账本、H4报告、Store接受 | 隔离链路通过；`test_harness_vertical`实际循环与协议替身 |
| 逐节→补审/修订 | 同一WorkItem候选、当前owner、登记检查点及审查收据 | 隔离链路通过；accepted跳过、saved候选不作者、受限修订 |
| 后台推进 | `executor`→固定`job_runner --harness-run`→Runtime确定性DAG | 隔离链路通过；真实child7项/7Attempt同Revision/BudgetRun |
| 恢复及人工操作 | 只读计划＋Store CAS/epoch/请求幂等 | 隔离链路通过；kill/reconcile/continue、耗尽/new_budget、new_revision、live cancel |
| 终审→预览→读取 | 完整图Gate、精确候选、显式确认、active指针、`course_reader`/Tutor | 隔离链路通过；双版本、重复确认、原字节读取 |
| HTTP操作/生成中心UI | 尚无H5创建/操作入口，不以旧标题补造批准 | 未接线；H6范围。既有阅读接口与页面已接活动读取 |

`settings.web_public_courses` 仍指向checkout的 `apps/web/public/courses`，**不随DATA_DIR迁移**。新链未调用publisher及全链目录不变是本次证据；测试写入守卫本身不能证明正式部署配置安全。正式启用仍须核查全部路径，不可从本次隔离通过推断可以上线。

## 本次最终验证与可重复入口

最终报告：`.debug/harness-h5-o1-o2-20261129/o5-o6-full-01.json`，**825项全量通过，0失败/错误/跳过**，41.184秒。13,254次SQLite连接均在隔离根；14个真实Harness子进程、418次MockTransport客户端构造（含每请求派生客户端）及显式loopback夹具；真实供应商/外网/越界写入/越界SQLite等禁止操作0。测试期间源快照未变，原目录2,689项/2,186文件保护复核未变。

实际成功和故障运行的身份、候选/报告哈希、epoch、用量及完整ledger另存到报告的 `sandbox-o5-o6-full-01/observed-*.json`：完整child确认、闭合phase强杀恢复、未闭合请求inspect、live cancel、显式新预算，共5份。临时DB清理后仍可核对这些记录；代码/守卫哈希、命令及逐项失败历史保留，不用最终绿结果覆盖诊断过程。

可重复命令（从本隔离树根运行；label每次唯一，现有证据拒绝覆盖）：

```sh
/Users/zhangyu/CodeDevelopment/ai-classroom/apps/api/.venv/bin/python -B \
  .debug/harness-h5-o1-o2-20261129/run_guarded_tests.py \
  --label h5-replay-UNIQUE --discover
```

守卫在应用/测试导入前设置临时DATA_DIR、课程、trace、KB、artifact、ledger和Research/Prep输出根，只有登记的实际child继承守卫及SDK协议替身。禁止直接以生产配置导入应用跑全量，也禁止直接手工运行 `job_runner --harness-run`：该内部入口需要父认领、PID CAS与stdin能力，不是新的自由文本点单接口。

最终静态检查：15个本轮相关源/测试文件Ruff、`git diff --check`、8个相关生产模块严格mypy定向检查（`--follow-imports=silent`）、前端tsc/Vite构建及oxlint通过，保留既有前端warning。普通严格mypy递归检查另报未修改 `outline_attribution.py` 的两项既有错误，未声称全库mypy通过；该文件与接手SHA一致，证据 `o5-o6-inherited-mypy-source.json`。Store另保留一条接手已有E501，不作无关格式化。HTTP/CSL契约的离线生成与漂移核对见O4证据，本轮未修改其schema。

## 限制与后续

以上只完成已授权的H5离线接线与必要验收。H0历史正式库差异未归因；H6创建/操作/候选预览HTTP及完整UI、H7更广故障组合/未闭合活动尾部的前向覆盖、H8真实模型质量Eval均未完成，正式迁移和启用也未授权。笔记材料无定位证据与Plan Gate要求的兼容缺口保留已记录分析；本次只证明显式Research新Task路径，不宣称全部历史/笔记入口已迁入新链，未伪造来源或降低Gate。

没有正式DB/知识库写入、迁移、真实模型/外网、正式启用/发布或推送。本轮没有提交，避免将继承的未提交修改混入成果；新接线仍仅在隔离树，未复制回运行热重载服务的原目录。回退只需不启用/不接入新创建入口，保留Task、旧账本、候选和已确认版本，不清库、不自动回退旧循环重跑。
