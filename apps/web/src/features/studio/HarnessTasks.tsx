import { harnessStatusLabel } from "./harnessStatus";
import { ArrowUpRight, BookOpen, FileCheck2, ListChecks, Play, Plus, RefreshCw, ShieldCheck } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { CostDecisionPanel, CostScopePanel } from "../../components/CostPanel";
import type { CostDecision } from "../../lib/costRequest";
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

type Summary = components["schemas"]["HarnessTaskSummary"];
type Detail = components["schemas"]["HarnessTaskDetail"];
type Result = components["schemas"]["HarnessOperationResult"];
type Preview = components["schemas"]["HarnessPreviewView"];
type OutlinePreview = components["schemas"]["SystemOutlinePreviewView"];
type Plan = components["schemas"]["HarnessRecoveryPlan"];
type CreateConfirmation = Omit<components["schemas"]["HarnessTaskCreate"], "project_key">;
type RevisionConfirmation = Omit<components["schemas"]["HarnessRevisionRequest"], "plan">;

const WORK: Record<string, string> = { research: "调研与材料", plan: "课程规划", section: "小节正文", review: "审查", final_review: "整课终审", publication_preview: "候选预览" };
const WORK_STATUS: Record<string, string> = { pending: "待执行", running: "执行中", candidate_saved: "候选已保存", awaiting_review: "候选待审", accepted: "成果已接受", needs_revision: "候选需修订", retry_wait: "等待接续", blocked: "阻塞", invalidated: "已失效" };
const DECISION: Record<string, string> = { reuse: "复用已接受成果", review_only: "仅补审候选", revise: "首稿、接续或受限修订", blocked: "暂不可执行", inspect: "需检查完整性" };
const STAGES = [
  { label: "调研", kinds: ["research"] }, { label: "规划", kinds: ["plan"] },
  { label: "逐节", kinds: ["section"] }, { label: "终审", kinds: ["review", "final_review"] },
  { label: "预览", kinds: ["publication_preview"] },
];
const seconds = (value: number | null) => value == null ? "未声明" : `${value.toLocaleString("zh-CN", { maximumFractionDigits: 1 })} 秒`;
const requestPath = (taskId: string, suffix = "") => `/api/v1/harness/tasks/${encodeURIComponent(taskId)}${suffix}`;
const OUTLINE_FIELDS: Record<string, string> = {
  title: "标题", overview: "整体说明", reading_order: "阅读顺序", version_conditions: "版本与条件",
  known_gaps: "已知缺口", role: "节点角色", parent_id: "所属篇章", goal: "学习目标", why: "编排理由",
  requirement_ids: "全局目标承接", scope: "学习范围", prerequisite_ids: "先修课程", concepts: "概念安排",
  methods: "方法安排", experiences: "经验安排", source_ids: "研究依据", operations: "学习操作",
  pass_criteria: "验收标准", depth: "学习深度", prerequisites: "基础要求", evidence_requirements: "证据要求",
  applicability: "适用条件",
};

function taskStatusLabel(task: Summary) {
  if (task.artifact_type === "system_outline" && task.status === "awaiting_user") {
    if (task.outline_decision_status === "confirmed") return "大纲已确认";
    if (task.outline_decision_status === "rejected") return "大纲待修订";
  }
  return harnessStatusLabel(task.status);
}

function TaskResult({ children }: { children: ReactNode }) {
  return <FocusRegion id="outline" label="学习大纲与进度" summary="阶段进展、课程目录与学习要求">
    <section id="studio-current-task" tabIndex={-1} className="studio-result-panel" aria-label="当前任务的目录与进度">{children}</section>
  </FocusRegion>;
}

