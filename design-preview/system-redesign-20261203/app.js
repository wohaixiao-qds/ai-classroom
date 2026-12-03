import { icon } from './icons.js';
import { renderLibrary, renderBook, renderCourse } from './pages-library.js';
import { renderReader, renderEvidence, renderPreview } from './pages-reading.js';
import { renderStudio, renderEval, renderSystem } from './pages-workspace.js';

const renderers = { library: renderLibrary, book: renderBook, course: renderCourse, studio: renderStudio, eval: renderEval, evidence: renderEvidence, reader: renderReader, preview: renderPreview, system: renderSystem };
const titles = { library: '学习与书架', book: '书内目录', course: '课程详情', studio: '生成中心', eval: '运行观测', evidence: '人工抽查', reader: '阅读与答疑', preview: '候选只读验课', system: '设计规则与组件' };
const context = {
  library: [['book', 'book-open', '查看书内目录'], ['course', 'file-text', '课程详情与笔记']],
  book: [['library', 'arrow-left', '返回书架'], ['course', 'file-text', '课程详情与笔记']],
  course: [['book', 'arrow-left', '返回书内目录'], ['reader', 'book-open', '进入阅读']],
  studio: [['preview', 'eye', '候选只读验课']],
  eval: [['evidence', 'file-check', '人工抽查课件']],
  evidence: [['eval', 'arrow-left', '返回运行观测']],
  preview: [['studio', 'arrow-left', '返回生成中心']],
};

let currentPage = 'library';
let toastTimer;
const evidenceJudgments = new Map();
const chatMessages = [];

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
}

function render() {
  const requested = location.hash.slice(1).split('?')[0];
  currentPage = Object.hasOwn(renderers, requested) ? requested : 'library';
  document.querySelector('#app-frame').classList.toggle('is-reader', currentPage === 'reader');
  document.querySelector('#main-content').innerHTML = renderers[currentPage]({ icon });
  document.querySelector('#page-select').value = currentPage;
  const active = ['book', 'course', 'reader'].includes(currentPage) ? 'library' : currentPage === 'evidence' ? 'eval' : currentPage === 'preview' ? 'studio' : currentPage;
  document.querySelectorAll('#primary-navigation [data-page]').forEach(button => {
    const selected = button.dataset.page === active;
    button.classList.toggle('is-active', selected);
    if (selected) button.setAttribute('aria-current', 'page'); else button.removeAttribute('aria-current');
  });
  const links = context[currentPage] ?? [];
  const sidebar = document.querySelector('#sidebar-context');
  sidebar.innerHTML = links.length ? `<p>相关页面</p>${links.map(([page, name, label]) => `<button class="context-link" data-page="${page}">${icon(name,15)}${label}</button>`).join('')}` : '';
  sidebar.hidden = !links.length;
  document.title = `${titles[currentPage]} · AI 课堂全站设计提案`;
  document.querySelectorAll('[data-icon]').forEach(element => { element.innerHTML = icon(element.dataset.icon); });
  if (currentPage === 'evidence') restoreEvidenceStatus();
  window.scrollTo({ top: 0, behavior: 'instant' });
}

function go(page, section) {
  if (currentPage === page) {
    window.scrollTo({ top: 0, behavior: 'smooth' });
  } else {
    location.hash = page;
  }
  if (section) showToast('已打开阅读版式；这里的章节跳转为设计示意。');
}

function showToast(message) {
  const toast = document.querySelector('#toast');
  toast.textContent = message;
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, 4200);
}

