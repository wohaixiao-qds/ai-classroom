import { ArrowDown, ArrowLeft, BookOpen, Check, List, MessageSquare, NotebookPen, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { RefObject } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";

import { Button } from "../../components/ui/button";
import { PageError, PageLoading } from "../../components/PageState";
import { cn } from "../../lib/utils";
import type { components } from "../../types/api.gen";

type CompletionState = components["schemas"]["CompletionState"];
import { ChatPanel, type ProgressLike } from "../chat";
import { isV2, parseCourse, type CourseV2 } from "../../types/csl";
import { Blocks, type CheckpointAskPayload } from "./Blocks";
import { EvidencePanel } from "./EvidencePanel";
import { LearningQuestions } from "../learning-questions/index";
import "./reader.css";

/** 书页阅读器(P6·M2):节目录 + 正文块渲染 + 内嵌检查点/闪卡 + 答疑侧栏。
 *  断点=滚动位置(localStorage);深链 ?section=N(1 起算)落到第 N 节。 */
export function ReaderPage() {
  const { courseId = "harness-01" } = useParams();
  const [course, setCourse] = useState<CourseV2 | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setCourse(null);
    setError(null);
    fetch(`/api/v1/courses/${encodeURIComponent(courseId)}`)
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json() as Promise<unknown>;
      })
      .then((d) => {
        const c = parseCourse(d);
        if (!isV2(c)) {
          setError("这份课件暂时无法打开，请返回学习页，或联系课程维护者。");
          return;
        }
        setCourse(c);
      })
      .catch(() => setError("这节课暂时打不开，请返回学习页后重试。"));
  }, [courseId]);

  if (error)
    return (
      <PageError
        message={error}
        back={
          <Button asChild variant="secondary" size="sm">
            <Link to="/courses">返回学习</Link>
          </Button>
        }
      />
    );
  if (!course) return <PageLoading label="正在打开这节课…" />;
  return <Reader key={course.id} course={course} />;
}

