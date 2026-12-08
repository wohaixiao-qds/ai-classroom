/** 运行记录与人工复核入口。所有 API 类型来自生成契约。 */
import {
  ChevronDown,
  Compass,
  FlaskConical,
  History,
  ListChecks,
  Repeat,
  Search,
  ShieldCheck,
  Timer,
} from "lucide-react";
import { useEffect, useState } from "react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { Collapse } from "../../components/Collapse";
import { EmptyState, PageLoading } from "../../components/PageState";
import { SectionHeader } from "../../components/SectionHeader";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Card } from "../../components/ui/card";
import { Textarea } from "../../components/ui/textarea";
import { cn } from "../../lib/utils";
import type { components } from "../../types/api.gen";
import "./eval.css";

type Schemas = components["schemas"];
type Trace = Schemas["TraceRecord"];
type Lesson = Schemas["Lesson"];
type Data = {
  summary: Schemas["EvalSummary"];
  traces: Schemas["EvalTraces"];
  repeats: Schemas["EvalRepeats"];
  gaps: Schemas["EvalGaps"];
  lessons: Schemas["EvalLessons"];
};

async function read<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) throw new Error(`请求失败 (${response.status})`);
  return response.json() as Promise<T>;
}

function RequestError({
  message,
  instruction,
  onRetry,
  className = "rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm",
}: {
  message: string;
  instruction: string;
  onRetry?: () => void;
  className?: string;
}) {
  return (
    <div role="alert" className={className}>
      <p className="text-destructive">{instruction}</p>
      <details className="eval-technical-details">
        <summary>技术详情：查看原始错误</summary>
        <p>{message}</p>
      </details>
      {onRetry && <Button variant="secondary" size="sm" onClick={onRetry}>重试</Button>}
    </div>
  );
}

const STAGES = { tutor: "答疑", grade: "批改", research: "课程调研", prep: "备课" } as const;
const STATUS: Record<string, string> = {
  running: "进行中", succeeded: "已完成", failed: "未完成", cancelled: "已取消",
  interrupted: "意外中断", unknown: "早期记录（状态未保存）",
};
const VERDICT: Record<string, string> = {
  supported: "有依据", partial: "部分有依据", unsupported: "暂未找到依据",
  uncertain: "暂时无法判断", unreviewed: "等待复核", skipped: "未完成复核", grounded: "旧版复核通过",
  fabricated: "旧版复核发现疑点",
};
const SKIP: Record<string, string> = {
  not_sampled: "本次未复核", judge_error: "复核未能完成", invalid_judge_output: "复核结果无法读取",
  incomplete_execution: "答疑没有正常结束", legacy_or_missing: "早期记录没有复核结果",
  pending: "等待复核", assessment_error: "复核时遇到问题", no_assessment: "没有复核结果",
};
const TOOL_LABELS: Record<string, string> = {
  fetch_page: "读取网页资料", search_web: "搜索资料", read_notes: "查阅学习笔记",
  read_course: "查阅课程内容", read_outline: "查阅课程目录", read_snapshot: "查阅本次任务记录",
};
const percent = (value: number | null | undefined) => value == null ? "暂无数据" : `${value}%`;
const countText = (counts: Record<string, number>, names: Record<string, string>) =>
  Object.entries(counts).map(([key, n]) => `${names[key] ?? "其他"} ${n}`).join(" · ");
const duration = (value: number | null | undefined) => value == null ? "未知" : `${value} 秒`;
function displayTime(value: string | null | undefined) {
  if (!value) return "时间未记录";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { hour12: false });
}
function knownSum(values: (number | null | undefined)[]) {
  const known = values.filter((value): value is number => typeof value === "number" && Number.isFinite(value));
  return { sum: known.reduce((sum, value) => sum + value, 0), known: known.length, unknown: values.length - known.length };
}
const knownValue = (total: ReturnType<typeof knownSum>, unit = "", decimals = 0) =>
  total.known ? `${total.sum.toFixed(decimals)}${unit}` : "未知";
const lessonLength = (text: string) => Array.from(text.trim()).length;