function dialogContent(kind) {
  const close = `<button class="button button--ghost button--icon" data-action="close-dialog" aria-label="关闭对话框">${icon('x')}</button>`;
  const formField = (id, label, placeholder) => `<label><span class="form-label">${label}</span><input class="field" id="${id}" placeholder="${placeholder}" autocomplete="off"></label>`;
  const forms = {
    checkpoint: {
      title: '复述检查',
      body: `<p class="text-muted text-small">围绕刚刚读到的机制，用自己的话说清楚。</p><h3>为什么模型的承诺不能替代执行边界？</h3><p>请指出提议、授权与执行分别发生在哪里。</p><label class="form-label" for="checkpoint-answer">你的回答</label><textarea class="field" id="checkpoint-answer" rows="5" placeholder="试着用一次文件读取或工具调用解释…"></textarea><div id="checkpoint-result" style="margin-top:18px" hidden></div><p class="text-muted text-small" style="margin-top:14px">这是复述界面的设计演示，不调用批改模型，不更改学习进度。</p>`,
      footer: `<button class="button button--ghost" data-action="checkpoint-help">${icon('messages-square',16)}问老师</button><button class="button button--primary" data-action="checkpoint-submit">提交复述${icon('arrow-right',16)}</button>`,
    },
    'note-draft': {
      title: '笔记草稿预览',
      body: `<div class="row between wrap"><span class="badge" data-tone="warning">草稿 · 尚未写入</span><span class="text-small text-muted">护栏与沙箱 · 设计示例</span></div><article class="dialog-prose"><h3>提议、授权与执行</h3><p>模型提出动作，Harness 组织校验、执行与结果回填。沙箱限制实际执行能够触达的资源。</p><h3>我需要继续核对的问题</h3><ul><li>沙箱实际覆盖哪些工具？</li><li>审批与运行环境分别约束什么？</li><li>结果与授权是否一致？</li></ul></article><label class="form-label" for="note-feedback">补充或修改意见</label><textarea class="field" id="note-feedback" placeholder="写下希望保留、删除或补充的内容…"></textarea><p class="text-small text-muted" style="margin-top:12px">草稿内容用于版式展示，确认按钮仅演示状态，不写入知识库。</p>`,
      footer: `<button class="button button--secondary" data-action="mock-action">重新生成</button><button class="button button--primary" data-action="mock-action">确认写入${icon('check',16)}</button>`,
    },
    evidence: {
      title: '原文依据',
      body: `<span class="badge" data-tone="info">来源对照 · 设计节选</span><h3 style="margin-top:20px">Claude Code · Sandboxing</h3><blockquote style="margin:16px 0;padding:18px;background:var(--bg);font-size:16px;line-height:1.9" lang="en">The sandbox covers shell commands only. Claude's file tools, MCP servers, and hooks run outside it.</blockquote><p class="text-muted text-small">引文来自项目已有调研材料。原文出处与对具体断言的支持判断分别查看。</p><a href="https://code.claude.com/docs/en/sandboxing" target="_blank" rel="noreferrer">打开来源原文 ${icon('arrow-up-right',14)}</a>`,
      footer: `<button class="button button--secondary" data-action="close-dialog">返回阅读</button><button class="button button--primary" data-action="open-evidence">人工对照${icon('arrow-right',16)}</button>`,
    },
    flashcard: {
      title: '闪卡复习',
      body: `<span class="badge">本页练习示意</span><div id="flashcard-content" style="padding:32px 0;text-align:center"><h3 style="font-size:21px">沙箱与审批分别解决什么问题？</h3><p class="text-muted">先在心中回答，再翻面核对。</p></div>`,
      footer: `<button class="button button--primary" data-action="flashcard-flip">翻面核对${icon('rotate-ccw',16)}</button>`,
    },
    confirmation: {
      title: '确认候选版本',
      body: `<div class="callout" data-tone="warning">${icon('info',17)}<p>此弹层仅展示具有确认能力的任务操作。直接打开只读验课页，不会获得版本确认能力。</p></div><form class="dialog-form" id="confirmation-form" style="margin-top:20px">${formField('confirm-reviewer','操作人','输入操作人标识') }<label><span class="form-label">确认理由</span><textarea class="field" id="confirm-reason" placeholder="说明已核对的内容和确认理由…"></textarea></label><label class="dialog-check"><input type="checkbox" id="confirm-candidate"><span>我已核对任务当前提供的确切候选。实际操作须继续通过服务端的版本与权限核验。</span></label></form><p class="text-muted text-small" style="margin-top:12px">本设计稿没有候选身份或写入能力，点击仅演示校验和反馈。</p>`,
      footer: `<button class="button button--secondary" data-action="mock-action">拒绝候选</button><button class="button button--primary" data-action="confirm-demo">确认此候选${icon('check',16)}</button>`,
    },
    contract: {
      title: '新建课程契约任务',
      body: `<p class="text-muted text-small">确认学习目标、范围与验收方式，再开始生成。以下仅展示表单结构。</p><form class="dialog-form">${formField('contract-title','课程名称','例如：理解 HTTP 缓存的行为边界')}<label><span class="form-label">学习目标</span><textarea class="field" placeholder="学完后，你希望能够解释或完成什么？"></textarea></label>${formField('contract-scope','本次范围与排除项','明确覆盖的主题，以及暂时不学的部分')}<details class="disclosure"><summary>证据与资源授权${icon('chevron-down')}</summary><div class="disclosure-content">来源要求、任务预算与授权内容在创建前核对，不能由视觉默认值替代确认。</div></details></form>`,
      footer: `<button class="button button--secondary" data-action="close-dialog">暂不创建</button><button class="button button--primary" data-action="mock-action">核对并创建</button>`,
    },
    resources: {
      title: '资源与任务操作',
      body: `<p class="text-muted text-small">继续执行、追加资源、建立新版本与取消任务具有不同含义，操作能力由服务端恢复计划决定。</p><dl class="stat-lines"><div><dt>继续执行</dt><dd>沿用原任务与原预算</dd></div><div><dt>追加资源</dt><dd>保留已有账本，明确新增授权</dd></div><div><dt>新版本</dt><dd>重新确认完整学习契约</dd></div><div><dt>未知调用</dt><dd>保留未知，不能当作零</dd></div></dl><label class="form-label" for="resource-reason" style="margin-top:20px">操作说明</label><textarea class="field" id="resource-reason" placeholder="说明本次需要处理的资源或恢复问题…"></textarea><p class="text-small text-muted" style="margin-top:12px">此处仅展示操作界面；未读取或修改任何预算、执行状态或权限。</p>`,
      footer: `<button class="button button--secondary" data-action="close-dialog">返回任务</button><button class="button button--primary" data-action="mock-action">查看授权确认样式</button>`,
    },
    'note-picker': {
      title: '从已有笔记生成',
      body: `<p class="text-muted">选择用于本次学习的材料，再核对目标与范围。</p><label class="form-label" for="note-search">搜索笔记</label><input class="field" id="note-search" placeholder="输入笔记名称…"><div class="empty-state">${icon('file-text',32)}<h3 style="margin:0">材料选择区</h3><p>这里展示笔记选择的空状态。设计稿没有读取知识库，不会创建任务。</p></div>`,
      footer: `<button class="button button--secondary" data-action="close-dialog">返回</button><button class="button" disabled>先选择材料</button>`,
    },
  };
  const form = forms[kind] ?? forms.evidence;
  return `<header class="dialog-header"><h2 id="dialog-title">${form.title}</h2>${close}</header><div class="dialog-body">${form.body}</div><footer class="dialog-footer">${form.footer}</footer>`;
}

