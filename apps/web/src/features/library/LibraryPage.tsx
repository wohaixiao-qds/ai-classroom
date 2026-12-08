/** 课程库(P7 两层导航)= 书架:每本大纲一本书(封面卡),点书进 /books/:topic
 *  看目录(篇→课,挂接课件平铺真实标题),从目录继续学习。
 *  旧「一页平铺所有大纲卡」换成了真实书架隐喻——目录细节下沉到书页层。 */
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { ArrowLeft, ArrowRight, ArrowUpRight, BookOpen, Bookmark, Check, ChevronRight, CircleCheck, ExternalLink, FileText, ListTree, LoaderCircle, NotebookPen, Plus, RotateCcw, Route, SquarePen } from "lucide-react";

import { FocusRegion, FocusWorkspace, useFocusWorkspace } from "../../components/FocusWorkspace";
import { KindIcon } from "../../components/KindIcon";
import { PageError, PageLoading } from "../../components/PageState";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../../components/ui/dialog";
import { cn } from "../../lib/utils";
import { fetchAllCourses } from "../../lib/learningPath";
import { useCatalog } from "../../hooks/useCatalog";
import type { components, paths } from "../../types/api.gen";
import { CostDecisionPanel, CostScopePanel } from "../../components/CostPanel";
import { costDecisionOf, CostRequestError, finishCostPending, isTerminalCostDecision, readCostPending, responseError, writeCostPending, type CostDecision } from "../../lib/costRequest";
import { courseUnits, isV2, type AnyCourse } from "../../types/csl";
import { BookCover } from "./BookCover";
import "./library.css";

type CompletionState = components["schemas"]["CompletionState"];
type NoteDraft = components["schemas"]["NoteDraft"];
type ApplyResult = components["schemas"]["ApplyResult"];
type ReviewDue = components["schemas"]["ReviewDue"];
type DraftQuery = NonNullable<paths["/api/v1/notes/draft-stream/{course_id}"]["get"]["parameters"]["query"]>;

/** 读阅读器断点:reader-pos-{id} = {top, sec}(原学习台逻辑随页面退役迁此) */
function progressOf(courseId: string): { sec: number } | null {
  try {
    const raw = localStorage.getItem(`reader-pos-${courseId}`);
    if (!raw) return null;
    const saved = JSON.parse(raw) as { sec?: number };
    return Number.isInteger(saved.sec) ? { sec: saved.sec as number } : null;
  } catch {
    return null;
  }
}

interface ShelfBook {
  topic: string;
  domain: string;
  courses: {
    id: string;
    title: string;
    part?: string;
    course_file_ids?: string[];
    prep_status?: string | null;
  }[];
}

function DueReviewPanel({ due }: { due: ReviewDue }) {
  const { active, enter } = useFocusWorkspace();
  const focused = active?.id === "reviews";

  return (
    <FocusRegion id="reviews" label="今日复习" summary={`${due.items.length} 项内容等你复习`}>
      <article className="library-surface library-review">
        <div className="library-review__heading"><h2><RotateCcw size={17} aria-hidden="true" />今日复习</h2><Badge variant="warning">{due.items.length} 项待复习</Badge></div>
        <p>先试着回想，再对照答案。记不牢的内容之后还会再出现。</p>
        <div className="library-actions">
          <Button variant="outline" asChild><Link to={`/read/${due.items[0].course_id}?section=${due.items[0].page_no}`} viewTransition>开始复习<ArrowRight size={16} aria-hidden="true" /></Link></Button>
          <Button variant="ghost" hidden={focused} onClick={(event) => enter("reviews", "今日复习", event.currentTarget)}>查看全部<ArrowUpRight size={15} aria-hidden="true" /></Button>
        </div>
        <div className="library-review__items" hidden={!focused}>
          <ul>
            {due.items.map((r) => (
              <li key={`${r.course_id}/${r.page_id}`}>
                <Link to={`/read/${r.course_id}?section=${r.page_no}`} viewTransition>
                  <span><strong>{r.page_title}</strong><small>{r.course_title}{r.overdue_days > 0 && ` · 晚了 ${r.overdue_days} 天`}</small></span>
                  <Badge variant={r.mastery >= 0.9 ? "success" : "warning"}>{Math.round(r.mastery * 100)}%</Badge>
                </Link>
                {r.gaps.length > 0 && <p>上次漏了：{r.gaps.join("；")}</p>}
              </li>
            ))}
          </ul>
        </div>
      </article>
    </FocusRegion>
  );
}