function Reader({ course }: { course: CourseV2 }) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const chatToggleRef = useRef<HTMLButtonElement>(null);
  const tocToggleRef = useRef<HTMLButtonElement>(null);
  const chatPaneRef = useRef<HTMLDivElement>(null);
  const tocPaneRef = useRef<HTMLElement>(null);
  const [active, setActive] = useState(0);
  const [showChat, setShowChat] = useState(false);
  const [showToc, setShowToc] = useState(false);
  const [invite, setInvite] = useState(false);
  const [doneState, setDoneState] = useState<CompletionState | null>(null);
  const [donePending, setDonePending] = useState(false);
  const [doneError, setDoneError] = useState(false);
  const [chatSeed, setChatSeed] = useState<
    { text: string; checkpoint?: CheckpointAskPayload } | null
  >(null);
  const articleRef = useRef<HTMLElement | null>(null); // 划词提问的作用域(正文区)
  const [selTerm, setSelTerm] = useState<string | null>(null); // 最近一次划词(面板提示条用)
  const [prefill, setPrefill] = useState<string | null>(null); // 划词→输入框可编辑预填
  const [searchParams] = useSearchParams();
  const restoredRef = useRef(false);

  // 只有覆盖正文的窄屏抽屉约束焦点；桌面并列栏继续允许自由切换。
  useEffect(() => {
    const chatDrawer = window.matchMedia("(width < 75rem)");
    const tocDrawer = window.matchMedia("(width < 50rem)");
    let release = () => {};
    const synchronize = () => {
      release();
      release = () => {};
      const isChat = showChat && chatDrawer.matches;
      const isToc = showToc && tocDrawer.matches;
      const panel = isChat ? chatPaneRef.current : isToc ? tocPaneRef.current : null;
      const trigger = isChat ? chatToggleRef.current : tocToggleRef.current;
      if (!panel) return;
      const controls = () => Array.from(panel.querySelectorAll<HTMLElement>(
        "a[href], button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), summary, [tabindex]:not([tabindex='-1'])",
      )).filter((element) => element.tabIndex >= 0 && !element.closest("[inert]") && element.getClientRects().length > 0 && getComputedStyle(element).visibility !== "hidden");
      const focusFirst = () => (controls()[0] ?? panel).focus({ preventScroll: true });
      const frame = requestAnimationFrame(() => {
        if (!panel.contains(document.activeElement)) focusFirst();
      });
      const containFocus = (event: FocusEvent) => {
        if (!panel.contains(event.target as Node)) focusFirst();
      };
      const containTab = (event: KeyboardEvent) => {
        if (event.key !== "Tab" || event.defaultPrevented) return;
        const items = controls();
        const index = items.indexOf(document.activeElement as HTMLElement);
        if (!items.length) { event.preventDefault(); return; }
        if (event.shiftKey && index <= 0) {
          event.preventDefault();
          items[items.length - 1].focus();
        } else if (!event.shiftKey && (index === -1 || index === items.length - 1)) {
          event.preventDefault();
          items[0].focus();
        }
      };
      document.addEventListener("focusin", containFocus);
      document.addEventListener("keydown", containTab);
      release = () => {
        cancelAnimationFrame(frame);
        document.removeEventListener("focusin", containFocus);
        document.removeEventListener("keydown", containTab);
        if (trigger?.getClientRects().length) trigger.focus({ preventScroll: true });
      };
    };
    synchronize();
    chatDrawer.addEventListener("change", synchronize);
    tocDrawer.addEventListener("change", synchronize);
    return () => {
      chatDrawer.removeEventListener("change", synchronize);
      tocDrawer.removeEventListener("change", synchronize);
      release();
    };
  }, [showChat, showToc]);

  // 三栏占比:左右栏宽全局持久化(跨课一致);中栏 flex-1 自适应
  const [panels, setPanels] = useState(() => {
    try {
      const raw = localStorage.getItem(PANELS_KEY);
      if (raw) {
        const p = JSON.parse(raw) as { toc?: number; chat?: number };
        return {
          toc: clampW(Number(p.toc) || DEFAULT_PANELS.toc, 160, 400),
          chat: clampW(Number(p.chat) || DEFAULT_PANELS.chat, 260, 560),
        };
      }
    } catch {
      /* 存不进就用默认 */
    }
    return DEFAULT_PANELS;
  });
  useEffect(() => {
    try {
      localStorage.setItem(PANELS_KEY, JSON.stringify(panels));
    } catch {
      /* 同上 */
    }
  }, [panels]);

  // 批改→答疑联动:复述没过,带着检查点全上下文去问 AI 老师
  const onAskTutor = useCallback((p: CheckpointAskPayload) => {
    setShowChat(true);
    setChatSeed({
      text: `这道回顾题我没答好：「${p.question}」。我的回答是：「${p.answer}」。请帮我弄懂还不熟的地方。`,
      checkpoint: p,
    });
  }, []);

  /** 答疑侧栏的进度适配器:当前节 + 跳节(引用侧「第N页」按钮沿用) */
  const jumpToPage = useCallback((n: number) => {
    setShowChat(false);
    setShowToc(false);
    const scroller = scrollRef.current;
    if (scroller) scrollToSection(scroller, n, true);
  }, []);
  const playback: ProgressLike = {
    state: { page: active },
    jumpToPage,
  };

  // 滚动 spy:标题越过容器顶缘 1/3 处即激活对应节
  const onScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const marks = Array.from(el.querySelectorAll<HTMLElement>("[data-sec]"));
    const y = el.scrollTop + el.clientHeight / 3;
    let cur = 0;
    marks.forEach((m, i) => {
      if (m.offsetTop <= y) cur = i;
    });
    setActive(cur);
    // 断点节流落盘(300ms):{top 像素, sec 节序}——学习台「继续学」读 sec
    if (!restoredRef.current) return;
    clearTimeout(Number(el.dataset.tmr));
    el.dataset.tmr = String(
      window.setTimeout(() => {
        try {
          localStorage.setItem(posKey(course.id), JSON.stringify({ top: el.scrollTop, sec: cur }));
        } catch {
          /* 隐私模式等存不进就算了 */
        }
      }, 300),
    );
  }, [course.id]);

  // 首次定位:优先深链 ?section=N,其次断点(节号,老数据退像素),都无则到顶
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const secN = Number(searchParams.get("section"));
    let target = -1;
    if (Number.isInteger(secN) && secN >= 1 && secN <= course.sections.length) {
      target = secN - 1;
    } else {
      try {
        const raw = localStorage.getItem(posKey(course.id));
        if (raw) {
          const saved = JSON.parse(raw) as { top?: number; sec?: number };
          if (Number.isInteger(saved.sec)) target = saved.sec as number;
          else if ((saved.top ?? 0) > 0) el.scrollTop = saved.top as number;
        }
      } catch {
        /* 坏数据当没断点 */
      }
    }
    if (target >= 0) scrollToSection(el, target);
    restoredRef.current = true;
    // 深链只在进入时生效一次
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [course.id]);

  const onDone = useCallback(() => {
    if (donePending) return;
    setDonePending(true);
    setDoneError(false);
    void fetch(`/api/v1/progress/${course.id}/done`, { method: "POST" })
      .then((r) => {
        if (!r.ok) throw new Error("save-failed");
        return r.json() as Promise<CompletionState>;
      })
      .then((d: CompletionState) => {
        setDoneState(d);
        if (d.ready) setInvite(true);
      })
      .catch(() => setDoneError(true))
      .finally(() => setDonePending(false));
  }, [course.id, donePending]);

  const goToCompletion = useCallback(() => {
    const scroller = scrollRef.current;
    const footer = scroller?.querySelector<HTMLElement>("#course-reader-completion");
    if (!scroller || !footer) return;
    const margin = Number.parseFloat(getComputedStyle(footer).scrollMarginTop) || 0;
    const top = footer.offsetTop - margin;
    const nearby = Math.abs(top - scroller.scrollTop) <= scroller.clientHeight;
    const smooth = nearby && !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    scroller.scrollTo({ top, behavior: smooth ? "smooth" : "instant" });
  }, []);

  // 浏览器标签页标题跟课名(P1 时代写死「harness 是什么」的遗留修复);离开恢复站名
  useEffect(() => {
    document.title = `${course.title} · AI 课堂`;
    return () => {
      document.title = "AI 课堂";
    };
  }, [course.title]);

  return (
    <div className="course-reader">
      <header className="course-reader-toolbar">
        <Button asChild variant="ghost" className="course-reader-back">
          <Link to="/courses" viewTransition aria-label="返回学习"><ArrowLeft aria-hidden="true" /> <span>返回学习</span></Link>
        </Button>
        <div className="course-reader-toolbar-title">
          <p>{course.title}</p>
          <span>{course.scenario} · {course.sections.length} 节</span>
        </div>
        <div className="course-reader-toolbar-actions">
          <Button
            ref={tocToggleRef}
            type="button"
            variant="ghost"
            className="course-reader-toc-toggle"
            aria-controls="reader-toc"
            aria-expanded={showToc}
            aria-label={showToc ? "关闭课程目录" : "打开课程目录"}
            onClick={() => { setShowToc((open) => !open); setShowChat(false); }}
          >
            <List aria-hidden="true" /><span>目录</span>
          </Button>
          <Button
            ref={chatToggleRef}
            type="button"
            variant="outline"
            aria-controls="reader-chat"
            aria-expanded={showChat}
            aria-label={showChat ? "关闭答疑" : "向老师提问"}
            className="course-reader-chat-toggle"
            onClick={() => { setShowChat((open) => !open); setShowToc(false); }}
          >
            <MessageSquare aria-hidden="true" /><span>问老师</span>
          </Button>
          <Button
            type="button"
            variant="outline"
            className="course-reader-completion-toggle"
            aria-label="跳到课程末尾"
            onClick={goToCompletion}
          >
            <ArrowDown aria-hidden="true" /><span>课程末尾</span>
          </Button>
        </div>
      </header>
      <div className="course-reader-progress" aria-hidden="true">
        <div style={{ width: `${course.sections.length ? ((active + 1) / course.sections.length) * 100 : 0}%` }} />
      </div>
      <div className="course-reader-workspace">
        <SelectionAsk
          articleRef={articleRef}
          onSelected={setSelTerm}
          onAsk={(q) => {
            setShowChat(true);
            setShowToc(false);
            setPrefill(q);
            setSelTerm(null);
          }}
        />
        {showToc && <button type="button" className="course-reader-panel-scrim course-reader-toc-scrim" aria-label="关闭课程目录" onClick={() => setShowToc(false)} />}
        <nav
          ref={tocPaneRef}
          id="reader-toc"
          aria-label="课程目录"
          data-open={showToc}
          style={{ width: panels.toc }}
          className="course-reader-toc"
          onKeyDown={(event) => {
            if (event.key === "Escape" && showToc) { setShowToc(false); event.stopPropagation(); }
          }}
        >
          <div className="course-reader-toc-heading"><h2>本课目录</h2><span>{course.sections.length} 节</span><Button type="button" variant="ghost" size="icon-sm" aria-label="关闭目录" className="course-reader-toc-close" onClick={() => setShowToc(false)}><X aria-hidden="true" /></Button></div>
          <div className="course-reader-toc-items">
            {course.sections.map((section, index) => (
              <button
                key={section.id}
                type="button"
                onClick={() => jumpToPage(index)}
                aria-current={active === index ? "location" : undefined}
                className={cn("course-reader-toc-item", active === index && "is-current")}
              >
                <span className="course-reader-section-number">{String(index + 1).padStart(2, "0")}</span>
                <span>{section.heading}</span>
              </button>
            ))}
          </div>
          <div className="course-reader-toc-footnote"><BookOpen size={16} aria-hidden="true" /><p>选中文字后可直接提问。阅读进度会自动保存，回来可以接着看。</p></div>
        </nav>
        <ColResizeHandle
          label="目录栏宽"
          className="course-reader-toc-resize"
          onDelta={(dx) => setPanels((panels) => ({ ...panels, toc: clampW(panels.toc + dx, 160, 400) }))}
          onReset={() => setPanels((panels) => ({ ...panels, toc: DEFAULT_PANELS.toc }))}
        />
        <main className="course-reader-main">
          {invite && (
            <div className="course-reader-completion-invite">
              <NotebookPen size={17} aria-hidden="true" />
              <span>回顾题都完成了。把这次学习整理成笔记，之后复习会更方便。</span>
              <Button size="sm" asChild><Link to={`/courses/${course.id}?sink=1`} viewTransition>整理成笔记</Link></Button>
              <Button variant="ghost" size="sm" onClick={() => setInvite(false)}>稍后再说</Button>
            </div>
          )}
          <div ref={scrollRef} onScroll={onScroll} className="course-reader-scroll">
            <article ref={articleRef} className="course-reader-prose">
              <header className="course-reader-document-heading"><h1>{course.title}</h1><p>{course.scenario} · 共 {course.sections.length} 节</p></header>
              {course.sections.map((section, index) => (
                <section key={section.id} id={`sec-${index}`} data-sec className="course-reader-section">
                  <h2><span>{String(index + 1).padStart(2, "0")}</span>{section.heading}</h2>
                  <Blocks blocks={section.blocks} courseId={course.id} sectionId={section.id} onAskTutor={onAskTutor} />
                </section>
              ))}
              <EvidencePanel course={course} />
              {(course.meta.sources?.length ?? 0) > 0 && (
                <section id="sources" className="course-reader-sources">
                  <h2>来源</h2>
                  <ol>
                    {course.meta.sources!.map((source, index) => (
                      <li key={index} id={`src-${source.id ?? index + 1}`}>
                        <span>[{source.id ?? index + 1}]</span>
                        <div><a href={source.url} target="_blank" rel="noopener noreferrer">{source.title}</a><p>{source.url}</p></div>
                      </li>
                    ))}
                  </ol>
                </section>
              )}
              <LearningQuestions courseId={course.id} sections={course.sections} />
              <footer id="course-reader-completion" className="course-reader-done">
                <div><h2>学完这节课了吗？</h2><p>点下面的按钮保存学习进度。完成回顾题后，还可以把重点整理成笔记。</p></div>
                <Button onClick={onDone} disabled={donePending}>
                  <Check size={16} aria-hidden="true" />
                  {donePending ? "正在保存…" : doneState?.done ? "更新学习进度" : "标记为已学完"}
                </Button>
                {doneError && <p role="alert" className="course-reader-done-status text-destructive">学习进度没有保存，请检查网络后重试。</p>}
                {doneState && (
                  <p role="status" className={cn("course-reader-done-status", doneState.ready && "text-success")}>
                    <Check size={15} aria-hidden="true" />
                    {doneState.checkpoints_total > 0
                      ? `已保存进度，复述练习完成 ${doneState.checkpoints_passed}/${doneState.checkpoints_total} 道。`
                      : "已保存进度，这节课没有回顾题。"}
                    {!doneState.ready && doneState.checkpoints_total > 0 && "完成剩下的复述练习后，就可以整理成笔记。"}
                  </p>
                )}
              </footer>
            </article>
          </div>
        </main>
        <ColResizeHandle
          label="答疑栏宽"
          className="course-reader-chat-resize"
          onDelta={(dx) => setPanels((panels) => ({ ...panels, chat: clampW(panels.chat - dx, 260, 560) }))}
          onReset={() => setPanels((panels) => ({ ...panels, chat: DEFAULT_PANELS.chat }))}
        />
        {showChat && <button type="button" className="course-reader-panel-scrim course-reader-chat-scrim" aria-label="关闭答疑" onClick={() => setShowChat(false)} />}
        <div
          ref={chatPaneRef}
          id="reader-chat"
          data-open={showChat}
          style={{ width: panels.chat }}
          onKeyDown={(event) => {
            if (event.key !== "Escape" || !showChat || !window.matchMedia("(width < 75rem)").matches) return;
            if (event.defaultPrevented || event.nativeEvent.isComposing) return;
            setShowChat(false);
            chatToggleRef.current?.focus();
          }}
          className="course-reader-assistant-pane"
        >
          <ChatPanel
            key={course.id}
            course={course}
            playback={playback}
            seed={chatSeed}
            onSeedConsumed={() => setChatSeed(null)}
            prefill={prefill}
            onPrefillConsumed={() => setPrefill(null)}
            onClose={() => { setShowChat(false); chatToggleRef.current?.focus(); }}
            selectionAsk={selTerm ? { text: selTerm, onAsk: () => { setPrefill(selQuestion(selTerm)); setSelTerm(null); } } : null}
          />
        </div>
      </div>
    </div>
  );
}

