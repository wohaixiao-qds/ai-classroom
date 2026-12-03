const books = [
  {
    id: "agent-harness", title: "Agent Harness", subject: "围绕工具、上下文、可靠执行与评估建立系统认识。",
    parts: 4, lessons: 8, prepared: 8, learned: 5, tone: "success", status: "学习中",
    cover: "harness", coverTitle: "Agent<br>Harness", note: "已学 5 / 8 课 · 可继续阅读", progress: [100, 100, 50, 0],
  },
  {
    id: "agent-harness-panorama", title: "Agent Harness 全景", subject: "从整体结构梳理模型、工具、运行时与交付的关系。",
    parts: 4, lessons: 7, prepared: 0, learned: 0, tone: "neutral", status: "待开始",
    cover: "panorama", coverTitle: "Agent Harness<br>全景", note: "目录已规划 · 尚未生成课件", progress: [0, 0, 0, 0],
  },
  {
    id: "harness-eval", title: "harness eval 层建设", subject: "理解评估案例、执行轨迹与回归判断各自能回答什么。",
    parts: 4, lessons: 7, prepared: 1, learned: 0, tone: "info", status: "待开始",
    cover: "eval", coverTitle: "harness eval<br>层建设", note: "已出 1 课 · 可开始阅读", progress: [0, 0, 0, 0],
  },
];

const parts = [
  { title: "认识 Harness", subtitle: "先建立整体结构", courses: [
    { n: 1, title: "Harness：从模型到系统", goal: "区分模型能力、Agent 行为与运行时提供的约束。", complete: true },
    { n: 2, title: "Agent 循环与任务边界", goal: "理解行动、观察和终止条件如何构成一个工作循环。", complete: true },
  ] },
  { title: "工具与上下文", subtitle: "让行动有输入，也有回填", courses: [
    { n: 3, title: "工具协议与观察回填", goal: "把工具定义、执行结果和失败反馈连成可检查的接口。", complete: true },
    { n: 4, title: "上下文与记忆", goal: "判断哪些信息应该留在当前上下文，哪些需要持久保存。", complete: true },
  ] },
  { title: "可靠执行", subtitle: "明确权限，再讨论恢复", courses: [
    { n: 5, title: "护栏与沙箱", goal: "区分内容护栏、工具权限与执行隔离，识别每层的能力边界。", complete: true, multi: true },
    { n: 6, title: "持久化与故障恢复", goal: "沿任务身份、检查点和副作用边界恢复工作，而非从头重来。", current: true },
  ] },
  { title: "评估与演进", subtitle: "从一次结果走向持续判断", courses: [
    { n: 7, title: "Harness Eval：评估与回归", goal: "区分程序检查、语义审查和人工验收，建立可比较的案例。" },
    { n: 8, title: "从轨迹到持续改进", goal: "以真实轨迹定位问题，保留失败证据，并验证改动是否有效。" },
  ] },
];

function cover(book, compact = false) {
  return `<div class="cover lib-cover lib-cover--${book.cover}${compact ? " lib-cover--compact" : ""}" aria-hidden="true">
    <span class="lib-cover__serial">研读文册 ${String(books.indexOf(book) + 1).padStart(2, "0")}</span>
    <strong>${book.coverTitle}</strong>
    <span class="lib-cover__diagram"><i></i><i></i><i></i><i></i><b></b></span>
    <span class="lib-cover__foot">${book.parts} 篇 · ${book.lessons} 课</span>
  </div>`;
}

function partProgress(book) {
  return `<div class="lib-part-progress" aria-label="已学 ${book.learned} / ${book.lessons} 课">${book.progress.map((value, index) => `<span title="第 ${index + 1} 篇学习进度"><i style="width:${value}%"></i></span>`).join("")}</div>`;
}

