/** 新手可直接操作的本地人工原文审查页。 */
import { ArrowLeft, BookOpenCheck, ChevronLeft, ChevronRight, ExternalLink, LoaderCircle } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { CostDecisionPanel } from "../../components/CostPanel";
import { EmptyState, PageError, PageLoading } from "../../components/PageState";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Card } from "../../components/ui/card";
import { Input } from "../../components/ui/input";
import { Textarea } from "../../components/ui/textarea";
import { costJSON, CostRequestError, finishCostPending, isTerminalCostDecision, readCostPending, responseError, writeCostPending, type CostDecision } from "../../lib/costRequest";
import type { components } from "../../types/api.gen";
import "./evidence-review.css";

type Schemas = components["schemas"];
type CourseSummary = Schemas["EvidenceReviewCourse"];
type ReviewDetail = Schemas["EvidenceReviewDetail"];
type ReviewBlock = Schemas["EvidenceReviewBlock"];
type ReviewVerdict = Schemas["EvidenceReviewSave"]["verdict"];
type EvidenceTranslation = Schemas["EvidenceReviewTranslation"];
type TranslationRequest = Schemas["EvidenceReviewTranslate"];
type ReviewDraft = { verdict: ReviewVerdict | ""; reason: string };

const PAGE_SIZE = 10;
const LABELS: Record<ReviewVerdict, string> = {
  supported: "有依据",
  unsupported: "没依据",
  uncertain: "看不出来",
};
const draftKey = (courseId: string, blockId: string) => `${courseId}:${blockId}`;
const evidenceKey = (courseId: string, blockId: string, evidenceId: string) =>
  `${courseId}:${blockId}:${evidenceId}`;

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) throw await responseError(response);
  return response.json() as Promise<T>;
}

function draftFor(block: ReviewBlock): ReviewDraft {
  return block.verdict === "unreviewed"
    ? { verdict: "", reason: "" }
    : { verdict: block.verdict, reason: block.reason };
}

