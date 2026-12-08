import { BookOpen, ChevronDown, ChevronUp, CircleCheck, CircleDashed, CircleX, ListChecks, LoaderCircle, Pause, Play, RefreshCw, ShieldCheck, Trash2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";

import { SectionHeader } from "../../components/SectionHeader";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../../components/ui/dialog";
import type { components } from "../../types/api.gen";

type Job = components["schemas"]["JobSummary"];
type Detail = components["schemas"]["JobDetail"];
type Trust = components["schemas"]["JobTrustReport"];
const STAGES = [
  ["scope", "确认学习范围"], ["research", "查找参考资料"], ["outline", "安排课程顺序"],
  ["material", "准备课程材料"], ["plan", "安排每节内容"], ["write", "编写课程内容"],
  ["review", "检查课程内容"], ["revision", "根据意见修改"], ["publish", "发布课程"],
] as const;
const STATUS: Record<string, string> = { queued: "等待开始", running: "进行中", stopping: "正在停止", cancelled: "已停止", failed: "中断", done: "已完成", deleted: "已删除" };
const VERDICT: Record<string, string> = { supported: "有资料依据", partial: "部分有资料依据", unsupported: "暂缺资料依据", uncertain: "暂时无法判断", unreviewed: "尚未检查", not_applicable: "不适用事实核对" };
const reviewStatus: Record<string, string> = { program_passed: "系统自动检查通过", model_reviewed: "AI 初步检查完成", blocked: "需要处理", unreviewed: "尚未检查", complete: "已完成", completed: "已完成", stale: "旧版本意见，仅供参考" };
const keyOf = (job: Job) => `${job.kind}:${job.target}`;
const paramsOf = (job: Job) => new URLSearchParams({ kind: job.kind, target: job.target });

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new Error(typeof data?.detail === "string" ? data.detail : `请求失败（HTTP ${response.status}）`);
  return data as T;
}