export function EvalPage() {
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [includeTest, setIncludeTest] = useState(false);
  const [revision, setRevision] = useState(0);
  const [stage, setStage] = useState<keyof typeof STAGES>("tutor");
  const [busyLesson, setBusyLesson] = useState<string | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [reviewError, setReviewError] = useState<string | null>(null);
  const [lessonView, setLessonView] = useState<"pending" | "reviewed">("pending");

  useEffect(() => {
    const controller = new AbortController();
    const q = `?include_test=${includeTest}`;
    const init = { signal: controller.signal };
    void Promise.all([
      read<Data["summary"]>(`/api/v1/eval/summary${q}`, init),
      read<Data["traces"]>(`/api/v1/eval/traces${q}&limit=50`, init),
      read<Data["repeats"]>(`/api/v1/eval/repeats${q}`, init),
      read<Data["gaps"]>(`/api/v1/eval/gaps${q}`, init),
      read<Data["lessons"]>("/api/v1/eval/lessons", init),
    ]).then(([summary, traces, repeats, gaps, lessons]) => {
      if (!controller.signal.aborted) setData({ summary, traces, repeats, gaps, lessons });
    }).catch((e: unknown) => {
      if (!controller.signal.aborted) setError(e instanceof Error ? e.message : "加载失败");
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [includeTest, revision]);

  function refresh() {
    setLoading(true);
    setError(null);
    setRevision((n) => n + 1);
  }

  async function review(lesson: Lesson, status: "approved" | "rejected") {
    setBusyLesson(lesson.id);
    setReviewError(null);
    try {
      const updated = await read<Lesson>(`/api/v1/eval/lessons/${encodeURIComponent(lesson.id)}/review`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ status, ...(status === "approved" ? {
          text: (drafts[lesson.id] ?? lesson.text).trim(),
        } : {}) }),
      });
      setData((current) => current && ({ ...current, lessons: {
        lessons: current.lessons.lessons.map((item) => item.id === updated.id ? updated : item),
      } }));
      setDrafts((current) => {
        if (!(lesson.id in current)) return current;
        const next = { ...current };
        delete next[lesson.id];
        return next;
      });
    } catch (e) {
      setReviewError(e instanceof Error ? e.message : "审核失败");
    } finally {
      setBusyLesson(null);
    }
  }

  const q = data?.summary.quality;
  const c = data?.summary.cost;
  const lessons = data?.lessons.lessons ?? [];
  const pendingLessons = lessons.filter((lesson) => lesson.status === "pending");
  const reviewedLessons = lessons.filter((lesson) => lesson.status !== "pending");
  const visibleLessons = lessonView === "pending" ? pendingLessons : reviewedLessons;
  return (
    <div className="workspace-page eval-page">
      <header className="workspace-header">
        <div className="workspace-heading">
          <h1 className="workspace-title">答疑回顾</h1>
          <p className="workspace-description">
            查看你和 AI 老师的答疑记录；需要时展开内容，回顾回答和当时参考的资料。
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-3">
          <Button asChild variant="secondary" className="min-h-11">
            <Link to="/evidence-review">核对课程原文</Link>
          </Button>
          <label className="eval-test-filter flex min-h-11 cursor-pointer items-center gap-2 text-sm">
            <input type="checkbox" checked={includeTest} onChange={(e) => {
              setLoading(true);
              setError(null);
              setIncludeTest(e.target.checked);
            }} />
            <span><span className="block">包括测试记录</span><span className="block text-xs text-muted-foreground">仅用于排查问题</span></span>
          </label>
          <Button variant="secondary" className="min-h-11" onClick={refresh}>刷新</Button>
        </div>
      </header>
      {loading ? <PageLoading label="读取执行与评价记录…" /> : error ? (
        <RequestError message={error} instruction="暂时无法读取答疑记录。请检查网络后重试。" onRetry={refresh} className="flex min-h-48 flex-col items-center justify-center gap-3 px-5 py-10 text-center" />
      ) : data && q && c ? <>
        <nav className="eval-page-nav" aria-label="本页内容">
          <a href="#eval-performance">表现概览</a>
          <a href="#eval-runs">最近运行</a>
          <a href="#eval-lessons">改进建议 <span>{pendingLessons.length}</span></a>
          <a href="#eval-repeats">相似提问 <span>{data.repeats.count}</span></a>
          <a href="#eval-gaps">可能需要补充 <span>{data.gaps.count}</span></a>
        </nav>

        <section id="eval-performance" className="eval-overview-grid" aria-label="答疑与调研表现">
          <section className="eval-overview-panel">
            <SectionHeader icon={FlaskConical} title="答疑表现" count={data.summary.asks} hint={`最近 ${data.summary.window} 次答疑记录`} />
            <div className="eval-metrics">
              <Metric label="有多少回答已经复核" value={percent(q.coverage_pct)} hint={`这段时间共 ${q.answers} 条回答，实际复核了 ${q.checked} 条；不是每条回答都会自动复核。`} />
              <Metric label="看起来有依据的回答" value={percent(q.support_rate_pct)} hint="这是系统的初步判断，重要内容仍要打开原文核实。" />
              <Metric label="回答里的引用能否对上原文" value={percent(q.valid_citation_pct)} hint={`已核对 ${q.citation_checks} 条引用；另有 ${q.citation_unknown} 条早期引用暂时无法核实。`} />
              <Metric label="发现超出课程范围的引用" value={q.guard_violations} warn={q.guard_violations > 0} hint="例如引用了不存在的章节或资料编号；有记录就值得打开原回答看看。" />
              <Metric label="可能把内容重复讲了一遍" value={q.reteach} hint="这可能是复习，也可能说明上次还没讲清楚，需要结合上下文判断。" />
              <Metric label="查资料时遇到的问题" value={q.tool_error} hint="例如搜索网页或读取课程内容时没有成功。" />
            </div>
            <details className="eval-more-info">
              <summary>查看复核说明</summary>
              <div className="eval-context space-y-2 text-sm leading-relaxed text-muted-foreground">
                <p>高风险回答会逐条复核，其余回答按系统抽样复核；复核范围和未复核原因见技术详情。</p>
                <p>回答暂未找到足够依据：{q.assessment_counts.unsupported ?? 0} 条；部分内容需要补充资料：{q.assessment_counts.partial ?? 0} 条。证据不足本身不能说明回答是编造的。</p>
                <details className="eval-technical-details"><summary>技术详情（复核范围、查阅记录与用量）</summary><div className="space-y-2">
                  <p>未复核原因：{countText(q.skip_reasons, SKIP) || "没有"}。资料查阅 {q.tool_used} 次；使用过资料不代表回答一定有依据。</p>
                  <p>答疑平均耗时 {c.avg_elapsed_s} 秒；模型输入 {c.in_tokens}、输出 {c.out_tokens} 个 token，另有 {c.unknown_usage} 次用量未记录。</p>
                  <p>复核耗时 {c.judge_elapsed_s} 秒；输入 {c.judge_in_tokens}、输出 {c.judge_out_tokens} 个 token。答疑和复核使用同一模型，结果仍需人工核对。</p>
                </div></details>
                <p>练习批改结果：{countText(data.summary.verdict_counts, { pass: "通过", warn: "待留意", fail: "未通过" }) || "暂无"}。其中 {data.summary.tutored_grades} 次给出了提示；这反映学员答题表现，不代表批改本身准确。</p>
              </div>
            </details>
          </section>

          <ResearchSection traces={data.traces.research} />
        </section>

        <section id="eval-runs" className="eval-page-section">
          <SectionHeader icon={History} title="最近运行" hint="每类最多显示最近 50 条；展开一条记录，可查看当时的回答和检查结果。" />
          <div className="eval-stage-tabs" aria-label="选择要查看的记录">
            {Object.entries(STAGES).map(([key, name]) => {
              const metrics = data.summary.stages[key];
              return <Button key={key} variant="ghost"
                className="h-auto min-h-11 flex-wrap items-center gap-x-3 gap-y-1 whitespace-normal rounded-none px-4 py-3 text-left"
                aria-pressed={stage === key} onClick={() => setStage(key as keyof typeof STAGES)}>
                <span className="font-medium">{name} <span className="font-normal">({metrics?.total ?? 0})</span></span>
                <span className="text-xs font-normal leading-relaxed">{countText(metrics?.statuses ?? {}, STATUS) || "暂无记录"}</span>
              </Button>;
            })}
          </div>
          <div key={stage} className="eval-traces">
            {data.traces[stage].length ? data.traces[stage].map((t, i) => (
              <TraceRow key={t.run_id ?? `${stage}-${i}`} trace={t} />
            )) : <EmptyState icon={History} title="暂无这类记录" hint="完成一次答疑、批改、课程调研或备课后，相关记录会显示在这里。" />}
          </div>
        </section>

        <section id="eval-lessons" className="eval-page-section">
          <SectionHeader icon={ListChecks} title="改进建议" count={visibleLessons.length} hint="先看适用情况和建议，再决定是否采用；已处理的建议会保留在历史记录里。" />
          <p className="eval-section-intro">自动总结可能有帮助，也可能不适用。待确认的课程准备建议可能已作为待验证线索被参考；确认后会供后续 AI 工作参考。</p>
          {reviewError && <RequestError
            message={reviewError}
            instruction="这条建议还没有保存。请检查网络后重试。"
            className="mb-3 rounded-lg border border-destructive/30 bg-destructive/5 p-3 text-sm"
          />}
          <div className="eval-lesson-tabs" role="group" aria-label="改进建议状态">
            <Button type="button" variant="ghost" aria-pressed={lessonView === "pending"}
              onClick={() => setLessonView("pending")}>
              待你确认 <span className="eval-lesson-count">{pendingLessons.length}</span>
            </Button>
            <Button type="button" variant="ghost" aria-pressed={lessonView === "reviewed"}
              onClick={() => setLessonView("reviewed")}>
              已处理 <span className="eval-lesson-count">{reviewedLessons.length}</span>
            </Button>
          </div>
          <div className="space-y-3">
            {visibleLessons.length ? visibleLessons.map((lesson) => (
              <Card key={lesson.id} className="space-y-3 p-5">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant={lesson.status === "approved" ? "success" : lesson.status === "rejected" ? "secondary" : "warning"} className="rounded-full px-2.5">
                    <i aria-hidden="true" className="size-1 rounded-full bg-current" />
                    {{ pending: "等你决定", approved: "已确认", rejected: "不采用" }[lesson.status]}
                  </Badge>
                  <span className="text-xs text-muted-foreground">{lessonUsage(lesson)}</span>
                </div>
                <LessonSuggestion text={drafts[lesson.id] ?? lesson.text} lesson={lesson} isEdited={lesson.id in drafts} />
                {lesson.status !== "approved" && <details className="eval-technical-details">
                  <summary>修改建议原文</summary>
                  <div className="space-y-2">
                    <p id={`lesson-help-${lesson.id}`}>确认后，这条建议会加入后续 AI 工作可参考的内容中。请保留适用条件和限制。</p>
                    <Textarea aria-label="修改建议原文" value={drafts[lesson.id] ?? lesson.text}
                      className="min-h-48" aria-describedby={`lesson-help-${lesson.id}`}
                      disabled={busyLesson !== null}
                      onChange={(e) => setDrafts((prev) => ({ ...prev, [lesson.id]: e.target.value }))} />
                    <p className={lessonLength(drafts[lesson.id] ?? lesson.text) > 1000 ? "text-destructive" : "text-muted-foreground"}>
                      {lessonLength(drafts[lesson.id] ?? lesson.text)} / 1000 字{lessonLength(drafts[lesson.id] ?? lesson.text) > 1000 ? "，请精简后再确认。" : ""}
                    </p>
                  </div>
                </details>}
                <LessonEvidence lesson={lesson} />
                <div className="flex flex-wrap gap-2">
                  {lesson.status !== "approved" && <Button className="min-h-11" disabled={busyLesson !== null || !(drafts[lesson.id] ?? lesson.text).trim() || lessonLength(drafts[lesson.id] ?? lesson.text) > 1000}
                    onClick={() => void review(lesson, "approved")}>{busyLesson === lesson.id ? "保存中…" : lesson.status === "rejected" ? "重新采用" : "确认采用这条建议"}</Button>}
                  {lesson.status !== "rejected" && <Button variant="outline" className="min-h-11" disabled={busyLesson !== null}
                    onClick={() => void review(lesson, "rejected")}>{lesson.status === "approved" ? "停止使用" : "暂不采用"}</Button>}
                </div>
                {lesson.status !== "approved" && lessonLength(drafts[lesson.id] ?? lesson.text) > 1000 && <p className="text-sm text-warning">原建议超过可保存的 1000 字，请展开“修改建议原文”精简后再确认。</p>}
              </Card>
            )) : lessonView === "pending" ? (
              <EmptyState icon={ListChecks} title="暂时没有需要你确认的建议"
                hint={reviewedLessons.length ? `已有 ${reviewedLessons.length} 条建议已处理，可切换到“已处理”查看。` : "答疑或课程准备产生的改进建议会显示在这里，你可以查看依据后决定是否采用。"} />
            ) : (
              <EmptyState icon={ListChecks} title="还没有已处理的建议" hint="你确认采用或暂不采用的建议会保留在这里，方便之后查阅或调整。" />
            )}
          </div>
        </section>

        <section id="eval-repeats" className="eval-page-section">
          <SectionHeader icon={Repeat} title="相似提问" count={data.repeats.count} hint="同一个问题可能是复习、重试，或课程内容还需要讲得更清楚。" />
          <div className="space-y-2">
            {data.repeats.repeats.length ? data.repeats.repeats.map((group, i) => (
              <details key={i} className="rounded-xl border border-border bg-card p-4">
                <summary className="min-h-11 cursor-pointer text-sm leading-relaxed">
                  {group.question} · 同一课程中出现 {group.count} 次
                  <span className="mt-1 block text-muted-foreground">{group.comparable ? "使用的课程内容和检查方式一致，可对照前后回答；是否更好仍需你判断。" : "两次回答使用的课程内容或检查方式不同（或记录不全），先不要直接比较好坏。"}</span>
                </summary>
                <div className="mt-3 space-y-2">{group.history.map((t, j) => <TraceRow key={j} trace={t} />)}</div>
              </details>
            )) : <EmptyState icon={Repeat} title="暂时没有相似提问记录" />}
          </div>
        </section>

        <section id="eval-gaps" className="eval-page-section">
          <SectionHeader icon={Compass} title="可能需要补充的讲解" count={data.gaps.count} hint="搜索资料、重复提问或练习未通过都只是提醒；是否需要补课由你判断。" />
          <ul className="eval-gap-list">{data.gaps.gaps.slice(0, 50).map((g, i) => (
            <li key={i} className="eval-gap-item">
              <span className="eval-gap-kind">{g.kind === "searched" ? "查找过补充资料" : g.kind === "repeated" ? "同一课程中多次提问" : "练习题未通过"}</span>
              <p className="break-words">{g.kind === "checkpoint_fail" ? "练习题未通过" : g.question}</p>
              <p className="mt-1 leading-relaxed text-muted-foreground">{gapDescription(g.kind, g.detail)}{g.ts ? ` · ${displayTime(g.ts)}` : ""}</p>
              <details className="eval-technical-details"><summary>查看记录编号</summary><p>课程：{g.course_id}</p>{g.kind === "checkpoint_fail" && <p>检查点：{g.question}</p>}</details>
            </li>
          ))}</ul>
          {!data.gaps.count && <EmptyState icon={Compass} title="暂无线索" />}
          {data.gaps.count > 50 && <p className="mt-2 text-sm text-muted-foreground">这里只显示最近 50 条提醒。</p>}
        </section>
      </> : null}
    </div>
  );
}