function scrollToSection(scroller: HTMLDivElement, index: number, allowSmooth = false) {
  const section = scroller.querySelector<HTMLElement>(`#sec-${index}`);
  if (!section) return;
  const margin = Number.parseFloat(getComputedStyle(section).scrollMarginTop) || 0;
  const top = section.offsetTop - margin;
  const nearby = Math.abs(top - scroller.scrollTop) <= scroller.clientHeight;
  const smooth = allowSmooth && nearby && !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  // 只滚正文，避免目录和外层布局跟着 scrollIntoView 移动。
  scroller.scrollTo({ top, behavior: smooth ? "smooth" : "instant" });
}

function posKey(courseId: string) {
  return `reader-pos-${courseId}`;
}

/** 划词提问的问题文案(浮钮与面板提示条共用) */
function selQuestion(sel: string): string {
  const quote = sel.length > 100 ? `${sel.slice(0, 100)}…` : sel;
  return `我在课件里看到「${quote}」,这个概念/名词不懂,请用零基础能懂的话解释一下`;
}

/** 划词提问(2026-11-18):选中课件正文 2~200 字 → 选区上方浮出「问 AI 老师」+
 *  右侧答疑面板顶部出现「解释一下」提示条(双入口)→ 一键种子进答疑。
 *  浮钮可能被系统级悬浮窗(划词翻译等)遮盖——面板内提示条在页面内部,永远可见。
 *  正文区(article)外不弹;任何滚动即隐浮钮(提示条保留最近一次选中);fixed 定位取选区矩形。 */
