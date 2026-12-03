const escapeHtml = (value) => String(value).replace(/[&<>"']/g, (character) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
})[character]);

const readerSections = [
  ['tools', '从工具层到执行层', '正在阅读'],
  ['claude', 'Claude Code 沙箱', '机制与边界'],
  ['codex', 'Codex 双层控制', '沙箱与审批'],
  ['openshell', 'OpenShell', '运行时控制'],
  ['boundaries', '执行与内容边界', '两种不同约束'],
  ['escape', '逃逸事件', '从失败检查边界'],
];

const sourceQuote = 'The sandbox covers shell commands only. Claude\'s file tools, MCP servers, and hooks run outside it.';
const sourceUrl = 'https://code.claude.com/docs/en/sandboxing';

const evidenceClaims = [
  'Claude Code 的 Bash 沙箱只覆盖 shell 命令。',
  '文件工具、MCP servers 和 hooks 不在 Bash 沙箱覆盖范围内。',
  '沙箱与审批策略承担不同职责，需要配合使用。',
  '沙箱模式约束执行环境能够触达的范围。',
  '隔离可以减小一次突破造成的影响。',
  '允许网络出口时，可读数据仍可能被传出。',
  'OpenShell 在 agent 工作负载之外执行运行时控制。',
  'OpenShell 的组件分别承担策略检查与文件、进程控制。',
  '执行没有逃出沙箱，不代表敏感信息没有离开。',
  '内容护栏与执行隔离需要分别检查覆盖范围。',
  '监控不能替代沙箱、权限与结果复查。',
  '选择隔离方式时，应先确定需要保护的执行范围。',
].map((title) => [title, sourceQuote, 'Claude Code · Sandboxing', sourceUrl]);