function TraceRow({ trace: t }: { trace: Trace }) {
  const [open, setOpen] = useState(false);
  const heading = t.question || t.subtopic || t.topic || "未记录主题";
  const status = STATUS[t.status ?? "unknown"] ?? "其他状态";
  return <Card className="eval-trace overflow-hidden">
    <button className="flex min-h-11 w-full items-start gap-3 p-4 text-left text-sm hover:bg-accent/50"
      aria-expanded={open} onClick={() => setOpen((v) => !v)}>
      <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-4 gap-y-1">
        <span className="min-w-0 max-w-full break-words">{heading}</span>
        <span className="text-xs leading-relaxed text-muted-foreground tabular-nums">{displayTime(t.ts)} · {status} · 用时 {t.elapsed_s} 秒</span>
      </span>
      <ChevronDown size={16} className={cn("mt-1 shrink-0 transition-transform", open && "rotate-180")} />
    </button>
    <Collapse open={open}>
      <div className="space-y-3 border-t border-border p-4 text-sm">
        {!!t.answer && <section className="eval-trace-answer"><h3>当时的回答</h3><p className="break-words leading-relaxed whitespace-pre-wrap">{t.answer}</p></section>}
        {t.error && <p className="break-words text-destructive">这次运行没有顺利完成。展开技术详情可查看具体原因。</p>}
        {!!t.validation_errors?.length && <p className="break-words text-destructive">内容检查有 {t.validation_errors.length} 处未通过，具体原因见技术详情。</p>}
        {!!t.guard_violations?.length && <p className="text-destructive">有 {t.guard_violations.length} 条引用需要核对，具体原因见技术详情。</p>}
        {!!t.reteach?.length && <p className="text-warning">可能重复讲解：{t.reteach.join("；")}</p>}
        <div className="space-y-1 text-muted-foreground">
          <p>系统的初步判断：{VERDICT[t.self_eval?.verdict ?? "skipped"] ?? "暂时无法读取"}。这只是检查线索，重要内容请打开原文核对。
            {t.self_eval?.skip_reason && ` 这条回答没有完成复核：${SKIP[t.self_eval.skip_reason] ?? "原因未记录"}。`}</p>
          {t.self_eval?.reason && <details className="eval-technical-details">
            <summary>查看系统判断的详细说明</summary>
            <p className="mt-2 whitespace-pre-wrap">{t.self_eval.reason}</p>
          </details>}
        </div>
        {!!t.tool_calls?.length && <p className="text-muted-foreground">本次查阅资料 {t.tool_calls.length} 次，其中 {t.tool_calls.filter((tool) => tool.error).length} 次遇到问题。具体记录见技术详情。</p>}
        {t.verdict && <p>练习批改：{({ pass: "通过", warn: "需要留意", fail: "未通过" } as Record<string, string>)[t.verdict] ?? "已完成"} · 得分 {t.score ?? "未记录"}{t.tutored && " · 已给学员提示"}</p>}
        {t.research_outline && <p>课程目录：{t.research_outline.sourced_courses} / {t.research_outline.courses} 门课程列出了来源，共 {t.research_outline.sources} 项资料。</p>}
        {t.research_evidence && <p>资料位置核对：{t.research_evidence.matched} / {t.research_evidence.total} 条摘录能在原文中找到；已复核 {t.research_evidence.reviewed} 条。核对结果：{countText(t.research_evidence.verdicts, VERDICT) || "暂无"}{t.research_evidence.review_error && " · 资料核对遇到问题，详情见技术详情。"}</p>}
        <details className="eval-technical-details">
          <summary>技术详情（排查问题、查看用量时打开）</summary>
          <div className="space-y-2">
            <p className="break-all">记录编号：{t.run_id ?? "早期记录未保存编号"} · 原始状态：{t.status} · 模型：{t.versions?.model ?? "未记录"} · 检查规则：{t.versions?.eval ?? "未记录"} · 循环次数：{t.turns ?? "未记录"}</p>
            <p className="break-all">提示版本：{t.versions?.prompt_hash?.slice(0, 12) ?? "未记录"} · 上下文版本：{t.versions?.context_hash?.slice(0, 12) ?? "未记录"} · 来源类型：{t.source}</p>
            {t.research_cost && <div><p>调研耗时：生成 {duration(t.research_cost.generation_s)} · 查找资料 {duration(t.research_cost.tool_s)} · 复核 {duration(t.research_cost.review_s)}</p><p>模型输入 {t.research_cost.total_usage?.input_tokens ?? "未知"}、输出 {t.research_cost.total_usage?.output_tokens ?? "未知"} 个 token；其中复核输入 {t.research_cost.review_usage?.input_tokens ?? "未知"}、输出 {t.research_cost.review_usage?.output_tokens ?? "未知"} 个 token。</p></div>}
            {t.stage === "research" && !t.research_cost && <p>这次没有记录调研耗时和模型用量。</p>}
            {!!t.error && <p className="break-words text-destructive">运行错误：{t.error}</p>}
            {!!t.validation_errors?.length && <p className="break-words">内容检查详情：{t.validation_errors.join("；")}</p>}
            {!!t.guard_violations?.length && <p className="break-words">引用检查详情：{t.guard_violations.join("；")}</p>}
            {t.research_evidence?.review_error && <p className="break-words">资料检查错误：{t.research_evidence.review_error}</p>}
            {!!t.tool_calls?.length && <ul className="space-y-2">{t.tool_calls.map((tool, i) => (
              <li key={i} className={cn("break-words", tool.error ? "text-destructive" : "text-muted-foreground")}>
                {TOOL_LABELS[tool.name] ?? "其他操作"} · {tool.ms} 毫秒{tool.args?.url ? ` · ${String(tool.args.url)}` : ""}
                {tool.reused_from_call != null ? ` · 沿用第 ${tool.reused_from_call + 1} 次找到的资料` : ""}
                {tool.error ? ` · ${tool.error}` : " · 已完成"}
                <span className="block">内部名称：{tool.name}{tool.args ? ` · 参数 ${JSON.stringify(tool.args)}` : ""}</span>
              </li>
            ))}</ul>}
          </div>
        </details>
      </div>
    </Collapse>
  </Card>;
}

