import type { components } from "../../types/api.gen";

type Detail = components["schemas"]["HarnessTaskDetail"];

const COST_NEXT_STEP: Record<string, string> = {
  scope_not_enabled: "请先打开任务资源账，声明各层模型请求次数和 AI 运行时间，再启用统一控制、重算收尾保护。刷新进度后，按可用操作继续生成。",
  account_not_authorized: "请在任务资源账配置当前周期的账户，并明确各层模型请求次数和 AI 运行时间。完成后刷新进度，再决定是否继续。",
  period_not_authorized: "当前周期还没有资源授权。请在任务资源账声明当前周期的可用资源，再刷新进度。",
  dimension_not_authorized: "任务资源还没有声明完整。请在任务资源账补齐提示的模型请求次数或 AI 运行时间；填写 0 可明确声明零额度。",
  completion_plan_stale: "请在任务资源账点击“重算收尾保护，不派发”，按当前进度更新计划，再刷新进度查看可用操作。",
  account_obligations_stale: "各账户的收尾保护需要更新。请在任务资源账点击“重算收尾保护，不派发”，再刷新进度。",
  future_obligations_stale: "后续工作所需资源需要更新。请在任务资源账重算收尾保护，再刷新进度。",
  activity_tail_unproven: "有一段历史运行时间缺少完整计量，需要受控核账处理。请查看下方来源任务、请求和处置说明；增加额度或普通估算不能解除这项阻塞。",
  limit_exceeded: "当前可用资源不足。请在任务资源账查看具体账户和缺口，再明确决定是否增加资源；增加后仍需核对其他阻塞。",
  scope_binding_changed: "任务与资源记录的绑定已变化。请刷新进度核对当前版本；若仍不能匹配，需要受控检查，不能直接重试执行。",
  resource_policy_binding_changed: "任务的资源规则需要核对。请查看任务资源账中的政策交接记录，再刷新进度；不要切换规则绕过阻塞。",
};

/** Translate internal recovery text into a learner-facing next action. */
export function learnerNextStep(detail: Detail): string {
  const { task, capabilities } = detail;
  const can = (capability: Detail["capabilities"][number]) => capabilities.includes(capability);
  const cost = detail.plan.cost?.decision;
  const costNextStep = cost && cost.decision !== "allow"
    ? COST_NEXT_STEP[cost.blockers?.[0]?.reason_code ?? ""]
      ?? "资源条件暂不允许继续。请查看下方具体原因和任务资源账，处理后刷新进度；已有内容会保留。"
    : null;
  const activeAttempt = detail.plan.reason_code === "task_has_active_owner"
    && detail.plan.attempts.some((attempt) => attempt.status === "running"
      && attempt.owner_epoch === detail.plan.expected_owner_epoch);

  if (task.artifact_type === "system_outline") {
    const decision = detail.system_outline_preview?.status;
    if (detail.reconcile_attempt) return "上次运行已经停止。请先核对结果，再决定下一步；系统不会自动重新开始。";
    if (task.status === "cancelled") return "这份学习计划已取消，已保存的资料和记录仍保留。";
    if (detail.stop_code === "worker_identity_unproven") return "暂时无法确认上次运行的进程身份。请先查看运行记录，系统不会自动重新开始。";
    if (activeAttempt) return "正在整理课程资料和学习顺序，已保存的内容可以随时查看。";
    if (decision === "confirmed") return "你已确认这份课程计划。接下来可以查看第一课的目标，再决定是否开始准备课程。";
    if (decision === "ready") return "课程目录已经准备好。请读完整份计划，再决定是否采用或提出修改。";
    if (costNextStep) return costNextStep;
    if (decision === "rejected") return can("continue")
      ? "你已提出修改意见。点击“继续生成”后会按意见修改，重新检查后再请你审阅。"
      : "你的修改意见已保存。请查看下方的准备记录，了解目前不能继续的原因和可用操作。";
    if (detail.outline_contract_mapping?.status === "complete") return "课程安排和各课学习目标已经整理好，正在准备审阅页面。";
    if (can("continue")) return "可以继续整理课程计划；开始前会检查当前可用的资源。";
    if (detail.curriculum_research?.report) return "资料和课程安排已经保存，但现在还不能继续。请到下方的准备记录查看原因和下一步。";
    return "课程资料还没有整理完成。请到下方的准备记录查看原因和下一步。";
  }

  if (task.status === "delivered") return "这门课程已准备并确认，可以从学习书架打开阅读和提问。";
  if (task.status === "cancelled") return "这次课程准备已取消，已保存的进度和记录仍保留。";
  if (detail.reconcile_attempt || detail.stop_code === "worker_interrupted_inspect") {
    return "上次生成意外停止。请先核对已保存的结果，再决定如何继续。";
  }
  if (detail.stop_code === "worker_identity_unproven") {
    return "暂时无法确认上次生成的进程身份。请先查看运行记录，系统不会自动重新开始。";
  }
  if (task.status === "running" && activeAttempt) return "课程正在生成，已完成的内容和当前进度会显示在下方。";
  if (detail.preview) return "课程内容已经检查通过。请打开预览，决定采用这一版，或提出修改。";
  if (costNextStep) return costNextStep;
  if (task.status === "awaiting_user" && detail.stop_code !== "first_section_accepted_pause") {
    return task.active_revision_id
      ? "你已退回这版课程。可以查看原意见或建立新的学习计划版本；原来确认的课程仍可阅读。"
      : "你已退回这版课程，目前还没有确认可阅读的版本。可以查看原意见，或建立新的学习计划版本。";
  }
  if (can("new_budget")) return "如需继续准备课程，请查看当前可用资源，并单独确认是否增加运行时间。";
  if (can("continue")) {
    return detail.stop_code === "first_section_accepted_pause"
      ? "第一节内容已完成并检查通过。可以沿当前计划继续后面的课程内容。"
      : "可以继续准备课程；开始前会检查当前可用的资源。";
  }
  if (detail.plan.status === "inspect_required") return "目前无法确认上次生成的完整结果。请查看详细记录，核对后再决定下一步。";
  if (can("new_revision")) return task.active_revision_id
    ? "如需调整学习目标或课程范围，可以建立一份新的计划；已确认的课程仍可继续阅读。"
    : "如需调整学习目标或课程范围，可以建立一份新的计划。目前还没有确认可阅读的课程。";
  return "课程准备暂时无法继续。已保存的内容会保留，请查看下方的问题说明和可用操作。";
}
