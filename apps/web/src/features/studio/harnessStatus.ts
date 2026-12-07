const STATUS: Record<string, string> = {
  ready: "待开始", running: "执行中", blocked: "等待处理", awaiting_contract: "待确认契约",
  awaiting_user: "等待用户处理", ready_to_preview: "候选待预览", delivered: "已确认交付", cancelled: "已取消", failed: "已停止",
};

export function harnessStatusLabel(status: string) {
  return STATUS[status] || status;
}