function ResearchSection({ traces }: { traces: Trace[] }) {
  const evidence = traces.flatMap((trace) => trace.research_evidence ? [trace.research_evidence] : []);
  const outlines = traces.flatMap((trace) => trace.research_outline ? [trace.research_outline] : []);
  const verdicts = evidence.reduce<Record<string, number>>((all, item) => {
    Object.entries(item.verdicts).forEach(([key, value]) => { all[key] = (all[key] ?? 0) + value; });
    return all;
  }, {});
  const matched = evidence.reduce((sum, item) => sum + item.matched, 0);
  const total = evidence.reduce((sum, item) => sum + item.total, 0);
  const reviewed = evidence.reduce((sum, item) => sum + item.reviewed, 0);
  const reviewErrors = evidence.filter((item) => item.review_error).length;
  const sourcedCourses = outlines.reduce((sum, item) => sum + item.sourced_courses, 0);
  const outlineCourses = outlines.reduce((sum, item) => sum + item.courses, 0);
  const sourceCount = outlines.reduce((sum, item) => sum + item.sources, 0);
  const generationS = knownSum(traces.map((trace) => trace.research_cost?.generation_s));
  const toolS = knownSum(traces.map((trace) => trace.research_cost?.tool_s));
  const reviewS = knownSum(traces.map((trace) => trace.research_cost?.review_s));
  const inputTokens = knownSum(traces.map((trace) => trace.research_cost?.total_usage?.input_tokens));
  const outputTokens = knownSum(traces.map((trace) => trace.research_cost?.total_usage?.output_tokens));
  const reviewInputTokens = knownSum(traces.map((trace) => trace.research_cost?.review_usage?.input_tokens));
  const reviewOutputTokens = knownSum(traces.map((trace) => trace.research_cost?.review_usage?.output_tokens));
  return (
    <section className="eval-overview-panel">
      <SectionHeader icon={Search} title="课程调研表现" count={traces.length} hint="查看课程计划有没有资料来源，以及引用能否在原文中找到。" />
      {!traces.length ? <EmptyState icon={Search} title="暂无课程调研记录" hint="完成一次课程调研后，这里会显示资料来源和原文核对结果。" /> : (
        <>
          <div className="eval-metrics">
            <Metric label="列出资料来源的课程有多少" value={outlineCourses ? `${sourcedCourses} / ${outlineCourses}` : "—"} hint="分子是至少列出一项资料的课程，分母是当前课程总数。" warn={outlineCourses > 0 && sourcedCourses < outlineCourses} />
            <Metric label="摘录能不能在原文中找到" value={total ? `${matched} / ${total}` : "—"} hint="这里只核对摘录位置，不代表摘录内容本身一定正确。" warn={total > 0 && matched < total} />
            <Metric label="有多少资料已经复核" value={total ? `${reviewed} / ${total}` : "—"} hint={reviewErrors ? `${reviewErrors} 次复核遇到问题；重要内容仍建议打开原文查看。` : "复核结果只能帮助定位线索，重要内容仍建议人工抽看。"} warn={reviewErrors > 0} />
            <Metric label="系统对资料的初步判断" value={countText(verdicts, VERDICT) || "—"} hint="这些判断用来找出值得人工复核的资料，不能代替你打开原文。" />
          </div>
          <p className="eval-context">共 {sourceCount} 项资料来源，覆盖 {outlines.length} 次课程计划。调研与资料检查的结论都只是线索，重要内容请打开原文核对。</p>
          <details className="eval-more-info">
            <summary>技术详情（查找、耗时和用量）</summary>
            <div className="eval-context space-y-2 text-sm leading-relaxed text-muted-foreground">
              <p>资料共被查阅 {traces.reduce((sum, trace) => sum + (trace.tool_calls?.length ?? 0), 0)} 次；同一轮会复用已经找到的资料。{reviewErrors ? `${reviewErrors} 次资料检查遇到问题。` : ""}</p>
              <p>模型输入 {knownValue(inputTokens)}、输出 {knownValue(outputTokens)} 个 token；有 {inputTokens.unknown} 条输入用量和 {outputTokens.unknown} 条输出用量未记录。</p>
              <p>调研生成约 {knownValue(generationS, " 秒", 1)}，查找资料约 {knownValue(toolS, " 秒", 1)}，自动检查约 {knownValue(reviewS, " 秒", 1)}。各项只统计有记录的运行，未知耗时不会按零计算。</p>
              <p>自动检查的模型输入 {knownValue(reviewInputTokens)}、输出 {knownValue(reviewOutputTokens)} 个 token；输入未知 {reviewInputTokens.unknown} 次，输出未知 {reviewOutputTokens.unknown} 次。</p>
              <span className="inline-flex items-center gap-1"><ShieldCheck size={14} /> 自动检查不能替代作者确认或原文核对。</span>
              <span className="inline-flex items-center gap-1"><Timer size={14} /> 统计范围为当前显示的 {traces.length} 次课程调研。</span>
            </div>
          </details>
        </>
      )}
    </section>
  );
}

