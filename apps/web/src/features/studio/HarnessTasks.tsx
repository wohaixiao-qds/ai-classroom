import { harnessStatusLabel } from "./harnessStatus";
import { ArrowUpRight, BookOpen, FileCheck2, ListChecks, Play, Plus, RefreshCw, ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { CostDecisionPanel, CostScopePanel } from "../../components/CostPanel";
import type { CostDecision } from "../../lib/costRequest";
import { formatDuration } from "../../lib/formatDuration";
import { SectionHeader } from "../../components/SectionHeader";
import { FocusRegion, useFocusWorkspace } from "../../components/FocusWorkspace";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../../components/ui/dialog";
import { Input } from "../../components/ui/input";
import { Textarea } from "../../components/ui/textarea";
import type { components } from "../../types/api.gen";
import { CurriculumResearch } from "./CurriculumResearch";
import { HarnessContractDialog, HarnessContractView } from "./HarnessContractDialog";
import { HarnessPreview } from "./HarnessPreview";
import { OutlineStages } from "./OutlineStages";
import { SystemOutline } from "./SystemOutline";
import { harnessErrorMessage, HarnessRequestError, harnessRequest, jsonRequest } from "./harnessRequest";
import { learnerNextStep } from "./learnerNextStep";
import { outlineFieldLabel, outlineMetadataText } from "./outlineText";

type Summary = components["schemas"]["HarnessTaskSummary"];
type Detail = components["schemas"]["HarnessTaskDetail"];
type Result = components["schemas"]["HarnessOperationResult"];
type Preview = components["schemas"]["HarnessPreviewView"];
type OutlinePreview = components["schemas"]["SystemOutlinePreviewView"];
type Plan = components["schemas"]["HarnessRecoveryPlan"];
type CreateConfirmation = Omit<components["schemas"]["HarnessTaskCreate"], "project_key">;
type RevisionConfirmation = Omit<components["schemas"]["HarnessRevisionRequest"], "plan">;

const WORK: Record<string, string> = { research: "整理资料", plan: "安排课程", section: "撰写课程内容", review: "检查内容", final_review: "检查整课", publication_preview: "最终预览" };
const WORK_STATUS: Record<string, string> = { pending: "还没开始", running: "正在进行", candidate_saved: "内容已保存", awaiting_review: "正在等待检查", accepted: "检查通过", needs_revision: "需要修改", retry_wait: "等待继续", blocked: "遇到问题", invalidated: "内容已更新" };
const DECISION: Record<string, string> = { reuse: "沿用已完成内容", review_only: "补充检查", revise: "撰写或修改内容", blocked: "暂时无法继续", inspect: "先核对完整性" };
const REASON_CATEGORY: Record<string, string> = { content: "内容进展", "cost/resource": "成本与资源", "gate/dependency": "审核与依赖", "execution/protocol": "执行与协议" };
const STAGES = [
  { label: "整理资料", kinds: ["research"] }, { label: "安排课程", kinds: ["plan"] },
  { label: "撰写内容", kinds: ["section"] }, { label: "检查整课", kinds: ["review", "final_review"] },
  { label: "最终预览", kinds: ["publication_preview"] },
];
const seconds = (value: number | null) => value == null ? "未声明" : formatDuration(value);
const requestPath = (taskId: string, suffix = "") => `/api/v1/harness/tasks/${encodeURIComponent(taskId)}${suffix}`;
function taskStatusLabel(task: Summary) {
  if (task.artifact_type === "system_outline" && task.status === "awaiting_user") {
    if (task.outline_decision_status === "confirmed") return "学习计划已确认";
    if (task.outline_decision_status === "rejected") return "已提交修改意见";
  }
  return harnessStatusLabel(task.status);
}

function TaskResult({ children }: { children: ReactNode }) {
  return <FocusRegion id="outline" label="课程安排与进度" summary="准备进度、课程目录与学习要求">
    <section id="studio-current-task" tabIndex={-1} className="studio-result-panel" aria-label="当前任务的目录与进度">{children}</section>
  </FocusRegion>;
}

function TaskDetail({ taskId, onChanged, onDetail, focusRequested, onFocused }: { taskId: string; onChanged: () => void; onDetail: (detail: Detail | null) => void; focusRequested: boolean; onFocused: (taskId: string) => void }) {
  const { active, enter } = useFocusWorkspace();
  const reviewing = active?.id === "outline" && active.title === "课程计划审阅";
  const [detail, setDetail] = useState<Detail | null>(null);
  const [costDecision, setCostDecision] = useState<CostDecision | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [retry, setRetry] = useState<{ suffix: string; body: unknown } | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [outlineDecision, setOutlineDecision] = useState<OutlinePreview | null>(null);
  const [outlineDecisionType, setOutlineDecisionType] = useState<"confirmed" | "rejected">("confirmed");
  const [outlineDecidedBy, setOutlineDecidedBy] = useState("");
  const [outlineDecisionReason, setOutlineDecisionReason] = useState("");
  const [outlineFeedbackNode, setOutlineFeedbackNode] = useState("");
  const [outlineFeedbackRequirement, setOutlineFeedbackRequirement] = useState("");
  const [outlineFeedbackField, setOutlineFeedbackField] = useState("overview");
  const [outlineFeedbackInstruction, setOutlineFeedbackInstruction] = useState("");
  const [outlineDecisionError, setOutlineDecisionError] = useState("");
  const [supplementConditions, setSupplementConditions] = useState("");
  const [supplementAddedBy, setSupplementAddedBy] = useState("");
  const [revisionPlan, setRevisionPlan] = useState<Plan | null>(null);
  const [operation, setOperation] = useState<{ kind: "new_budget" | "cancel" | "reconcile"; snapshot: Detail } | null>(null);
  const [operationError, setOperationError] = useState("");
  const [increment, setIncrement] = useState("");
  const [authorizedBy, setAuthorizedBy] = useState("");
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const inFlight = useRef(false);
  const reading = useRef(false);
  const requestIds = useRef(new Map<string, string>());

  const load = useCallback(async (signal?: AbortSignal) => {
    if (inFlight.current || reading.current || signal?.aborted) return;
    reading.current = true;
    try {
      const value = await harnessRequest<Detail>(requestPath(taskId), { signal });
      if (!signal?.aborted) { setDetail(value); setLoadError(""); }
    } catch (cause) { if (!signal?.aborted) setLoadError(harnessErrorMessage(cause)); }
    finally { reading.current = false; if (!signal?.aborted) setLoading(false); }
  }, [taskId]);
  useEffect(() => {
    const controller = new AbortController();
    queueMicrotask(() => { if (!controller.signal.aborted) void load(controller.signal); });
    const timer = window.setInterval(() => {
      if (!document.hidden) void load(controller.signal);
    }, 5000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [load]);
  useEffect(() => onDetail(detail), [detail, onDetail]);
  useEffect(() => {
    if (!focusRequested || loading || (detail ? detail.task.task_id !== taskId : !loadError)) return;
    const frame = requestAnimationFrame(() => {
      const overview = document.getElementById("studio-current-task");
      if (!overview) return;
      overview.focus({ preventScroll: true });
      overview.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth", block: "start" });
      onFocused(taskId);
    });
    return () => cancelAnimationFrame(frame);
  }, [detail, focusRequested, loadError, loading, onFocused, taskId]);

  function keyFor(body: unknown) {
    const signature = JSON.stringify(body);
    let key = requestIds.current.get(signature);
    if (!key) { key = crypto.randomUUID(); requestIds.current.set(signature, key); }
    return key;
  }

  async function perform(suffix: string, body: unknown): Promise<Result> {
    if (inFlight.current) throw new Error("上一项操作仍在提交，请等待结果。");
    inFlight.current = true; setBusy(suffix); setError(""); setNotice(""); setOperationError(""); setCostDecision(null);
    try {
      const result = await harnessRequest<Result>(requestPath(taskId, suffix), jsonRequest(body));
      setNotice(result.note); setRetry(null);
      return result;
    } catch (cause) {
      setError(harnessErrorMessage(cause));
      if (cause instanceof HarnessRequestError) setCostDecision(cause.costDecision);
      if (!(cause instanceof HarnessRequestError) || cause.status >= 500) setRetry({ suffix, body });
      else setRetry(null);
      throw cause;
    } finally {
      inFlight.current = false; setBusy(null);
      void load(); onChanged();
    }
  }

  function openOperation(kind: "new_budget" | "cancel" | "reconcile", snapshot: Detail) {
    setIncrement(""); setAuthorizedBy(""); setReason(""); setConfirmed(false); setOperationError("");
    setOperation({ kind, snapshot });
  }

  async function submitOperation() {
    if (!operation) return;
    const snapshot = operation.snapshot;
    try {
      if (operation.kind === "new_budget") {
        const delta = Number(increment);
        if (!Number.isSafeInteger(delta) || delta <= 0 || !authorizedBy.trim() || !reason.trim() || !confirmed) return;
        const body = { plan: snapshot.plan, active_time_increment_seconds: delta, authorized_by: authorizedBy.trim(), reason: reason.trim(), confirmed: true as const };
        const request: components["schemas"]["HarnessBudgetRequest"] = { ...body, idempotency_key: keyFor(body) };
        await perform("/new-budget", request);
      } else if (operation.kind === "cancel") {
        const request: components["schemas"]["HarnessCancelRequest"] = { expected_revision_id: snapshot.task.revision_id, expected_owner_epoch: snapshot.plan.expected_owner_epoch };
        await perform("/cancel", request);
      } else if (snapshot.reconcile_attempt) {
        await perform("/reconcile", snapshot.reconcile_attempt);
      }
      setOperation(null);
    } catch (cause) { setOperationError(harnessErrorMessage(cause)); }
  }

  async function createRevision(confirmation: RevisionConfirmation) {
    if (!revisionPlan) return;
    const request: components["schemas"]["HarnessRevisionRequest"] = { ...confirmation, plan: revisionPlan };
    await perform("/new-revision", request);
    setRevisionPlan(null);
  }

  async function applyOutlineProvenance() {
    const provenance = detail?.outline_provenance;
    if (!provenance?.can_apply || !provenance.proposal_hash || inFlight.current) return;
    const body = {
      expected_revision_id: provenance.expected_revision_id,
      expected_owner_epoch: provenance.expected_owner_epoch,
      expected_policy_hash: provenance.expected_policy_hash,
      proposal_hash: provenance.proposal_hash,
      authorized_by: "用户授权O5来源归属纠正（沿原消息证据）",
    };
    inFlight.current = true; setBusy("outline-provenance"); setError(""); setNotice("");
    try {
      await harnessRequest<components["schemas"]["OutlineProvenanceResult"]>(
        requestPath(taskId, "/outline-provenance-corrections"),
        jsonRequest({ ...body, idempotency_key: keyFor(body) }),
      );
      setNotice("学习需求的来源已核对并记录。之前的版本和你的确认仍然保留，可以继续整理课程计划。");
    } catch (cause) { setError(harnessErrorMessage(cause)); }
    finally { inFlight.current = false; setBusy(null); void load(); onChanged(); }
  }

  async function addOutlineSupplement() {
    const feedback = detail?.outline_repair_feedback;
    if (!feedback?.can_append || inFlight.current) return;
    const body = {
      expected_revision_id: feedback.expected_revision_id,
      expected_owner_epoch: feedback.expected_owner_epoch,
      decision_id: feedback.decision_id,
      expected_candidate_hash: feedback.candidate_hash,
      expected_policy_hash: feedback.expected_policy_hash,
      added_by: supplementAddedBy.trim(),
      conditions: supplementConditions.split("\n").map((line) => line.trim()).filter(Boolean),
    };
    inFlight.current = true; setBusy("outline-supplement"); setError(""); setNotice("");
    try {
      await harnessRequest<components["schemas"]["SystemOutlineFeedbackSupplementResult"]>(
        requestPath(taskId, "/outline-feedback-supplements"),
        jsonRequest({ ...body, idempotency_key: keyFor(body) }),
      );
      setNotice("补充要求已加入本次修改。之前的决定和记录仍然保留。");
      setSupplementConditions(""); setSupplementAddedBy("");
    } catch (cause) { setError(harnessErrorMessage(cause)); }
    finally { inFlight.current = false; setBusy(null); void load(); onChanged(); }
  }

  if (loading) return <TaskResult><p role="status" className="py-8 text-sm text-muted-foreground">正在读取课程准备进度…</p></TaskResult>;
  if (!detail) return <TaskResult><div className="space-y-3 py-8"><div role="alert" className="space-y-1 text-sm text-destructive"><p>暂时无法读取课程准备进度。请重试；如果问题仍在，请展开技术详情。</p><details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：查看读取错误</summary><p className="break-words">{loadError}</p></details></div><Button variant="outline" className="min-h-11" onClick={() => void load()}>重新读取进度</Button></div></TaskResult>;
  const { task, resources } = detail;
  const costControlled = resources.authority === "cost_accounts";
  const controlledPause = task.status === "awaiting_user" && detail.stop_code === "first_section_accepted_pause";
  const has = (capability: Detail["capabilities"][number]) => detail.capabilities.includes(capability);
  const budgetValid = Number.isSafeInteger(Number(increment)) && Number(increment) > 0 && authorizedBy.trim() && reason.trim() && confirmed;
  const outlinePreview = detail.system_outline_preview;
  const outlineCandidate = detail.outline_candidate;
  const outline = outlineCandidate?.outline;
  const courseNodeCount = outline?.nodes.filter((node) => node.role === "course").length ?? 0;
  const mapping = detail.outline_contract_mapping;
  const mappedCourseCount = mapping?.contracts?.filter((item) => item.contract && !item.field_errors?.length).length ?? 0;
  const mappingNeedsReviewCount = mapping?.contracts?.filter((item) => !item.contract || Boolean(item.field_errors?.length)).length;
  const reviewSummary = outlineCandidate?.status === "system_review_passed" || outlineCandidate?.status === "confirmed"
    ? "系统已初步检查课程顺序、学习目标和资料，请你再通读一遍"
    : outlineCandidate?.status === "reviewing" ? "正在初步检查课程安排"
      : outlineCandidate?.status === "needs_revision" ? `有 ${outlineCandidate.findings.length} 处需要修改课程安排`
        : "还没有初步检查结果";
  const mappingSummary = mapping?.status === "complete" && courseNodeCount > 0
    ? `${mappedCourseCount} 门课程的学习目标和练习安排已准备好${mappedCourseCount < courseNodeCount ? `，另有 ${courseNodeCount - mappedCourseCount} 门还需补充` : ""}`
    : mappingNeedsReviewCount
      ? `还有 ${mappingNeedsReviewCount} 门课程的学习目标需要补充或检查`
      : mapping?.issues?.length
        ? "部分课程的学习目标还需要补充或检查"
      : "各课的学习目标还在整理中";
  const decisionSummary = outlinePreview?.status === "ready" ? "读完整份课程计划后，再决定是否采用"
    : outlinePreview?.status === "confirmed" ? "你已确认这份计划；可以继续核对第一课"
      : "上一版已退回，修改后还要请你再看一次";
  const decisionTime = outlinePreview?.decided_at
    ? new Date(outlinePreview.decided_at).toLocaleString("zh-CN", {
      timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    }) : "时间未记录";
  const decisionRecord = outlinePreview && outlinePreview.status !== "ready"
    ? <p className="text-sm text-muted-foreground">{outlinePreview.status === "confirmed" ? "已确认" : "已提出修改意见"} · {outlinePreview.decided_by ?? "未填写姓名"} · {decisionTime}（北京时间） · 说明：{outlinePreview.decision_reason ?? "未填写"}</p>
    : null;
  const feedbackOutline = detail.outline_candidate?.outline;
  const feedbackTarget = outlineFeedbackNode
    ? feedbackOutline?.nodes.find((node) => node.id === outlineFeedbackNode) : feedbackOutline;
  const feedbackFields = Object.keys(feedbackTarget ?? {}).filter((field) => field !== "id" && field !== "nodes");
  const feedbackRequirements = outlineFeedbackNode && feedbackTarget && "requirement_ids" in feedbackTarget
    ? feedbackTarget.requirement_ids : [...new Set(feedbackOutline?.nodes.flatMap((node) => node.requirement_ids) ?? [])];
  const openOutlineDecision = (decision: "confirmed" | "rejected") => {
    if (!outlinePreview) return;
    setOutlineDecisionType(decision); setOutlineDecidedBy(""); setOutlineDecisionReason("");
    setOutlineFeedbackNode(""); setOutlineFeedbackRequirement(""); setOutlineFeedbackField("overview");
    setOutlineFeedbackInstruction(""); setOutlineDecisionError(""); setOutlineDecision(outlinePreview);
  };
  const submitOutlineDecision = async () => {
    if (inFlight.current || !outlineDecision || !outlineDecidedBy.trim() || !outlineDecisionReason.trim()
      || (outlineDecisionType === "rejected" && !outlineFeedbackInstruction.trim())) return;
    const body = {
      expected_revision_id: outlineDecision.revision_id,
      expected_owner_epoch: outlineDecision.owner_epoch,
      expected_preview_hash: outlineDecision.preview_hash,
      decided_by: outlineDecidedBy.trim(),
      decision: outlineDecisionType,
      reason: outlineDecisionReason.trim(),
      feedback: outlineDecisionType === "rejected" ? {
        node_id: outlineFeedbackNode || null, requirement_id: outlineFeedbackRequirement || null,
        field: outlineFeedbackField, responsible_work_key: "outline_compose" as const,
        instruction: outlineFeedbackInstruction.trim(),
      } : null,
    } as const;
    const request: components["schemas"]["SystemOutlinePreviewDecision"] = { ...body, idempotency_key: keyFor(body) };
    inFlight.current = true; setBusy("/outline-preview-decision"); setError(""); setOutlineDecisionError("");
    try {
      const result = await harnessRequest<components["schemas"]["SystemOutlinePreviewDecisionResult"]>(
        requestPath(taskId, "/outline-preview-decision"), jsonRequest(request));
      setNotice(result.status === "confirmed" ? "已保存你对这份课程计划的确认；课程正文尚未生成。" : "已保存你的修改意见；修改完成后会重新检查，再请你审阅。");
      setOutlineDecision(null);
      inFlight.current = false; await load(); onChanged();
    } catch (cause) { setOutlineDecisionError(harnessErrorMessage(cause)); }
    finally { inFlight.current = false; setBusy(null); }
  };
  return <div className="studio-task-detail">
    <TaskResult>
      <div className="studio-result-heading"><div><h2>{task.artifact_type === "system_outline" ? "课程计划" : "课程准备进度"}</h2>{task.artifact_type !== "system_outline" && <p className="mt-1 text-sm text-muted-foreground [overflow-wrap:anywhere]">{task.goal}</p>}</div><div className="studio-result-actions">
      <Badge variant={task.status === "delivered" ? "success" : task.status === "blocked" || task.status === "failed" ? "warning" : "secondary"}>第 {task.revision_no} 版</Badge>
      {task.artifact_type === "system_outline" && outlinePreview && <Button type="button" variant="ghost" onClick={(event) => enter("outline", "课程计划审阅", event.currentTarget)}>{outlinePreview.status === "ready" ? "查看并决定是否采用" : outlinePreview.status === "confirmed" ? "查看确认情况" : "查看修改记录"}<ArrowUpRight size={15} aria-hidden="true" /></Button>}
    </div>
    </div>
    {task.artifact_type === "system_outline" && <div hidden={active === null}><OutlineStages detail={detail} /></div>}
    {task.artifact_type === "system_outline" && outlinePreview && <section hidden={!reviewing} aria-label="课程计划审阅确认" className="studio-review-detail mb-5 space-y-3 rounded-xl border border-primary/30 bg-primary/5 p-4">
      <Button type="button" variant="ghost" onClick={() => enter("outline", "课程安排与进度")}>查看完整课程目录</Button>
      <div className="flex flex-wrap items-start justify-between gap-3"><div><h3 className="flex items-center gap-2 text-base font-semibold"><ShieldCheck size={17} aria-hidden="true" />请看看这份课程计划</h3><p className="mt-1 text-sm leading-6 text-muted-foreground">{outlinePreview.status === "rejected" ? "你已退回上一版并留下意见。修改后的计划会重新检查，再请你审阅。" : outlinePreview.status === "confirmed" ? "你已确认这份计划。下一步可以查看第一课的学习安排；其他课程还没有开始准备。" : "自动检查已完成，重点核对了课程顺序、每课目标和资料依据。请通读后再决定是否采用；确认计划不会发布课程，也不会自动生成正文。"}</p></div><Badge variant={outlinePreview.status === "ready" ? "secondary" : outlinePreview.status === "confirmed" ? "success" : "warning"}>{outlinePreview.status === "ready" ? "等你查看" : outlinePreview.status === "confirmed" ? "计划已确认" : "需要修改"}</Badge></div>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="min-w-0 rounded-lg border border-border bg-background p-3"><p className="text-xs text-muted-foreground">这份课程计划</p><p className="mt-1 font-medium [overflow-wrap:anywhere]">{detail.outline_intent?.topic ?? outlinePreview.title}</p>{outline?.version_conditions.length ? <p className="mt-1 text-sm text-muted-foreground">适用范围：{outline.version_conditions.map(outlineMetadataText).join("；")}</p> : null}</div>
        <div className="rounded-lg border border-border bg-background p-3"><p className="text-xs text-muted-foreground">系统初步检查</p><p className="mt-1 font-medium">{reviewSummary}</p></div>
        <div className="rounded-lg border border-border bg-background p-3"><p className="text-xs text-muted-foreground">每课的学习安排</p><p className="mt-1 font-medium">{mappingSummary}</p><p className="mt-1 text-sm text-muted-foreground">展开课程目录，可查看每课目标、练习和参考资料。</p></div>
        <div className="rounded-lg border border-border bg-background p-3"><p className="text-xs text-muted-foreground">当前进度</p><p className="mt-1 font-medium">{decisionSummary}</p></div>
      </div>
      <details className="min-w-0 rounded-lg border border-border bg-background px-3">
        <summary className="min-h-11 cursor-pointer content-center text-sm font-medium">技术详情：课程版本校验信息</summary>
        <dl className="grid min-w-0 gap-x-4 gap-y-2 pb-3 text-xs text-muted-foreground sm:grid-cols-2">
          <div><dt>大纲内容校验值</dt><dd className="break-all font-mono">{outlinePreview.outline_hash}</dd></div>
          <div><dt>独立审查记录校验值</dt><dd className="break-all font-mono">{outlinePreview.review_report_hash}</dd></div>
          <div><dt>课程要求映射校验值</dt><dd className="break-all font-mono">{outlinePreview.contract_mapping_hash}</dd></div>
          <div><dt>本次审阅版本校验值</dt><dd className="break-all font-mono">{outlinePreview.preview_hash}</dd></div>
          <div><dt>候选内容校验值</dt><dd className="break-all font-mono">{outlinePreview.candidate_hash}</dd></div>
          <div><dt>任务 / 版本 / 并发标记</dt><dd className="break-all font-mono">{outlinePreview.task_id} / {outlinePreview.revision_id} / {outlinePreview.owner_epoch}</dd></div>
        </dl>
      </details>
      {outlinePreview.status === "ready" && <div className="flex flex-wrap gap-2"><Button className="min-h-11" disabled={busy !== null || !has("outline_decision")} onClick={() => openOutlineDecision("confirmed")}>确认采用这份课程安排</Button><Button variant="outline" className="min-h-11" disabled={busy !== null || !has("outline_decision")} onClick={() => openOutlineDecision("rejected")}>提出修改意见</Button></div>}
      {decisionRecord}
    </section>}
    {detail.outline_repair_feedback && <section aria-label="本版修改记录" className="mb-4 space-y-3 rounded-xl border border-border p-4 text-sm">
      <h3 className="font-semibold">这份计划的修改记录</h3>
      <p>上一版为什么需要修改：{detail.outline_repair_feedback.reason}</p>
      <p>你提出的修改意见：{detail.outline_repair_feedback.feedback.instruction}</p>
      <p className="text-muted-foreground">之前的决定和补充要求都会保留。补充要求提交后不能再改，也不会改变原来的学习目标或已整理资料。</p>
      {detail.outline_repair_feedback.supplements.map((record) => <div key={record.supplement_id} className="space-y-2 rounded-lg bg-muted/50 p-3">
        <p>补充人：{record.added_by} · {new Date(record.created_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false })}（北京时间）</p>
        <ol className="list-decimal space-y-1 pl-5">{record.conditions.map((condition, index) => <li key={index}>{condition}</li>)}</ol>
      </div>)}
      {detail.outline_repair_feedback.can_append && <div className="space-y-2">
        <p>开始修改前，还可以补充本次需要满足的要求。提交后不能再改。</p>
        <label className="block space-y-1"><span>还需要满足哪些要求？（每行一条）</span><Textarea value={supplementConditions} onChange={(event) => setSupplementConditions(event.target.value)} /></label>
        <label className="block space-y-1"><span>提交人</span><Input value={supplementAddedBy} onChange={(event) => setSupplementAddedBy(event.target.value)} /></label>
        <Button className="min-h-11" disabled={busy !== null || !supplementConditions.trim() || !supplementAddedBy.trim()} onClick={() => void addOutlineSupplement()}>保存补充要求</Button>
      </div>}
    </section>}
    {detail.outline_provenance && <details aria-label="学习计划来源说明" className="rounded-xl border border-border px-4 text-sm [overflow-wrap:anywhere]">
      <summary className="min-h-11 cursor-pointer content-center font-medium">这份计划参考了哪些信息？</summary>
      <section className="space-y-3 pb-4">
        <p>原始对话和你的确认都已保留。下面会说明哪些学习内容采纳了学习助手的建议；还没有说明的基础和设备情况，会显示为“还不确定”。</p>
        {detail.outline_provenance.changes.map((change) => <div key={change.field} className="space-y-2">
          <p className="font-medium">{change.field === "included" ? "本次学习内容" : "相关学习信息"}：根据你确认的对话，采用了学习助手提出的内容</p>
          <p>{Array.isArray(change.value) ? change.value.join("；") : String(change.value)}</p>
          <details><summary className="min-h-11 cursor-pointer">查看原始对话</summary>
            <p className="whitespace-pre-wrap">{change.message_text}</p>
            <details><summary className="min-h-11 cursor-pointer">技术详情：消息编号与来源校验</summary><p>消息编号：{change.message_id} · 响应校验值：{change.response_hash}</p><pre className="whitespace-pre-wrap">{JSON.stringify({ original: change.old_sources, effective: change.new_sources }, null, 2)}</pre></details>
          </details>
        </div>)}
        {detail.outline_provenance.record && <details><summary className="min-h-11 cursor-pointer">技术详情：本次修改的记录</summary><pre className="whitespace-pre-wrap">{JSON.stringify(detail.outline_provenance.record, null, 2)}</pre></details>}
        {detail.outline_provenance.issue && <div role="status" className="space-y-1"><p>这部分来源还在核对中。</p><details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：查看核对信息</summary><p className="break-words">{detail.outline_provenance.issue}</p></details></div>}
        {detail.outline_provenance.can_apply && <Button className="min-h-11" disabled={busy !== null} onClick={() => void applyOutlineProvenance()}>按原对话核对并保存</Button>}
      </section>
    </details>}
    {detail.outline_candidate && <SystemOutline view={detail.outline_candidate}
      contractMapping={detail.outline_contract_mapping} decisionStatus={outlinePreview?.status} displayTitle={detail.outline_intent?.topic} />}
    {detail.outline_candidate_error && <div role="alert" className="text-sm text-destructive">
      <p>课程安排还没有准备好，请看下面的准备进度。</p>
      <details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer">查看准备原因</summary><p className="break-words">{detail.outline_candidate_error}</p></details>
    </div>}
    {task.artifact_type === "system_outline" && !detail.outline_candidate && <div className="studio-result-empty"><ListChecks size={28} aria-hidden="true" /><h3>正在整理课程安排</h3><p>课程计划准备好后会显示在这里。展开任一课程，可查看学习目标、内容范围和参考资料。</p></div>}
    {task.artifact_type !== "system_outline" && <div className="grid min-w-0 gap-3 sm:grid-cols-2">
      <div className="min-w-0 space-y-2 rounded-xl border border-border p-4"><h4 className="text-sm font-medium">本次课程准备</h4><p className="text-sm text-muted-foreground">{task.active_revision_id === task.revision_id ? "这版课程已确认，可以开始阅读。" : controlledPause ? "第一节已检查并保存，按开始前约定暂停；你可以查看结果后决定是否继续。" : task.status === "awaiting_user" ? "这版课程已退回；可以查看原意见，或建立新版本。" : detail.preview ? "课程内容已经检查通过，等待你决定是否采用。" : "详细准备进度见下方。"}</p>{has("preview") && detail.preview && <Button className="min-h-11" disabled={busy !== null} onClick={() => setPreview(detail.preview)}><FileCheck2 size={16} />预览并决定是否采用</Button>}</div>
      <div className="min-w-0 space-y-2 rounded-xl border border-border p-4"><h4 className="text-sm font-medium">当前可阅读的课程</h4>{task.active_revision_id ? <><p className="text-sm text-muted-foreground">{task.active_revision_id === task.revision_id ? "你已确认使用这版课程。" : "准备新版本期间，原来确认的课程仍可继续阅读。"}</p><Button variant="outline" className="min-h-11" asChild><Link to={`/read/${encodeURIComponent(task.active_revision_id)}`}><BookOpen size={16} />打开课程阅读</Link></Button></> : <p className="text-sm text-muted-foreground">还没有确认可阅读的课程；保存草稿不会自动发布。</p>}</div>
    </div>}

    {task.artifact_type !== "system_outline" && <section aria-label="课程准备进度" className="space-y-3"><h4 className="text-sm font-medium">课程准备进度</h4><ol className="grid min-w-0 grid-cols-2 gap-2 sm:grid-cols-5">{STAGES.map((stage) => {
      const items = detail.work_items.filter((item) => stage.kinds.includes(item.kind));
      const accepted = items.filter((item) => item.status === "accepted").length;
      return <li key={stage.label} className="min-w-0 rounded-lg border border-border p-3"><p className="text-sm font-medium">{stage.label}</p><p className="mt-1 text-sm text-muted-foreground">{items.length ? `已通过检查 ${accepted} 项，共 ${items.length} 项` : "还没开始"}</p>{items.some((item) => item.status === "running") && <p className="mt-1 text-xs text-primary">正在进行</p>}</li>;
    })}</ol></section>}
    </TaskResult>

    <section id="studio-run-records" className="studio-run-records space-y-5" aria-label="当前任务运行记录与操作">
    <div className="studio-record-heading"><h2>下一步和课程准备情况</h2><span className="text-sm text-muted-foreground tabular-nums">第 {task.revision_no} 版</span></div>
    <section aria-label="当前状态与下一步" className="space-y-3 rounded-xl border border-primary/30 bg-primary/5 p-4">
      <h3 className="text-base font-semibold">接下来可以做什么</h3>
      <p className="whitespace-pre-wrap text-sm leading-relaxed [overflow-wrap:anywhere]">{learnerNextStep(detail)}</p>
      <div className="flex flex-wrap gap-2">
        {has("continue") && <Button className="min-h-11" disabled={busy !== null} onClick={() => {
          const body = { plan: detail.plan };
          const request: components["schemas"]["HarnessPlanRequest"] = { ...body, idempotency_key: keyFor(body) };
          void perform("/continue", request).catch(() => undefined);
        }}><Play size={16} />{busy === "/continue" ? "正在继续…" : "继续生成"}</Button>}
        {has("new_budget") && !costControlled && <Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => openOperation("new_budget", detail)}>追加可用时间</Button>}
        {has("new_revision") && <Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => setRevisionPlan(detail.plan)}>建立新的学习计划版本</Button>}
        {has("reconcile") && detail.reconcile_attempt && <Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => openOperation("reconcile", detail)}>检查上次运行结果</Button>}
        {has("cancel") && <Button variant="destructive" className="min-h-11" disabled={busy !== null} onClick={() => openOperation("cancel", detail)}>取消当前任务</Button>}
        <Button variant="ghost" className="min-h-11" disabled={busy !== null} onClick={() => void load()}><RefreshCw size={16} />刷新进度</Button>
      </div>
      <p className="text-xs text-muted-foreground">点击开始或继续后，会先检查可用资源。刷新只更新进度，不会重新开始课程准备。</p>
    </section>
    {task.artifact_type === "system_outline" && <details className="studio-record-disclosure text-sm"><summary className="min-h-11 cursor-pointer font-medium">本次学习范围与准备约定</summary><section aria-label="本次学习范围与准备约定" className="space-y-3 pt-3">
      <h4 className="font-medium">你希望学习的内容</h4>
      {detail.outline_intent && <><p><span className="text-muted-foreground">主题：</span>{detail.outline_intent.topic}</p><p><span className="text-muted-foreground">已有基础：</span>{detail.outline_intent.audience_background || "尚未说明"}</p><p><span className="text-muted-foreground">这次想学：</span>{detail.outline_intent.included.join("；")}</p><p><span className="text-muted-foreground">暂不涉及：</span>{(detail.outline_intent.excluded ?? []).join("；") || "没有特别排除的内容"}</p><p><span className="text-muted-foreground">关注的版本和设备：</span>{[...(detail.outline_intent.technical_versions ?? []), ...(detail.outline_intent.environment_conditions ?? [])].join("；") || "没有特别限定"}</p></>}
      <p className="text-muted-foreground">{costControlled ? "资源用量会按上方的任务设置记录。打开这段说明不会增加资源。" : <>本次课程共用一份资源上限：最多 {seconds(resources.task_authorized_seconds)} 和 {resources.attempt_limit ?? "尚未设定"} 次 AI 请求，不会为每个阶段重复计算。</>}</p>
    </section></details>}
    {detail.curriculum_research && <details className="studio-record-disclosure"><summary className="min-h-11 cursor-pointer text-sm font-medium">课程资料整理记录</summary><CurriculumResearch taskId={task.task_id} research={detail.curriculum_research} /></details>}
    {detail.curriculum_research_error && <div role="alert" className="space-y-1 text-sm text-destructive"><p>课程资料暂时无法读取，请查看准备进度和问题说明。</p><details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：查看读取错误</summary><p className="break-words">{detail.curriculum_research_error}</p></details></div>}

    {detail.execution_policy && <details className="min-w-0 rounded-xl border border-border p-4 text-sm [overflow-wrap:anywhere]">
      <summary className="min-h-11 cursor-pointer content-center font-medium">资料范围与运行说明</summary>
      <section aria-label="资料范围与运行说明" className="space-y-2 pt-2">
        {detail.execution_policy.sources && <>
          <p>本次只会使用已经保存的资料，不会联网补充新来源。你可以在上方查看资料内容和待核实之处。</p>
          <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：资料包位置与校验值</summary><p className="break-all font-mono">{detail.execution_policy.sources.bundle_ref}</p><p className="break-all font-mono">SHA-256：{detail.execution_policy.sources.bundle_sha256}</p><p>规则版本：{detail.execution_policy.version}</p></details>
        </>}
        {detail.execution_policy.pause_after_first_accepted_section && <p>{controlledPause ? "第一节内容已检查并保存，按开始前约定暂停。请先查看结果，再决定是否继续。" : "本次会在第一节内容检查并保存后暂停，等你查看并决定是否继续。"}</p>}
      </section>
    </details>}

    {task.artifact_type !== "system_outline" && detail.autonomy && !costControlled && <details className="space-y-2 rounded-xl border border-border p-4 text-sm">
      <summary className="min-h-11 cursor-pointer content-center font-medium">技术详情：自动继续规则</summary>
      <section aria-label="自动继续规则" className="space-y-2">
        <p>系统会在可用资源允许、且课程内容有实际进展时继续；到达上限后会暂停，并显示下一步。</p>
        <p className="text-muted-foreground">本任务预留了部分资源用于后续课程和整课检查；具体估计会随课程长度变化。</p>
        <details className="text-sm text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：运行规则记录</summary><p>规则版本：{detail.autonomy.policy_version}</p><p>本次可用上限：{seconds(resources.current_authorized_seconds)}；AI 请求 {resources.model_request_attempts}/{resources.attempt_limit ?? "未声明"}</p><p>课程安排调整 {detail.autonomy.plan_extensions} 次，逐节课程调整 {detail.autonomy.section_extensions} 次。</p>{detail.autonomy.reserve_estimated && <p>后续工作预留量使用了估算值；这里的单位不是 token 或现金。</p>}{detail.autonomy.last_decisions.map((decision) => <p key={decision} className="break-all">{decision}</p>)}</details>
      </section>
    </details>}

    {detail.research && <section aria-label="本次参考资料" className="min-w-0 space-y-3 rounded-xl border border-border p-4">
      <h4 className="text-sm font-medium">本次参考资料</h4>
      <p className="text-sm text-muted-foreground">目前整理了 {detail.research.sources.length} 份资料、{detail.research.points} 条要点。网页内容可能抓取不全；下方会标出需要核对的地方。</p>
      {detail.research.gaps.length > 0 && <div role="status" className="space-y-2 text-sm text-warning [overflow-wrap:anywhere]"><p>还有 {detail.research.gaps.length} 个资料问题需要留意，查看具体说明后再判断课程内容是否完整。</p><details><summary className="min-h-11 cursor-pointer">查看需要补充或核实的内容</summary><ul className="space-y-2">{detail.research.gaps.map((gap, index) => <li key={index}>{outlineMetadataText(gap)}</li>)}</ul></details></div>}
      <details><summary className="min-h-11 cursor-pointer content-center text-sm">查看资料和整理情况</summary>
        {detail.research.last_read && <details className="mt-2 text-sm [overflow-wrap:anywhere]"><summary className="min-h-11 cursor-pointer content-center">技术详情：最近一次资料读取</summary><p>{detail.research.last_read.instruction}</p><p className="text-xs text-muted-foreground">读取位置：{detail.research.last_read.offset}–{detail.research.last_read.end} / {detail.research.last_read.total} 字符{detail.research.last_read.query ? ` · 查找词“${detail.research.last_read.query}”` : ""}{detail.research.last_read.repeated ? " · 其中部分内容之前读过" : ""}</p></details>}
        <ul className="mt-2 space-y-3 text-sm">{detail.research.sources.map((source) => <li key={source.url} className="min-w-0 space-y-1 [overflow-wrap:anywhere]">
          <a href={source.url} target="_blank" rel="noreferrer" className="text-primary underline">{source.url}</a>
          <p className="text-muted-foreground">{source.characters.toLocaleString("zh-CN")} 字 · {source.capture_status === "complete" ? "网页内容已读取，是否完整还需核对" : source.capture_status === "truncated" ? "网页内容没有读完，可换一个来源" : "无法确认保存的网页内容是否完整"} · {source.has_saved_points ? "已整理出要点" : "还没有整理要点"}</p>
        </li>)}</ul>
      </details>
    </section>}

    <CostScopePanel scopeKey={`task:${task.task_id}`} view={detail.cost_view} runId={detail.plan.budget_run_id} onChanged={() => void load()} />
    <details className="rounded-xl border border-border p-3"><summary className="min-h-11 cursor-pointer text-sm font-medium">{resources.usage_unknown ? "部分用量还在核对中" : "查看本次资源使用情况"}</summary><section aria-label="资源使用情况" className="space-y-3 rounded-xl border border-border p-4"><h4 className="text-sm font-medium">本次资源使用情况</h4>{costControlled ? <p className="text-sm text-muted-foreground">资源上限和可用量请看上方的任务资源设置。</p> : <dl className="grid min-w-0 gap-4 sm:grid-cols-3"><div><dt className="text-sm text-muted-foreground">剩余可用时间</dt><dd className="mt-1 font-medium tabular-nums">{resources.balance_verified ? seconds(resources.remaining_active_seconds) : "余额待核对"}</dd></div><div><dt className="text-sm text-muted-foreground">本次已用 / 本次分配时间</dt><dd className="mt-1 text-sm tabular-nums">{seconds(resources.current_used_seconds)} / {seconds(resources.current_authorized_seconds)}</dd></div><div><dt className="text-sm text-muted-foreground">任务累计已用 / 累计分配时间</dt><dd className="mt-1 text-sm tabular-nums">{seconds(resources.task_used_seconds)} / {seconds(resources.task_authorized_seconds)}</dd></div></dl>}<details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：调用次数和资源预留</summary><p className="tabular-nums">逻辑调用 {resources.logical_calls} 次 · 底层请求 {resources.request_attempts} 次（含工具HTTP）{!costControlled && <> · 在途资源预留 {seconds(resources.reserved_active_seconds)}</>}</p>{!costControlled && <p>等待确认和排队不计入 AI 运行时间；{resources.attempt_limit !== null ? `本任务累计不超过 ${resources.attempt_limit} 次模型请求。` : "全程模型请求上限仍待核对。"}增加资源不会清除已发生的用量。</p>}</details>{resources.usage_unknown && <p role="status" className="text-sm text-warning">有些用量尚未核对，因此系统暂时保留相应资源；这不代表没有发生用量。</p>}</section></details>

    {notice && <p role="status" className="rounded-lg bg-primary/5 p-3 text-sm text-primary [overflow-wrap:anywhere]">{notice}</p>}
    {(loadError || error) && <div role="alert" className="space-y-2 text-sm text-destructive"><p>{loadError ? "暂时无法读取最新进度。请点击上方“刷新进度”后再继续。" : retry ? "这次操作还没有明确结果。请先查看上次运行状态，再决定是否重试。" : "暂时无法完成这次操作。请刷新进度后确认当前状态，再继续。"}</p><details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：查看原始错误</summary><p className="break-words">{error || loadError}</p></details></div>}
    <CostDecisionPanel decision={costDecision ?? detail.plan.cost?.decision} />
    {retry && <div className="space-y-1"><Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => void perform(retry.suffix, retry.body).catch(() => undefined)}>再试一次</Button><p className="text-xs text-muted-foreground">如果页面没有显示结果，请先刷新进度；仍不清楚时查看运行记录，再决定是否重试。</p></div>}
    <details className="min-w-0 rounded-xl border border-border p-4"><summary className="min-h-11 cursor-pointer content-center text-sm font-medium">完整学习目标与课程要求</summary><div className="mt-4"><HarnessContractView contract={detail.contract} /></div></details>
    <details className="min-w-0 rounded-xl border border-border p-4"><summary className="min-h-11 cursor-pointer content-center text-sm font-medium">查看各阶段的准备记录（{detail.work_items.length}）</summary><ul className="mt-3 space-y-3">{detail.work_items.map((item, index) => <li key={item.work_item_id} className="min-w-0 space-y-2 rounded-lg border border-border p-3 text-sm"><div className="flex flex-wrap items-center gap-2"><span className="font-medium">{WORK[item.kind] || "课程准备"} {index + 1}</span><Badge variant={item.status === "accepted" ? "success" : item.status === "blocked" ? "warning" : "secondary"}>{WORK_STATUS[item.status] || "状态待核对"}</Badge></div><p>{DECISION[item.decision] || "正在核对下一步"}</p>{item.reason_category && ["blocked", "inspect"].includes(item.decision) && <p className="text-sm text-warning">停止类别：{REASON_CATEGORY[item.reason_category] || item.reason_category}</p>}<details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：本阶段的来源说明</summary><p className="[overflow-wrap:anywhere]">{item.inherit_reason}</p><dl className="mt-2 space-y-1">{Object.entries(item.reason_sources).filter(([, value]) => value).map(([key, value]) => <div key={key}><dt>{key}</dt><dd className="break-all font-mono text-xs">{value}</dd></div>)}</dl></details><p className="text-muted-foreground">当前草稿：{item.candidate_hash ? "已保存" : "还没有"} · 系统检查通过的内容：{item.accepted_hash ? "有" : "没有"}</p>{item.stop_code && <details className="text-warning"><summary className="min-h-11 cursor-pointer">技术详情：暂停原因</summary><p className="break-all font-mono text-xs">{item.stop_code}</p></details>}<details><summary className="min-h-11 cursor-pointer content-center text-xs text-muted-foreground">技术详情：版本校验值</summary><p className="mt-1 break-all font-mono text-xs">当前草稿 SHA-256：{item.candidate_hash || "无"}</p><p className="mt-1 break-all font-mono text-xs">已采用内容 SHA-256：{item.accepted_hash || "无"}</p></details></li>)}</ul></details>
    <details className="min-w-0 text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：内部身份与资源授权记录</summary><dl className="space-y-2 font-mono"><div><dt>Task</dt><dd className="break-all">{task.task_id}</dd></div><div><dt>工作 Revision / 活动 Revision</dt><dd className="break-all">{task.revision_id} / {task.active_revision_id || "无"}</dd></div><div><dt>恢复计划 / owner epoch</dt><dd className="break-all">{detail.plan.plan_hash} / {detail.plan.expected_owner_epoch}</dd></div><div><dt>内部任务状态</dt><dd className="break-all">{task.status}</dd></div>{detail.stop_code && <div><dt>整体停止类别 / 停止代码</dt><dd className="break-all">{REASON_CATEGORY[detail.plan.reason_category || ""] || detail.plan.reason_category || "未分类"} / {detail.stop_code}</dd></div>}</dl><ul className="mt-3 space-y-2">{resources.budgets.map((budget) => <li key={budget.budget_run_id} className="[overflow-wrap:anywhere]">{budget.authority === "cost_accounts" ? "执行批次" : "授权"} {budget.ordinal} · {budget.status} · 已用 {seconds(budget.used_seconds)}{budget.authority === "cost_accounts" ? " · 额度由统一账户约束" : <> / 授权 {seconds(budget.authorized_seconds)}</>} · 未知执行 {budget.unknown_worker_attempts} 次</li>)}</ul></details>
    </section>

    {revisionPlan && <HarnessContractDialog mode="new_revision" initialContract={detail.contract} onClose={() => setRevisionPlan(null)} onSubmit={createRevision} />}
    {preview && <HarnessPreview taskId={taskId} preview={preview} onClose={() => setPreview(null)} onDecision={async (decision) => { await perform("/preview-decision", decision); setPreview(null); }} />}
    {outlineDecision && <Dialog open onOpenChange={(open) => { if (!open && busy === null) setOutlineDecision(null); }}>
      <DialogContent className="max-h-[85dvh] overflow-y-auto [&>button:last-child]:grid [&>button:last-child]:size-11 [&>button:last-child]:place-items-center [&>button:last-child]:top-2 [&>button:last-child]:right-2" onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }} onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}>
        <DialogHeader className="pr-10"><DialogTitle>{outlineDecisionType === "confirmed" ? "确认采用这份课程安排？" : "提出修改意见"}</DialogTitle><DialogDescription>{outlineDecisionType === "confirmed" ? "确认后会保存你对当前课程安排的选择；课程不会因此发布，正文也不会自动生成。" : "写清需要修改的部分。课程安排或资料内容修改后，会重新检查，再交由你审阅。"}</DialogDescription></DialogHeader>
        <div className="space-y-4">
          <label className="block space-y-2 text-sm">你的姓名或署名<Input className="min-h-11" maxLength={2000} readOnly={busy !== null} value={outlineDecidedBy} onChange={(event) => setOutlineDecidedBy(event.target.value)} /></label>
          <label className="block space-y-2 text-sm">{outlineDecisionType === "confirmed" ? "为什么采用这份课程安排？" : "为什么需要修改？"}<Textarea className="min-h-24" maxLength={2000} readOnly={busy !== null} value={outlineDecisionReason} onChange={(event) => setOutlineDecisionReason(event.target.value)} /></label>
          {outlineDecisionType === "rejected" && <>
            <label className="block space-y-2 text-sm">哪一课需要修改？<select className="min-h-11 w-full rounded-md border border-input bg-background px-3 text-sm" disabled={busy !== null} value={outlineFeedbackNode} onChange={(event) => { setOutlineFeedbackNode(event.target.value); setOutlineFeedbackRequirement(""); setOutlineFeedbackField(event.target.value ? "goal" : "overview"); }}><option value="">整份大纲</option>{feedbackOutline?.nodes.map((node) => <option key={node.id} value={node.id}>{node.title}</option>)}</select></label>
            <label className="block space-y-2 text-sm">需要修改哪一部分？<select className="min-h-11 w-full rounded-md border border-input bg-background px-3 text-sm" disabled={busy !== null} value={outlineFeedbackField} onChange={(event) => setOutlineFeedbackField(event.target.value)}>{feedbackFields.map((field) => <option key={field} value={field}>{outlineFieldLabel(field)}</option>)}</select></label>
            <label className="block space-y-2 text-sm">关联到哪个学习目标？（可选）<select className="min-h-11 w-full rounded-md border border-input bg-background px-3 text-sm" disabled={busy !== null} value={outlineFeedbackRequirement} onChange={(event) => setOutlineFeedbackRequirement(event.target.value)}><option value="">不指定学习目标</option>{feedbackRequirements.map((id) => <option key={id} value={id}>{detail.outline_intent?.outcomes.find((item) => item.id === id)?.action ?? id}</option>)}</select></label>
            <label className="block space-y-2 text-sm">请具体说明希望如何修改<Textarea className="min-h-24" maxLength={2000} readOnly={busy !== null} value={outlineFeedbackInstruction} onChange={(event) => setOutlineFeedbackInstruction(event.target.value)} /></label>
            <p className="text-sm text-muted-foreground">你的意见会退回课程规划；修改后将重新检查。原版本和这次决定会保留，提交意见不会立即开始生成。</p>
          </>}
          <p className="text-sm text-muted-foreground">提交前会重新核对当前大纲。如果页面显示的是旧内容，需要先刷新再提交。</p>
          <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">查看本次版本校验值</summary><p className="break-all font-mono">{outlineDecision.preview_hash}</p></details>
          {outlineDecisionError && <div role="alert" className="space-y-1 text-sm text-destructive"><p>暂时没有收到保存结果。请先刷新并查看课程计划状态，再决定是否重试。填写的内容目前仍在此窗口。</p><details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：查看原始错误</summary><p className="break-words">{outlineDecisionError}</p></details></div>}
        </div>
        <DialogFooter><Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => setOutlineDecision(null)}>返回大纲</Button><Button variant={outlineDecisionType === "rejected" ? "destructive" : "default"} className="min-h-11" disabled={busy !== null || !outlineDecidedBy.trim() || !outlineDecisionReason.trim() || (outlineDecisionType === "rejected" && !outlineFeedbackInstruction.trim())} onClick={() => void submitOutlineDecision()}>{busy ? "正在保存…" : outlineDecisionType === "confirmed" ? "确认采用" : "提交修改意见"}</Button></DialogFooter>
      </DialogContent>
    </Dialog>}
    {operation && <Dialog open onOpenChange={(open) => { if (!open && !busy) setOperation(null); }}>
      <DialogContent className="[&>button:last-child]:grid [&>button:last-child]:size-11 [&>button:last-child]:place-items-center [&>button:last-child]:top-2 [&>button:last-child]:right-2" onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }} onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}>
        <DialogHeader className="pr-10">
          <DialogTitle>{operation.kind === "new_budget" ? "增加可用时间" : operation.kind === "cancel" ? "取消当前课程准备？" : "检查上次运行结果"}</DialogTitle>
          <DialogDescription className="text-sm leading-relaxed">{operation.kind === "new_budget" ? "确认后会为这门课增加你填写的时间；之后还需要回到课程准备页面，单独点击继续。" : operation.kind === "cancel" ? "取消后会停止后续准备，并尝试停止正在运行的工作。已经保存的课程内容会保留；已经发出的 AI 请求可能仍会完成。" : "上次运行结果还没有确认。检查后会更新准备记录；如果仍可继续，你可以再单独选择继续。"}</DialogDescription>
        </DialogHeader>
        <details className="text-sm text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：本次操作的系统记录</summary><p>{operation.kind === "new_budget" ? "系统会保留已有用量和暂时无法核实的资源，并为增加的时间单独记录。" : operation.kind === "cancel" ? "系统会停止后续提交，并尝试停止已经核实身份的进程；停止信号不保证已发出的服务请求同时取消。" : "如果仍有未结束的运行记录，系统会暂缓核对和增加资源。"}</p></details>
        {operation.kind === "new_budget" && <div className="space-y-4">
          <p className="text-sm tabular-nums">这门课已使用：{seconds(operation.snapshot.resources.task_used_seconds)} / 可用上限 {seconds(operation.snapshot.resources.task_authorized_seconds)}</p>
          <label className="block space-y-2 text-sm">增加运行时间（秒）<Input type="number" className="min-h-11" min={1} step={1} value={increment} readOnly={busy !== null} onChange={(event) => { setIncrement(event.target.value); setConfirmed(false); }} /></label>
          <label className="block space-y-2 text-sm">授权人<Input className="min-h-11" value={authorizedBy} readOnly={busy !== null} maxLength={2000} onChange={(event) => { setAuthorizedBy(event.target.value); setConfirmed(false); }} /></label>
          <label className="block space-y-2 text-sm">增加时间的原因<Textarea value={reason} readOnly={busy !== null} maxLength={2000} onChange={(event) => { setReason(event.target.value); setConfirmed(false); }} /></label>
          <label className="flex min-h-11 cursor-pointer items-start gap-3 py-3 text-sm leading-relaxed"><input type="checkbox" className="mt-1 size-5 shrink-0 accent-primary" checked={confirmed} disabled={busy !== null} onChange={(event) => setConfirmed(event.target.checked)} /><span>我授权增加以上时间。已有用量会保留；学习目标和课程范围不会改变。</span></label>
        </div>}
        {operationError && <div role="alert" className="text-sm text-destructive"><p>暂时没有收到明确结果。请关闭此窗口并刷新进度，确认上次操作状态后再继续。</p><details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：查看原始错误</summary><p className="break-words">{operationError}</p></details></div>}
        <DialogFooter>
          <Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => setOperation(null)}>返回</Button>
          <Button variant={operation.kind === "cancel" ? "destructive" : "default"} className="min-h-11" disabled={busy !== null || (operation.kind === "new_budget" && !budgetValid)} onClick={() => void submitOperation()}>{busy ? "正在处理…" : operation.kind === "new_budget" ? "确认增加时间" : operation.kind === "cancel" ? "确认取消准备" : "检查运行状态"}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>}
  </div>;
}