export function renderLibrary({ icon }) {
  return `<div class="lib-page">
    <header class="page-header">
      <div><h1>学习</h1><p class="text-muted">回到正在读的内容，也给到期的知识留一点时间。</p></div>
      <div class="heading-actions"><button class="button button--primary" data-page="studio">${icon("plus", 17)}创建学习计划</button></div>
    </header>

    <section class="lib-today" aria-label="今日学习">
      <article class="surface lib-resume">
        <div class="lib-resume__copy">
          <div class="lib-eyeline">${icon("bookmark", 15)}阅读位置示例<span class="lib-eyeline__dot"></span><span>Agent Harness</span></div>
          <h2>护栏与沙箱</h2>
          <p class="text-muted">上次读到「进程隔离与权限边界」。带着具体问题回读，让概念落到执行过程。</p>
          <div class="lib-resume__bottom"><button class="button button--primary" data-page="reader">继续阅读${icon("arrow-right", 16)}</button><button class="button button--ghost" data-page="course">课程详情</button></div>
        </div>
        <div class="lib-resume__location"><span class="lib-reading-mark">${icon("book-open", 25)}</span><strong>阅读断点</strong><span>位置自动保存</span><div class="lib-dot-track" aria-label="全书已学5课">${Array.from({ length: 8 }, (_, i) => `<i class="${i < 5 ? "is-complete" : ""}"></i>`).join("")}</div><span class="text-small text-muted">全书已学 5 / 8 课</span></div>
      </article>
      <article class="surface lib-review">
        <div class="lib-review__heading"><span class="lib-eyeline">${icon("rotate-ccw", 15)}到期复习</span><span class="badge" data-tone="warning">今日到期</span></div>
        <div class="lib-review__count"><strong>34</strong><span>项</span></div>
        <p class="text-muted">复述检查点与闪卡已进入复习排期。<br>从一条开始，回忆后再对照。</p>
        <button class="button button--secondary" data-modal="checkpoint">开始复习${icon("arrow-right", 16)}</button>
      </article>
    </section>

    <section class="lib-shelf" aria-labelledby="lib-shelf-title">
      <div class="section-heading"><div><h2 id="lib-shelf-title">我的书架 <span class="lib-heading-count">3</span></h2><p class="text-muted">课程按书组织；已出课件与学习完成分别记录。</p></div></div>
      <div class="lib-books">${books.map(book => `<article class="surface lib-book">
        <div class="lib-book__top">${cover(book)}<span class="badge lib-book__status" data-tone="${book.tone}">${book.status}</span></div>
        <div class="lib-book__body"><h3><button class="lib-book__title" data-page="book" data-book="${book.id}"><span>${book.title}</span>${icon("arrow-up-right", 16)}</button></h3><p class="lib-book__description text-muted">${book.subject}</p>
          <dl class="lib-book__numbers"><div><dt>目录</dt><dd>${book.parts} 篇 ${book.lessons} 课</dd></div><div><dt>已出</dt><dd>${book.prepared} <small>/ ${book.lessons}</small></dd></div><div><dt>已学</dt><dd>${book.learned} <small>/ ${book.lessons}</small></dd></div></dl>
          ${partProgress(book)}<div class="lib-book__progress-label"><span>分篇学习进度</span><strong>${book.learned ? "63%" : "尚未开始"}</strong></div>
        </div>
        <footer class="lib-book__footer"><p>${book.note}</p><button class="button button--ghost" data-page="book" data-book="${book.id}" aria-label="查看《${book.title}》目录">查看目录${icon("arrow-right", 15)}</button></footer>
      </article>`).join("")}</div>
    </section>

    <section class="lib-study-note" aria-label="学习记录说明">${icon("circle-check", 17)}<p>阅读位置会自动保存。课程完成以学习记录和检查点结果为准，打开课件不会自动标记为学会。</p></section>
  </div>`;
}