export function renderReader({ icon }) {
  return `
    <div class="reader-shell">
      <header class="reader-toolbar">
        <button class="button button--ghost reader-back" data-page="library">${icon('arrow-left', 17)}<span>返回学习</span></button>
        <div class="reader-toolbar-title"><span>护栏与沙箱：给会动手的 agent 装刹车</span><small>Agent Harness · 课程节选</small></div>
        <div class="reader-toolbar-actions">
          <button class="button button--ghost reader-mobile-toc" data-action="reader-toggle-toc" aria-label="展开课程目录" aria-expanded="false">${icon('list', 19)}</button>
          <details class="reader-settings">
            <summary class="button button--ghost" aria-label="阅读设置">${icon('type', 19)}<span>阅读设置</span></summary>
            <div class="reader-settings-panel surface">
              <span class="form-label">正文字号</span>
              <label><input type="radio" name="reader-type" value="regular" checked> 标准 · 18px</label>
              <label><input type="radio" name="reader-type" value="large"> 大号 · 20px</label>
              <p class="text-small text-muted">设置仅作用于本次设计预览。</p>
            </div>
          </details>
          <button class="button button--secondary reader-chat-toggle" data-action="reader-toggle-chat" aria-expanded="false">${icon('messages-square', 17)}<span>AI 答疑</span></button>
        </div>
      </header>

      <div class="reader-workspace">
        <aside class="reader-toc" aria-label="课程目录">
          <div class="reader-toc-heading"><h2>本课目录</h2><span class="text-small text-muted">6 节</span></div>
          <nav>${readerSections.map(([id, title, description], index) => `
            <button class="reader-toc-item ${index === 0 ? 'is-current' : ''}" data-action="reader-section" data-target="reader-section-${id}" ${index === 0 ? 'aria-current="location"' : ''}>
              <span class="reader-toc-number">${String(index + 1).padStart(2, '0')}</span>
              <span><strong>${title}</strong><small>${description}</small></span>
            </button>`).join('')}
          </nav>
          <div class="reader-toc-tools">
            <button class="button button--ghost" data-modal="flashcard">${icon('layers', 17)}闪卡复习</button>
            <button class="button button--ghost" data-modal="note-draft">${icon('notebook-pen', 17)}整理笔记草稿</button>
          </div>
          <p class="reader-toc-footnote">课程内容为设计节选。<br>阅读位置与练习状态仅演示。</p>
        </aside>

        <main class="reader-document" id="reader-document">
          <article class="reader-prose">
            <section id="reader-section-tools" class="reader-section" aria-labelledby="reader-heading-tools">
              <h1 id="reader-heading-tools">从工具层到执行层</h1>
              <div class="reader-document-meta"><span class="badge" data-tone="neutral">第 1 节 / 共 6 节</span><span>课程节选 · 设计提案</span></div>
              <p class="reader-lead">模型的提议与真实动作之间必须设卡。审批与确认就是那道关卡，但反复审批会带来审批疲劳。</p>
              <p>护栏与沙箱把约束从人的自觉转为系统的执行边界。关键问题因此变成：<strong>谁提出动作，谁决定放行，谁真正执行？</strong></p>

              <figure class="reader-figure">
                <div class="reader-flow" role="img" aria-label="模型提出工具调用，Harness 校验权限和审批，执行环境在沙箱内运行并返回结果">
                  <div class="reader-flow-node">${icon('brain-circuit', 23)}<strong>模型</strong><span>提出工具调用</span></div>
                  <span class="reader-flow-arrow">${icon('arrow-right', 18)}</span>
                  <div class="reader-flow-node reader-flow-node--primary">${icon('shield-check', 23)}<strong>Harness</strong><span>检查权限与审批</span></div>
                  <span class="reader-flow-arrow">${icon('arrow-right', 18)}</span>
                  <div class="reader-flow-node">${icon('terminal', 23)}<strong>执行环境</strong><span>在边界内运行</span></div>
                </div>
                <figcaption>工具请求先经过执行边界，再产生真实动作；执行结果回到下一轮上下文。</figcaption>
              </figure>

              <h2>把“能做什么”写进运行环境</h2>
              <p>Prompt 可以告诉模型不要读取某个目录，沙箱则直接限制进程能否读取它。二者约束的位置不同。检查安全边界时，先沿着一次真实工具调用走一遍，再确认每一层覆盖了什么。</p>
              <div class="reader-table-wrap table-wrap">
                <table class="data-table reader-boundary-table">
                  <caption>一次动作经过的职责边界</caption>
                  <thead><tr><th scope="col">层</th><th scope="col">负责什么</th><th scope="col">需要检查</th></tr></thead>
                  <tbody>
                    <tr><th scope="row">模型</th><td>生成提议与参数</td><td>提议是否符合目标</td></tr>
                    <tr><th scope="row">Harness</th><td>校验、审批、执行与回填</td><td>动作是否获准执行</td></tr>
                    <tr><th scope="row">沙箱</th><td>约束进程可达的资源</td><td>文件、网络与进程范围</td></tr>
                    <tr><th scope="row">人工复查</th><td>审阅具体动作与结果</td><td>授权与产物是否一致</td></tr>
                  </tbody>
                </table>
              </div>

              <blockquote class="reader-source-quote">
                <p lang="en">“The sandbox covers shell commands only. Claude's file tools, MCP servers, and hooks run outside it.”</p>
                <footer><span>Claude Code · Sandboxing</span><button data-modal="evidence" class="reader-source-link">原文依据 ${icon('arrow-up-right', 14)}</button></footer>
              </blockquote>
              <p class="reader-source-note">引文取自项目已存调研材料。本次仅核对这句引文，用于设计内容展示；未重新核验整课时效。</p>

              <div class="reader-recall">
                <div class="reader-recall-heading">${icon('message-square-text', 20)}<h3>停一下，试着复述</h3></div>
                <p>为什么模型说“我不会越界”，不能代替沙箱？请分别指出提议、授权和执行发生在哪里。</p>
                <div class="reader-recall-actions"><button class="button button--primary" data-modal="checkpoint">开始复述 ${icon('arrow-right', 16)}</button><button class="button button--ghost" data-modal="flashcard">转成闪卡</button></div>
              </div>
            </section>

            <section id="reader-section-claude" class="reader-section reader-section--excerpt">
              <h2>Claude Code 沙箱</h2>
              <p>先检查沙箱包住了哪些工具。课程已有来源将 Bash 沙箱界定为 shell 命令的边界；文件工具、MCP servers 和 hooks 在其外。需要更广的隔离范围时，要重新审视整个进程的运行环境。</p>
              <button class="reader-source-link" data-modal="evidence">查看这一节的原文依据 ${icon('arrow-up-right', 14)}</button>
            </section>
            <section id="reader-section-codex" class="reader-section reader-section--excerpt">
              <h2>Codex 双层控制</h2>
              <p>Sandbox mode 约束环境技术上能够触达什么；approval policy 决定执行动作前何时需要询问。理解配置时，把资源边界与人工授权分别写下来，才能解释一次动作为什么被放行或阻止。</p>
              <details class="reader-inline-details"><summary>用一次文件写入理解两层控制 ${icon('chevron-down', 16)}</summary><p>先判断目标路径是否在允许写入的范围，再判断这次动作是否需要额外审批。即使获得人的确认，也仍要核对实际执行环境采用了哪种权限。</p></details>
            </section>
            <section id="reader-section-openshell" class="reader-section reader-section--excerpt">
              <h2>OpenShell</h2>
              <p>OpenShell 展示另一种装配方式：把权限执行放到 agent 工作负载之外，由运行时检查出站请求，并施加文件系统与进程控制。读这类架构时，重点看策略由谁加载、在哪执行，以及 agent 能否修改控制面。</p>
            </section>
            <section id="reader-section-boundaries" class="reader-section reader-section--excerpt">
              <h2>执行与内容边界</h2>
              <p>命令在沙箱内执行，不代表命令发送的内容一定合适。允许访问的服务仍可能收到敏感文本。因此，要分别检查进程能到哪里，以及哪些内容可以通过被允许的通道离开。</p>
              <div class="reader-inline-note">${icon('scan-text', 20)}<p>检查边界时，使用两个独立问题：<strong>这次执行获准了吗？发送的内容也获准了吗？</strong></p></div>
            </section>
            <section id="reader-section-escape" class="reader-section reader-section--excerpt">
              <h2>逃逸事件</h2>
              <p>阅读失败案例时，把“宣称覆盖的边界”与“实际经过的通道”画在同一张图上。文件、网络、控制面，以及由沙箱外组件继续执行的产物，都值得逐项核对。这里保留课程的分析方法，不把历史事件描述当作本次重新核实的结论。</p>
              <div class="reader-lesson-end"><span>本次课程节选到这里</span><button class="button button--secondary" data-modal="checkpoint">复述本课要点 ${icon('arrow-right', 16)}</button></div>
            </section>
          </article>
        </main>

        <aside class="reader-chat" aria-label="AI 答疑">
          <header class="reader-chat-header"><div>${icon('messages-square', 19)}<h2>AI 答疑</h2></div><button class="button button--ghost reader-chat-close" data-action="reader-toggle-chat" aria-label="关闭答疑">${icon('x', 18)}</button></header>
          <div class="reader-chat-context">${icon('book-open', 15)}<span>当前上下文：从工具层到执行层</span></div>
          <div class="reader-chat-thread" id="reader-chat-thread" aria-live="polite">
            <div class="reader-chat-empty">
              <span class="reader-chat-empty-icon">${icon('messages-square', 30)}</span>
              <h3>哪里还没想明白？</h3>
              <p>可以围绕当前段落提问，也可以请老师用一个具体例子解释。</p>
              <div class="reader-prompts">
                <button data-action="reader-prompt" data-prompt="审批与沙箱分别解决什么问题？">审批与沙箱有什么区别？ ${icon('arrow-up-left', 14)}</button>
                <button data-action="reader-prompt" data-prompt="请用一次文件写入解释执行边界。">用一次文件写入举例 ${icon('arrow-up-left', 14)}</button>
              </div>
            </div>
          </div>
          <form class="reader-chat-composer" id="reader-chat-form">
            <label for="reader-question" class="reader-composer-label">向老师提问</label>
            <textarea class="field" id="reader-question" name="question" rows="3" placeholder="写下你的问题…"></textarea>
            <div class="reader-composer-actions"><span>围绕当前课程回答</span><button class="button button--primary" type="button" data-action="reader-ask" aria-label="演示发送问题">${icon('arrow-up', 17)}</button></div>
            <p class="reader-chat-prototype">原型演示，问题不会发送给模型。</p>
          </form>
        </aside>
      </div>
      <button class="reader-chat-scrim" data-action="reader-toggle-chat" aria-label="关闭答疑侧栏" tabindex="-1"></button>
    </div>`;
}