export function EvidenceReviewPage() {
  const [courses, setCourses] = useState<CourseSummary[] | null>(null);
  const [courseId, setCourseId] = useState("");
  const [detail, setDetail] = useState<ReviewDetail | null>(null);
  const [offset, setOffset] = useState(0);
  const [selectedBlockId, setSelectedBlockId] = useState<string | null>(null);
  const [drafts, setDrafts] = useState<Record<string, ReviewDraft>>({});
  const [translations, setTranslations] = useState<Record<string, EvidenceTranslation>>({});
  const translationLocks = useRef(new Set<string>());
  const [translationDecisions, setTranslationDecisions] = useState<Record<string, CostDecision | null>>({});
  const [visibleTranslations, setVisibleTranslations] = useState<Record<string, boolean>>({});
  const [translationErrors, setTranslationErrors] = useState<Record<string, string>>({});
  const [reviewer, setReviewer] = useState(() => {
    try { return localStorage.getItem("evidence-reviewer") || "我"; } catch { return "我"; }
  });
  const [loading, setLoading] = useState(true);
  const [savingId, setSavingId] = useState<string | null>(null);
  const [translating, setTranslating] = useState<Record<string, boolean>>({});
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const totalPages = useMemo(
    () => detail ? Math.max(1, Math.ceil(detail.total_blocks / PAGE_SIZE)) : 1,
    [detail],
  );

  useEffect(() => {
    const controller = new AbortController();
    void request<Schemas["EvidenceReviewCourses"]>("/api/v1/evidence-review/courses", {
      signal: controller.signal,
    }).then((result) => {
      if (controller.signal.aborted) return;
      setCourses(result.courses);
      setCourseId((current) => current || result.courses[0]?.course_id || "");
      if (result.courses.length === 0) setLoading(false);
    }).catch((cause: unknown) => {
      if (!controller.signal.aborted) {
        setError(cause instanceof Error ? cause.message : "课程列表加载失败");
        setLoading(false);
      }
    });
    return () => controller.abort();
  }, [reloadKey]);

  useEffect(() => {
    if (!courseId) return;
    const controller = new AbortController();
    void request<ReviewDetail>(
      `/api/v1/evidence-review/${encodeURIComponent(courseId)}?offset=${offset}&limit=${PAGE_SIZE}`,
      { signal: controller.signal },
    ).then((result) => {
      if (controller.signal.aborted) return;
      setDetail(result);
      setDrafts((current) => {
        const next = { ...current };
        result.blocks.forEach((block) => {
          const key = draftKey(courseId, block.id);
          if (!next[key]) next[key] = draftFor(block);
          else if (block.stale) next[key] = { verdict: "", reason: "" };
        });
        return next;
      });
      setLoading(false);
    }).catch((cause: unknown) => {
      if (!controller.signal.aborted) {
        setError(cause instanceof Error ? cause.message : "课程内容加载失败");
        setLoading(false);
      }
    });
    return () => controller.abort();
  }, [courseId, offset, reloadKey]);

  function retry() {
    setLoading(true);
    setError(null);
    setReloadKey((value) => value + 1);
  }

  function updateDraft(blockId: string, change: Partial<ReviewDraft>) {
    const key = draftKey(courseId, blockId);
    setDrafts((current) => ({
      ...current,
      [key]: { ...(current[key] ?? { verdict: "", reason: "" }), ...change },
    }));
  }

  async function translate(block: ReviewBlock, evidenceId: string) {
    const key = evidenceKey(courseId, block.id, `${evidenceId}:${block.input_hash}`);
    const storageKey = `evidence-translation:${key}`;
    const existing = translations[key];
    if (existing) {
      setVisibleTranslations((current) => ({ ...current, [key]: !current[key] }));
      return;
    }
    if (translationLocks.current.has(key)) return;
    translationLocks.current.add(key);
    setTranslationErrors((current) => ({ ...current, [key]: "" }));
    setTranslationDecisions((current) => ({ ...current, [key]: null }));
    setTranslating((current) => ({ ...current, [key]: true }));
    try {
      const body = readCostPending<TranslationRequest>(storageKey) ?? {
        request_id: crypto.randomUUID(), block_id: block.id,
        evidence_id: evidenceId, input_hash: block.input_hash,
      };
      writeCostPending(storageKey, body);
      const result = await request<EvidenceTranslation>(
        `/api/v1/evidence-review/${encodeURIComponent(courseId)}/translate`, costJSON(body),
      );
      finishCostPending(storageKey);
      setTranslations((current) => ({ ...current, [key]: result }));
      setVisibleTranslations((current) => ({ ...current, [key]: true }));
    } catch (cause: unknown) {
      if (cause instanceof CostRequestError) setTranslationDecisions((current) => ({ ...current, [key]: cause.costDecision }));
      setTranslationErrors((current) => ({
        ...current,
        [key]: cause instanceof Error ? cause.message : "翻译失败，请沿用原请求重试",
      }));
    } finally {
      translationLocks.current.delete(key);
      setTranslating((current) => ({ ...current, [key]: false }));
    }
  }

  async function save(block: ReviewBlock) {
    const draft = drafts[draftKey(courseId, block.id)];
    if (!draft?.verdict || !draft.reason.trim() || !reviewer.trim()) return;
    setSavingId(block.id);
    setError(null);
    setNotice(null);
    try {
      const saved = await request<Schemas["EvidenceReviewSaved"]>(
        `/api/v1/evidence-review/${encodeURIComponent(courseId)}`,
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            block_id: block.id,
            reviewer: reviewer.trim(),
            input_hash: block.input_hash,
            verdict: draft.verdict,
            reason: draft.reason.trim(),
          }),
        },
      );
      try { localStorage.setItem("evidence-reviewer", reviewer.trim()); } catch { /* 可选偏好 */ }
      setDetail((current) => current?.course_id !== courseId ? current : current && ({
        ...current,
        reviewed_blocks: saved.reviewed_blocks,
        supported: current.supported + Number(saved.verdict === "supported") - Number(block.verdict === "supported"),
        unsupported: current.unsupported + Number(saved.verdict === "unsupported") - Number(block.verdict === "unsupported"),
        uncertain: current.uncertain + Number(saved.verdict === "uncertain") - Number(block.verdict === "uncertain"),
        blocks: current.blocks.map((item) => item.id === block.id
          ? { ...item, verdict: saved.verdict, reason: saved.reason, reviewer: saved.reviewer, stale: false }
          : item),
      }));
      const ordinal = offset + (detail?.blocks.findIndex((item) => item.id === block.id) ?? 0) + 1;
      setNotice(`《${detail?.title ?? courseId}》第 ${ordinal} 条已保存「${LABELS[saved.verdict]}」。你的判断只记在本地审查记录中。`);
    } catch (cause: unknown) {
      setError(cause instanceof Error ? cause.message : "保存失败，请重试");
    } finally {
      setSavingId(null);
    }
  }

  if (loading && courses === null) return <PageLoading label="正在准备审查页面…" />;
  if (error && courses === null) return <PageError message={error} onRetry={retry} />;

  const detailLoading = loading || (
    Boolean(courseId) && !error && (detail?.course_id !== courseId || detail?.offset !== offset)
  );
  const selectedBlock = detail?.blocks.find((block) => block.id === selectedBlockId) ?? detail?.blocks[0];
  return (
    <div className="workspace-page evidence-page space-y-6">
      <header className="workspace-header">
        <div className="workspace-heading">
          <h1 className="workspace-title">人工抽查课件</h1>
          <p className="workspace-description">逐条对照原文，看看课程内容是否真的有依据。</p>
        </div>
        <Link to="/eval" className="inline-flex min-h-11 items-center gap-2 text-sm text-muted-foreground hover:text-foreground">
          <ArrowLeft size={15} aria-hidden="true" /> 返回观测
        </Link>
      </header>

      <div className="evidence-guidance">
        <BookOpenCheck size={19} aria-hidden="true" />
        <div className="evidence-guidance-body">
          <p>先读课件断言，再对照原文；没有把握就选“看不出来”。</p>
          <details>
            <summary>查看判断标准</summary>
            <div className="mt-2 space-y-2">
              <p><strong>有依据：</strong>重要事实都能在原文中找到，没有额外夸大的结论。</p>
              <p><strong>没依据：</strong>主要事实在原文里找不到，或与原文矛盾。</p>
              <p><strong>看不出来：</strong>原文不够、看不懂，或暂时无法判断，可以先跳过。</p>
              <p>每页 10 条。保存只更新本地审查记录，不改课程或笔记。</p>
            </div>
          </details>
        </div>
      </div>

      <section className="evidence-filters">
        <label className="evidence-filter text-sm font-medium" htmlFor="review-course">
          <span>选择课程</span>
          <select id="review-course" value={courseId} onChange={(event) => {
            setOffset(0);
            setSelectedBlockId(null);
            setDetail(null);
            setError(null);
            setNotice(null);
            setCourseId(event.target.value);
          }} disabled={!courses?.length}
            className="flex h-11 w-full rounded-md border border-input bg-card px-3 text-sm outline-none focus-visible:ring-[3px] focus-visible:ring-ring disabled:opacity-60">
            {!courses?.length && <option value="">暂无可抽查课程</option>}
            {courses?.map((course) => (
              <option key={course.course_id} value={course.course_id}>
                {course.title} · 已审 {course.reviewed_blocks}/{course.total_blocks}
              </option>
            ))}
          </select>
        </label>
        <label className="evidence-filter text-sm font-medium" htmlFor="reviewer-name">
          <span>你的名字或称呼</span>
          <Input id="reviewer-name" value={reviewer} maxLength={80} onChange={(event) => setReviewer(event.target.value)} className="h-11" />
        </label>
      </section>

      {error && <p role="alert" className="rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive">{error}</p>}
      {notice && <p role="status" className="rounded-lg border border-success/30 bg-success/5 p-3 text-sm text-success">{notice}</p>}
      {detailLoading ? <PageLoading label="正在载入课程内容…" /> : error && !detail ? (
        <PageError message={error} onRetry={retry} />
      ) : !courses?.length ? (
        <EmptyState icon={BookOpenCheck} title="暂无可抽查的课程" hint="这里会列出已发布且关联原文依据的书页课程。">
          <Button asChild variant="outline"><Link to="/courses">返回学习书架</Link></Button>
        </EmptyState>
      ) : detail?.course_id === courseId && detail.offset === offset ? <>
        <section className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card p-4">
          <div className="evidence-course-summary">
            <h2 className="font-semibold">{detail.title}</h2>
            <p className="text-sm text-muted-foreground">已审 {detail.reviewed_blocks}/{detail.total_blocks} 条 · 有依据 {detail.supported} · 没依据 {detail.unsupported} · 看不出来 {detail.uncertain}</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" className="min-h-11" disabled={offset === 0} onClick={() => {
              setDetail(null);
              setSelectedBlockId(null);
              setOffset(Math.max(0, offset - PAGE_SIZE));
            }}>
              <ChevronLeft size={16} aria-hidden="true" /> 上 10 条
            </Button>
            <span className="min-w-16 text-center text-xs text-muted-foreground">{Math.floor(offset / PAGE_SIZE) + 1} / {totalPages}</span>
            <Button variant="outline" className="min-h-11" disabled={offset + PAGE_SIZE >= detail.total_blocks} onClick={() => {
              setDetail(null);
              setSelectedBlockId(null);
              setOffset(offset + PAGE_SIZE);
            }}>
              下 10 条 <ChevronRight size={16} aria-hidden="true" />
            </Button>
          </div>
        </section>

        {(detail.evidence_errors ?? []).length > 0 && (
          <Card className="rounded-xl border-warning/40 bg-warning/5 p-4 text-sm text-warning">
            这门课有部分来源编号或证据结构问题；本页仍允许对可显示的原文逐条判断。{(detail.evidence_errors ?? []).slice(0, 2).join("；")}
          </Card>
        )}

        <section className="evidence-workbench" aria-label="课件与原文对照">
          <aside className="evidence-claim-list" aria-label="本页断言">
            <h2>本页断言 <span>{detail.blocks.length} 条</span></h2>
            <div className="evidence-claim-items">
              {detail.blocks.map((block, index) => (
                <button key={block.id} type="button" aria-pressed={block.id === selectedBlock?.id}
                  onClick={() => { setSelectedBlockId(block.id); setNotice(null); }}>
                  <span className="evidence-claim-number">{offset + index + 1}</span>
                  <span className="min-w-0">
                    <span className="evidence-claim-text">{block.text}</span>
                    <span className="evidence-claim-verdict">{block.stale ? "内容已变化，待重审" : block.verdict === "unreviewed" ? "待判断" : LABELS[block.verdict]}</span>
                  </span>
                </button>
              ))}
            </div>
            <p className="p-4 text-xs leading-relaxed text-muted-foreground">切换断言会保留本页未保存的判断与理由。</p>
          </aside>
          <div className="min-w-0">
          {detail.blocks.map((block, index) => {
            if (block.id !== selectedBlock?.id) return null;
            const draft = drafts[draftKey(courseId, block.id)] ?? draftFor(block);
            const ordinal = offset + index + 1;
            return (
              <div key={block.id} className="evidence-inspector">
                <div className="evidence-inspector-heading">
                  <Badge variant={block.verdict === "supported" ? "success" : block.verdict === "unsupported" ? "destructive" : block.verdict === "uncertain" ? "warning" : "secondary"}>
                    {block.verdict === "unreviewed" ? "待判断" : LABELS[block.verdict]}
                  </Badge>
                  {block.stale && <Badge variant="warning">课件已变化，请重新判断</Badge>}
                  <span className="text-xs text-muted-foreground">第 {ordinal} 条 · {block.section}</span>
                </div>

                <div className="evidence-comparison">
                <div className="evidence-assertion">
                  <h3>课件断言</h3>
                  <p className="evidence-assertion-text">{block.text}</p>
                  <p className="mt-5 text-sm text-muted-foreground">所在章节：{block.section}</p>
                </div>

                <div className="evidence-source space-y-4">
                  <h3>对应原文</h3>
                  {!block.evidence.length && <p className="text-sm text-muted-foreground">这条断言没有可显示的原文摘录，请保留不确定性。</p>}
                  {block.evidence.map((item) => {
                    const source = block.sources.find((entry) => entry.id === item.source_id);
                    const key = evidenceKey(courseId, block.id, `${item.id}:${block.input_hash}`);
                    const translation = translations[key];
                    const isTranslating = Boolean(translating[key]);
                    const storageKey = `evidence-translation:${key}`;
                    const pending = readCostPending<TranslationRequest>(storageKey);
                    return (
                      <div key={item.id} className="evidence-source-item">
                        <p className="text-xs leading-relaxed text-muted-foreground">资料要点：{item.point}</p>
                        <blockquote className="my-4 text-base leading-8 [overflow-wrap:anywhere]">
                          {item.quote || "没有保存原文摘录。"}
                        </blockquote>
                        <div className="mt-3 flex flex-wrap items-center gap-3">
                          <Button type="button" variant="outline" className="min-h-11"
                            disabled={isTranslating || (!item.quote && !item.context)}
                            onClick={() => void translate(block, item.id)}>
                            {isTranslating ? <><LoaderCircle size={15} className="animate-spin" aria-hidden="true" /> 翻译中…</> : translation ? (visibleTranslations[key] ? "隐藏中文" : "显示中文") : pending ? "核对并重放原翻译" : "翻译成中文"}
                          </Button>
                          <span className="text-xs text-muted-foreground">点击后会调用当前配置的模型翻译这条原文；结果只暂存在本页。翻译仅供理解，判断时仍可对照英文原文和来源。</span>
                        </div>
                        {translationErrors[key] && <p role="alert" className="mt-2 text-sm text-destructive">{translationErrors[key]}</p>}
                        {pending && <p role="status" className="mt-2 text-xs text-muted-foreground">原翻译的完整请求已保留，刷新或请求未完成时沿用原编号。</p>}
                        <CostDecisionPanel decision={translationDecisions[key]} />
                        {pending && isTerminalCostDecision(translationDecisions[key]) && <Button type="button" variant="outline" className="mt-2" disabled={isTranslating} onClick={() => {
                          finishCostPending(storageKey);
                          setTranslationDecisions((current) => ({ ...current, [key]: null }));
                          setTranslationErrors((current) => ({ ...current, [key]: "原操作回执已保留；可以准备新的翻译请求。" }));
                        }}>结束原操作，准备新翻译</Button>}
                        {translation && visibleTranslations[key] && translation.quote_translation && (
                          <div className="mt-3 rounded-lg bg-muted/50 p-3 text-sm leading-7">
                            <p className="mb-1 text-xs font-medium text-muted-foreground">中文翻译（原文摘录）</p>
                            <p className="whitespace-pre-wrap break-words">{translation.quote_translation}</p>
                          </div>
                        )}
                        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 text-xs">
                          <span className="text-muted-foreground">{item.quote_status === "matched" ? "摘录在抓取正文中找到" : "摘录位置未确认"}</span>
                          {source && <a href={source.url} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-11 items-center gap-1 text-primary underline underline-offset-2 [overflow-wrap:anywhere]">
                            打开来源：{source.title} <ExternalLink size={13} aria-hidden="true" />
                          </a>}
                        </div>
                        {item.context && <details className="mt-2 text-xs text-muted-foreground">
                          <summary className="flex min-h-11 cursor-pointer items-center">查看前后文</summary>
                          <p className="whitespace-pre-wrap break-words rounded-md bg-muted/50 p-3 leading-relaxed">{item.context}</p>
                          {translation?.context_translation && visibleTranslations[key] && (
                            <div className="mt-2 rounded-md bg-muted/50 p-3 leading-relaxed">
                              <p className="mb-1 font-medium">中文翻译（前后文）</p>
                              <p className="whitespace-pre-wrap break-words">{translation.context_translation}</p>
                            </div>
                          )}
                        </details>}
                      </div>
                    );
                  })}
                </div>
                </div>

                <fieldset className="evidence-decision space-y-3">
                  <legend className="text-sm font-medium">你的判断</legend>
                  <div className="flex flex-wrap gap-2">
                    {(["supported", "unsupported", "uncertain"] as const).map((verdict) => (
                      <Button key={verdict} type="button" variant={draft.verdict === verdict ? "default" : "outline"}
                        aria-pressed={draft.verdict === verdict} className="min-h-11"
                        onClick={() => updateDraft(block.id, { verdict })}>
                        {LABELS[verdict]}
                      </Button>
                    ))}
                  </div>
                  <label htmlFor={`reason-${block.id}`} className="block space-y-2 text-sm">
                    简单说说为什么
                    <Textarea id={`reason-${block.id}`} value={draft.reason} maxLength={2000} rows={3}
                      placeholder="例如：原文只说系统支持重试，没有提到成功率提高到 95%。"
                      onChange={(event) => updateDraft(block.id, { reason: event.target.value })} />
                  </label>
                  <div className="flex flex-wrap items-center gap-3">
                    <Button className="min-h-11" disabled={!draft.verdict || !draft.reason.trim() || !reviewer.trim() || savingId !== null}
                      onClick={() => void save(block)}>
                      {savingId === block.id ? <><LoaderCircle size={16} className="animate-spin" aria-hidden="true" /> 保存中…</> : block.verdict === "unreviewed" ? "保存判断" : "更新判断"}
                    </Button>
                    {block.reviewer && <span className="text-xs text-muted-foreground">上次由 {block.reviewer} 审查；再次保存会更新这条判断。</span>}
                  </div>
                </fieldset>
              </div>
            );
          })}
          </div>
        </section>
      </> : null}
    </div>
  );
}