function TaskDetail({ taskId, onChanged, onDetail, focusRequested, onFocused }: { taskId: string; onChanged: () => void; onDetail: (detail: Detail | null) => void; focusRequested: boolean; onFocused: (taskId: string) => void }) {
  const { active, enter } = useFocusWorkspace();
  const reviewing = active?.id === "outline" && active.title === "大纲审阅与决定";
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
      setNotice("来源纠正已不可变记录；原值、确认和历史收据保留，可沿现有预算返修。");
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
      setNotice("补充验收条件已不可变地加入返修；可继续现有预算。");
      setSupplementConditions(""); setSupplementAddedBy("");
    } catch (cause) { setError(harnessErrorMessage(cause)); }
    finally { inFlight.current = false; setBusy(null); void load(); onChanged(); }
  }

  if (loading) return <TaskResult><p role="status" className="py-8 text-sm text-muted-foreground">正在读取运行详情与恢复计划…</p></TaskResult>;
  if (!detail) return <TaskResult><div className="space-y-3 py-8"><p role="alert" className="text-sm text-destructive [overflow-wrap:anywhere]">{loadError}</p><Button variant="outline" className="min-h-11" onClick={() => void load()}>重试详情</Button></div></TaskResult>;
  const { task, resources } = detail;
  const costControlled = resources.authority === "cost_accounts";
  const controlledPause = task.status === "awaiting_user" && detail.stop_code === "first_section_accepted_pause";
  const has = (capability: Detail["capabilities"][number]) => detail.capabilities.includes(capability);
  const budgetValid = Number.isSafeInteger(Number(increment)) && Number(increment) > 0 && authorizedBy.trim() && reason.trim() && confirmed;
  const outlinePreview = detail.system_outline_preview;
  const decisionTime = outlinePreview?.decided_at
    ? new Date(outlinePreview.decided_at).toLocaleString("zh-CN", {
      timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    }) : "时间未记录";
  const decisionRecord = outlinePreview && outlinePreview.status !== "ready"
    ? <p className="text-sm text-muted-foreground">{outlinePreview.decided_by ?? "决定人未记录"} · {outlinePreview.status === "confirmed" ? "已确认" : "已拒绝"} · {decisionTime}（北京时间） · 理由：{outlinePreview.decision_reason ?? "未提供理由"}</p>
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
      setNotice(result.status === "confirmed" ? "已记录决定人对当前大纲版本的确认；未发布课程。" : "已记录拒绝与具名意见；相关审查结果已按服务端规则处理。");
      setOutlineDecision(null);
      inFlight.current = false; await load(); onChanged();
    } catch (cause) { setOutlineDecisionError(harnessErrorMessage(cause)); }
    finally { inFlight.current = false; setBusy(null); }
  };
  return <div className="studio-task-detail">
    <TaskResult>
    <div className="studio-result-heading"><div><h2>{task.artifact_type === "system_outline" ? "学习目录" : "课程生成进度"}</h2>{task.artifact_type !== "system_outline" && <p className="mt-1 text-sm text-muted-foreground [overflow-wrap:anywhere]">{task.goal}</p>}</div><div className="studio-result-actions">
      <Badge variant={task.status === "delivered" ? "success" : task.status === "blocked" || task.status === "failed" ? "warning" : "secondary"}>版本 {task.revision_no}</Badge>
      {task.artifact_type === "system_outline" && outlinePreview && <Button type="button" variant="ghost" onClick={(event) => enter("outline", "大纲审阅与决定", event.currentTarget)}>{outlinePreview.status === "ready" ? "审阅与确认" : "审阅详情"}<ArrowUpRight size={15} aria-hidden="true" /></Button>}
    </div>
    </div>
    {task.artifact_type === "system_outline" && <div hidden={active === null}><OutlineStages detail={detail} /></div>}
    {task.artifact_type === "system_outline" && outlinePreview && <section hidden={!reviewing} aria-label="系统课程大纲审阅确认" className="studio-review-detail mb-5 space-y-3 rounded-xl border border-primary/30 bg-primary/5 p-4">
      <Button type="button" variant="ghost" onClick={() => enter("outline", "学习大纲与进度")}>查看全部目录</Button>
      <div className="flex flex-wrap items-start justify-between gap-3"><div><h3 className="flex items-center gap-2 text-base font-semibold"><ShieldCheck size={17} aria-hidden="true" />用户审阅入口</h3><p className="mt-1 text-sm leading-6 text-muted-foreground">{outlinePreview.status === "rejected" ? "该旧版本的拒绝与具名意见已保存，修订版须重新审查和确认。" : outlinePreview.status === "confirmed" ? "大纲确认阶段已完成。可在目录第一课核对学习要求并单独授权生成；其他课程不会自动创建。" : "当前版本已通过独立审查和单课契约映射。确认只记录大纲版本，不发布课程、不生成正文。"}</p></div><Badge variant={outlinePreview.status === "ready" ? "secondary" : outlinePreview.status === "confirmed" ? "success" : "warning"}>{outlinePreview.status === "ready" ? "等待用户决定" : outlinePreview.status === "confirmed" ? "大纲已确认" : "已拒绝"}</Badge></div>
      <dl className="grid gap-2 text-xs text-muted-foreground sm:grid-cols-2"><div><dt>大纲版本</dt><dd className="break-all font-mono">{outlinePreview.outline_hash}</dd></div><div><dt>审查报告</dt><dd className="break-all font-mono">{outlinePreview.review_report_hash}</dd></div><div><dt>契约映射</dt><dd className="break-all font-mono">{outlinePreview.contract_mapping_hash}</dd></div><div><dt>预览指纹</dt><dd className="break-all font-mono">{outlinePreview.preview_hash}</dd></div></dl>
      {outlinePreview.status === "ready" && <div className="flex flex-wrap gap-2"><Button className="min-h-11" disabled={busy !== null || !has("outline_decision")} onClick={() => openOutlineDecision("confirmed")}>确认此大纲版本</Button><Button variant="outline" className="min-h-11" disabled={busy !== null || !has("outline_decision")} onClick={() => openOutlineDecision("rejected")}>拒绝并提出具名意见</Button></div>}
      {decisionRecord}
    </section>}
    {detail.outline_repair_feedback && <section aria-label="拒绝与补充返修条件" className="mb-4 space-y-3 rounded-xl border border-border p-4 text-sm">
      <h3 className="font-semibold">拒绝与补充返修条件</h3>
      <p>原拒绝理由：{detail.outline_repair_feedback.reason}</p>
      <p>原具名返修意见：{detail.outline_repair_feedback.feedback.instruction}</p>
      <p className="text-muted-foreground">原拒绝及已加入的条件保留为不可编辑、不可删除的记录；补充不改变学习定位、调研成果或预算。</p>
      {detail.outline_repair_feedback.supplements.map((record) => <div key={record.supplement_id} className="space-y-2 rounded-lg bg-muted/50 p-3">
        <p>已加入返修 · {record.added_by} · {new Date(record.created_at).toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false })}（北京时间）</p>
        <ol className="list-decimal space-y-1 pl-5">{record.conditions.map((condition, index) => <li key={index}>{condition}</li>)}</ol>
      </div>)}
      {detail.outline_repair_feedback.can_append && <div className="space-y-2">
        <p>已拒绝、待返修。开始返修前可明确加入一次补充验收条件，提交后不能修改。</p>
        <label className="block space-y-1"><span>补充验收条件（每行一条）</span><Textarea value={supplementConditions} onChange={(event) => setSupplementConditions(event.target.value)} /></label>
        <label className="block space-y-1"><span>补充人或授权说明</span><Input value={supplementAddedBy} onChange={(event) => setSupplementAddedBy(event.target.value)} /></label>
        <Button disabled={busy !== null || !supplementConditions.trim() || !supplementAddedBy.trim()} onClick={() => void addOutlineSupplement()}>明确加入本次返修</Button>
      </div>}
    </section>}
    {detail.outline_provenance && <section aria-label="学习定位来源纠正" className="space-y-3 rounded-xl border border-border p-4 text-sm [overflow-wrap:anywhere]">
      <h4 className="font-medium">学习定位来源 · {detail.outline_provenance.record ? "纠正已记录" : "待核对纠正"}</h4>
      <p>原聊天、学习内容和定位确认保持原记录。用户授权采用助手建议，不代表用户最初亲自陈述；未陈述的基础与环境保留未知。</p>
      {detail.outline_provenance.changes.map((change) => <div key={change.field} className="space-y-2">
        <p className="font-medium">{change.field === "included" ? "包含范围" : change.field}：用户陈述 → 助手建议</p>
        <p>{Array.isArray(change.value) ? change.value.join("；") : String(change.value)}</p>
        <details><summary className="min-h-11 cursor-pointer">查看原消息、模型响应与来源依据</summary>
          <p className="whitespace-pre-wrap">{change.message_text}</p>
          <p>消息 {change.message_id} · 响应 {change.response_hash}</p>
          <pre className="whitespace-pre-wrap">{JSON.stringify({ original: change.old_sources, effective: change.new_sources }, null, 2)}</pre>
        </details>
      </div>)}
      {detail.outline_provenance.record && <details><summary className="min-h-11 cursor-pointer">不可变纠正收据与兼容交接</summary><pre className="whitespace-pre-wrap">{JSON.stringify(detail.outline_provenance.record, null, 2)}</pre></details>}
      {detail.outline_provenance.issue && <p>{detail.outline_provenance.issue}</p>}
      {detail.outline_provenance.can_apply && <Button disabled={busy !== null} onClick={() => void applyOutlineProvenance()}>按消息证据记录来源纠正并加入返修</Button>}
    </section>}
    {detail.outline_candidate && <SystemOutline view={detail.outline_candidate}
      contractMapping={detail.outline_contract_mapping} decisionStatus={outlinePreview?.status} />}
    {detail.outline_candidate_error && <p role="alert" className="text-sm text-destructive">{detail.outline_candidate_error}</p>}
    {task.artifact_type === "system_outline" && !detail.outline_candidate && <div className="studio-result-empty"><ListChecks size={28} aria-hidden="true" /><h3>学习目录正在这里形成</h3><p>真实候选保存后会展示完整目录，展开课程可查看目标、范围与研究依据。</p></div>}
    {task.artifact_type !== "system_outline" && <div className="grid min-w-0 gap-3 sm:grid-cols-2">
      <div className="min-w-0 space-y-2 rounded-xl border border-border p-4"><h4 className="text-sm font-medium">工作版本 {task.revision_no}</h4><p className="text-sm text-muted-foreground">契约版本 {task.contract_version} · {task.active_revision_id === task.revision_id ? "此工作版本已确认并成为当前课程" : controlledPause ? "首个合格小节已提交；按启动约定暂停，等待同预算继续" : task.status === "awaiting_user" ? "此候选已被拒绝；可重新预览决定或建立新版本" : detail.preview ? "已有通过门槛的确切候选，等待用户决定" : "候选准备进度见下方阶段"}</p>{has("preview") && detail.preview && <Button className="min-h-11" disabled={busy !== null} onClick={() => setPreview(detail.preview)}><FileCheck2 size={16} />预览候选</Button>}</div>
      <div className="min-w-0 space-y-2 rounded-xl border border-border p-4"><h4 className="text-sm font-medium">当前确认版</h4>{task.active_revision_id ? <><p className="text-sm text-muted-foreground">{task.active_revision_id === task.revision_id ? "当前工作版本已由用户确认" : "新版本准备或拒绝期间，原确认版持续可读"}</p><Button variant="outline" className="min-h-11" asChild><Link to={`/read/${encodeURIComponent(task.active_revision_id)}`}><BookOpen size={16} />阅读已确认课程</Link></Button></> : <p className="text-sm text-muted-foreground">尚无已确认课程；保存或接受候选不会自动发布。</p>}</div>
    </div>}

    {task.artifact_type !== "system_outline" && <section aria-label="阶段进度" className="space-y-3"><h4 className="text-sm font-medium">阶段进度</h4><ol className="grid min-w-0 grid-cols-2 gap-2 sm:grid-cols-5">{STAGES.map((stage) => {
      const items = detail.work_items.filter((item) => stage.kinds.includes(item.kind));
      const accepted = items.filter((item) => item.status === "accepted").length;
      return <li key={stage.label} className="min-w-0 rounded-lg border border-border p-3"><p className="text-sm font-medium">{stage.label}</p><p className="mt-1 text-sm text-muted-foreground">{items.length ? `${accepted}/${items.length} 已接受` : "待上游规划"}</p>{items.some((item) => item.status === "running") && <p className="mt-1 text-xs text-primary">执行中</p>}</li>;
    })}</ol></section>}
    </TaskResult>

    <section id="studio-run-records" className="studio-run-records space-y-5" aria-label="当前任务运行记录与操作">
    <div className="studio-record-heading"><h2>运行记录与任务操作</h2><span className="text-sm text-muted-foreground tabular-nums">候选版本 {task.revision_no}</span></div>
    {task.artifact_type === "system_outline" && <details className="studio-record-disclosure text-sm"><summary className="min-h-11 cursor-pointer font-medium">已确认学习定位与本次执行边界</summary><section aria-label="系统课程大纲输入" className="space-y-3 pt-3">
      <h4 className="font-medium">系统课程大纲 · 已确认定位</h4>
      {detail.outline_intent && <><p><span className="text-muted-foreground">主题：</span>{detail.outline_intent.topic}</p><p><span className="text-muted-foreground">已有基础：</span>{detail.outline_intent.audience_background || "未限定，由调研保留未知项"}</p><p><span className="text-muted-foreground">范围：</span>{detail.outline_intent.included.join("；")}</p><p><span className="text-muted-foreground">排除：</span>{(detail.outline_intent.excluded ?? []).join("；") || "无"}</p><p><span className="text-muted-foreground">版本/环境：</span>{[...(detail.outline_intent.technical_versions ?? []), ...(detail.outline_intent.environment_conditions ?? [])].join("；") || "未限定"}</p></>}
      <p className="text-muted-foreground">{costControlled ? "本任务受下方统一账户约束；执行批次不再单独授予额度。" : <>旧政策：本 Task 的上限是 {seconds(resources.task_authorized_seconds)} 和 {resources.attempt_limit ?? "未声明"} 次模型请求；这些是整 Task 共享上限，不是每个节点各自的额度。阶段执行、审阅与确认入口会随实现逐步开放。</>}</p>
    </section></details>}
    {detail.curriculum_research && <details className="studio-record-disclosure"><summary className="min-h-11 cursor-pointer text-sm font-medium">系统课程调研 · 已保存报告与来源</summary><CurriculumResearch taskId={task.task_id} research={detail.curriculum_research} /></details>}
    {detail.curriculum_research_error && <p role="alert" className="text-sm text-destructive">{detail.curriculum_research_error}</p>}

    {detail.execution_policy && <section aria-label="任务执行边界" className="min-w-0 space-y-2 rounded-xl border border-border p-4 text-sm [overflow-wrap:anywhere]">
      <h4 className="font-medium">任务执行边界 · {detail.execution_policy.version}</h4>
      {detail.execution_policy.sources && <>
        <p>来源限冻结本地原文；搜索仅列本任务来源目录，禁止实时搜索及联网补源，继续时重验原文哈希。</p>
        <p className="font-mono text-xs">{detail.execution_policy.sources.bundle_ref}</p>
        <p className="font-mono text-xs text-muted-foreground">SHA-256：{detail.execution_policy.sources.bundle_sha256}</p>
      </>}
      {detail.execution_policy.pause_after_first_accepted_section && <p>{controlledPause ? "首节提交边界暂停已触发，owner已释放，可按原预算继续。" : "启动约定：首个小节通过并提交后、下一次模型请求前暂停一次。"}</p>}
    </section>}

    {task.artifact_type !== "system_outline" && detail.autonomy && !costControlled && <section aria-label="自主续行政策" className="space-y-2 rounded-xl border border-border p-4 text-sm">
      <h4 className="font-medium">自主续行 · {detail.autonomy.policy_version}</h4>
      <p>活动时间硬上限 {seconds(resources.current_authorized_seconds)} · 模型请求 {resources.model_request_attempts}/{resources.attempt_limit ?? "未声明"}</p>
      <p>已在原账本内调剂：规划 {detail.autonomy.plan_extensions} 次，逐节 {detail.autonomy.section_extensions} 次。每次须有真实候选改善，并为剩余正文与终审保留资源。</p>
      {detail.autonomy.reserve_estimated && <p className="text-muted-foreground">后续工作保留含保守估计，结合实际节数、块数与已观察耗时；预算单位不是计费 token 或现金费用。</p>}
      {detail.autonomy.last_decisions.map((decision) => <p key={decision} className="break-all text-muted-foreground">{decision}</p>)}
    </section>}

    {detail.research && <section aria-label="调研原文与材料缺口" className="min-w-0 space-y-3 rounded-xl border border-border p-4">
      <h4 className="text-sm font-medium">调研原文与材料缺口</h4>
      <p className="text-sm text-muted-foreground">已保存 {detail.research.sources.length} 个来源、{detail.research.points} 条要点。长文保存在本地，单次仅分段返回；快照读完不代表原始文档完整。</p>
      {detail.research.last_read && <div className="space-y-1 text-sm [overflow-wrap:anywhere]">
        <p>最近读取：{detail.research.last_read.offset}–{detail.research.last_read.end} / {detail.research.last_read.total} 字符{detail.research.last_read.query ? ` · 关键词 ${detail.research.last_read.query}` : ""}{detail.research.last_read.repeated ? " · 已读范围" : ""}</p>
        <p className="text-muted-foreground">{detail.research.last_read.instruction}</p>
      </div>}
      {detail.research.gaps.length > 0 && <ul className="space-y-2 text-sm text-warning [overflow-wrap:anywhere]">{detail.research.gaps.map((gap, index) => <li key={index}>{gap}</li>)}</ul>}
      <details><summary className="min-h-11 cursor-pointer content-center text-sm">查看来源采集状态</summary>
        <ul className="mt-2 space-y-3 text-sm">{detail.research.sources.map((source) => <li key={source.url} className="min-w-0 space-y-1 [overflow-wrap:anywhere]">
          <a href={source.url} target="_blank" rel="noreferrer" className="text-primary underline">{source.url}</a>
          <p className="text-muted-foreground">{source.characters.toLocaleString("zh-CN")} 字符 · {source.capture_status === "complete" ? "直接响应已接收，提取质量仍待核验" : source.capture_status === "truncated" ? "采集已截断，请换途径或来源" : "上游或历史快照完整性未知"} · {source.has_saved_points ? "已有要点" : "尚无要点"}</p>
        </li>)}</ul>
      </details>
    </section>}

    <CostScopePanel scopeKey={`task:${task.task_id}`} view={detail.cost_view} runId={detail.plan.budget_run_id} onChanged={() => void load()} />
    <details open={!costControlled && task.artifact_type !== "system_outline"} className="rounded-xl border border-border p-3"><summary className="min-h-11 cursor-pointer text-sm font-medium">{costControlled ? "执行批次用量记录" : "旧政策资源、用量与账本"}</summary><section aria-label={costControlled ? "执行批次记录" : "资源余额"} className="space-y-3 rounded-xl border border-border p-4"><h4 className="text-sm font-medium">{costControlled ? "执行批次记录" : "资源余额"}</h4>{costControlled ? <p className="text-sm text-muted-foreground">额度和可用量以统一账户为准；执行批次只记录归属，不授予独立时间或模型次数。</p> : <dl className="grid min-w-0 gap-4 sm:grid-cols-3"><div><dt className="text-sm text-muted-foreground">本次授权可用时间</dt><dd className="mt-1 font-medium tabular-nums">{resources.balance_verified ? seconds(resources.remaining_active_seconds) : "余额待核验"}</dd></div><div><dt className="text-sm text-muted-foreground">本次已用 / 授权</dt><dd className="mt-1 text-sm tabular-nums">{seconds(resources.current_used_seconds)} / {seconds(resources.current_authorized_seconds)}</dd></div><div><dt className="text-sm text-muted-foreground">任务累计已用 / 累计授权</dt><dd className="mt-1 text-sm tabular-nums">{seconds(resources.task_used_seconds)} / {seconds(resources.task_authorized_seconds)}</dd></div></dl>}<p className="text-sm text-muted-foreground tabular-nums">逻辑调用 {resources.logical_calls} 次 · 底层请求 {resources.request_attempts} 次（含工具HTTP）{!costControlled && <> · 在途预占 {seconds(resources.reserved_active_seconds)}</>}</p>{resources.usage_unknown && <p role="status" className="text-sm text-warning">存在未知用量或未闭合记录；未知不等于零，原预占与账本保留。</p>}{!costControlled && <p className="text-xs text-muted-foreground">等待用户和排队不计活动时间；{resources.attempt_limit !== null ? `本任务已声明全链 ${resources.attempt_limit} 次模型请求硬上限。` : "全链调用次数与用量上限仍待校准。"}追加资源不会清空既有累计或局部修订额度。</p>}</section></details>

    <section aria-label="当前状态与下一步" className="space-y-3"><h4 className="text-sm font-medium">当前状态与下一步</h4><p className="whitespace-pre-wrap text-sm leading-relaxed [overflow-wrap:anywhere]">{detail.next_step}</p><div className="flex flex-wrap gap-2">
      {has("continue") && <Button className="min-h-11" disabled={busy !== null} onClick={() => {
        const body = { plan: detail.plan };
        const request: components["schemas"]["HarnessPlanRequest"] = { ...body, idempotency_key: keyFor(body) };
        void perform("/continue", request).catch(() => undefined);
      }}><Play size={16} />{busy === "/continue" ? "提交中…" : costControlled ? "继续当前任务" : "继续现有预算"}</Button>}
      {has("new_budget") && !costControlled && <Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => openOperation("new_budget", detail)}>明确追加资源</Button>}
      {has("new_revision") && <Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => setRevisionPlan(detail.plan)}>以新契约建立版本</Button>}
      {has("reconcile") && detail.reconcile_attempt && <Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => openOperation("reconcile", detail)}>核对已退出的进程</Button>}
      {has("cancel") && <Button variant="destructive" className="min-h-11" disabled={busy !== null} onClick={() => openOperation("cancel", detail)}>取消任务</Button>}
      <Button variant="ghost" className="min-h-11" disabled={busy !== null} onClick={() => void load()}><RefreshCw size={16} />刷新状态</Button>
    </div><p className="text-xs text-muted-foreground">操作能力由服务端恢复计划决定。创建或恢复执行批次不会授予额度；资源增量与核账完成后仍需明确继续。新版本须确认完整契约，页面刷新不会自动派发。</p></section>
    {notice && <p role="status" className="rounded-lg bg-primary/5 p-3 text-sm text-primary [overflow-wrap:anywhere]">{notice}</p>}
    {(loadError || error) && <p role="alert" className="whitespace-pre-wrap text-sm text-destructive [overflow-wrap:anywhere]">{error || loadError}</p>}
    <CostDecisionPanel decision={costDecision ?? detail.plan.cost?.decision} />
    {retry && <Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => void perform(retry.suffix, retry.body).catch(() => undefined)}>以原幂等请求重试上次操作</Button>}
    <details className="min-w-0 rounded-xl border border-border p-4"><summary className="min-h-11 cursor-pointer content-center text-sm font-medium">完整学习契约（版本 {detail.contract.version}）</summary><div className="mt-4"><HarnessContractView contract={detail.contract} /></div></details>
    <details className="min-w-0 rounded-xl border border-border p-4"><summary className="min-h-11 cursor-pointer content-center text-sm font-medium">成果与继承清单（{detail.work_items.length}）</summary><ul className="mt-3 space-y-3">{detail.work_items.map((item, index) => <li key={item.work_item_id} className="min-w-0 space-y-2 rounded-lg border border-border p-3 text-sm"><div className="flex flex-wrap items-center gap-2"><span className="font-medium">{WORK[item.kind] || item.kind} {index + 1}</span><Badge variant={item.status === "accepted" ? "success" : item.status === "blocked" ? "warning" : "secondary"}>{WORK_STATUS[item.status] || item.status}</Badge></div><p>{DECISION[item.decision] || item.decision}</p><p className="text-muted-foreground [overflow-wrap:anywhere]">继承依据：{item.inherit_reason}</p><p className="text-muted-foreground">候选：{item.candidate_hash ? "已保存" : "尚无"} · 已接受成果：{item.accepted_hash ? "已登记" : "尚无"}</p>{item.stop_code && <p className="break-all font-mono text-xs text-warning">{item.stop_code}</p>}<details><summary className="min-h-11 cursor-pointer content-center text-xs text-muted-foreground">查看成果指纹</summary><p className="mt-1 break-all font-mono text-xs">候选 SHA-256：{item.candidate_hash || "无"}</p><p className="mt-1 break-all font-mono text-xs">接受 SHA-256：{item.accepted_hash || "无"}</p></details></li>)}</ul></details>
    <details className="min-w-0 text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：内部身份与资源授权记录</summary><dl className="space-y-2 font-mono"><div><dt>Task</dt><dd className="break-all">{task.task_id}</dd></div><div><dt>工作 Revision / 活动 Revision</dt><dd className="break-all">{task.revision_id} / {task.active_revision_id || "无"}</dd></div><div><dt>恢复计划 / owner epoch</dt><dd className="break-all">{detail.plan.plan_hash} / {detail.plan.expected_owner_epoch}</dd></div><div><dt>内部任务状态 / 停止代码</dt><dd className="break-all">{task.status} / {detail.stop_code || "无"}</dd></div></dl><ul className="mt-3 space-y-2">{resources.budgets.map((budget) => <li key={budget.budget_run_id} className="[overflow-wrap:anywhere]">{budget.authority === "cost_accounts" ? "执行批次" : "授权"} {budget.ordinal} · {budget.status} · 已用 {seconds(budget.used_seconds)}{budget.authority === "cost_accounts" ? " · 额度由统一账户约束" : <> / 授权 {seconds(budget.authorized_seconds)}</>} · 未知执行 {budget.unknown_worker_attempts} 次</li>)}</ul></details>
    </section>

    {revisionPlan && <HarnessContractDialog mode="new_revision" initialContract={detail.contract} onClose={() => setRevisionPlan(null)} onSubmit={createRevision} />}
    {preview && <HarnessPreview taskId={taskId} preview={preview} onClose={() => setPreview(null)} onDecision={async (decision) => { await perform("/preview-decision", decision); setPreview(null); }} />}
    {outlineDecision && <Dialog open onOpenChange={(open) => { if (!open && busy === null) setOutlineDecision(null); }}>
      <DialogContent className="max-h-[85dvh] overflow-y-auto [&>button:last-child]:grid [&>button:last-child]:size-11 [&>button:last-child]:place-items-center [&>button:last-child]:top-2 [&>button:last-child]:right-2" onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }} onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}>
        <DialogHeader className="pr-10"><DialogTitle>{outlineDecisionType === "confirmed" ? "确认系统课程大纲" : "拒绝并回交具名意见"}</DialogTitle><DialogDescription>{outlineDecisionType === "confirmed" ? "确认精确的大纲、审查报告和单课契约映射版本。此操作不会发布课程或生成正文。" : "意见回交大纲编排，修订后须重新独立审查。资料缺口由独立审查按原流程回系统调研。"}</DialogDescription></DialogHeader>
        <div className="space-y-4">
          <label className="block space-y-2 text-sm">决定人<Input className="min-h-11" maxLength={2000} readOnly={busy !== null} value={outlineDecidedBy} onChange={(event) => setOutlineDecidedBy(event.target.value)} /></label>
          <label className="block space-y-2 text-sm">{outlineDecisionType === "confirmed" ? "确认说明" : "拒绝理由"}<Textarea className="min-h-24" maxLength={2000} readOnly={busy !== null} value={outlineDecisionReason} onChange={(event) => setOutlineDecisionReason(event.target.value)} /></label>
          {outlineDecisionType === "rejected" && <>
            <label className="block space-y-2 text-sm">意见对应位置<select className="min-h-11 w-full rounded-md border border-input bg-background px-3 text-sm" disabled={busy !== null} value={outlineFeedbackNode} onChange={(event) => { setOutlineFeedbackNode(event.target.value); setOutlineFeedbackRequirement(""); setOutlineFeedbackField(event.target.value ? "goal" : "overview"); }}><option value="">整体大纲</option>{feedbackOutline?.nodes.map((node) => <option key={node.id} value={node.id}>{node.title}（{node.id}）</option>)}</select></label>
            <label className="block space-y-2 text-sm">具体字段<select className="min-h-11 w-full rounded-md border border-input bg-background px-3 text-sm" disabled={busy !== null} value={outlineFeedbackField} onChange={(event) => setOutlineFeedbackField(event.target.value)}>{feedbackFields.map((field) => <option key={field} value={field}>{OUTLINE_FIELDS[field] ?? field}</option>)}</select></label>
            <label className="block space-y-2 text-sm">关联全局目标（可选）<select className="min-h-11 w-full rounded-md border border-input bg-background px-3 text-sm" disabled={busy !== null} value={outlineFeedbackRequirement} onChange={(event) => setOutlineFeedbackRequirement(event.target.value)}><option value="">不指定目标</option>{feedbackRequirements.map((id) => <option key={id} value={id}>{id}</option>)}</select></label>
            <label className="block space-y-2 text-sm">请编排作者具体修改什么<Textarea className="min-h-24" maxLength={2000} readOnly={busy !== null} value={outlineFeedbackInstruction} onChange={(event) => setOutlineFeedbackInstruction(event.target.value)} /></label>
            <p className="text-sm text-muted-foreground">责任阶段：大纲编排。原版本及决定收据保留；拒绝会使编排接受与下游审查失效，不会自动请求模型。</p>
          </>}
          <p className="break-all text-xs text-muted-foreground">本次预览：{outlineDecision.preview_hash}</p>
          {outlineDecisionError && <p role="alert" className="whitespace-pre-wrap text-sm text-destructive">{outlineDecisionError} 可保留当前内容重试；相同内容沿用原幂等请求。</p>}
        </div>
        <DialogFooter><Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => setOutlineDecision(null)}>返回</Button><Button variant={outlineDecisionType === "rejected" ? "destructive" : "default"} className="min-h-11" disabled={busy !== null || !outlineDecidedBy.trim() || !outlineDecisionReason.trim() || (outlineDecisionType === "rejected" && !outlineFeedbackInstruction.trim())} onClick={() => void submitOutlineDecision()}>{busy ? "提交中…" : outlineDecisionType === "confirmed" ? "确认当前版本" : "提交拒绝意见"}</Button></DialogFooter>
      </DialogContent>
    </Dialog>}
    {operation && <Dialog open onOpenChange={(open) => { if (!open && !busy) setOperation(null); }}><DialogContent className="[&>button:last-child]:grid [&>button:last-child]:size-11 [&>button:last-child]:place-items-center [&>button:last-child]:top-2 [&>button:last-child]:right-2" onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }} onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}><DialogHeader className="pr-10"><DialogTitle>{operation.kind === "new_budget" ? "明确授权追加资源" : operation.kind === "cancel" ? "取消这项契约任务？" : "核对已退出的进程"}</DialogTitle><DialogDescription className="text-sm leading-relaxed">{operation.kind === "new_budget" ? "追加创建独立 BudgetRun，保留原有用量与未知预占。授权后不会自动执行，请重新核对状态再继续。" : operation.kind === "cancel" ? "先撤销提交权限，再尽力停止已核实身份的进程。已有成果、账本和已确认课程保留；发出停止信号不代表供应商请求一定取消。" : "只核对确认已退出的进程和持久账本。根活动区间未闭合时仍会 inspect 阻断，不追加资源、不启动进程。"}</DialogDescription></DialogHeader>
      {operation.kind === "new_budget" && <div className="space-y-4"><p className="text-sm tabular-nums">既有累计：已用 {seconds(operation.snapshot.resources.task_used_seconds)} / 已授权 {seconds(operation.snapshot.resources.task_authorized_seconds)}</p><label className="block space-y-2 text-sm">追加活动时间（秒）<Input type="number" className="min-h-11" min={1} step={1} value={increment} readOnly={busy !== null} onChange={(event) => { setIncrement(event.target.value); setConfirmed(false); }} /></label><label className="block space-y-2 text-sm">授权人<Input className="min-h-11" value={authorizedBy} readOnly={busy !== null} maxLength={2000} onChange={(event) => { setAuthorizedBy(event.target.value); setConfirmed(false); }} /></label><label className="block space-y-2 text-sm">追加理由<Textarea value={reason} readOnly={busy !== null} maxLength={2000} onChange={(event) => { setReason(event.target.value); setConfirmed(false); }} /></label><label className="flex min-h-11 cursor-pointer items-start gap-3 py-3 text-sm leading-relaxed"><input type="checkbox" className="mt-1 size-5 shrink-0 accent-primary" checked={confirmed} disabled={busy !== null} onChange={(event) => setConfirmed(event.target.checked)} /><span>我明确授权追加以上时间增量；保留旧账本与局部额度，不改变目标或范围。</span></label></div>}
      {operationError && <p role="alert" className="text-sm text-destructive [overflow-wrap:anywhere]">{operationError}</p>}<DialogFooter><Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => setOperation(null)}>返回</Button><Button variant={operation.kind === "cancel" ? "destructive" : "default"} className="min-h-11" disabled={busy !== null || (operation.kind === "new_budget" && !budgetValid)} onClick={() => void submitOperation()}>{busy ? "提交中…" : operation.kind === "new_budget" ? "确认追加资源" : operation.kind === "cancel" ? "确认取消任务" : "核对持久状态"}</Button></DialogFooter></DialogContent></Dialog>}
  </div>;
}