function Metric({ label, value, hint, warn }: { label: string; value: ReactNode; hint?: string; warn?: boolean }) {
  return <div className={cn("eval-metric", warn && "bg-warning/5")}>
    <p className="text-sm text-muted-foreground">{label}</p>
    <p className={cn("eval-metric-value", typeof value === "string" && value.length > 20 && "eval-metric-value--text", warn && "text-warning")}>{value}</p>
    {hint && <p className="eval-metric-hint text-xs leading-relaxed text-muted-foreground">{hint}</p>}
  </div>;
}

function gapDescription(kind: Schemas["GapSignal"]["kind"], detail: string) {
  if (kind === "searched") return "可能是在核对细节，也可能是课程里还缺少一段解释。";
  if (kind === "repeated") {
    const count = detail.match(/重复\s+(\d+)\s+次/)?.[1];
    return `这类问题在同一课程中出现${count ? `了 ${count} 次` : "过多次"}；可能是复习，也可能还没讲清楚。`;
  }
  return detail ? `学员的补充说明：${detail}` : "可以回看这次作答，找找还需要补充说明的地方。";
}

const LESSON_AGENTS: Record<string, string> = {
  curriculum_research: "课程调研", outline_compose: "学习目录编排", outline_review: "学习目录检查",
};
const LESSON_FAILURES: Record<string, string> = {
  upstream_unavailable: "运行所需的服务暂时不可用",
  review_incomplete: "检查没完成，反馈了缺项、重复或格式问题",
  content_needs_revision: "检查发现课程安排有需要修改的地方",
  no_progress: "连续处理后仍没有可确认的新进展",
  unexpected_execution_failure: "执行过程中出现了意外问题",
};
const LESSON_ACTIONS: Record<string, string> = {
  upstream_unavailable: "先查看运行记录中的具体原因。服务恢复后，按页面提示继续；保留已有进度。",
  review_incomplete: "对照检查反馈整理已有内容：补齐缺项、处理重复项或无效编号，并修正字段格式，再重新核对一次。",
  content_needs_revision: "先处理检查指出的问题，确认课程目标和已有资料对应得上；无法确认的内容先标明或缩小范围，再检查课程安排。",
  no_progress: "先查看已经确认的问题并做出实际修改；如果缺少必要信息，就说明还缺什么并暂停，不要重复没有变化的操作。",
  unexpected_execution_failure: "先查看具体报错和已经完成的步骤，再按页面提示处理；保留已有进度，不要重复没有变化的操作。",
};

