import { Check, Circle, FileText, ListTree, LoaderCircle, LockKeyhole, MessageSquare, Search, ShieldCheck, TriangleAlert } from "lucide-react";

import { useFocusWorkspace } from "../../components/FocusWorkspace";
import type { components } from "../../types/api.gen";
import { learnerNextStep } from "./learnerNextStep";

type Detail = components["schemas"]["HarnessTaskDetail"];
const STAGES = [
  { key: "curriculum_research", title: "整理资料", description: "查找公开资料，为课程内容提供可核对的出处", icon: Search },
  { key: "outline_compose", title: "安排课程", description: "安排课程顺序、每课目标和学习内容", icon: ListTree },
  { key: "outline_review", title: "检查课程安排", description: "检查课程顺序、学习目标和资料依据", icon: ShieldCheck },
  { key: "outline_preview", title: "你来决定", description: "读完课程计划后，决定是否采用", icon: MessageSquare },
] as const;

export function OutlineStages({ detail, compact = false }: { detail: Detail; compact?: boolean }) {
  const { enter } = useFocusWorkspace();
  const owner = detail.reconcile_attempt ? null : detail.plan.attempts.find((attempt) => attempt.status === "running");
  const active = detail.work_items.find((work) => work.work_item_id === owner?.work_item_id);
  const findings = detail.outline_candidate?.findings ?? [];
  const reviewPassed = detail.outline_candidate?.status === "system_review_passed";
  const mappingComplete = detail.outline_contract_mapping?.status === "complete";
  const decision = detail.system_outline_preview?.status;
  const blocked = !active && detail.work_items.some((work) => ["blocked", "needs_revision", "retry_wait"].includes(work.status));
  const title = active ? `正在${STAGES.find((stage) => stage.key === active.work_key)?.title ?? "安排学习计划"}`
    : decision === "confirmed" ? "课程计划已确认" : decision === "ready" ? "课程计划已准备好，请你查看"
      : decision === "rejected" ? "已收到你的修改意见，等待修改" : reviewPassed ? "课程安排检查已完成"
        : blocked ? "课程准备遇到问题，请看下方说明" : detail.capabilities.includes("continue") ? "可以继续准备课程"
          : "课程准备尚未开始";

  function openFirstCourse() {
    const summary = document.querySelector<HTMLElement>("[data-first-course-summary]");
    if (!summary) return;
    summary.click();
    requestAnimationFrame(() => summary.scrollIntoView({
      block: "start",
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
    }));
  }

  return <section aria-label="学习计划进度" className="studio-stages">
    <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-sm font-medium">学习计划进度</h3><p role="status" className="text-sm text-muted-foreground">{title}</p></div>
    <ol className="studio-stage-track">{STAGES.map((stage) => {
      const work = detail.work_items.find((item) => item.work_key === stage.key);
      const current = Boolean(active && active.work_key === stage.key);
      const previewStage = stage.key === "outline_preview";
      const complete = previewStage ? decision === "confirmed" : work?.status === "accepted";
      const needsRepair = Boolean(work && ["blocked", "needs_revision", "retry_wait"].includes(work.status))
        || (previewStage && decision === "rejected");
      const unavailable = previewStage && !decision && !complete && !current;
      const state = complete ? (previewStage ? "已确认" : "已完成") : current ? "进行中"
        : previewStage && decision === "ready" ? "等你查看"
          : previewStage && decision === "rejected" ? "等修改" : unavailable ? "完成前一步后继续"
        : work?.status === "awaiting_review" ? "等待检查" : needsRepair ? "需要处理" : "尚未开始";
      const Icon = complete ? Check : current ? LoaderCircle : unavailable ? LockKeyhole : needsRepair ? TriangleAlert : Circle;
      return <li key={stage.key} data-state={complete ? "complete" : current ? "active" : needsRepair ? "warning" : "pending"} aria-current={current ? "step" : undefined} title={stage.description}>
        <span className="studio-stage-icon"><Icon aria-hidden="true" size={15} className={current ? "motion-safe:animate-spin" : ""} /></span>
        <strong>{stage.title}</strong><span className="studio-stage-state">{state}</span>
        {!compact && needsRepair && <p className="text-xs leading-6 text-warning">{findings.some((finding) => finding.responsible_work_key === stage.key)
          ? "具体问题见课程目录下方。"
          : "这一步没有顺利完成。请查看下方的原因说明和下一步。"}</p>}
      </li>;
    })}</ol>
    {!compact && reviewPassed && <p className="studio-stage-notice">可在下方展开完整课程目录。{mappingComplete
      ? `${detail.outline_contract_mapping?.contracts?.length ?? 0} 门课程的学习目标和练习安排已整理好。${decision === "confirmed" ? "你已确认这份课程计划。" : "请在下方读完课程计划，再决定是否采用。"}`
      : "各门课程的学习要求还在整理中，课程计划暂时不能确认。"}</p>}
    {(blocked || detail.reconcile_attempt) && <p role="status" className="studio-stage-warning">{compact
      ? <>{detail.reconcile_attempt ? "上次运行需要核对。" : "有一项问题需要处理。"}<a href="#studio-run-records" className="ml-2 text-primary underline underline-offset-4">查看原因和下一步</a></>
      : learnerNextStep(detail)}</p>}
    <div className="studio-next-stage"><FileText size={18} aria-hidden="true" /><div><strong>{decision === "confirmed" && mappingComplete ? "接下来：查看第一课" : decision === "ready" ? "下一步：决定是否采用课程计划" : "后续：查看第一课"}</strong>{!compact && <p>{decision === "confirmed" && mappingComplete ? "先看第一课的学习目标和内容，再决定是否开始准备课程。其他课程还没有开始。" : decision === "ready" ? "通读课程目录后，你可以确认采用，也可以提出修改意见。" : "课程计划准备好后，可以在这里查看并决定是否采用。"}</p>}</div>{decision === "confirmed" && mappingComplete
      ? <button type="button" className="text-sm text-primary underline underline-offset-4" onClick={openFirstCourse}>打开第一课</button>
      : decision === "ready"
        ? <button type="button" className="min-h-11 text-sm text-primary underline underline-offset-4" onClick={() => enter("outline", "课程计划审阅")}>查看并决定是否采用</button>
        : <span className="text-sm text-muted-foreground">课程安排完成后可查看</span>}</div>
  </section>;
}