function SelectionAsk({
  articleRef,
  onAsk,
  onSelected,
}: {
  articleRef: RefObject<HTMLElement | null>;
  onAsk: (q: string) => void;
  onSelected: (sel: string | null) => void;
}) {
  const [pos, setPos] = useState<{ x: number; y: number } | null>(null);
  const selRef = useRef("");

  useEffect(() => {
    const hide = () => setPos(null);
    const onUp = (e: MouseEvent) => {
      // 点击提问入口自身(浮钮/提示条):mouseup 会先于 click 清掉选区,
      // 若在此清理状态会把按钮卸载、click 落空——跳过
      if ((e.target as Element)?.closest?.("[data-sel-ask]")) return;
      // 双击/拖选都先触发 selectionchange,等选区稳定再取
      window.setTimeout(() => {
        const sel = window.getSelection();
        const text = sel?.toString().trim() ?? "";
        if (
          !sel ||
          sel.rangeCount === 0 ||
          text.length < 2 ||
          text.length > 200 ||
          !articleRef.current?.contains(sel.anchorNode)
        ) {
          // 取消选中(点了空白/选区清空)→ 浮钮与提示条一起撤
          selRef.current = "";
          setPos(null);
          onSelected(null);
          return;
        }
        selRef.current = text;
        onSelected(text); // 面板提示条同步(遮不住的安全入口)
        const rect = sel.getRangeAt(0).getBoundingClientRect();
        setPos({ x: rect.left + rect.width / 2, y: rect.top });
      }, 10);
    };
    document.addEventListener("mouseup", onUp);
    window.addEventListener("scroll", hide, true); // 捕获:正文容器滚动也触发
    return () => {
      document.removeEventListener("mouseup", onUp);
      window.removeEventListener("scroll", hide, true);
    };
  }, [articleRef, onSelected]);

  if (!pos) return null;
  return (
    <button
      type="button"
      data-sel-ask
      style={{ left: pos.x, top: pos.y }}
      onClick={() => {
        const sel = selRef.current;
        window.getSelection()?.removeAllRanges();
        setPos(null);
        if (sel) onAsk(selQuestion(sel));
      }}
      className="course-reader-selection-ask"
    >
      <MessageSquare size={15} aria-hidden="true" /> 问 AI 老师
    </button>
  );
}