function lessonUsage(lesson: Lesson) {
  if (lesson.status === "approved") return "已确认，可供后续 AI 工作参考";
  if (lesson.status === "rejected") return "后续不再参考这条建议";
  return lesson.evidence.artifact_type === "system_outline"
    && lesson.evidence.memory_version === "curriculum-react-v1"
    ? "尚待确认；课程准备可能作为待验证线索参考"
    : "确认后才会供后续答疑参考";
}

function LessonSuggestion({ text, lesson, isEdited }: { text: string; lesson: Lesson; isEdited: boolean }) {
  if (isEdited) return <div className="eval-lesson-suggestion eval-lesson-edited">
    <p className="eval-lesson-edit-label">已修改；确认时会保存以下内容</p>
    <p className="break-words whitespace-pre-wrap">{text}</p>
  </div>;
  const parts = /^触发条件：([\s\S]*?)\n实际证据：([\s\S]*?)\n待验证原因：([\s\S]*?)\n下次动作：([\s\S]*?)\n不适用：([\s\S]*)$/u.exec(text);
  if (!parts) return <p className="break-words text-sm leading-relaxed whitespace-pre-wrap">{text}</p>;
  const agent = typeof lesson.evidence.agent === "string" ? lesson.evidence.agent : "";
  const failure = typeof lesson.evidence.failure_code === "string" ? lesson.evidence.failure_code : "";
  const originalCondition = parts[1];
  return <div className="eval-lesson-suggestion">
    {LESSON_AGENTS[agent] && <p className="eval-lesson-source">来自{LESSON_AGENTS[agent]}</p>}
    <dl>
      <div><dt>什么时候适用</dt><dd>{originalCondition}</dd></div>
      <div><dt>下一步可以怎么做</dt><dd>{parts[4]}</dd></div>
    </dl>
    <details className="eval-technical-details">
      <summary>查看当时记录和适用范围</summary>
      <dl className="pt-2">
        <div><dt>当时发生了什么</dt><dd>{parts[2]}</dd></div>
        <div><dt>还不确定什么</dt><dd>{parts[3]}</dd></div>
        <div><dt>哪些情况不适用</dt><dd>{parts[5]}</dd></div>
      </dl>
      <details className="eval-technical-details"><summary>查看完整原文</summary><p className="whitespace-pre-wrap">{text}</p></details>
    </details>
    {LESSON_FAILURES[failure] && <details className="eval-technical-details">
      <summary>根据运行记录整理的参考提示</summary>
      <p>记录显示：{LESSON_AGENTS[agent] ?? "本次课程准备"}时，{LESSON_FAILURES[failure]}。</p>
      <p>系统参考做法：{LESSON_ACTIONS[failure]}</p>
      <p>这是根据当时记录生成的提示；上方显示的是这条建议当前实际保存的内容。</p>
    </details>}
  </div>;
}