export function renderEvidence({ icon }) {
  const claimRows = evidenceClaims.map(([title, quote, source, url], index) => `
    <button type="button" class="evidence-claim ${index === 0 ? 'is-selected' : ''}" data-action="evidence-select" data-claim="${index + 1}" data-title="${escapeHtml(title)}" data-quote="${escapeHtml(quote)}" data-source="${escapeHtml(source)}" data-url="${escapeHtml(url)}" data-evidence-page="${index < 10 ? 1 : 2}" ${index >= 10 ? 'hidden' : ''} ${index === 0 ? 'aria-current="true"' : ''}>
      <span class="evidence-claim-number">${String(index + 1).padStart(2, '0')}</span><span class="evidence-claim-copy"><strong>${title}</strong><small class="evidence-claim-state">未抽查</small></span>
    </button>`).join('');

  return `
    <div class="evidence-page stack">
      <header class="page-header">
        <div><h1>人工抽查</h1><p class="text-muted">将课程断言与来源原文放在一起，留下独立的人工判断。</p></div>
        <div class="heading-actions"><span class="badge" data-tone="neutral">设计样本</span><button class="button button--secondary" data-page="eval">${icon('arrow-left', 16)}返回运行观测</button></div>
      </header>

      <div class="evidence-notice callout">${icon('info', 19)}<p>12 条断言为抽查界面的设计样本，不代表真实课程审查集合。各条共用一段已核实短摘录，不意味着均获支持。判断初始为空，保存仅在原型内存中演示；自动评价不代表人工通过。</p></div>

      <form id="evidence-review-form" class="evidence-review-form" novalidate>
        <div class="evidence-toolbar surface">
          <div class="evidence-course-field"><label class="form-label" for="evidence-course">抽查课程</label><select class="field" id="evidence-course" name="course" data-action="evidence-course"><option value="guardrails">护栏与沙箱：给会动手的 agent 装刹车</option><option value="harness-boundary">模型与 Harness 的职责边界（设计示例）</option></select></div>
          <div class="evidence-reviewer-field"><label class="form-label" for="evidence-reviewer">审查人 <span aria-hidden="true">*</span></label><input class="field" id="evidence-reviewer" name="reviewer" placeholder="输入姓名或审查标识" required autocomplete="off"></div>
          <div class="evidence-toolbar-status"><span>人工抽查状态</span><strong id="evidence-overall-status">尚未保存判断</strong></div>
        </div>

        <div class="evidence-workbench surface">
          <aside class="evidence-claims" aria-label="待抽查断言">
            <div class="evidence-claims-heading"><h2>课程断言</h2><span>12 条设计样本</span></div>
            <nav class="evidence-claim-list" id="evidence-claim-list">${claimRows}</nav>
            <div class="evidence-pagination"><span id="evidence-page-range">1–10 / 12</span><div><button class="button button--ghost" type="button" data-action="evidence-page" data-page-number="1" aria-label="上一页" disabled>${icon('chevron-left', 17)}</button><button class="button button--ghost" type="button" data-action="evidence-page" data-page-number="2" aria-label="下一页">${icon('chevron-right', 17)}</button></div></div>
          </aside>

          <div class="evidence-inspector">
            <div class="evidence-inspector-heading"><span id="evidence-current-label">断言 01 / 12</span><span class="badge" data-tone="neutral">人工未判断</span></div>
            <div class="evidence-comparison">
              <section class="evidence-assertion" aria-labelledby="evidence-assertion-heading"><div class="evidence-pane-heading">${icon('file-text', 18)}<h2 id="evidence-assertion-heading">课程中的断言</h2></div><p class="evidence-assertion-text" id="evidence-assertion-text">${evidenceClaims[0][0]}</p><div class="evidence-assertion-location">候选课程正文 · 设计样本<br>按断言逐条核对来源</div><div class="evidence-auto-result"><span>自动评价</span><strong>未载入真实结果</strong><p>设计提案未连接自动审查记录。</p></div></section>
              <section class="evidence-source" aria-labelledby="evidence-source-heading"><div class="evidence-pane-heading">${icon('quote', 18)}<h2 id="evidence-source-heading">来源摘录排版示例</h2></div><blockquote lang="en" id="evidence-source-quote">${sourceQuote}</blockquote><div class="evidence-source-meta"><strong id="evidence-source-title">Claude Code · Sandboxing</strong><span>已核实短文 · 设计样本共用，未绑定逐条审查</span><a href="${sourceUrl}" target="_blank" rel="noreferrer" id="evidence-source-url">打开来源原文 ${icon('arrow-up-right', 14)}</a></div><details class="evidence-source-context"><summary>阅读时需要核对什么 ${icon('chevron-down', 16)}</summary><p>检查断言的范围、条件与语气是否和原文一致。原文不足以判断时，可以选择“看不出来”，并说明还缺少哪些上下文。</p></details></section>
            </div>

            <section class="evidence-judgment" aria-labelledby="evidence-judgment-heading">
              <div class="section-heading"><h2 id="evidence-judgment-heading">你的判断</h2><span class="text-small text-muted">判断与理由均为必填</span></div>
              <fieldset class="evidence-verdicts"><legend class="evidence-sr-only">原文是否支持这条断言</legend>
                <label><input type="radio" name="verdict" value="supported" required><span>${icon('check', 18)}<strong>有依据</strong><small>原文支持这条断言</small></span></label>
                <label><input type="radio" name="verdict" value="unsupported"><span>${icon('x', 18)}<strong>没依据</strong><small>原文不能支持或相矛盾</small></span></label>
                <label><input type="radio" name="verdict" value="unclear"><span>${icon('circle-help', 18)}<strong>看不出来</strong><small>信息不足，需要更多上下文</small></span></label>
              </fieldset>
              <label class="form-label" for="evidence-reason">判断理由 <span aria-hidden="true">*</span></label>
              <textarea class="field" id="evidence-reason" name="reason" rows="3" required placeholder="指出支持或不支持的具体语句；信息不足时，说明缺少什么。"></textarea>
              <p id="evidence-form-error" class="evidence-form-error" role="alert" hidden></p>
              <div class="evidence-save-row"><p id="evidence-save-status" aria-live="polite">尚未保存 · 仅原型内存演示</p><button class="button button--primary" type="button" data-action="evidence-save">${icon('check', 17)}保存本条判断</button></div>
            </section>
          </div>
        </div>
      </form>
    </div>`;
}

