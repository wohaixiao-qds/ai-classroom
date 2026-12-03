import { Check, Circle, FileText, ListTree, LoaderCircle, LockKeyhole, MessageSquare, Search, ShieldCheck, TriangleAlert } from "lucide-react";

import type { components } from "../../types/api.gen";

type Detail = components["schemas"]["HarnessTaskDetail"];
const STAGES = [
  { key: "curriculum_research", title: "系统调研", description: "查阅公开资料，形成可追溯报告", icon: Search },
  { key: "outline_compose", title: "大纲编排", description: "组织章节、学习顺序与目标", icon: ListTree },
  { key: "outline_review", title: "独立验收", description: "检查目标覆盖、教学安排与依据", icon: ShieldCheck },
  { key: "outline_preview", title: "审阅确认", description: "后续完成单课契约映射后开放", icon: MessageSquare },
] as const;

export function OutlineStages({ detail }: { detail: Detail }) {
  const owner = detail.reconcile_attempt ? null : detail.plan.attempts.find((attempt) => attempt.status === "running");
  const active = detail.work_items.find((work) => work.work_item_id === owner?.work_item_id);
  const findings = detail.outline_candidate?.findings ?? [];
  const reviewPassed = detail.outline_candidate?.status === "system_review_passed";
  const mappingComplete = detail.outline_contract_mapping?.status === "complete";
  const blocked = !active && detail.work_items.some((work) => ["blocked", "needs_revision", "retry_wait"].includes(work.status));
  const title = active ? `${STAGES.find((stage) => stage.key === active.work_key)?.title ?? "大纲规划"}中`
    : reviewPassed ? "目录独立审查通过" : blocked ? "等待处理具体问题" : "等待开始或接续";

  return <section aria-label="生成阶段图" className="studio-stages">
    <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-sm font-medium">大纲规划</h3><p role="status" className="text-sm text-muted-foreground">{title}</p></div>
    <ol className="studio-stage-track">{STAGES.map((stage) => {
      const work = detail.work_items.find((item) => item.work_key === stage.key);
      const current = Boolean(active && active.work_key === stage.key);
      const complete = work?.status === "accepted";
      const needsRepair = Boolean(work && ["blocked", "needs_revision", "retry_wait"].includes(work.status));
      const unavailable = stage.key === "outline_preview" && !complete && !current;
      const state = complete ? "已完成" : current ? "正在执行" : unavailable ? "尚未开放"
        : work?.status === "awaiting_review" ? "已提交待审" : needsRepair ? "需修订或接续" : "等待前序";
      const Icon = complete ? Check : current ? LoaderCircle : unavailable ? LockKeyhole : needsRepair ? TriangleAlert : Circle;
      return <li key={stage.key} data-state={complete ? "complete" : current ? "active" : needsRepair ? "warning" : "pending"} aria-current={current ? "step" : undefined} title={stage.description}>
        <span className="studio-stage-icon"><Icon aria-hidden="true" size={15} className={current ? "motion-safe:animate-spin" : ""} /></span>
        <strong>{stage.title}</strong><span className="studio-stage-state">{state}</span>
        {needsRepair && <p className="text-xs leading-6 text-warning">{findings.some((finding) => finding.responsible_work_key === stage.key) ? "具体问题见目录下方" : work?.stop_code ?? "查看运行记录"}</p>}
      </li>;
    })}</ol>
    {reviewPassed && <p className="studio-stage-notice">可展开下方完整目录。{mappingComplete ? "六个可出课节点的单课契约草案已通过字段校验，等待后续审阅确认入口。" : "单课契约映射仍在等待，最终用户确认尚未开放。"}</p>}
    {(blocked || detail.reconcile_attempt) && <p role="status" className="studio-stage-warning">{detail.next_step}</p>}
    <div className="studio-next-stage"><FileText size={18} aria-hidden="true" /><div><strong>章节生成</strong><p>大纲通过完整验收并由你确认后开放。</p></div><button type="button" disabled><LockKeyhole size={14} aria-hidden="true" />尚未开放</button></div>
  </section>;
}
