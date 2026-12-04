/* Independent interaction prototype. No business API, generation, or task mutations. */
const courses = [
  {
    chapter: "定位与骨架篇", short: "链路总览", title: "RAG 后端总览：三段职责与端到端数据流",
    lead: "把 RAG 拆成检索、上下文组装与生成三段，先看清数据如何流动，再决定后续实验应该观察什么。",
    goals: ["画出从用户问题到最终回答的端到端数据流，并标出每一步的输入与输出。", "区分离线索引与在线问答的职责，解释检索结果为什么还不能直接等同于答案。", "识别检索质量、上下文质量和生成质量各自可能造成的失败。"],
    scope: ["离线：资料接入、切分、表示与索引。", "在线：查询处理、召回、重排、上下文组装与生成。", "横向观察：证据引用、延迟、成本与失败定位。"],
    actions: ["选择一份熟悉的技术文档和三个具体问题，用图说明回答所需的信息经过哪些节点。", "为每一段定义一份最小观察记录：检索结果、实际进入模型的上下文、最终回答。", "构造一个资料缺失的例子，说明系统应该如何暴露不确定性。"],
    checks: ["能用同一个问题贯穿三段链路，所有输入输出都有明确落点。", "遇到回答错误时，能提出需要检查的中间产物，而不是直接归因于模型。", "能说明当前实验结论的适用范围，不把单个成功案例当作整体效果。"],
    prerequisite: "默认具备后端开发、HTTP 和数据库基础。向量检索与大模型调用的经验不作为已掌握条件；相关概念在后续课程内建立。",
    evidence: "示例将以公开技术文档和可检查的中间产物组织学习。这里只演示课程要求的阅读方式，未绑定真实来源或审查结果。"
  },
  {
    chapter: "检索篇", short: "切分与召回", title: "检索链路（一）：语料切分、索引表示与召回",
    lead: "同一份资料，为什么换一种切分方法，答案就找不到了？这一课用可对照的检索实验，连接语料组织与召回结果。",
    goals: ["解释切分边界、重叠范围和元数据如何影响可被检索到的证据。", "区分关键词检索与向量检索解决的问题，说明各自可能遗漏什么。", "根据实际命中片段判断召回质量，而不只关注是否返回了结果。"],
    scope: ["切分：段落与标题边界、固定长度、重叠窗口，以及原文定位信息的保留。", "表示：关键词索引与稠密向量的基本差异，不推导训练细节。", "召回：查询到候选片段的过程，以及片段粒度与候选数量的取舍。"],
    actions: ["用同一份公开文档建立两组切分结果：一组按固定长度，一组保留标题与段落边界；保存参数和原文位置。", "准备一组包含专有名词、同义表达和跨段信息的问题，分别观察两组切分下的检索结果。", "选出至少一个失败案例，沿着问题、候选片段、缺失证据三个层面记录原因，再只改一个变量复查。"],
    checks: ["实验使用相同资料与问题集；每次对比明确写出改变的变量。", "能回到原文解释一次命中与一次遗漏，并说明是切分、表示还是查询造成的。", "能提出有依据的下一步调整，同时列出该调整可能牺牲的上下文完整性或检索成本。"],
    prerequisite: "需要先能识别 RAG 的离线索引与在线问答两条路径。第 1 课只是建议先修顺序，并不代表你已经完成或掌握。",
    evidence: "实验数据、问题集与命中片段应能逐项回查。不同资料结构、语言和查询类型可能得到不同结论；案例不预设某个切分长度是通用最优值。"
  },
  {
    chapter: "检索篇", short: "混合与重排", title: "检索链路（二）：混合检索、重排与上下文增强",
    lead: "当单一路径找不全或排不准时，先明确失败发生在哪一步，再判断是否需要混合检索、重排或上下文增强。",
    goals: ["区分召回覆盖与排序相关性，解释混合检索和重排各自介入的位置。", "比较关键词与语义候选合并前后的证据覆盖变化。", "用收益、延迟和复杂度共同评价检索增强方案。"],
    scope: ["候选融合与去重、重排前后的候选范围。", "Contextual Retrieval 等上下文增强思路的作用位置与前置条件。", "额外调用、索引更新与在线延迟的工程成本。"],
    actions: ["复用同一份资料与问题集，记录基础召回的遗漏和排序问题。", "分别加入候选融合与重排，保留每一步的候选集合及次序。", "针对一项改善和一项退化，回查证据并解释可能原因。"],
    checks: ["每种增强手段都有明确针对的失败类型。", "能够用命中证据与排序结果支持改善判断。", "记录新增成本，不以单一指标上涨代替整体评价。"],
    prerequisite: "建议先理解切分、表示与召回，并有一组可复用的查询和检索记录。先修关系仅用于安排学习，不自动标记掌握。",
    evidence: "公开方法说明用于理解机制，具体收益需在自己的语料和问题集上验证。此案例不提供未经实验的效果数字。"
  },
  {
    chapter: "生成篇", short: "上下文与生成", title: "生成链路：上下文组装、模型调用与边缘情况",
    lead: "找到相关资料之后，还需要决定把哪些证据、以什么顺序交给模型，以及证据不足或互相冲突时如何回答。",
    goals: ["解释候选片段到最终上下文之间的筛选、去重和组织过程。", "设计带有来源定位的回答输出，区分证据与推断。", "识别上下文截断、证据冲突与无答案等边缘情况。"],
    scope: ["上下文预算、片段排序、重复内容与来源标记。", "模型请求和响应的可观察记录。", "资料不足、相互矛盾和请求失败时的用户反馈。"],
    actions: ["给同一个问题准备两种上下文组织方式，检查模型实际接收的内容。", "设计有答案、无答案和证据冲突三类问题，分别记录输出。", "逐条检查引用是否支持对应结论，并记录无法支持的断言。"],
    checks: ["回答能追溯到确切上下文片段。", "能够区分检索遗漏与模型没有正确使用证据。", "证据不足时能清楚表达限制，不编造缺失依据。"],
    prerequisite: "建议先掌握候选片段与召回结果的含义。具体模型的请求格式属于后续实现细节，不在此处预设。",
    evidence: "不同模型与上下文预算会改变输出行为。实验需要保留请求与证据版本，避免把提示词变化和检索变化混在同一次对比中。"
  },
  {
    chapter: "评估与迭代篇", short: "评估设计", title: "效果评估（一）：维度框架、指标与评估方案",
    lead: "让“这个回答看起来还行”变成可以讨论的判断：分别检查资料有没有找到、证据有没有用对，以及答案是否完成了问题。",
    goals: ["把检索质量、证据使用与回答完成度拆成可独立检查的维度。", "设计覆盖常见任务与失败类型的问题集。", "解释人工评价与自动指标各自能说明什么、不能说明什么。"],
    scope: ["问题集、参考证据、判断标准与标注一致性。", "检索覆盖、引用支持与回答质量的分层评价。", "成本、延迟和数据版本作为实验记录的一部分。"],
    actions: ["从真实学习目标中整理一组问题，并标注所需证据和通过条件。", "对一批回答做人工检查，将错误归到对应链路。", "选择一项可重复的指标，检查其结论是否与具体案例一致。"],
    checks: ["每个评价维度有明确对象与判定标准。", "能够指出指标上涨但实际回答退化的可能情况。", "结果可以复查，未覆盖的问题类型被明确列出。"],
    prerequisite: "建议先了解完整检索与生成链路，并保留可回查的中间产物。不要求已有评测平台经验。",
    evidence: "评估结论依赖样本、标注和运行配置。案例数量有限时应明确不确定性，不把局部结果推广为全场景结论。"
  },
  {
    chapter: "评估与迭代篇", short: "诊断与迭代", title: "评估驱动迭代：瓶颈定位与公开工程实例",
    lead: "从一组具体失败出发，判断先改哪一段；通过一次变量清楚、结果可回查的迭代，建立自己的排查顺序。",
    goals: ["根据分层评估结果识别优先处理的瓶颈。", "把工程实例中的方法映射到自身场景，并核对前提。", "制定同时包含收益、代价和停止条件的改进实验。"],
    scope: ["失败聚类、瓶颈假设、最小改动与复查。", "公开工程案例的上下文、技术选择与适用边界。", "版本记录、退化样本与后续改进优先级。"],
    actions: ["从已有记录选出一类高频失败，写下可检验的原因假设。", "只改变一个主要变量，使用相同问题集观察前后变化。", "写一份简短迭代记录：改善了什么、损失了什么，以及下一步是否值得继续。"],
    checks: ["结论直接关联失败样本和中间产物。", "能区分有效改善、结果无变化与代价过高三种情况。", "保留退化案例和适用限制，不只展示成功结果。"],
    prerequisite: "建议先完成一组有标准、有证据的链路评估。课程顺序不替代对实际基础的确认。",
    evidence: "公开工程实例只提供参考机制和经验。数据规模、团队约束和服务目标不同，不能直接照搬其收益或架构。"
  }
];