function CourseFocusSection({ id, title, summary, preview, children }: {
  id: string;
  title: string;
  summary: string;
  preview: string;
  children: ReactNode;
}) {
  const { active, enter } = useFocusWorkspace();
  const focused = active?.id === id;
  const compactPreview = preview.replace(/\s+/g, " ").trim();

  return (
    <FocusRegion id={id} label={title} summary={summary}>
      <section className="course-section" aria-labelledby={`course-${id}-title`}>
        <div className="library-section-heading"><h2 id={`course-${id}-title`}>{title}</h2><span>{summary}</span></div>
        <div className="course-focus-summary" hidden={focused}>
          <p>{compactPreview.slice(0, 120)}{compactPreview.length > 120 ? "…" : ""}</p>
          <Button variant="outline" onClick={(event) => enter(id, title, event.currentTarget)}>查看{title}<ArrowUpRight size={15} aria-hidden="true" /></Button>
        </div>
        <div className="course-focus-body" hidden={!focused}>{children}</div>
      </section>
    </FocusRegion>
  );
}

export function LibraryPage() {
  const { cat } = useCatalog();
  const [books, setBooks] = useState<ShelfBook[] | null>(null);
  const [readyById, setReadyById] = useState<Map<string, boolean>>(new Map());
  const [error, setError] = useState<string | null>(null);
  const [due, setDue] = useState<ReviewDue | null>(null);

  const load = useCallback(async () => {
    try {
      const list = (await fetch("/api/v1/outlines").then((r) => r.json())) as {
        topic: string;
      }[];
      const [ds, r] = await Promise.all([
        Promise.all(
          list.map((o) =>
            fetch(`/api/v1/outlines/${encodeURIComponent(o.topic)}`)
              .then((res) => res.json() as Promise<ShelfBook>)
              .catch(() => null),
          ),
        ),
        fetchAllCourses().then(({ readyById }) => readyById),
      ]);
      setBooks(ds.filter((d): d is ShelfBook => d !== null));
      setReadyById(r);
    } catch (e: unknown) {
      setError(String(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // 任一本书有课在备课中 → 8s 轮询,封面状态自动跟走
  const cooking = books?.some((b) =>
    b.courses.some((c) => c.prep_status === "queued" || c.prep_status === "running"),
  );
  useEffect(() => {
    if (!cooking) return;
    const t = window.setInterval(() => void load(), 8000);
    return () => window.clearInterval(t);
  }, [cooking, load]);

  // 今日横条:到期复习卡(学习台退役后其独有职责收编至此)
  useEffect(() => {
    void fetch("/api/v1/review/due")
      .then((r) => r.json())
      .then((d: ReviewDue) => setDue(d))
      .catch(() => {});
  }, []);

  if (error) return <PageError message={`加载失败:${error}`} />;
  if (!books) return <PageLoading />;

  // 今日两件事(学习台退役后收编):断点继续学 + 到期复习。都没有则横条不渲染
  const continuing = (cat?.learning ?? [])
    .map((c) => ({ ...c, prog: progressOf(c.id) }))
    .filter((c) => c.prog !== null);

  return (
    <div className="workspace-page library-page">
      <header className="workspace-header library-page-header">
        <div className="workspace-heading">
          <h1 className="workspace-title">学习</h1>
          <p className="workspace-description">接着上次的进度学，也花点时间复习快要忘记的内容。</p>
        </div>
        <Button asChild><Link to="/studio"><Plus size={17} aria-hidden="true" />创建学习计划</Link></Button>
      </header>

      <FocusWorkspace className="library-focus" overviewLabel="返回学习概览">
      {(continuing.length > 0 || (due && due.items.length > 0)) && (
        <section aria-label="今日学习" className={cn("library-today", !(continuing.length > 0 && due && due.items.length > 0) && "library-today--single")}>
          {continuing.length > 0 && (() => {
            const c = continuing[0];
            return (
              <FocusRegion id="resume" label="继续阅读" summary={`${c.title} · 第 ${(c.prog!.sec ?? 0) + 1} 节`}>
              <article className="library-surface library-resume">
                <div className="library-resume__copy">
                  <div className="library-section-label"><Bookmark size={16} aria-hidden="true" /><h2>继续阅读</h2>{continuing.length > 1 && <span className="text-muted-foreground">· {continuing.length} 门正在学习</span>}</div>
                  <h3>{c.title}</h3>
                  <p>从上次读到的第 {(c.prog!.sec ?? 0) + 1} 节接着学，也可以回到课程目录换一门课。</p>
                  <div className="library-actions">
                    <Button asChild><Link to={`/read/${c.id}?section=${(c.prog!.sec ?? 0) + 1}`} viewTransition>继续阅读<ArrowRight size={16} aria-hidden="true" /></Link></Button>
                    <Button variant="ghost" asChild><Link to={`/courses/${c.id}`}>课程详情</Link></Button>
                  </div>
                </div>
                <div className="library-resume__position">
                  <span className="library-reading-mark"><BookOpen size={25} aria-hidden="true" /></span>
                  <strong>第 {(c.prog!.sec ?? 0) + 1} 节</strong>
                  <span>上次读到这里</span>
                  <span className="library-position-note">已为你记住进度</span>
                </div>
              </article>
              </FocusRegion>
            );
          })()}
          {due && due.items.length > 0 && <DueReviewPanel due={due} />}
        </section>
      )}

      <FocusRegion id="bookshelf" label="我的书架" summary={`${books.length} 本书`}>
      <section aria-labelledby="bookshelf-title">
        <div className="library-section-heading"><div><h2 id="bookshelf-title">我的书架 <span>{books.length} 本</span></h2><p>选一本接着学，或打开目录挑一节开始。</p></div></div>
        {books.length === 0 ? (
          <div className="library-empty">
            <BookOpen size={28} aria-hidden="true" />
            <h3>你的书架还空着</h3><p>告诉我们你想学什么，我们会为你整理成一份学习计划。</p>
            <Button asChild><Link to="/studio">创建学习计划<ArrowRight size={16} aria-hidden="true" /></Link></Button>
          </div>
        ) : (
          <div className="library-books">
            {books.map((b) => {
              // 与书内目录同口径：多片课件全部完成，才计为一门大纲课完成。
              const rowComplete = (c: ShelfBook["courses"][number]) =>
                (c.course_file_ids ?? []).length > 0 && (c.course_file_ids ?? []).every((r) => readyById.get(r));
              const done = b.courses.filter(rowComplete).length;
              const cursor = b.courses.find((c) => (c.course_file_ids ?? []).length > 0 && !rowComplete(c));
              const cursorFile = cursor?.course_file_ids?.find((r) => !readyById.get(r)) ?? (cursor?.course_file_ids ?? [])[0];
              const busy = b.courses.some((c) => c.prep_status === "queued" || c.prep_status === "running");
              const allDone = b.courses.length > 0 && done === b.courses.length;
              const fileCount = b.courses.filter((c) => (c.course_file_ids ?? []).length > 0).length;
              const partList: { name: string; done: number; total: number }[] = [];
              for (const c of b.courses) {
                const name = c.part?.trim() || "正文";
                const last = partList[partList.length - 1];
                if (last && last.name === name) {
                  last.total += 1;
                  if (rowComplete(c)) last.done += 1;
                } else partList.push({ name, total: 1, done: rowComplete(c) ? 1 : 0 });
              }
              return (
                <article key={b.topic} className="library-surface library-book">
                  <div className="library-book__top">
                    <Link to={`/books/${encodeURIComponent(b.topic)}`} viewTransition className="library-book__cover-link" aria-label={`打开《${b.topic}》目录`}>
                      <BookCover title={b.topic} domain={b.domain} parts={partList.length} lessons={b.courses.length} compact />
                    </Link>
                    <div className="library-book__intro">
                      <Badge variant={busy ? "warning" : allDone || done > 0 ? "success" : "secondary"}>
                        {busy && <LoaderCircle size={12} className="animate-spin" aria-hidden="true" />}
                        {busy ? "正在准备课程" : allDone ? "已学完" : done > 0 ? "学习中" : "待开始"}
                      </Badge>
                      <h3><Link to={`/books/${encodeURIComponent(b.topic)}`} viewTransition>{b.topic}<ArrowUpRight size={17} aria-hidden="true" /></Link></h3>
                      <p className="library-book__description">{b.domain ? `${b.domain} · ` : "围绕这个主题，"}{partList.length} 篇内容，共 {b.courses.length} 节课。</p>
                    </div>
                  </div>
                  <div className="library-book__body">
                    <dl className="library-book__numbers"><div><dt>课程</dt><dd>{b.courses.length} 节</dd></div><div><dt>已准备</dt><dd>{fileCount} <small>/ {b.courses.length} 节</small></dd></div><div><dt>已完成</dt><dd>{done} <small>/ {b.courses.length} 节</small></dd></div></dl>
                    <div className="library-part-progress" aria-label={`已学 ${done} / ${b.courses.length} 课`}>
                      {partList.map((seg, index) => <span key={`${seg.name}-${index}`} title={`${seg.name} · 已学 ${seg.done}/${seg.total}`}><i style={{ width: `${seg.total ? Math.round((100 * seg.done) / seg.total) : 0}%` }} /></span>)}
                    </div>
                    <div className="library-book__progress-label"><span>学习进度</span><span>{done > 0 && b.courses.length ? `${Math.round((100 * done) / b.courses.length)}%` : "还没开始"}</span></div>
                  </div>
                  <footer className="library-book__footer">
                    <p>{allDone ? <><CircleCheck size={14} aria-hidden="true" />这本书已经学完</> : cursor ? <><span>接下来学</span><strong>{cursor.title}</strong></> : fileCount === 0 ? "先打开目录，挑一节准备学习。" : "打开目录，看看还有哪些课程。"}</p>
                    <div className="library-book__actions">
                      <Button asChild><Link to={cursorFile ? `/read/${cursorFile}` : `/books/${encodeURIComponent(b.topic)}`} viewTransition>{cursorFile ? "继续学习" : allDone ? "回顾课程" : "打开课程目录"}<ArrowRight size={15} aria-hidden="true" /></Link></Button>
                      {cursorFile && <Button variant="ghost" asChild><Link to={`/books/${encodeURIComponent(b.topic)}`} viewTransition>课程目录</Link></Button>}
                    </div>
                  </footer>
                </article>
              );
            })}
          </div>
        )}
      </section>
      {books.length > 0 && <p className="library-footnote"><CircleCheck size={17} aria-hidden="true" />读到哪里会自动记住；完成课程后，进度会在这里更新。</p>}
      </FocusRegion>
      </FocusWorkspace>
    </div>
  );
}

export function CourseDetailPage() {
  const { courseId = "" } = useParams();
  return <CourseDetail key={courseId} courseId={courseId} />;
}

function CourseDetail({ courseId }: { courseId: string }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const [course, setCourse] = useState<AnyCourse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [prog, setProg] = useState<CompletionState | null>(null);
  const [draft, setDraft] = useState<NoteDraft | null>(null);
  const [draftBusy, setDraftBusy] = useState(false);
  const [refine, setRefine] = useState(""); // 重蒸要求:对上一版草稿的修改意见,随「重新生成」带上
  const [draftErr, setDraftErr] = useState<string | null>(null);
  const draftPendingKey = `notes-pending:${courseId}`;
  const [draftPending, setDraftPending] = useState<DraftQuery | null>(() => readCostPending(draftPendingKey));
  const [draftDecision, setDraftDecision] = useState<CostDecision | null>(null);
  const [draftScope, setDraftScope] = useState<string | null>(null);
  const draftLock = useRef(false);
  const [written, setWritten] = useState<string | null>(null);
  const [applying, setApplying] = useState(false);
  const [draftDialogOpen, setDraftDialogOpen] = useState(false);
  // 蒸馏进度(P7):后端 SSE 真实阶段 + 已产出字数 + 已等待秒数
  const [draftStage, setDraftStage] = useState<"connect" | "collect" | "distill" | null>(null);
  const [distillChars, setDistillChars] = useState(0);
  const [draftElapsed, setDraftElapsed] = useState(0);
  const draftAbortRef = useRef<AbortController | null>(null);
  const [depTitles, setDepTitles] = useState<Record<string, string>>({});
  // 书内相邻(P7):本课所在大纲书里的上一课/下一课(取代全局拓扑路线)
  const [neighbors, setNeighbors] = useState<{
    book: string;
    step: number;
    total: number;
    goal: string;
    why: string;
    fileCount: number;
    prev: { title: string; file: string } | null;
    next: { title: string; file: string } | null;
  } | null>(null);

  useEffect(() => {
    setDraft(null); setDraftErr(null); setDraftDecision(null); setDraftScope(null); setWritten(null);
    setDraftPending(readCostPending(draftPendingKey));
    return () => draftAbortRef.current?.abort();
  }, [draftPendingKey]);

  // 先修课标题(详情页展示用;拉不到就用 id 兜底)
  useEffect(() => {
    if (!course) return;
    for (const d of course.meta.depends_on ?? []) {
      void fetch(`/api/v1/courses/${encodeURIComponent(d.id)}`)
        .then((r) => {
          if (!r.ok) throw new Error(`HTTP ${r.status}`);
          return r.json() as Promise<AnyCourse>;
        })
        .then((c) => setDepTitles((prev) => ({ ...prev, [c.id]: c.title })))
        .catch(() => {});
    }
  }, [course]);

  useEffect(() => {
    void (async () => {
      try {
        const list = (await fetch("/api/v1/outlines").then((r) => r.json())) as {
          topic: string;
        }[];
        for (const o of list) {
          const d = (await fetch(`/api/v1/outlines/${encodeURIComponent(o.topic)}`)
            .then((r) => r.json())) as components["schemas"]["OutlineDetail"];
          const idx = d.courses.findIndex(
            (c) =>
              c.course_file_id === courseId ||
              (c.course_file_ids ?? []).includes(courseId),
          );
          if (idx < 0) continue;
          const at = (i: number) => {
            const c = d.courses[i];
            const file = c.course_file_id ?? (c.course_file_ids ?? [])[0];
            return file ? { title: c.title, file } : null;
          };
          setNeighbors({
            book: d.topic,
            step: idx + 1,
            total: d.courses.length,
            goal: d.courses[idx].goal,
            why: d.courses[idx].why ?? "",
            fileCount: (d.courses[idx].course_file_ids ?? []).length,
            prev: idx > 0 ? at(idx - 1) : null,
            next: idx < d.courses.length - 1 ? at(idx + 1) : null,
          });
          return;
        }
        setNeighbors(null);
      } catch {
        setNeighbors(null);
      }
    })();
  }, [courseId]);

  useEffect(() => {
    setCourse(null);
    setError(null);
    fetch(`/api/v1/courses/${encodeURIComponent(courseId)}`)
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json() as Promise<AnyCourse>;
      })
      .then(setCourse)
      .catch((e: unknown) => setError(String(e)));
    void fetch(`/api/v1/progress/${courseId}`)
      .then((r) => r.json())
      .then(setProg)
      .catch(() => {});
  }, [courseId]);

  function openDraft() {
    setDraftDialogOpen(true);
    if (draftBusy || draft || draftPending) return;
    setWritten(null);
    startDraftSSE();
  }

  function startDraftSSE(feedback?: string, replay = false) {
    if (draftBusy || draftLock.current || (!replay && draftPending)) return;
    const query: DraftQuery = replay && draftPending ? draftPending : {
      request_id: crypto.randomUUID(),
      ...(feedback?.trim() ? { feedback: feedback.trim().slice(0, 200) } : {}),
    };
    draftLock.current = true;
    setDraftErr(null); setDraftDecision(null); setDraft(null);
    setDraftBusy(true); setDraftStage("connect"); setDistillChars(0); setDraftElapsed(0);
    const started = Date.now();
    const controller = new AbortController(); draftAbortRef.current = controller;
    const timer = window.setInterval(() => setDraftElapsed(Math.round((Date.now() - started) / 1000)), 1000);
    void (async () => {
      let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
      try {
        writeCostPending(draftPendingKey, query); setDraftPending(query);
        const params = new URLSearchParams();
        if (query.request_id) params.set("request_id", query.request_id);
        if (query.feedback) params.set("feedback", query.feedback);
        const response = await fetch(`/api/v1/notes/draft-stream/${encodeURIComponent(courseId)}?${params}`, { signal: controller.signal });
        if (!response.ok) throw await responseError(response);
        if (!response.body) throw new Error("草稿流未建立，原请求已保留。");
        reader = response.body.getReader();
        const decoder = new TextDecoder(); let buffer = "";
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const blocks = buffer.split("\n\n"); buffer = blocks.pop() ?? "";
          for (const block of blocks) {
            const stage = /^event: (.+)$/m.exec(block)?.[1];
            const data = JSON.parse(/^data: (.+)$/m.exec(block)?.[1] ?? "{}") as Record<string, unknown>;
            if (typeof data.cost_scope_key === "string") setDraftScope(data.cost_scope_key);
            if (stage === "collect") setDraftStage("collect");
            else if (stage === "distill") { setDraftStage("distill"); setDistillChars(Number(data.chars ?? 0)); }
            else if (stage === "done") {
              const completed = data.draft as NoteDraft;
              setDraft(completed);
              if (completed.cost_scope_key) setDraftScope(completed.cost_scope_key);
              writeCostPending(draftPendingKey, null); setDraftPending(null);
              return;
            } else if (stage === "cost") {
              const decision = costDecisionOf(data);
              if (!decision) throw new Error("资源结果无法读取，原请求已保留。");
              setDraftDecision(decision);
              if (decision.scope_key) setDraftScope(decision.scope_key);
              return;
            } else if (stage === "error") {
              setDraftErr(String(data.message ?? "本轮草稿未完成")); return;
            }
          }
        }
        throw new Error("连接在草稿完成回执前结束，原请求已保留。");
      } catch (cause) {
        if (cause instanceof CostRequestError) {
          setDraftDecision(cause.costDecision);
          if (cause.costDecision?.scope_key) setDraftScope(cause.costDecision.scope_key);
        }
        setDraftErr(cause instanceof Error && cause.name === "AbortError" ? "已停止读取草稿；原请求保留，供应商结算由服务端核对。" : cause instanceof Error ? cause.message : String(cause));
      } finally {
        window.clearInterval(timer); void reader?.cancel().catch(() => {});
        draftAbortRef.current = null; draftLock.current = false; setDraftBusy(false); setDraftStage(null);
      }
    })();
  }

  // 课堂学完邀请跳来(?sink=1)→ 自动开草稿
  useEffect(() => {
    if (searchParams.get("sink") === "1" && prog?.ready) {
      searchParams.delete("sink");
      setSearchParams(searchParams, { replace: true });
      openDraft();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 邀请只应触发一次
  }, [prog?.ready]);

  function confirmWrite() {
    setApplying(true); // 正常应是缓存命中秒回;409=缓存失效,红字提示重新生成
    const exact: components["schemas"]["NoteApplyRequest"] | null = draft?.draft_id && draft.draft_hash
      ? { draft_id: draft.draft_id, draft_hash: draft.draft_hash } : null;
    void fetch(`/api/v1/notes/apply/${encodeURIComponent(courseId)}`, exact
      ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(exact) }
      : { method: "POST" })
      .then(async (r) => {
        if (!r.ok) throw await responseError(r);
        return r.json() as Promise<ApplyResult>;
      })
      .then((r) => {
        setWritten(r.note_path);
        setDraft(null);
      })
      .catch((cause: unknown) => {
        if (cause instanceof CostRequestError) setDraftDecision(cause.costDecision);
        setDraftErr(cause instanceof Error ? cause.message : String(cause));
      })
      .finally(() => setApplying(false));
  }

  if (error) return <PageError message={`课件加载失败:${error}`} back={<Button asChild variant="secondary" size="sm"><Link to="/courses">← 课程库</Link></Button>} />;
  if (!course) return <PageLoading />;

  const units = courseUnits(course);
  const cps = units.filter((u) => u.hasCheckpoint);
  // 本课在路线中的位置(拉不到全量课时不显示)
  const stepIdx = neighbors ? neighbors.step - 1 : -1;
  const prevCourse = neighbors?.prev ?? null;
  const nextCourse = neighbors?.next ?? null;
  const sinkTip = !prog?.ready
    ? `学完解锁(还差:${[
        !prog?.done ? "播放到最后一页" : "",
        prog && prog.checkpoints_passed < prog.checkpoints_total
          ? `复述练习 ${prog.checkpoints_passed}/${prog.checkpoints_total}`
          : "",
      ]
        .filter(Boolean)
        .join(";")})`
    : "生成笔记草稿,预览确认后写入知识库";
  function closeDraftDialog() {
    // 只关弹层:蒸馏继续跑,重开弹窗能接上进度/草稿(P7)
    setDraftDialogOpen(false);
  }

  function finishWritten() {
    // 写回已成功,没有可续的流:全重置+关闭,不留空壳弹窗
    setWritten(null);
    setDraft(null);
    setDraftErr(null);
    setDraftDialogOpen(false);
  }

  function cancelDraftGen() {
    draftAbortRef.current?.abort();
    setDraftBusy(false);
    setDraftStage(null);
    setDraftDialogOpen(false);
    setDraftErr("已停止读取草稿；原请求保留，供应商结算由服务端核对。");
  }

  function regenerateDraft() {
    setDraft(null);
    setDraftErr(null);
    startDraftSSE(refine);
  }

  return (
    <div className="workspace-page library-page course-page">
      <nav className="library-breadcrumb" aria-label="当前位置">
        <Link to="/courses">学习</Link><ChevronRight size={13} aria-hidden="true" />
        {neighbors ? <><Link to={`/books/${encodeURIComponent(neighbors.book)}`}>{neighbors.book}</Link><ChevronRight size={13} aria-hidden="true" /></> : course.meta.topic ? <><span>{course.meta.topic}</span><ChevronRight size={13} aria-hidden="true" /></> : null}
        <span aria-current="page">课程详情</span>
      </nav>
      <header className="workspace-header library-page-header">
        <div className="workspace-heading"><h1 className="workspace-title">{course.title}</h1><p className="workspace-description">{course.scenario} · {isV2(course) ? `${units.length} 节内容` : `${units.length} 页 · ${sumSentences(course)} 句`} · {cps.length} 个复述练习{neighbors && ` · 书内第 ${stepIdx + 1} / ${neighbors.total} 课`}</p></div>
        <div className="library-actions">
          <Button variant="outline" onClick={openDraft} disabled={!prog?.ready || draftBusy} title={sinkTip}><SquarePen size={16} aria-hidden="true" />生成笔记草稿</Button>
          <Button asChild><Link to={`/read/${course.id}`} viewTransition><BookOpen size={17} aria-hidden="true" />阅读课程</Link></Button>
        </div>
      </header>

      {prog && <section className="library-surface course-completion" aria-label="本课学习进度">
        <div className="course-completion__status">{prog.ready ? <CircleCheck size={25} aria-hidden="true" /> : <BookOpen size={25} aria-hidden="true" />}<div><h2>{prog.ready ? "本课学习已完成" : "继续完成本课学习"}</h2><p>{prog.ready ? "阅读已打卡，复述练习已完成，可以生成笔记草稿。" : `${prog.done ? "阅读已打卡" : "阅读尚未打卡"}；${prog.checkpoints_total > 0 ? `已完成 ${prog.checkpoints_passed} / ${prog.checkpoints_total} 个复述练习` : "本课没有复述练习"}。`}</p></div></div>
        <div className="course-completion__numbers"><span><strong>{units.length}</strong>{isV2(course) ? "节内容" : "页内容"}</span><span><strong>{prog.checkpoints_passed} / {prog.checkpoints_total}</strong>复述练习</span>{neighbors && neighbors.fileCount > 1 && <span><strong>{neighbors.fileCount}</strong>片关联课件</span>}</div>
      </section>}

      <FocusWorkspace key={course.id} className="course-focus" overviewLabel="返回课程概览">
      <div className="course-layout">
        <div className="course-main">
          {neighbors?.goal && <CourseFocusSection id="goals" title="学习目标" summary={neighbors.fileCount > 1 ? `${neighbors.fileCount} 片课件共同覆盖` : "本课学习要求"} preview={neighbors.goal}><div className="course-learning-goal"><Check size={18} aria-hidden="true" /><p>{neighbors.goal}</p></div>{neighbors.why && <p className="course-goal-reason">学习动机：{neighbors.why}</p>}{neighbors.fileCount > 1 && <p className="course-goal-reason">这是所在大纲课的整体目标，由 {neighbors.fileCount} 片互补课件共同覆盖。</p>}</CourseFocusSection>}

          <CourseFocusSection id="outline" title="本课目录" summary={`${units.length} ${isV2(course) ? "节" : "页"} · ${cps.length} 个复述练习`} preview={units.slice(0, 3).map((unit) => unit.title).join("、") + (units.length > 3 ? "等" : "")}>
            <ol className="library-surface course-units">{units.map((u, i) => <li key={u.id}>
              <span className="course-unit-number">{String(i + 1).padStart(2, "0")}</span><span className="course-unit-kind" aria-hidden="true">{u.kind ? <KindIcon kind={u.kind} /> : <BookOpen size={17} />}</span>
              <div className="course-unit-name"><h3>{u.title}</h3>{u.sentences > 0 && <span>{u.sentences} 句</span>}</div>
              {u.hasCheckpoint && <span className="course-unit-checkpoint"><CircleCheck size={15} aria-hidden="true" />含复述检查</span>}
              <Button variant="ghost" asChild><Link to={`/read/${course.id}?section=${i + 1}`} viewTransition aria-label={`阅读第 ${i + 1} ${isV2(course) ? "节" : "页"}：${u.title}`}>阅读<ArrowRight size={15} aria-hidden="true" /></Link></Button>
            </li>)}</ol>
          </CourseFocusSection>

          {(course.meta.depends_on?.length ?? 0) > 0 && <CourseFocusSection id="prerequisites" title="建议先学" summary={`建议先学 ${course.meta.depends_on!.length} 门课`} preview={course.meta.depends_on!.slice(0, 3).map((dependency) => depTitles[dependency.id] ?? dependency.id).join("、") + (course.meta.depends_on!.length > 3 ? "等" : "")}><p className="library-detail-note">这些课程是推荐的基础内容；系统还没有核对你是否熟悉。想补基础时，可以打开下面的课程先学。</p><ul className="course-prerequisites">{course.meta.depends_on!.map((d) => <li key={d.id}><span className="course-prerequisite-icon"><Route size={20} aria-hidden="true" /></span><div><h3><Link to={`/courses/${d.id}`}>{depTitles[d.id] ?? d.id}</Link></h3>{d.reason && <details><summary className="min-h-11 cursor-pointer">为什么推荐这门课</summary><p>{d.reason}</p></details>}</div><Link to={`/courses/${d.id}`} aria-label={`查看先修课程 ${depTitles[d.id] ?? d.id}`}><ArrowUpRight size={17} aria-hidden="true" /></Link></li>)}</ul></CourseFocusSection>}

          {(course.meta.sources?.length || course.meta.source_notes.length) ? <CourseFocusSection id="sources" title="来源与关联材料" summary={`${course.meta.sources?.length ?? 0} 条公开来源 · ${course.meta.source_notes.length} 篇关联材料`} preview="查看课程依据、原文链接与关联材料。来源记录用于核查，不代表每条断言都已完成人工确认。"><div className="library-surface course-sources">
            {course.meta.sources?.length ? <section><h3><ExternalLink size={17} aria-hidden="true" />公开来源 <small>{course.meta.sources.length} 条</small></h3><ol>{course.meta.sources.map((source, index) => <li key={`${source.url}-${index}`}><span className="course-source-number">{String(index + 1).padStart(2, "0")}</span><a href={source.url} target="_blank" rel="noreferrer"><strong>{source.title || source.url}</strong><span>{source.url}</span></a><ExternalLink size={15} aria-hidden="true" /></li>)}</ol></section> : null}
            {course.meta.source_notes.length > 0 && <section><h3><FileText size={17} aria-hidden="true" />关联材料 <small>{course.meta.source_notes.length} 篇</small></h3><ul className="course-materials">{course.meta.source_notes.map((note) => <li key={note} title={note}><FileText size={15} aria-hidden="true" />{note.split("/").slice(-1)[0]}</li>)}</ul></section>}
          </div><p className="library-detail-note">来源记录用于核查依据；列出来源不代表每条断言都已完成人工确认。</p></CourseFocusSection> : null}
        </div>

        <aside className="course-aside">
          <FocusRegion id="notes" label="笔记草稿" summary={prog?.ready ? "可以生成草稿，确认后写回" : "完成阅读与复述练习后开放"}>
          <section className="library-surface course-note"><span className="course-note__icon"><NotebookPen size={24} aria-hidden="true" /></span><h2>整理成自己的学习笔记</h2><p>课程内容、练习反馈和答疑会整理成一份草稿。你可以先检查内容和保存位置，再决定是否写入。</p><ol><li><span>1</span>生成并预览草稿</li><li><span>2</span>补充修改意见，可重新生成</li><li><span>3</span>你确认后才写入</li></ol>
            <Button onClick={openDraft} disabled={!prog?.ready || draftBusy} title={sinkTip}><SquarePen size={16} aria-hidden="true" />{draftBusy ? "草稿生成中…" : draft ? "查看笔记草稿" : "生成笔记草稿"}</Button>
            <p className="course-note__caption">{prog?.ready ? "预览草稿不会写入知识库" : "完成阅读与全部复述练习后开放"}</p>
          </section>
          </FocusRegion>
          {neighbors && <FocusRegion id="neighbors" label="在这本书中" summary={`${neighbors.book} · 第 ${stepIdx + 1} / ${neighbors.total} 课`}><section className="course-neighbors"><h2>在这本书中</h2><p>{neighbors.book} · 第 {stepIdx + 1} / {neighbors.total} 课</p>{prevCourse && <Link className="course-neighbor" to={`/read/${prevCourse.file}`}><span><ArrowLeft size={15} aria-hidden="true" />上一课</span><strong>{prevCourse.title}</strong></Link>}{nextCourse && <Link className="course-neighbor" to={`/read/${nextCourse.file}`}><span>下一课<ArrowRight size={15} aria-hidden="true" /></span><strong>{nextCourse.title}</strong></Link>}<Button variant="ghost" asChild><Link to={`/books/${encodeURIComponent(neighbors.book)}`}><ListTree size={16} aria-hidden="true" />返回整本目录</Link></Button></section></FocusRegion>}
        </aside>
      </div>
      </FocusWorkspace>

      <Dialog open={draftDialogOpen} onOpenChange={(o) => !o && (written ? finishWritten() : closeDraftDialog())}>
        <DialogContent className="course-draft-dialog">
          {written ? <div className="course-draft-success"><CircleCheck size={38} aria-hidden="true" /><DialogHeader><DialogTitle>已写回知识库</DialogTitle><DialogDescription>{written}</DialogDescription></DialogHeader><p>笔记里的练习部分会留空，方便你之后自己完成。</p><Button onClick={finishWritten}>完成</Button></div> : <>
            <DialogHeader className="course-draft-header"><DialogTitle>笔记草稿预览</DialogTitle><DialogDescription>{draft ? <>{draft.mode === "append" ? "追加到" : "新建"}：<span className="course-draft-path">{draft.note_path}</span></> : "课程内容、练习反馈和答疑会整理成一份草稿；确认前不会写入。"}</DialogDescription>{draftErr && <p role="alert" className="course-draft-error">{draftErr}</p>}</DialogHeader>
            <CostDecisionPanel decision={draftDecision} />
            <CostScopePanel scopeKey={draftScope ?? draft?.cost_scope_key} />
            {draftPending && !draftBusy && <div className="space-y-2 text-sm"><p>原草稿请求已保存；核对结果前不会创建另一份生成请求。</p><div className="flex flex-wrap gap-2"><Button variant="outline" onClick={() => startDraftSSE(undefined, true)}>核对并重放原草稿请求</Button>{isTerminalCostDecision(draftDecision) && <Button variant="ghost" onClick={() => { finishCostPending(draftPendingKey); setDraftPending(null); setDraftDecision(null); setDraftErr("原请求已结束。可关闭后重新生成草稿；历史费用与未知占用保留。"); }}>结束原请求，准备重新生成</Button>}</div></div>}
            {draftBusy && <div className="course-draft-loading" role="status"><LoaderCircle size={25} className="animate-spin" aria-hidden="true" />{(() => {
              const pct = draftStage === "collect" ? 5 : Math.min(95, Math.round((distillChars / 3200) * 100));
              return <><div className="library-progress"><span style={{ width: `${pct}%` }} /></div><strong>{draftStage === "collect" ? "正在整理课程内容和答疑记录…" : `正在整理笔记 · 已写出 ${distillChars} 字`}</strong><p>已等待 {draftElapsed} 秒 · 进度约 {pct}%</p><Button variant="ghost" onClick={cancelDraftGen}>取消生成</Button></>;
            })()}</div>}
            {draft && <div className="course-draft-body"><p className="course-draft-awaiting"><NotebookPen size={16} aria-hidden="true" />等待你确认，尚未写入知识库</p>{draft.todo_edit && <div className="course-draft-diff"><h3>同步更新学习清单</h3><p className="course-draft-path">{draft.todo_edit.file}</p><del>{draft.todo_edit.old_line.trim()}</del><ins>{draft.todo_edit.new_line.trim()}</ins></div>}<pre className="course-draft-content">{draft.content}</pre></div>}
            {draft && <DialogFooter className="course-draft-footer"><label htmlFor="note-refine">修改意见（可选）</label><Input id="note-refine" value={refine} onChange={(e) => setRefine(e.target.value)} placeholder="例如：更精简，或补充一个代码示例" disabled={applying} /><div className="library-actions"><Button variant="ghost" disabled={applying} onClick={() => setDraft(null)}>取消</Button><Button variant="outline" disabled={applying} onClick={regenerateDraft}><RotateCcw size={15} aria-hidden="true" />重新生成{refine.trim() ? "（带要求）" : ""}</Button><Button onClick={confirmWrite} disabled={applying}>{applying ? "写入中…" : "确认写回"}<ArrowRight size={15} aria-hidden="true" /></Button></div></DialogFooter>}
          </>}
        </DialogContent>
      </Dialog>
    </div>
  );
}

function sumSentences(c: AnyCourse): number {
  return isV2(c) ? 0 : c.pages.reduce((n, p) => n + p.script.length, 0);
}