export function HarnessTasks({ focusTaskId, intentPanel }: { focusTaskId?: string | null; intentPanel?: ReactNode }) {
  const { active } = useFocusWorkspace();
  const [tasks, setTasks] = useState<Summary[]>([]);
  const [progressDetail, setProgressDetail] = useState<Detail | null>(null);
  const [taskSearch, setTaskSearch] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const [pendingTaskFocus, setPendingTaskFocus] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const reading = useRef(false);
  const completeTaskFocus = useCallback((taskId: string) => {
    setPendingTaskFocus((current) => current === taskId ? null : current);
  }, []);
  const load = useCallback(async (signal?: AbortSignal) => {
    if (reading.current || signal?.aborted) return;
    reading.current = true;
    try {
      const values = await harnessRequest<Summary[]>("/api/v1/harness/tasks?limit=100", { signal });
      if (signal?.aborted) return;
      setTasks(values); setError("");
      setSelected((current) => current ?? values.find((task) => task.artifact_type === "system_outline")?.task_id ?? null);
    } catch (cause) { if (!signal?.aborted) setError(harnessErrorMessage(cause)); }
    finally { reading.current = false; if (!signal?.aborted) setLoading(false); }
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    queueMicrotask(() => { if (!controller.signal.aborted) void load(controller.signal); });
    const timer = window.setInterval(() => {
      if (!document.hidden) void load(controller.signal);
    }, 5000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [load]);
  useEffect(() => {
    if (!focusTaskId) return;
    const controller = new AbortController();
    queueMicrotask(() => {
      if (controller.signal.aborted) return;
      setSelected(focusTaskId);
      setPendingTaskFocus(focusTaskId);
      void load(controller.signal);
    });
    return () => controller.abort();
  }, [focusTaskId, load]);
  async function create(confirmation: CreateConfirmation, projectKey: string) {
    const request: components["schemas"]["HarnessTaskCreate"] = { ...confirmation, project_key: projectKey };
    const result = await harnessRequest<Result>("/api/v1/harness/tasks", jsonRequest(request));
    setNotice(result.note); setSelected(result.task_id); setCreateOpen(false); await load();
  }
  const normalizedSearch = taskSearch.trim().toLocaleLowerCase("zh-CN");
  const visibleTasks = tasks.filter((task) => !normalizedSearch || [
    task.task_id, task.goal, task.project_key,
  ].some((value) => value.toLocaleLowerCase("zh-CN").includes(normalizedSearch)));
  return <div className="studio-task-layout">
    <div className="studio-task-progress" hidden={active !== null || progressDetail?.task.task_id !== selected || progressDetail?.task.artifact_type !== "system_outline"}>
      {progressDetail && <OutlineStages detail={progressDetail} compact />}
    </div>
    {intentPanel}
    {selected ? <TaskDetail key={selected} taskId={selected} onChanged={() => void load()} onDetail={setProgressDetail} focusRequested={pendingTaskFocus === selected} onFocused={completeTaskFocus} /> : <TaskResult>
      <div className="studio-result-heading"><h2>课程计划</h2></div>
      <div className="studio-result-empty"><ListChecks size={28} aria-hidden="true" /><h3>{loading ? "正在读取学习计划…" : "从学习目标开始"}</h3><p>{loading ? "已保存的课程安排和准备进度会在这里显示。" : "先和学习助手说说你想学什么。确认主题和范围后，课程安排和准备进度会显示在这里。"}</p></div>
    </TaskResult>}
    <section id="harness-tasks" aria-label="学习计划列表" className="studio-task-history min-w-0 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-3"><SectionHeader icon={ListChecks} title="学习计划记录" count={visibleTasks.length} hint={taskSearch ? `共 ${tasks.length} 份计划，当前显示 ${visibleTasks.length} 份。可按主题、目标关键词或学习内容查找。` : "选择一份计划，查看课程安排和准备进度。"} className="mb-0 min-w-0 flex-1" /><Button variant="outline" className="min-h-11" onClick={() => setCreateOpen(true)}><Plus size={16} />手动填写学习计划</Button></div>
      <label className="block space-y-1.5 text-sm"><span>查找学习计划</span><Input type="search" className="min-h-11" value={taskSearch} onChange={(event) => setTaskSearch(event.target.value)} placeholder="输入学习目标中的关键词" aria-label="按学习目标查找计划" /></label>
      {notice && <p role="status" className="text-sm text-primary [overflow-wrap:anywhere]">{notice}</p>}
      {loading && <p role="status" className="text-sm text-muted-foreground">正在读取学习计划…</p>}
      {error && <div role="alert" className="space-y-2 text-sm text-destructive"><p>暂时无法读取学习计划记录。请重试；计划和课程内容不会因此改变。</p><details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：查看读取错误</summary><p className="break-words">{error}</p></details><Button variant="outline" className="min-h-11" onClick={() => void load()}>重新读取计划</Button></div>}
      {!loading && !error && !tasks.length && <div className="rounded-xl border border-dashed border-border p-5 text-sm leading-relaxed text-muted-foreground"><p>这里还没有学习计划。</p><p className="mt-1">可以先在上方和学习助手聊聊，也可以直接填写学习计划。</p></div>}
      {!loading && !error && tasks.length > 0 && visibleTasks.length === 0 && <p className="rounded-xl border border-dashed border-border p-4 text-sm text-muted-foreground">没有找到相关计划。试试主题或学习内容里的关键词。</p>}
      <div className="studio-task-table">{visibleTasks.map((task) => {
        const current = selected === task.task_id;
        const createdAt = new Date(task.created_at);
        const createdLabel = Number.isNaN(createdAt.getTime()) ? task.created_at
          : createdAt.toLocaleString("zh-CN", { dateStyle: "medium", timeStyle: "short" });
        return <button key={task.task_id} type="button" className="studio-task-row" aria-pressed={current} onClick={() => {
          setPendingTaskFocus(task.task_id);
          setSelected(task.task_id);
        }}><span className="min-w-0"><span className="block line-clamp-2 font-medium [overflow-wrap:anywhere]">{task.goal}</span><span className="mt-2 block text-xs text-muted-foreground [overflow-wrap:anywhere]">{task.artifact_type === "system_outline" ? "课程计划" : "单课准备"} · 创建于 {createdLabel} · 第 {task.revision_no} 版</span></span><Badge variant={task.status === "delivered" || taskStatusLabel(task) === "学习计划已确认" ? "success" : task.status === "blocked" || task.status === "failed" ? "warning" : "secondary"}>{taskStatusLabel(task)}</Badge><span className="studio-task-row-action">{current ? "正在查看" : task.artifact_type === "system_outline" ? "查看课程安排" : "查看准备进度"}<ArrowUpRight size={15} aria-hidden="true" /></span></button>;
      })}</div>
    </section>
    {createOpen && <HarnessContractDialog mode="create" onClose={() => setCreateOpen(false)} onSubmit={create} />}
  </div>;
}
