const STATUS: Record<string, string> = {
  ready: "等待开始", running: "进行中", blocked: "需要处理", awaiting_contract: "等待确认学习要求",
  awaiting_user: "等待你处理", ready_to_preview: "等你审阅", delivered: "已确认当前版本", cancelled: "已取消", failed: "已停止",
};

export function harnessStatusLabel(status: string) {
  return STATUS[status] || "状态待核对";
}
