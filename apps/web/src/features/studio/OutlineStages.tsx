import { ArrowDown, ArrowRight, Check, Circle, FileText, ListTree, LoaderCircle, LockKeyhole, MessageSquare, Search, ShieldCheck, TriangleAlert } from "lucide-react";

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
  const blocked = !active && detail.work_items.some((work) => ["blocked", "needs_revision", "retry_wait"].includes(work.status));
  const title = active ? `${STAGES.find((stage) => stage.key === active.work_key)?.title ?? "大纲规划"}中`
    : reviewPassed ? "目录独立审查通过" : blocked ? "等待处理具体问题" : "等待开始或接续";

  return <section aria-label="生成阶段图" className="space-y-4">
    <div><h4 className="text-base font-semibold">生成进度</h4><p className="mt-1 text-sm text-muted-foreground">跟随实际工作节点更新。先规划大纲，再由你审阅；正文尚未生成。</p></div>
    <div className="grid min-w-0 gap-3 lg:grid-cols-[minmax(0,1.5fr)_auto_minmax(0,1fr)]">
      <div className="min-w-0 overflow-hidden rounded-2xl border border-primary/30 bg-primary/5">
        <details open className="group">
          <summary className="flex min-h-20 cursor-pointer items-center gap-3 p-4 sm:p-5">
            <span className="flex size-11 shrink-0 items-center justify-center rounded-xl bg-primary/10 text-primary">{active ? <LoaderCircle aria-hidden="true" className="motion-safe:animate-spin" size={23} /> : blocked ? <TriangleAlert aria-hidden="true" size={23} /> : <ListTree aria-hidden="true" size={23} />}</span>
            <span className="min-w-0 flex-1"><span className="block font-semibold">1 · 大纲规划</span><span role="status" className="mt-1 block text-sm text-muted-foreground">{title}</span></span>
            <ArrowDown size={16} aria-hidden="true" className="shrink-0 text-muted-foreground transition-transform group-open:rotate-180 motion-reduce:transition-none" />
          </summary>
          <ol className="space-y-0 border-t border-primary/15 px-4 py-4 sm:px-5">{STAGES.map((stage, index) => {
            const work = detail.work_items.find((item) => item.work_key === stage.key);
            const current = Boolean(active && active.work_key === stage.key);
            const complete = work?.status === "accepted";
            const needsRepair = work && ["blocked", "needs_revision", "retry_wait"].includes(work.status);
            const unavailable = stage.key === "outline_preview";
            const state = complete ? "已完成" : current ? "正在执行" : unavailable ? "尚未开放"
              : work?.status === "awaiting_review" ? "已提交待审" : needsRepair ? "需修订或接续" : "等待前序完成";
            const Icon = complete ? Check : current ? LoaderCircle : unavailable ? LockKeyhole : needsRepair ? TriangleAlert : Circle;
            return <li key={stage.key} className="relative flex min-w-0 gap-3 pb-5 last:pb-0">
              {index < STAGES.length - 1 && <span aria-hidden="true" className="absolute left-[11px] top-6 h-[calc(100%-1rem)] border-l border-border" />}
              <span className={`relative z-10 mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-full ${complete ? "bg-primary text-primary-foreground" : current ? "bg-primary/15 text-primary" : "bg-card text-muted-foreground"}`}><Icon aria-hidden="true" size={14} className={current ? "motion-safe:animate-spin" : ""} /></span>
              <div className="min-w-0 flex-1"><div className="flex flex-wrap items-center gap-x-3 gap-y-1"><p className="text-sm font-medium">{stage.title}</p><span className={`text-xs ${current ? "text-primary" : needsRepair ? "text-warning" : "text-muted-foreground"}`}>{state}</span></div><p className="mt-1 text-xs leading-6 text-muted-foreground">{stage.description}</p>{needsRepair && <p className="mt-1 text-xs leading-6 text-warning">{findings.some((finding) => finding.responsible_work_key === stage.key) ? "具体问题已列在目录下方，按负责节点修订。" : work?.stop_code ?? "查看下方停止原因与合法下一步。"}</p>}</div>
            </li>;
          })}</ol>
        </details>
        {active && <div aria-hidden="true" className="h-1 bg-primary/20 motion-safe:animate-pulse" />}
      </div>
      <div aria-hidden="true" className="flex items-center justify-center text-muted-foreground"><ArrowRight size={20} className="hidden lg:block" /><ArrowDown size={20} className="lg:hidden" /></div>
      <div className="min-w-0 rounded-2xl border border-dashed border-border bg-muted/20 p-4 sm:p-5">
        <div className="flex items-center gap-3"><span className="flex size-11 shrink-0 items-center justify-center rounded-xl bg-muted text-muted-foreground"><FileText size={23} aria-hidden="true" /></span><div><h5 className="font-semibold">2 · 章节生成</h5><p className="mt-1 text-sm text-muted-foreground">尚未开放</p></div></div>
        <p className="mt-4 text-sm leading-7 text-muted-foreground">大纲通过完整验收并由你确认后，后续才提供章节生成。各章将收在这一阶段内，按需展开。</p>
        <button type="button" disabled className="mt-4 inline-flex min-h-11 items-center gap-2 rounded-lg border border-border px-3 text-sm text-muted-foreground disabled:cursor-not-allowed"><LockKeyhole size={15} aria-hidden="true" />章节生成尚未开放</button>
      </div>
    </div>
    {reviewPassed && <p className="text-sm leading-7 text-primary">目录独立审查已通过，可直接阅读下方完整目录。单课契约映射与最终用户确认尚未开放，大纲规划仍未全部完成。</p>}
    {(blocked || detail.reconcile_attempt) && <p role="status" className="rounded-lg bg-warning/10 p-3 text-sm leading-7">{detail.next_step}</p>}
  </section>;
}