function openModal(kind) {
  document.querySelector('#dialog-content').innerHTML = dialogContent(kind);
  const dialog = document.querySelector('#preview-dialog');
  if (!dialog.open) dialog.showModal();
}

function closeModal() { document.querySelector('#preview-dialog').close(); }

function selectEvidence(button) {
  document.querySelectorAll('.evidence-claim').forEach(row => {
    row.classList.toggle('is-selected', row === button);
    if (row === button) row.setAttribute('aria-current', 'true'); else row.removeAttribute('aria-current');
  });
  const value = button.dataset;
  document.querySelector('#evidence-current-label').textContent = `断言 ${String(value.claim).padStart(2,'0')} / 12`;
  document.querySelector('#evidence-assertion-text').textContent = value.title;
  document.querySelector('#evidence-source-quote').textContent = value.quote;
  document.querySelector('#evidence-source-title').textContent = value.source;
  document.querySelector('#evidence-source-url').href = value.url;
  document.querySelector('#evidence-form-error').hidden = true;
  const judgment = evidenceJudgments.get(value.claim);
  document.querySelector('#evidence-reason').value = judgment?.reason ?? '';
  document.querySelectorAll('input[name="verdict"]').forEach(input => { input.checked = judgment?.verdict === input.value; });
  document.querySelector('#evidence-save-status').textContent = judgment ? '已在本次原型内存中保存' : '尚未保存 · 仅原型内存演示';
}

