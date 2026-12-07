import { Check, Circle, FileText, ListTree, LoaderCircle, LockKeyhole, MessageSquare, Search, ShieldCheck, TriangleAlert } from "lucide-react";

import type { components } from "../../types/api.gen";

type Detail = components["schemas"]["HarnessTaskDetail"];
const STAGES = [
  { key: "curriculum_research", title: "系统调研", description: "查阅公开资料，形成可追溯报告", icon: Search },
  { key: "outline_compose", title: "大纲编排", description: "组织章节、学习顺序与目标", icon: ListTree },
  { key: "outline_review", title: "独立验收", description: "检查目标覆盖、教学安排与依据", icon: ShieldCheck },
  { key: "outline_preview", title: "审阅确认", description: "审阅通过验收的大纲并决定", icon: MessageSquare },
] as const;

export function OutlineStages({ detail, compact = false }: { detail: Detail; compact?: boolean }) {
  const owner = detail.reconcile_attempt ? null : detail.plan.attempts.find((attempt) => attempt.status === "running");
  const active = detail.work_items.find((work) => work.work_item_id === owner?.work_item_id);
  const findings = detail.outline_candidate?.findings ?? [];
  const reviewPassed = detail.outline_candidate?.status === "system_review_passed";
  const mappingComplete = detail.outline_contract_mapping?.status === "complete";
  const decision = detail.system_outline_preview?.status;
  const blocked = !active && detail.work_items.some((work) => ["blocked", "needs_revision", "retry_wait"].includes(work.status));
  const title = active ? `${STAGES.find((stage) => stage.key === active.work_key)?.title ?? "大纲规划"}中`
    : decision === "confirmed" ? "用户已确认此大纲版本" : decision === "ready" ? "等待用户审阅确认"
      : decision === "rejected" ? "等待按用户意见修订" : reviewPassed ? "目录独立审查通过"
        : blocked ? "等待处理具体问题" : "等待开始或接续";

  return <section aria-label="生成阶段图" className="studio-stages">
    <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-sm font-medium">大纲规划</h3><p role="status" className="text-sm text-muted-foreground">{title}</p></div>
    <ol className="studio-stage-track">{STAGES.map((stage) => {
      const work = detail.work_items.find((item) => item.work_key === stage.key);
      const current = Boolean(active && active.work_key === stage.key);
      const previewStage = stage.key === "outline_preview";
      const complete = previewStage ? decision === "confirmed" : work?.status === "accepted";
      const needsRepair = Boolean(work && ["blocked", "needs_revision", "retry_wait"].includes(work.status))
        || (previewStage && decision === "rejected");
      const unavailable = previewStage && !decision && !complete && !current;
      const state = complete ? (previewStage ? "已确认" : "已完成") : current ? "正在执行"
        : previewStage && decision === "ready" ? "等待你的决定"
          : previewStage && decision === "rejected" ? "已拒绝，待返修" : unavailable ? "等待验收通过"
        : work?.status === "awaiting_review" ? "已提交待审" : needsRepair ? "需修订或接续" : "等待前序";
      const Icon = complete ? Check : current ? LoaderCircle : unavailable ? LockKeyhole : needsRepair ? TriangleAlert : Circle;
      return <li key={stage.key} data-state={complete ? "complete" : current ? "active" : needsRepair ? "warning" : "pending"} aria-current={current ? "step" : undefined} title={stage.description}>
        <span className="studio-stage-icon"><Icon aria-hidden="true" size={15} className={current ? "motion-safe:animate-spin" : ""} /></span>
        <strong>{stage.title}</strong><span className="studio-stage-state">{state}</span>
        {!compact && needsRepair && <p className="text-xs leading-6 text-warning">{findings.some((finding) => finding.responsible_work_key === stage.key) ? "具体问题见目录下方" : work?.stop_code ?? "查看运行记录"}</p>}
      </li>;
    })}</ol>
    {!compact && reviewPassed && <p className="studio-stage-notice">可展开下方完整目录。{mappingComplete
      ? `${detail.outline_contract_mapping?.contracts?.length ?? 0} 个可出课节点的单课契约草案已通过字段校验。${decision === "confirmed" ? "你的版本确认已保存。" : "请在下方用户审阅入口阅读并作出决定。"}`
      : "单课契约映射仍在等待，用户确认暂不可用。"}</p>}
    {(blocked || detail.reconcile_attempt) && <p role="status" className="studio-stage-warning">{compact ? <>{detail.reconcile_attempt ? "执行结果待核对。" : "存在待处理的问题。"}<a href="#studio-run-records" className="ml-2 text-primary underline underline-offset-4">查看运行记录详情</a></> : detail.next_step}</p>}
    <div className="studio-next-stage"><FileText size={18} aria-hidden="true" /><div><strong>章节生成</strong>{!compact && <p>{decision === "confirmed" && mappingComplete ? "展开完整目录的第一课，核对学习要求后可独立生成正文候选；后续课程尚未开放。" : "先完成大纲审阅确认，再核对第一课学习要求。"}</p>}</div>{decision === "confirmed" && mappingComplete ? <span className="text-sm text-primary">第一课可核对</span> : <button type="button" disabled><LockKeyhole size={14} aria-hidden="true" />等待大纲确认</button>}</div>
  </section>;
}