const icon = (name, className = "") => `<svg class="icon ${className}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
const overview = document.querySelector("#overview");
const focusView = document.querySelector("#focus-view");
const focusContent = document.querySelector("#focus-content");
const focusNavigation = document.querySelector("#focus-navigation");
const contextSummary = document.querySelector("#context-summary");
const announcement = document.querySelector("#announcement");
let mode = "overview";
let selectedCourse = 1;
let origin = null;
let draft = "";

const chapters = [...new Set(courses.map((course) => course.chapter))];
document.querySelector("#course-outline").innerHTML = chapters.map((chapter, chapterIndex) => {
  const entries = courses.map((course, index) => ({ course, index })).filter(({ course }) => course.chapter === chapter);
  return `<details class="chapter" id="chapter-${chapterIndex}" open><summary>${icon("chevron")}<span>${chapter}</span><small>${entries.length} 课</small></summary><div class="chapter-courses">${entries.map(({ course, index }) => `<button class="course-open" id="open-course-${index}" data-course="${index}" aria-label="展开第 ${index + 1} 课学习要求：${course.title}"><span class="course-number">${String(index + 1).padStart(2, "0")}</span><span class="course-title">${course.title}</span><span class="course-action">学习要求${icon("expand")}</span></button>`).join("")}</div></details>`;
}).join("");

function resizeDraft(field) {
  if (field.getClientRects().length === 0) return;
  field.style.height = "auto";
  field.style.height = `${field.scrollHeight + 2}px`;
}

function syncDrafts() {
  document.querySelectorAll(".draft-field").forEach((field) => {
    field.value = draft;
    resizeDraft(field);
  });
  const preview = document.querySelector("#draft-preview");
  const text = draft.trim();
  const characters = [...text];
  const summary = [...text.replace(/\s+/gu, " ")];
  preview.textContent = text ? `${summary.slice(0, 90).join("")}${summary.length > 90 ? "……" : ""}` : "想补充实验偏好或学习重点？";
  preview.classList.toggle("empty", !text);
  document.querySelector("#draft-meta").textContent = text ? `已保留 ${characters.length} 字草稿${characters.length > 90 ? "，此处为摘要；展开查看和编辑全文。" : "，仅在当前页面保留，不会发送。"}` : "完整编辑也在专注模式中进行，返回后会显示草稿摘要。";
}

function draftMarkup() {
  return `<div class="draft-area focus-draft"><label for="focus-draft">补充学习需求 <span>草稿</span></label><textarea id="focus-draft" class="draft-field" rows="3" placeholder="记录你想补充的学习需求……"></textarea><p class="field-help">与双栏中的草稿同步，仅保留在当前页面，不会发送。</p></div>`;
}

function renderCourse(index) {
  selectedCourse = index;
  const course = courses[index];
  document.querySelectorAll(".course-open").forEach((button) => {
    const selected = Number(button.dataset.course) === index;
    button.classList.toggle("selected", selected);
    if (selected) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
  });
  document.querySelector("#focus-mode-label").textContent = "大纲专注阅读";
  contextSummary.innerHTML = `<span class="context-marker">学习需求</span><p class="context-text">后端开发基础 · 重点关注检索、生成与效果评估</p><button class="text-button" data-focus="brief">查看需求${icon("expand")}</button>`;
  focusNavigation.innerHTML = `<span class="nav-caption">切换课程</span>${courses.map((item, itemIndex) => `<button class="lesson-tab" data-course="${itemIndex}" aria-current="${itemIndex === index}" aria-label="第 ${itemIndex + 1} 课：${item.title}"><span>${String(itemIndex + 1).padStart(2, "0")}</span>${item.short}</button>`).join("")}`;
  const list = (items, tag = "ul") => `<${tag}>${items.map((text) => `<li>${text}</li>`).join("")}</${tag}>`;
  focusContent.className = "reading";
  focusContent.innerHTML = `<p class="eyebrow">${course.chapter} / 第 ${index + 1} 课，共 6 课 · 学习要求</p><h2 id="focus-title" tabindex="-1">${course.title}</h2><p class="lead">${course.lead}</p><section aria-labelledby="goals-heading"><h3 id="goals-heading"><span class="section-number">01</span>学习目标</h3>${list(course.goals)}</section><section aria-labelledby="scope-heading"><h3 id="scope-heading"><span class="section-number">02</span>内容范围</h3>${list(course.scope)}</section><section aria-labelledby="actions-heading"><h3 id="actions-heading"><span class="section-number">03</span>动手操作</h3>${list(course.actions, "ol")}</section><section aria-labelledby="checks-heading"><h3 id="checks-heading"><span class="section-number">04</span>如何验收</h3><div class="acceptance-box">${list(course.checks)}</div></section><section aria-labelledby="prerequisite-heading"><h3 id="prerequisite-heading"><span class="section-number">05</span>开始前</h3><p>${course.prerequisite}</p></section><section aria-labelledby="evidence-heading"><h3 id="evidence-heading"><span class="section-number">06</span>证据与适用边界</h3><p class="scope-note">${course.evidence}</p></section>`;
  document.querySelector("#focus-footer").innerHTML = `<button class="text-button" data-action="back">${icon("layout")}返回双栏概览</button><div class="lesson-pagination"><button class="pagination-button" data-course="${index - 1}" ${index === 0 ? "disabled" : ""}>${icon("arrow")}上一课</button><button class="pagination-button" data-course="${index + 1}" ${index === courses.length - 1 ? "disabled" : ""}>下一课${icon("arrow", "next-arrow")}</button></div>`;
}

function renderRequirements(section) {
  document.querySelector("#focus-mode-label").textContent = "需求专注阅读";
  contextSummary.innerHTML = `<span class="context-marker">学习大纲</span><p class="context-text">4 篇 · 6 课 · 独立审查通过，等待审阅</p><button class="text-button" data-course="${selectedCourse}">查看大纲${icon("expand")}</button>`;
  focusNavigation.innerHTML = `<button class="section-tab" data-focus="brief" aria-pressed="${section === "brief"}">定位说明</button><button class="section-tab" data-focus="conversation" aria-pressed="${section === "conversation"}">对话记录</button><button class="section-tab" data-focus="draft" aria-pressed="${section === "draft"}">补充需求</button>`;
  focusContent.className = `reading${section === "conversation" ? " full-conversation" : ""}${section === "draft" ? " draft-editing" : ""}`;
  focusContent.innerHTML = section === "draft"
    ? `<p class="eyebrow">学习需求 / 草稿编辑</p><h2 id="focus-title" tabindex="-1">还有哪些想补充的？</h2><p class="lead">记下希望加强的内容、实验偏好，或暂时没想清楚的问题。返回双栏时会保留完整草稿，并以摘要呈现。</p>${draftMarkup()}`
    : section === "brief"
    ? `<p class="eyebrow">学习需求 / 完整定位</p><h2 id="focus-title" tabindex="-1">这次学习，要解决什么问题？</h2><p class="lead">以工程实践为线索，建立 RAG 后端的整体认识，并能通过可回查的实验判断改动是否有效。</p><section><h3><span class="section-number">01</span>想获得的能力</h3><p>学习结束后，能够画出完整链路，解释各环节的职责；遇到回答质量问题时，能先定位证据在哪一步丢失，再设计一次变量明确的改进实验。</p></section><section><h3><span class="section-number">02</span>重点内容</h3><ul><li>检索：从资料切分、索引表示到召回与重排。</li><li>生成：从上下文组织、模型调用到证据不足的处理。</li><li>评估：把问题集、参考证据与通过标准连接起来。</li></ul></section><section><h3><span class="section-number">03</span>当前基础</h3><p>具备后端开发、HTTP 与数据库经验。向量检索与 RAG 评估不视为已经掌握；课程需要解释概念，也要通过具体操作展示取舍。</p></section><section><h3><span class="section-number">04</span>本轮内容边界</h3><p>围绕公开资料与可复查的工程案例展开。暂不连接私人知识库，不扩展到大规模生产部署、模型训练或与当前学习目标无关的基础设施建设。</p></section><section><h3><span class="section-number">05</span>学习方式</h3><p>概念解释、动手实验与案例分析放在同一条主线上。每课给出目标、操作和验收方式，避免只列术语或依赖一个“看起来不错”的演示。</p></section>${draftMarkup()}`
    : `<p class="eyebrow">学习需求 / 对话记录 · 示例</p><h2 id="focus-title" tabindex="-1">从一个问题，整理成学习方向</h2><p class="lead">这里展开完整对话。大纲暂时压成上方摘要，阅读不再被另一列的空白打断。</p><div class="message user-message"><div class="message-label"><span class="avatar user-avatar">我</span><strong>我的需求</strong><span class="conversation-time">第 1 轮</span></div><p>我想系统学一下 RAG 后端。我有后端基础，但看了很多零散文章，还是不清楚一个完整系统应该怎么拆。</p></div><div class="message assistant-message"><div class="message-label"><span class="avatar assistant-avatar">${icon("book")}</span><strong>学习助手</strong></div><p>可以把主线放在资料如何进入系统、问题如何找到证据，以及证据如何成为回答。你更关心先跑通一个示例，还是理解检索和评估中的工程取舍？</p></div><div class="message user-message"><div class="message-label"><span class="avatar user-avatar">我</span><strong>补充重点</strong><span class="conversation-time">第 2 轮</span></div><p>更关心取舍。重点想看检索链路、上下文组装和效果评估。希望有实验，能知道为什么某种改法有效，暂时不用讲大规模部署。</p></div><div class="message assistant-message"><div class="message-label"><span class="avatar assistant-avatar">${icon("book")}</span><strong>学习助手</strong></div><p>那就先建立整条链路，再用相同资料与问题集比较不同方案。课程会保留检索结果和模型上下文，让每一次失败都能回到中间产物解释。</p><p>定位摘要是：以后端经验为起点，覆盖检索、生成和评估；采用公开资料和工程实验；暂不涉及生产部署。示例大纲将按这条主线分成 4 篇、6 课。</p></div>${draftMarkup()}`;
  document.querySelector("#focus-footer").innerHTML = `<button class="text-button" data-action="back">${icon("layout")}返回双栏概览</button><button class="pagination-button" data-course="${selectedCourse}">查看学习大纲${icon("chevron")}</button>`;
  syncDrafts();
}

function openFocus(nextMode, trigger, courseIndex) {
  if (mode === "overview") {
    origin = { scrollY: window.scrollY, trigger };
  }
  mode = nextMode;
  overview.hidden = true;
  focusView.hidden = false;
  if (nextMode === "course") renderCourse(courseIndex);
  else renderRequirements(nextMode);
  document.body.dataset.mode = nextMode;
  const top = focusView.getBoundingClientRect().top + window.scrollY;
  window.scrollTo({ top: Math.max(0, top), behavior: "instant" });
  document.querySelector("#focus-title").focus({ preventScroll: true });
  announcement.textContent = nextMode === "course" ? `已展开第 ${courseIndex + 1} 课学习要求，工作区切换为通栏。` : "已展开学习需求，工作区切换为通栏。";
}

function returnToOverview() {
  if (mode === "overview") return;
  mode = "overview";
  document.body.dataset.mode = mode;
  focusView.hidden = true;
  overview.hidden = false;
  syncDrafts();
  const previous = origin;
  origin = null;
  if (previous) {
    previous.trigger?.focus({ preventScroll: true });
    window.scrollTo({ top: previous.scrollY, behavior: "instant" });
  }
  announcement.textContent = "已返回双栏，草稿、目录展开状态和阅读前的位置已保留。";
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button || button.disabled) return;
  if (button.dataset.action === "back") returnToOverview();
  else if (button.dataset.course !== undefined) {
    const index = Number(button.dataset.course);
    if (index >= 0 && index < courses.length) openFocus("course", button, index);
  } else if (button.dataset.focus) openFocus(button.dataset.focus, button);
});

document.addEventListener("input", (event) => {
  if (!event.target.matches(".draft-field")) return;
  draft = event.target.value;
  syncDrafts();
});

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || event.isComposing || event.defaultPrevented || mode === "overview") return;
  if (event.target.closest("input, textarea, select, [contenteditable='true']")) return;
  event.preventDefault();
  returnToOverview();
});

window.addEventListener("resize", () => document.querySelectorAll(".draft-field").forEach(resizeDraft));
document.body.dataset.mode = mode;