function restoreEvidenceStatus() {
  const overall = document.querySelector('#evidence-overall-status');
  if (overall) overall.textContent = evidenceJudgments.size ? `本次演示已审 ${evidenceJudgments.size} / 12` : '尚未保存判断';
  document.querySelectorAll('.evidence-claim').forEach(row => {
    const judgment = evidenceJudgments.get(row.dataset.claim);
    if (judgment) row.querySelector('.evidence-claim-state').textContent = { supported: '有依据', unsupported: '没依据', unclear: '看不出来' }[judgment.verdict];
  });
}

function saveEvidence() {
  const reviewer = document.querySelector('#evidence-reviewer').value.trim();
  const reason = document.querySelector('#evidence-reason').value.trim();
  const verdict = document.querySelector('input[name="verdict"]:checked')?.value;
  const error = document.querySelector('#evidence-form-error');
  if (!reviewer || !reason || !verdict) {
    error.textContent = '请填写审查人，选择判断，并说明具体理由。';
    error.hidden = false;
    (!reviewer ? document.querySelector('#evidence-reviewer') : !verdict ? document.querySelector('input[name="verdict"]') : document.querySelector('#evidence-reason')).focus();
    return;
  }
  const claim = document.querySelector('.evidence-claim.is-selected').dataset.claim;
  evidenceJudgments.set(claim, { reviewer, reason, verdict });
  error.hidden = true;
  document.querySelector('#evidence-save-status').textContent = '已在本次原型内存中保存 · 不写入正式审查记录';
  restoreEvidenceStatus();
  showToast('判断已在本次设计演示中保存，未修改真实审查记录。');
}

function readerAsk() {
  const input = document.querySelector('#reader-question');
  const question = input.value.trim();
  if (!question) { input.focus(); return; }
  const thread = document.querySelector('#reader-chat-thread');
  if (!chatMessages.length) thread.innerHTML = '';
  chatMessages.push(question);
  const message = document.createElement('div');
  message.className = 'reader-demo-message';
  message.style.cssText = 'padding:14px;border-radius:10px;background:#e6f3ed;margin-bottom:14px;overflow-wrap:anywhere;font-size:14px;line-height:1.8';
  message.textContent = question;
  thread.append(message);
  const result = document.createElement('p');
  result.className = 'text-small text-muted';
  result.textContent = '已展示问题的消息版式。这里不会调用模型或生成答疑记录。';
  thread.append(result);
  input.value = '';
  thread.scrollTo({ top: thread.scrollHeight, behavior: 'smooth' });
}