function courseRow(course, icon) {
  const state = course.complete ? "已学完" : course.current ? "下一课" : "未学习";
  const files = course.multi ? ["护栏与沙箱", "工具权限与执行边界"] : [course.title];
  return `<li class="book-course${course.current ? " book-course--current" : ""}">
    <details${course.multi || course.current ? " open" : ""}>
      <summary><span class="book-course__number">${String(course.n).padStart(2, "0")}</span><span class="book-course__state ${course.complete ? "is-complete" : course.current ? "is-current" : ""}">${icon(course.complete ? "check" : course.current ? "play" : "minus", 15)}</span><span class="book-course__name"><strong>${course.title}</strong><span>${course.goal}</span></span><span class="book-course__meta">${course.multi ? `<span class="book-pieces">2 片课件</span>` : ""}<span class="badge" data-tone="${course.complete ? "success" : course.current ? "info" : "neutral"}">${state}</span></span><span class="book-course__chevron">${icon("chevron-down", 16)}</span></summary>
      <div class="book-course__expanded">${course.multi ? `<p class="book-course__explanation">这门大纲课包含两片互补课件。两片均完成，才计为本课学完。</p>` : ""}<ul class="book-files">${files.map((title, index) => `<li><span class="book-file-icon">${icon("file-text", 16)}</span><span class="book-file-name">${title}${course.multi ? `<small>课件 ${index + 1} / 2</small>` : ""}</span><span class="book-file-state">${course.complete ? `${icon("circle-check", 15)}已学` : "已出课"}</span><button class="button button--ghost" data-page="${course.n === 5 ? "course" : "reader"}">${course.complete ? "回看" : "阅读"}${icon("arrow-right", 14)}</button></li>`).join("")}</ul>${course.n === 5 ? `<button class="book-detail-link" data-page="course">查看学习目标、检查点与笔记${icon("arrow-up-right", 14)}</button>` : ""}</div>
    </details>
  </li>`;
}

export function renderBook({ icon }) {
  return `<div class="book-page">
    <nav class="lib-breadcrumb" aria-label="当前位置"><button data-page="library">学习</button>${icon("chevron-right", 13)}<span>Agent Harness</span></nav>
    <header class="page-header"><div><h1>Agent Harness</h1><p class="text-muted">把模型放进一个可以行动、观察、约束与恢复的系统。</p></div><div class="heading-actions"><button class="button button--primary" data-page="reader">继续读第 6 课${icon("arrow-right", 16)}</button></div></header>

    <section class="surface book-overview" aria-label="书籍概览">
      <div class="book-overview__intro">${cover(books[0], true)}<div><span class="badge" data-tone="success">学习中</span><h2>从执行循环到可验证的交付</h2><p class="text-muted">理解工具、上下文、护栏、恢复与评估之间的联系。每课保留来源与学习检查，按自己的节奏逐项推进。</p><div class="book-overview__facts"><span>${icon("layers", 15)}4 篇</span><span>${icon("book-open", 15)}8 门大纲课</span><span>${icon("file-check", 15)}已出 8 课</span></div></div></div>
      <div class="book-overview__progress"><div><span class="text-small text-muted">全书学习进度</span><strong>5 <small>/ 8</small></strong></div>${partProgress(books[0])}<p><span>已学完 5 门大纲课</span><span>63%</span></p></div>
    </section>

    <div class="book-layout"><section aria-labelledby="book-toc-title"><div class="section-heading book-toc-heading"><h2 id="book-toc-title">课程目录</h2><span class="text-small text-muted">按学习顺序 · 展开查看课件</span></div>
      <p class="book-example-note">目录设计示例 · 下方课名、顺序、课件关联与进度分布用于展示界面，不作为当前生成结果。</p><div class="surface book-toc">${parts.map((part, index) => `<section class="book-part"><header><span class="book-part__index">${String(index + 1).padStart(2, "0")}</span><div><h3>${part.title}</h3><p>${part.subtitle}</p></div><span class="text-small text-muted">2 课</span></header><ol>${part.courses.map(course => courseRow(course, icon)).join("")}</ol></section>`).join("")}</div>
    </section>

    <aside class="book-aside">
      <section class="surface book-next"><div class="lib-eyeline">${icon("arrow-right", 15)}下一步</div><span class="text-small text-muted">第 6 / 8 课</span><h3>持久化与故障恢复</h3><p class="text-muted">当一次执行被打断，哪些状态可以复用，哪些副作用必须重新核对？</p><button class="button button--primary" data-page="reader">开始阅读${icon("arrow-right", 15)}</button></section>
      <section class="book-side-section"><h3>${icon("route", 17)}学习如何计入进度</h3><ul><li>每门大纲课可关联一片或多片课件。</li><li>多片课件全部完成，整门课才标记为已学。</li><li>全书完成后可进行综合复测，薄弱检查点优先。</li></ul></section>
      <section class="book-side-section"><h3>${icon("link", 17)}调研来源</h3><p class="text-muted">目录的学习顺序与内容范围保留调研依据。来源记录和正文审查分别查看。</p><details class="book-source-details"><summary>查看来源与原文记录${icon("chevron-down", 14)}</summary><ul><li>Agent 循环、工具与运行时</li><li>上下文管理与持久化</li><li>护栏、隔离与评估方法</li></ul><button class="button button--ghost" data-page="evidence">查看原文对照${icon("arrow-up-right", 14)}</button></details></section>
    </aside></div>
  </div>`;
}