export function renderPreview({ icon }) {
  const sections = [
    ['proposal', '模型生成什么', '提议与参数'],
    ['execution', 'Harness 执行什么', '校验、调用与回填'],
    ['context', '上下文与状态', '让下一轮接得上'],
    ['stop', '停止与恢复', '明确结束条件'],
    ['failure', '观察一次失败', '沿执行记录定位'],
    ['exercise', '综合练习', '检验职责判断'],
  ];
  return `
    <div class="preview-page stack">
      <header class="page-header preview-page-header"><div><h1>模型与 Harness 的职责边界</h1><p class="text-muted">设计示例 · 候选课程内容预览</p></div><div class="heading-actions"><button class="button button--secondary" data-page="studio">${icon('arrow-left', 16)}返回生成中心</button><button class="button button--secondary" data-action="preview-section" data-target="preview-sources">${icon('book-open', 16)}查看来源</button></div></header>
      <div class="preview-status surface"><div>${icon('eye', 21)}<span class="badge" data-tone="info">只读验课</span><span class="badge" data-tone="warning">正文未发布</span></div><p>阅读候选内容，检查讲解、来源和练习。这里的练习只在当前预览中生效。</p></div>

      <div class="preview-layout">
        <aside class="preview-outline surface" aria-label="完整课程目录"><div class="preview-outline-heading"><h2>完整目录</h2><span>6 节 · 设计示例</span></div><nav>${sections.map(([id, title, description], index) => `<button class="preview-outline-item ${index === 0 ? 'is-current' : ''}" data-action="preview-section" data-target="preview-section-${id}"><span>${String(index + 1).padStart(2, '0')}</span><span><strong>${title}</strong><small>${description}</small></span></button>`).join('')}</nav><div class="preview-outline-note">${icon('info', 17)}<p>当前内容用于展示验课界面，不对应新的生成任务或发布记录。</p></div></aside>

        <main class="preview-document surface">
          <article class="preview-prose">
            <section id="preview-section-proposal" class="preview-section"><h2>模型生成什么</h2><p class="preview-lead">模型输出下一步的提议。让提议真正产生动作，是 Harness 的职责。</p><p>例如，模型可以生成“读取配置文件”的工具请求，并给出路径参数。请求到这里仍是一份待处理的结构化输出。是否接受参数、是否允许读取，以及读取后如何反馈结果，都需要运行时完成。</p><p>判断职责的一个实用方法，是问：<strong>如果移除这段外部程序，模型的这段输出还会产生真实动作吗？</strong></p></section>

            <section id="preview-section-execution" class="preview-section"><h2>Harness 执行什么</h2><div class="table-wrap"><table class="data-table preview-role-table"><caption>从提议到下一轮输入</caption><thead><tr><th>环节</th><th>职责</th><th>可观察产物</th></tr></thead><tbody><tr><th scope="row">模型</th><td>提出工具与参数</td><td>工具请求</td></tr><tr><th scope="row">Harness</th><td>校验并处理权限</td><td>放行、拒绝或待审批</td></tr><tr><th scope="row">工具执行</th><td>在约束下读取或写入</td><td>结果或错误</td></tr><tr><th scope="row">Harness</th><td>组织反馈和下一轮上下文</td><td>工具结果消息</td></tr></tbody></table></div><p>权限与沙箱继续约束实际执行。两者需要按各自覆盖的资源和工具范围检查，不能只凭模型的一段自然语言承诺判断动作安全。</p></section>

            <section id="preview-section-context" class="preview-section"><h2>上下文与状态</h2><p>下一轮模型输入需要包含已经发生的事实：调用了哪个工具、返回了什么、哪些步骤失败。Harness 负责保留并组织这些信息，让模型能够在可用上下文中继续工作。</p><details class="preview-detail"><summary>验课时可检查的一个问题 ${icon('chevron-down', 16)}</summary><p>课程是否把“模型根据当前输入推理”与“程序负责持久化、恢复和重新组装输入”分开讲清楚？如果混在一起，学习者就难以定位刷新或恢复后的信息丢失。</p></details></section>

            <section id="preview-section-stop" class="preview-section"><h2>停止与恢复</h2><p>循环需要明确的结束条件。达到目标、需要人工决定、执行失败与资源耗尽，代表不同的运行结果。验课时应检查课程是否保留这些区别，并说明恢复时从哪份已保存状态继续。</p></section>

            <section id="preview-section-failure" class="preview-section"><h2>观察一次失败</h2><p>假设读取请求被拒绝，先沿记录确认：模型提出了什么路径，运行时采用什么权限，工具最终返回了什么。把失败放回具体环节，比笼统归结为“模型没做好”更有助于定位。</p><blockquote class="preview-source-quote"><p lang="en">“The sandbox covers shell commands only. Claude's file tools, MCP servers, and hooks run outside it.”</p><footer>Claude Code · Sandboxing <button class="reader-source-link" data-modal="evidence">查看原文依据 ${icon('arrow-up-right', 14)}</button></footer></blockquote><p class="preview-source-note">引用取自项目已有调研材料，仅用于展示验课时的来源核对。</p></section>

            <section id="preview-section-exercise" class="preview-section preview-exercise"><h2>综合练习</h2><p>模型返回了一条合法的文件读取请求，但目标路径超出当前允许范围。谁负责阻止这次实际读取？</p><form id="preview-exercise-form"><fieldset><legend class="evidence-sr-only">选择负责阻止读取的组件</legend><label><input type="radio" name="preview-answer" value="model">模型通过文字承诺阻止执行</label><label><input type="radio" name="preview-answer" value="harness">Harness 与执行环境按权限边界阻止执行</label><label><input type="radio" name="preview-answer" value="source">课程的来源文档阻止执行</label></fieldset><div class="preview-exercise-actions"><button class="button button--primary" type="button" data-action="preview-exercise">检查本页答案</button><span>仅当前预览生效</span></div><div class="preview-exercise-feedback callout" id="preview-exercise-feedback" aria-live="polite" hidden></div></form></section>

            <section class="preview-sources" id="preview-sources" aria-labelledby="preview-sources-heading"><h2 id="preview-sources-heading">本页引用来源</h2><ol><li><a href="${sourceUrl}" target="_blank" rel="noreferrer">Claude Code · Sandboxing ${icon('arrow-up-right', 14)}</a><p>核对沙箱实际覆盖的工具范围。</p></li><li><a href="https://learn.chatgpt.com/docs/agent-approvals-security.md" target="_blank" rel="noreferrer">Codex · Agent approvals &amp; security ${icon('arrow-up-right', 14)}</a><p>核对沙箱与审批策略的职责。</p></li></ol></section>
          </article>
          <footer class="preview-document-footer">${icon('eye', 17)}<span>设计示例阅读结束 · 正文仍未发布</span><button class="button button--ghost" data-page="studio">返回生成中心 ${icon('arrow-right', 16)}</button></footer>
        </main>
      </div>
    </div>`;
}