document.addEventListener('click', event => {
  const pageButton = event.target.closest('[data-page]');
  if (pageButton) { event.preventDefault(); go(pageButton.dataset.page, pageButton.dataset.section); return; }
  const modalButton = event.target.closest('[data-modal]');
  if (modalButton) { event.preventDefault(); openModal(modalButton.dataset.modal); return; }
  const button = event.target.closest('[data-action]');
  if (!button || button.disabled) return;
  event.preventDefault();
  const action = button.dataset.action;
  if (action === 'close-dialog') closeModal();
  else if (action === 'mock-action' || action === 'debug-toggle') showToast('这是设计稿中的交互示意，未向业务服务提交请求。');
  else if (action === 'studio-top') document.querySelector('.studio-grid').scrollIntoView({ behavior: 'smooth', block: 'start' });
  else if (action === 'open-evidence') { closeModal(); go('evidence'); }
  else if (action === 'reader-toggle-toc' || action === 'reader-toggle-chat') {
    const shell = document.querySelector('.reader-shell');
    const className = action === 'reader-toggle-toc' ? 'is-toc-open' : 'is-chat-open';
    const open = shell.classList.toggle(className);
    if (action === 'reader-toggle-chat') shell.classList.remove('is-toc-open');
    document.querySelectorAll(`[data-action="${action}"]`).forEach(control => control.setAttribute('aria-expanded', String(open)));
  } else if (action === 'reader-section' || action === 'preview-section') {
    document.getElementById(button.dataset.target)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    const selector = action === 'reader-section' ? '.reader-toc-item' : '.preview-outline-item';
    document.querySelectorAll(selector).forEach(control => { control.classList.toggle('is-current', control === button); if (control === button) control.setAttribute('aria-current', 'location'); else control.removeAttribute('aria-current'); });
    document.querySelector('.reader-shell')?.classList.remove('is-toc-open');
  } else if (action === 'reader-prompt') {
    document.querySelector('#reader-question').value = button.dataset.prompt;
    document.querySelector('#reader-question').focus();
  } else if (action === 'reader-ask') readerAsk();
  else if (action === 'evidence-select') selectEvidence(button);
  else if (action === 'evidence-save') saveEvidence();
  else if (action === 'evidence-page') {
    const page = Number(button.dataset.pageNumber);
    document.querySelectorAll('.evidence-claim').forEach(row => { row.hidden = Number(row.dataset.evidencePage) !== page; });
    document.querySelector('#evidence-page-range').textContent = page === 1 ? '1–10 / 12' : '11–12 / 12';
    document.querySelectorAll('[data-action="evidence-page"]').forEach(control => { control.disabled = Number(control.dataset.pageNumber) === page; });
    const first = document.querySelector(`.evidence-claim[data-evidence-page="${page}"]`);
    if (first) selectEvidence(first);
  } else if (action === 'preview-exercise') {
    const choice = document.querySelector('input[name="preview-answer"]:checked');
    const feedback = document.querySelector('#preview-exercise-feedback');
    feedback.hidden = false;
    feedback.dataset.tone = choice?.value === 'harness' ? '' : 'warning';
    feedback.textContent = !choice ? '先选择一个答案，再检查本页练习。' : choice.value === 'harness' ? '职责判断正确：实际执行由 Harness 与执行环境按权限边界约束。本页练习不记录学习进度。' : '再区分一次：模型提出请求，Harness 与执行环境负责真正阻止越界动作。此反馈仅用于本页练习。';
  } else if (action === 'checkpoint-submit') {
    const input = document.querySelector('#checkpoint-answer');
    if (!input.value.trim()) { input.focus(); showToast('先写下自己的理解，再查看反馈版式。'); return; }
    const result = document.querySelector('#checkpoint-result');
    result.hidden = false;
    result.className = 'callout';
    result.innerHTML = `${icon('message-square',18)}<p><strong>复述反馈区</strong><br>这里将显示得分、已经说清楚的部分、缺失点与下一步。设计稿不生成批改结论，也不标记通过。</p>`;
  } else if (action === 'checkpoint-help') { closeModal(); go('reader'); showToast('可在阅读页的 AI 答疑区继续演示提问。'); }
  else if (action === 'flashcard-flip') {
    document.querySelector('#flashcard-content').innerHTML = '<h3 style="font-size:21px">沙箱约束能够触达的资源，审批决定何时需要人的确认。</h3><p class="text-muted">翻面后进行自评，再进入相应复习排期。</p>';
    document.querySelector('.dialog-footer').innerHTML = '<button class="button button--secondary" data-action="mock-action">还没记住</button><button class="button button--primary" data-action="mock-action">记住了</button>';
  } else if (action === 'confirm-demo') {
    const reviewer = document.querySelector('#confirm-reviewer').value.trim();
    const reason = document.querySelector('#confirm-reason').value.trim();
    const checked = document.querySelector('#confirm-candidate').checked;
    showToast(reviewer && reason && checked ? '确认信息已通过本页示意校验；没有切换活动版本或写入数据。' : '请填写操作人、确认理由，并勾选已核对候选。');
  } else if (action === 'trace-type') {
    document.querySelectorAll('[data-action="trace-type"]').forEach(control => control.classList.toggle('is-active', control === button));
    const panel = document.querySelector('#trace-records');
    if (button.dataset.type === '答疑') panel.innerHTML = `<div class="disclosure"><div style="padding:20px 0">已完成执行示例：工具观测呢？ · 10.958s<br><span class="text-muted text-small">原始轨迹和完整载荷在正常观测页查看。</span></div></div>`;
    else panel.innerHTML = `<div class="empty-state">${icon('list',26)}<h3 style="margin:0">${escapeHtml(button.dataset.type)}轨迹区域</h3><p>切换后的列表、状态与展开明细在这里呈现。设计稿未加载这类执行的完整记录。</p></div>`;
  }
});

document.addEventListener('submit', event => { event.preventDefault(); if (event.target.id === 'reader-chat-form') readerAsk(); });
document.querySelector('#page-select').addEventListener('change', event => go(event.target.value));
document.querySelector('#preview-dialog').addEventListener('click', event => { if (event.target === event.currentTarget) { const rect = event.currentTarget.getBoundingClientRect(); if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) closeModal(); } });
window.addEventListener('hashchange', render);
render();