/** 三栏手动占比(2026-11-17):左右两栏可拖拽调宽,全局持久化(跨课一致),双击手柄复位。
 *  中栏 flex-1 自适应;正文本身保持约 38 个汉字行宽居中。 */
const DEFAULT_PANELS = { toc: 224, chat: 320 };
const PANELS_KEY = "reader-panels";
const clampW = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

function ColResizeHandle({
  onDelta,
  onReset,
  label,
  className,
}: {
  onDelta: (dx: number) => void;
  onReset: () => void;
  label: string;
  className: string;
}) {
  const [dragging, setDragging] = useState(false);
  const start = (e: React.MouseEvent) => {
    e.preventDefault();
    setDragging(true);
    let last = e.clientX;
    const move = (ev: MouseEvent) => {
      onDelta(ev.clientX - last);
      last = ev.clientX;
    };
    const up = () => {
      setDragging(false);
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
      document.body.classList.remove("select-none", "cursor-col-resize");
    };
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    document.body.classList.add("select-none", "cursor-col-resize");
  };
  return (
    <div
      onMouseDown={start}
      onDoubleClick={onReset}
      role="separator"
      tabIndex={0}
      aria-orientation="vertical"
      aria-label={label}
      onKeyDown={(event) => {
        if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
          event.preventDefault();
          onDelta(event.key === "ArrowLeft" ? -16 : 16);
        } else if (event.key === "Home") {
          event.preventDefault();
          onReset();
        }
      }}
      title={`${label}:拖拽调宽,双击复位`}
      className={cn(
        "course-reader-resize",
        className,
        dragging && "is-dragging",
      )}
    >
      <span
        className={cn(
          "my-auto h-full w-px",
          dragging ? "bg-primary/60" : "bg-border",
        )}
      />
    </div>
  );
}