function LessonEvidence({ lesson }: { lesson: Lesson }) {
  const evidence = lesson.evidence;
  const question = typeof evidence.question === "string" ? evidence.question : null;
  const answer = typeof evidence.answer === "string" ? evidence.answer : null;
  const facts = Array.isArray(evidence.facts) ? evidence.facts.filter((item): item is string => typeof item === "string") : [];
  const hypotheses = Array.isArray(evidence.hypotheses) ? evidence.hypotheses.filter((item): item is string => typeof item === "string") : [];
  const assessment = evidence.assessment && typeof evidence.assessment === "object"
    ? evidence.assessment as Record<string, unknown>
    : null;
  const verdict = typeof assessment?.verdict === "string" ? VERDICT[assessment.verdict] ?? "暂时无法判断" : null;
  const reason = typeof assessment?.reason === "string" ? assessment.reason : null;
  const origin = evidence.origin && typeof evidence.origin === "object"
    ? evidence.origin as Record<string, unknown>
    : null;
  const artifact = evidence.artifact_type === "system_outline" ? "学习目录规划" : null;
  const agent = typeof evidence.agent === "string" ? LESSON_AGENTS[evidence.agent] : null;

  return <details className="eval-lesson-evidence">
    <summary>查看这条建议的来由</summary>
    <div className="eval-lesson-evidence-body">
      {question && <p><strong>学员当时问：</strong>{question}</p>}
      {answer && <p><strong>当时的回答：</strong>{answer}</p>}
      {verdict && <p><strong>自动检查结果：</strong>{verdict}{reason ? `。${reason}` : ""}</p>}
      {facts.length > 0 && <div><strong>当时记录到的情况：</strong><ul>{facts.map((fact, index) => <li key={index}>{fact}</li>)}</ul></div>}
      {hypotheses.length > 0 && <div><strong>可能原因（尚待确认）：</strong><ul>{hypotheses.map((item, index) => <li key={index}>{item}</li>)}</ul></div>}
      {artifact && <p><strong>相关内容：</strong>{artifact}</p>}
      {agent && <p><strong>建议来源：</strong>{agent}</p>}
      {!question && !answer && !verdict && facts.length === 0 && hypotheses.length === 0 && <p>没有保存当时的问答内容；请结合建议文字判断是否适用。</p>}
      <details className="eval-technical-details">
        <summary>技术详情（内部编号和原始记录）</summary>
        <div className="space-y-2">
          <p>运行编号：{lesson.run_id ?? "早期记录未保存"}</p>
          {origin && <p className="break-all">关联记录：{Object.entries(origin).map(([key, value]) => `${key}: ${String(value)}`).join(" · ")}</p>}
          <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-all text-xs">{JSON.stringify(evidence, null, 2)}</pre>
        </div>
      </details>
    </div>
  </details>;
}