export function HarnessTasks({ focusTaskId, intentPanel }: { focusTaskId?: string | null; intentPanel?: ReactNode }) {
  const { active } = useFocusWorkspace();
  const [tasks, setTasks] = useState<Summary[]>([]);
  const [progressDetail, setProgressDetail] = useState<Detail | null>(null);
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
  return <div className="studio-task-layout">
    <div className="studio-task-progress" hidden={active !== null || progressDetail?.task.task_id !== selected || progressDetail?.task.artifact_type !== "system_outline"}>
      {progressDetail && <OutlineStages detail={progressDetail} compact />}
    </div>
    {intentPanel}
    {selected ? <TaskDetail key={selected} taskId={selected} onChanged={() => void load()} onDetail={setProgressDetail} focusRequested={pendingTaskFocus === selected} onFocused={completeTaskFocus} /> : <TaskResult>
      <div className="studio-result-heading"><h2>学习目录</h2></div>
      <div className="studio-result-empty"><ListChecks size={28} aria-hidden="true" /><h3>{loading ? "正在读取任务…" : "从学习目标开始"}</h3><p>{loading ? "已保存的目录和真实阶段会在这里恢复。" : "先在学习需求对话中聊清目标。确认定位并开始调研后，这里会显示真实进展与学习目录。"}</p></div>
    </TaskResult>}
    <section id="harness-tasks" aria-label="契约生成任务" className="studio-task-history min-w-0 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-3"><SectionHeader icon={ListChecks} title="契约与大纲任务" count={tasks.length} hint="选择任务，在上方查看目录、阶段和运行记录。" className="mb-0 min-w-0 flex-1" /><Button variant="outline" className="min-h-11" onClick={() => setCreateOpen(true)}><Plus size={16} />新建课程契约任务</Button></div>
      {notice && <p role="status" className="text-sm text-primary [overflow-wrap:anywhere]">{notice}</p>}
      {loading && <p role="status" className="text-sm text-muted-foreground">正在读取契约任务…</p>}
      {error && <div role="alert" className="space-y-2 text-sm text-destructive"><p className="[overflow-wrap:anywhere]">{error}</p><Button variant="outline" className="min-h-11" onClick={() => void load()}>重新加载契约任务</Button></div>}
      {!loading && !error && !tasks.length && <div className="rounded-xl border border-dashed border-border p-5 text-sm leading-relaxed text-muted-foreground"><p>还没有契约或系统课程大纲任务。</p><p className="mt-1">系统大纲从学习需求对话开始；独立课程也可以通过完整契约建立任务。</p></div>}
      <div className="studio-task-table">{tasks.map((task) => {
        const current = selected === task.task_id;
        return <button key={task.task_id} type="button" className="studio-task-row" aria-pressed={current} onClick={() => {
          setPendingTaskFocus(task.task_id);
          setSelected(task.task_id);
        }}><span className="min-w-0"><span className="block font-medium [overflow-wrap:anywhere]">{task.goal}</span><span className="mt-1 block text-sm text-muted-foreground [overflow-wrap:anywhere]">{task.artifact_type === "system_outline" ? "系统课程大纲" : "课程任务"} · 候选版本 {task.revision_no} · 契约版本 {task.contract_version}{task.artifact_type !== "system_outline" && <> · {task.project_key}</>}</span></span><Badge variant={task.status === "delivered" || taskStatusLabel(task) === "大纲已确认" ? "success" : task.status === "blocked" || task.status === "failed" ? "warning" : "secondary"}>{task.artifact_type === "system_outline" && task.status === "running" ? "查看阶段进度" : taskStatusLabel(task)}</Badge><span className="studio-task-row-action">{current ? "正在查看" : "查看进展"}<ArrowUpRight size={15} aria-hidden="true" /></span></button>;
      })}</div>
    </section>
    {createOpen && <HarnessContractDialog mode="create" onClose={() => setCreateOpen(false)} onSubmit={create} />}
  </div>;
}