function TrustEvidence({ report }: { report: Trust }) {
  const { checks = [], sources = [], mappings = [], reviews = [], limitations = [] } = report;
  return (
    <div className="space-y-5 rounded-xl border border-border bg-background/50 p-4">
      <div>
        <h4 className="flex items-center gap-2 font-medium"><ShieldCheck size={16} />核对依据</h4>
        <p className="mt-1 text-sm text-muted-foreground">这里分别列出系统自动检查和 AI 的初步意见。目前没有人工审核记录，也不把这些检查合并成一个分数。</p>
      </div>
      <div>
        <h5 className="mb-2 text-sm font-medium">系统自动检查</h5>
        <ul className="space-y-2">
          {checks.map((check) => (
            <li key={check.id} className="text-sm">
              <div className="flex flex-wrap items-center gap-2"><Badge variant={check.status === "passed" ? "success" : check.status === "failed" ? "destructive" : "secondary"}>{check.status === "passed" ? "通过" : check.status === "failed" ? "未通过" : "待核对"}</Badge><span>{check.label}</span></div>
              <p className="mt-1 break-words text-muted-foreground">{check.detail}</p>
            </li>
          ))}
        </ul>
      </div>
      <details>
        <summary className="cursor-pointer text-sm font-medium">来源与原文记录（{sources.length}）</summary>
        <ul className="mt-3 space-y-3">
          {sources.map((source) => (
            <li key={`${source.stage}:${source.id}:${source.url}`} className="min-w-0 border-b border-border pb-3 text-sm">
              {/^(https?):\/\//i.test(source.url) ? <a href={source.url} target="_blank" rel="noreferrer" className="break-words text-primary underline underline-offset-4">{source.title || source.url}</a> : <span className="break-words">{source.title}</span>}
              <p className="mt-1 text-xs text-muted-foreground">{source.stage === "outline" ? "课程安排参考" : "课程材料参考"} · 目前还不能确认资料来自所标注的发布方 · {source.fetched_at ? `读取于 ${source.fetched_at}` : "读取时间未记录"}</p>
              {source.excerpt && <blockquote className="mt-2 whitespace-pre-wrap break-words text-muted-foreground">{source.excerpt}</blockquote>}
              {source.sha256 && <p className="mt-2 break-all font-mono text-xs text-muted-foreground">SHA-256: {source.sha256}</p>}
            </li>
          ))}
          {!sources.length && <li className="text-sm text-muted-foreground">暂时没有来源记录，课程依据还无法核对。</li>}
        </ul>
      </details>
      {mappings.length > 0 && <details>
        <summary className="cursor-pointer text-sm font-medium">课程与参考资料的对应关系（{mappings.length} 门课）</summary>
        <p className="mt-2 text-sm text-muted-foreground">AI 已把课程目标与资料关联起来，目前还没有人工核对；这不能证明课程内容已经完整。</p>
        <ul className="mt-3 space-y-3">{mappings.map((mapping) => {
          const linkedSources = sources.filter((source) => source.stage === "outline" && mapping.source_ids?.includes(Number(source.id)));
          const linkedCount = mapping.source_ids?.length ?? 0;
          return <li key={mapping.course_id} className="text-sm"><p className="font-medium">{mapping.title}</p><p className="mt-1 text-muted-foreground">学习目标：{mapping.goal || "未记录"}</p><p className="text-muted-foreground">学习范围：{mapping.scope || "未记录"}</p><p className="text-xs text-muted-foreground">关联资料：{linkedCount ? `${linkedCount} 条${linkedSources.length < linkedCount ? "（部分资料信息暂不可用）" : ""}` : "暂无关联资料"}</p>{linkedSources.length > 0 && <p className="text-xs text-muted-foreground">资料名称：{linkedSources.map((source) => source.title || "未命名资料").join("、")}</p>}{linkedCount > 0 ? <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：资料编号</summary><span className="break-all font-mono">{mapping.source_ids?.join("、")}</span></details> : null}</li>;
        })}</ul>
      </details>}
      <div>
        <h5 className="mb-2 text-sm font-medium">AI 初步检查意见</h5>
        {!reviews.length && <p className="text-sm text-muted-foreground">还没有 AI 检查意见。</p>}
        {reviews.map((review) => <details key={review.stage} className="mt-2 rounded-lg border border-border p-3 text-sm">
          <summary className="cursor-pointer">{review.stage === "material" ? "课程材料" : "最终课件"} · {reviewStatus[review.status] ?? "状态待确认"}</summary>
          {review.status === "stale" && <p className="mt-2 font-medium text-warning">以下为失效历史意见，不能用于当前版本验收。</p>}
          <p className="mt-2 break-words text-muted-foreground">以下是 AI 提供的参考意见，可能有误；请结合课程原文判断。</p>
          {review.reviewed_at && <p className="text-xs text-muted-foreground">检查时间：{review.reviewed_at}</p>}
          <ul className="mt-3 max-h-80 space-y-3 overflow-y-auto">{(review.items || []).map((item) => <li key={item.id}><Badge variant={review.status === "stale" ? "secondary" : item.verdict === "supported" ? "success" : item.verdict === "not_applicable" ? "secondary" : "warning"}>{VERDICT[item.verdict] ?? "结果待确认"}</Badge><p className="mt-1 whitespace-pre-wrap break-words text-muted-foreground">{item.reason}</p><details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">查看这条意见的内部编号</summary><span className="break-all font-mono">{item.id}</span></details></li>)}</ul>
        </details>)}
      </div>
      <div className="text-sm"><p className="font-medium">发布前检查：{report.publication_status === "allowed" ? "当前版本符合发布要求" : report.publication_status === "blocked" ? "当前版本还不符合发布要求" : "尚无检查结论"}</p><p className="mt-1 text-muted-foreground">通过检查表示满足发布规则，不代表所有事实都绝对准确。</p></div>
      {limitations.length > 0 && <ul className="list-disc space-y-1 pl-4 text-xs leading-relaxed text-muted-foreground">{limitations.map((limitation, index) => <li key={index}>{limitation}</li>)}</ul>}
    </div>
  );
}

function JobProgress({ job, onChanged }: { job: Job; onChanged: () => void }) {
  const [detail, setDetail] = useState<Detail | null>(null);
  const [trust, setTrust] = useState<Trust | null>(null);
  const [error, setError] = useState("");
  const [trustError, setTrustError] = useState("");
  const [busy, setBusy] = useState<"cancel" | "resume" | "delete" | null>(null);
  const [notice, setNotice] = useState("");
  const [deleteOpen, setDeleteOpen] = useState(false);
  const { kind, target } = job;
  const load = useCallback(async (signal?: AbortSignal) => {
    const query = new URLSearchParams({ kind, target });
    const [progress, evidence] = await Promise.allSettled([
      request<Detail>(`/api/v1/jobs/detail?${query}`, { signal }),
      request<Trust>(`/api/v1/jobs/trust?${query}`, { signal }),
    ]);
    if (signal?.aborted) return;
    if (progress.status === "fulfilled") { setDetail(progress.value); setError(""); }
    else setError(progress.reason instanceof Error ? progress.reason.message : "任务详情加载失败");
    if (evidence.status === "fulfilled") { setTrust(evidence.value); setTrustError(""); }
    else { setTrust(null); setTrustError(evidence.reason instanceof Error ? evidence.reason.message : "依据报告加载失败"); }
  }, [kind, target]);
  useEffect(() => {
    const controller = new AbortController();
    queueMicrotask(() => { if (!controller.signal.aborted) void load(controller.signal); });
    const timer = window.setInterval(() => void load(controller.signal), 5000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [load]);
  const perform = async (operation: "cancel" | "resume" | "delete") => {
    setBusy(operation); setError(""); setNotice("");
    try {
      const query = paramsOf(job);
      const response = await request<components["schemas"]["JobOperation"]>(operation === "delete" ? `/api/v1/jobs?${query}` : `/api/v1/jobs/${operation}?${query}`, { method: operation === "delete" ? "DELETE" : "POST" });
      // cancel is retained as a legacy endpoint; its note is also shown rather
      // than assuming a signal request means the process has already stopped.
      setNotice(response.note || "操作已提交");
      setDeleteOpen(false);
      onChanged();
      await load();
    } catch (reason) { setError(reason instanceof Error ? reason.message : "操作失败，请重试"); }
    finally { setBusy(null); }
  };
  const currentJob = detail?.job || job;
  const running = ["running", "queued", "stopping"].includes(currentJob.status);
  return <div className="space-y-4 border-t border-border p-4 sm:p-5">
    <div className="flex flex-wrap gap-2">
      {running && <Button variant="outline" size="sm" disabled={busy !== null || currentJob.status === "stopping"} onClick={() => void perform("cancel")}><Pause size={14} />{busy === "cancel" || currentJob.status === "stopping" ? "正在停止…" : "停止"}</Button>}
      {currentJob.can_resume && <Button size="sm" disabled={busy !== null} onClick={() => void perform("resume")}><Play size={14} />{busy === "resume" ? "正在继续…" : currentJob.resume_policy === "retry_review" ? "继续检查未完成内容" : "继续准备"}</Button>}
      {currentJob.status === "done" && currentJob.course_id && <Button asChild size="sm"><Link to={`/read/${encodeURIComponent(currentJob.course_id)}`}><BookOpen size={14} />开始学习</Link></Button>}
      <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => setDeleteOpen(true)}><Trash2 size={14} />删除{currentJob.status === "done" ? "记录" : "任务"}</Button>
      <Button variant="ghost" size="sm" disabled={busy !== null} onClick={() => void load()}><RefreshCw size={14} />刷新</Button>
    </div>
    {notice && <p role="status" className="text-sm text-primary">{notice}</p>}
    {error && <p role="alert" className="break-words text-sm text-destructive">{error}</p>}
    {!running && !currentJob.can_resume && currentJob.stop_code && <p role="status" className="text-sm text-muted-foreground">{
      currentJob.resume_policy === "new_budget_required" ? "本次预算已用完，草稿与缺口已保留。需要明确的新预算与版本后才能重试。"
        : currentJob.resume_policy === "new_material_required" ? "完成目标所需原始材料不足，请先补齐缺口并建立新材料版本。"
          : "当前产物需要检查，请先查看缺口及保存位置。"
    }</p>}
    {!!currentJob.issues?.length && <details className="text-sm"><summary className="cursor-pointer">查看未解决缺口（{currentJob.issues.length}）</summary><ul className="mt-2 list-disc space-y-1 pl-5">{currentJob.issues.map((issue, index) => <li key={index} className="whitespace-pre-wrap break-words">{issue}</li>)}</ul></details>}
    {!!Object.keys(currentJob.artifact_locations || {}).length && <details className="text-xs text-muted-foreground"><summary className="cursor-pointer">保存的产物位置</summary><dl className="mt-2 space-y-1">{Object.entries(currentJob.artifact_locations || {}).filter(([, path]) => path).map(([kind, path]) => <div key={kind}><dt>{kind}</dt><dd className="break-all font-mono">{path}</dd></div>)}</dl></details>}
    {!detail && !error && <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground"><LoaderCircle size={14} className="motion-safe:animate-spin" />正在读取流程记录…</p>}
    {detail && <>
      <p className="text-sm text-muted-foreground">{detail.history_recorded ? "以下显示这项课程准备的已有进度记录。" : "这项较早的课程准备没有保存完整进度，下面只显示已有记录。"}</p>
      <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：本次处理记录</summary><p>本次处理 {detail.attempts} 次；{detail.history_recorded ? "阶段信息来自已保存的记录。" : "这项较早的课程准备没有保存完整阶段记录。"}</p></details>
      {currentJob.detail && <p className="whitespace-pre-wrap break-words text-sm text-muted-foreground">{currentJob.detail}</p>}
      <ol className="ml-2 border-l border-border">
        {STAGES.map(([stage, label]) => {
          const events = detail.events.filter((event) => event.stage === stage);
          const latest = events.at(-1);
          const state = latest?.status;
          const activelyRunning = state === "running" && ["running", "queued"].includes(currentJob.status);
          const Icon = state === "completed" ? CircleCheck : state === "failed" ? CircleX : state === "running" ? LoaderCircle : CircleDashed;
          return <li key={stage} className="relative pb-5 pl-6 last:pb-0">
            <Icon aria-hidden="true" size={17} className={`absolute -left-[9px] top-0.5 bg-card ${state === "completed" ? "text-success" : state === "failed" ? "text-destructive" : activelyRunning ? "text-primary motion-safe:animate-spin" : "text-muted-foreground"}`} />
            <div className="flex flex-wrap items-center gap-2"><span className="text-sm font-medium">{label}</span><span className="text-xs text-muted-foreground">{state === "completed" ? "完成" : state === "failed" ? "需要处理" : state === "running" ? activelyRunning ? "进行中" : currentJob.status === "stopping" ? "正在停止，保留进度" : "已中断，保留进度" : state === "skipped" ? "不适用" : detail.history_recorded ? "还没有这项进度" : "较早记录没有保存这项进度"}</span>{latest?.total != null && latest.current != null && <span className="font-mono text-xs text-muted-foreground tabular-nums">{latest.current}/{latest.total}</span>}</div>
            {latest && <p className="mt-1 whitespace-pre-wrap break-words text-sm text-muted-foreground">{latest.detail}</p>}
            {events.length > 1 && <details className="mt-2 text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">查看这一步的历史记录（{events.length} 条）</summary><ul className="mt-2 space-y-2">{events.map((event) => <li key={event.id} className="break-words"><time>{event.created_at}</time><br />{event.detail}<details><summary className="min-h-11 cursor-pointer">查看运行编号</summary><span className="break-all font-mono">{event.action_id}</span></details></li>)}</ul></details>}
          </li>;
        })}
      </ol>
    </>}
    {trustError && <p role="alert" className="text-sm text-destructive">核对依据暂时无法显示：{trustError}</p>}
    {trust && <TrustEvidence report={trust} />}
    <Dialog open={deleteOpen} onOpenChange={setDeleteOpen}>
      <DialogContent>
        <DialogHeader><DialogTitle>删除这项课程准备记录？</DialogTitle><DialogDescription className="text-sm leading-relaxed">将移除“{job.label || "这项课程准备"}”的记录及专属未发布草稿。运行中的任务会先停止；已经发布的课程和学习记录保留。</DialogDescription></DialogHeader>
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        <DialogFooter><Button variant="outline" disabled={busy !== null} onClick={() => setDeleteOpen(false)}>保留任务</Button><Button variant="destructive" disabled={busy !== null} onClick={() => void perform("delete")}>{busy === "delete" ? "正在删除…" : "确认删除"}</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  </div>;
}

export function GenerationTasks({ refreshKey, focusJob }: {
  refreshKey?: string;
  focusJob?: Pick<Job, "kind" | "target"> | null;
}) {
  const [jobs, setJobs] = useState<Job[]>([]);
  const [selected, setSelected] = useState<string | null | undefined>(undefined);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const pendingFocus = useRef(false);
  const region = useRef<HTMLElement>(null);
  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      const data = await request<Job[]>("/api/v1/jobs", { signal });
      if (signal?.aborted) return;
      setJobs(data); setError("");
      setSelected((old) => {
        if (old !== undefined) return old && data.some((job) => keyOf(job) === old) ? old : old === null ? null : undefined;
        const active = data.find((job) => ["running", "queued", "stopping"].includes(job.status));
        return active ? keyOf(active) : undefined;
      });
    } catch (reason) { if (!signal?.aborted) setError(reason instanceof Error ? reason.message : "任务加载失败"); }
    finally { if (!signal?.aborted) setLoading(false); }
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    queueMicrotask(() => { if (!controller.signal.aborted) void load(controller.signal); });
    const timer = window.setInterval(() => void load(controller.signal), 5000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [load, refreshKey]);
  useEffect(() => {
    if (!focusJob) return;
    const controller = new AbortController();
    queueMicrotask(async () => {
      await load(controller.signal);
      if (controller.signal.aborted) return;
      pendingFocus.current = true;
      setHistoryOpen(true);
      setSelected(`${focusJob.kind}:${focusJob.target}`);
    });
    return () => controller.abort();
  }, [focusJob, load]);
  useEffect(() => {
    if (!pendingFocus.current || !selected) return;
    const job = jobs.find((item) => keyOf(item) === selected);
    if (!job) return;
    const article = region.current?.querySelector<HTMLElement>(`#generation-job-${job.id}`);
    if (!article) return;
    pendingFocus.current = false;
    article.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
    article.querySelector<HTMLButtonElement>("button")?.focus({ preventScroll: true });
  }, [jobs, selected, historyOpen]);
  const active = jobs.filter((job) => ["running", "queued", "stopping"].includes(job.status));
  const history = jobs.filter((job) => !["running", "queued", "stopping"].includes(job.status));
  const renderJob = (job: Job) => {
    const key = keyOf(job); const open = selected === key;
    return <article id={`generation-job-${job.id}`} key={key} className={`scroll-mt-6 overflow-hidden rounded-2xl border bg-card shadow-(--shadow-1) ${open ? "" : "card-lift"} ${["running", "queued", "stopping"].includes(job.status) ? "border-primary/40" : "border-border"}`}>
      <button type="button" aria-expanded={open} aria-controls={`generation-${job.id}`} onClick={() => setSelected(open ? null : key)} className="flex min-h-11 w-full items-start gap-3 p-4 text-left sm:p-5">
        <div className="min-w-0 flex-1"><p className="break-words font-medium">{job.label || "课程准备记录"}</p><p className="mt-1 text-sm text-muted-foreground">{job.kind === "request_research" ? "主题资料整理与第一课" : job.kind === "outline_prep" ? "按计划准备课程" : "准备学习笔记"} · {job.created_at}</p></div>
        <Badge variant={job.status === "done" ? "success" : job.status === "failed" ? "destructive" : ["running", "queued", "stopping"].includes(job.status) ? "warning" : "secondary"} className="rounded-full px-2.5"><i aria-hidden="true" className="size-1 rounded-full bg-current" />{STATUS[job.status] ?? "状态待确认"}</Badge>
        {open ? <ChevronUp size={16} className="mt-1 shrink-0" /> : <ChevronDown size={16} className="mt-1 shrink-0" />}
      </button>
      {open && <div id={`generation-${job.id}`}><JobProgress job={job} onChanged={() => void load()} /></div>}
    </article>;
  };
  return <div className="space-y-8"><section ref={region} aria-label="其他课程与笔记准备记录" className="studio-generation-history space-y-3">
    <SectionHeader icon={ListChecks} title="其他课程与笔记准备记录" count={jobs.length} hint="这里保留旧版课程和笔记准备记录；新的学习计划及大纲进度请看上方。" />
    {error && <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-destructive">{error}<Button variant="outline" size="sm" onClick={() => void load()}>重新加载</Button></div>}
    {loading && <p role="status" className="text-sm text-muted-foreground">正在读取任务…</p>}
    {!loading && !error && !jobs.length && <p className="rounded-xl border border-dashed border-border p-5 text-sm text-muted-foreground">这里还没有其他课程或笔记准备记录。新的学习计划和大纲进度在上方的“学习计划”中查看，也可以从“学习需求”开始。</p>}
    {active.map(renderJob)}
    {!loading && jobs.length > 0 && active.length === 0 && <p className="text-sm text-muted-foreground">当前没有正在生成的任务。</p>}
    {history.length > 0 && <details open={historyOpen} onToggle={(event) => { if (event.target === event.currentTarget) setHistoryOpen(event.currentTarget.open); }} className="rounded-2xl border border-border bg-card p-4 shadow-(--shadow-1)">
      <summary className="min-h-11 cursor-pointer content-center text-sm font-medium">历史任务（{history.length}）</summary>
      {historyOpen && <div className="mt-3 space-y-3">{history.map(renderJob)}</div>}
    </details>}
  </section></div>;
}