export function renderCourse({ icon }) {
  return `<div class="course-page">
    <nav class="lib-breadcrumb" aria-label="当前位置"><button data-page="library">学习</button>${icon("chevron-right", 13)}<button data-page="book">Agent Harness</button>${icon("chevron-right", 13)}<span>护栏与沙箱</span></nav>
    <header class="page-header"><div><div class="course-heading-meta"><span>Agent Harness · 第 5 / 8 课</span><span class="badge" data-tone="success">已学完</span></div><h1>护栏与沙箱</h1><p class="text-muted">为内容判断、工具权限与进程隔离分别建立清晰的边界。</p></div><div class="heading-actions"><button class="button button--secondary" data-modal="note-draft">${icon("file-pen-line", 16)}生成笔记草稿</button><button class="button button--primary" data-page="reader">${icon("book-open", 17)}阅读课程</button></div></header>

    <p class="book-example-note">完成态设计示例 · 下方章节、检查点、先修关系与来源摘要用于展示页面，不代表实际学习记录。</p><section class="surface course-completion" aria-label="学习完成情况示例"><div class="course-completion__status">${icon("circle-check", 23)}<div><strong>本课学习已完成</strong><span>阅读已打卡，全部检查点已通过，可预览笔记草稿。</span></div></div><div class="course-completion__facts"><span><strong>3</strong> 节内容</span><span><strong>3 / 3</strong> 检查点</span><span><strong>2</strong> 片关联课件</span></div></section>

    <div class="course-layout"><div class="course-main">
      <section class="course-section"><div class="section-heading"><h2>本课学习目标</h2></div><ul class="course-goals"><li><span>${icon("check", 15)}</span><p>能说明内容护栏检查什么，以及它为什么不能替代执行隔离。</p></li><li><span>${icon("check", 15)}</span><p>能从文件、网络、进程与凭据四个方面，描述一个工具需要的最小权限。</p></li><li><span>${icon("check", 15)}</span><p>面对一次越界动作，能判断应在哪一层阻断，并说明保留哪些失败证据。</p></li></ul></section>

      <section class="course-section"><div class="section-heading"><h2>本课目录</h2><span class="text-small text-muted">3 节 · 每节含学习检查</span></div><div class="surface course-sections">${[
        ["先分清三条边界", "输入输出检查、工具授权与执行隔离各司其职。", "护栏阻断后，哪些动作仍可能已经发生？"],
        ["把权限落实到执行环境", "以文件、网络和进程为例，检查实际可访问的范围。", "怎样判断一次工具调用拿到了过大的权限？"],
        ["从失败路径验证边界", "结合恶意输入、越权访问与中断，判断拦截是否有效。", "一条拒绝日志能否证明系统没有产生副作用？"],
      ].map((item, index) => `<details class="course-section-row"${index === 0 ? " open" : ""}><summary><span class="course-section-row__number">${String(index + 1).padStart(2, "0")}</span><span><strong>${item[0]}</strong><small>${item[1]}</small></span><span class="course-section-row__passed">${icon("circle-check", 15)}已通过</span><span class="course-section-row__chevron">${icon("chevron-down", 15)}</span></summary><div class="course-section-row__content"><p><span class="text-muted">学习检查</span>${item[2]}</p><div><button class="button button--ghost" data-page="reader" data-section="${index + 1}">回读本节${icon("arrow-right", 14)}</button><button class="button button--ghost" data-modal="checkpoint">查看复述检查${icon("arrow-up-right", 14)}</button></div></div></details>`).join("")}</div></section>

      <section class="course-section"><div class="section-heading"><h2>建议先学</h2></div><div class="course-prerequisite"><span class="course-prerequisite__icon">${icon("workflow", 21)}</span><div><strong>工具协议与观察回填</strong><p class="text-muted">先理解一次调用如何产生动作与观察，再检查授权和拦截发生的位置。</p></div><span class="badge" data-tone="success">已学</span><button class="button button--ghost" data-page="book">查看目录${icon("arrow-right", 14)}</button></div></section>

      <section class="course-section"><div class="section-heading"><h2>来源与关联材料</h2></div><div class="surface course-sources"><details open><summary><span>${icon("link", 17)}公开来源与原文依据</span><span class="course-section-row__chevron">${icon("chevron-down", 15)}</span></summary><div class="course-source-list"><div><span class="course-source-index">01</span><div><strong>护栏的执行位置与中断机制</strong><p class="text-muted">围绕输入、输出与工具调用的原文关联。</p></div><button class="button button--ghost" data-page="evidence">对照原文${icon("arrow-up-right", 14)}</button></div><div><span class="course-source-index">02</span><div><strong>工具权限与执行环境</strong><p class="text-muted">文件、网络、进程权限及其限制条件。</p></div><button class="button button--ghost" data-page="evidence">对照原文${icon("arrow-up-right", 14)}</button></div></div></details><details><summary><span>${icon("file-text", 17)}关联材料</span><span class="course-section-row__chevron">${icon("chevron-down", 15)}</span></summary><div class="course-source-material"><p>Agent Harness · 系统调研材料</p><p>工具执行边界与故障记录</p><span class="text-small text-muted">关联只说明材料来源，不能替代正文核验。</span></div></details></div><p class="course-source-note text-small text-muted">程序核验、模型审查与人工原文判断分别记录。列出来源不等于每条断言都已经人工确认。</p></section>
    </div>

    <aside class="course-aside"><section class="surface course-note"><span class="course-note__icon">${icon("notebook-pen", 23)}</span><h2>沉淀为自己的笔记</h2><p class="text-muted">把课件、复述纠偏和答疑整理成草稿。先检查内容与目标位置，再确认是否写回。</p><ol><li><span>1</span>生成并预览草稿</li><li><span>2</span>补充修改意见，可重新生成</li><li><span>3</span>你确认后才写回</li></ol><button class="button button--primary" data-modal="note-draft">生成笔记草稿${icon("arrow-right", 15)}</button><p class="course-note__caption">尚未写入知识库</p></section>
      <section class="course-neighbors"><h3>在这本书中</h3><button data-page="reader"><span>${icon("arrow-left", 15)}上一课</span><strong>上下文与记忆</strong></button><button data-page="reader"><span>下一课${icon("arrow-right", 15)}</span><strong>持久化与故障恢复</strong></button><button class="button button--ghost" data-page="book">返回整本目录${icon("list-tree", 15)}</button></section>
    </aside></div>
  </div>`;
}
