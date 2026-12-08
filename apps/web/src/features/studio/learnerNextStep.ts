import type { components } from "../../types/api.gen";

type Detail = components["schemas"]["HarnessTaskDetail"];

/** Translate internal recovery text into a learner-facing next action. */
export function learnerNextStep(detail: Detail): string {
  const { task, capabilities } = detail;
  const can = (capability: Detail["capabilities"][number]) => capabilities.includes(capability);

  if (task.artifact_type === "system_outline") {
    const decision = detail.system_outline_preview?.status;
    if (detail.reconcile_attempt) return "上次运行已经停止。请先核对结果，再决定下一步；系统不会自动重新开始。";
    if (task.status === "cancelled") return "这份学习计划已取消，已保存的资料和记录仍保留。";
    if (detail.work_items.some((work) => work.status === "running")) return "正在整理课程资料和学习顺序，已保存的内容可以随时查看。";
    if (decision === "confirmed") return "你已确认这份课程计划。接下来可以查看第一课的目标，再决定是否开始准备课程。";
    if (decision === "ready") return "课程目录已经准备好。请读完整份计划，再决定是否采用或提出修改。";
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
  if (task.status === "running") return "课程正在生成，已完成的内容和当前进度会显示在下方。";
  if (task.status === "awaiting_user" && detail.stop_code !== "first_section_accepted_pause") {
    return task.active_revision_id
      ? "你已退回这版课程。可以查看原意见或建立新的学习计划版本；原来确认的课程仍可阅读。"
      : "你已退回这版课程，目前还没有确认可阅读的版本。可以查看原意见，或建立新的学习计划版本。";
  }
  if (can("new_budget")) return "如需继续准备课程，请查看当前可用资源，并单独确认是否增加运行时间。";
  if (detail.preview) return "课程内容已经检查通过。请打开预览，决定采用这一版，或提出修改。";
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
