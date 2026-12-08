export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "未核验";

  const rounded = Math.round(Math.abs(seconds) * 10) / 10;
  const hours = Math.floor(rounded / 3600);
  const minutes = Math.floor((rounded - hours * 3600) / 60);
  const remainder = Number((rounded - hours * 3600 - minutes * 60).toFixed(1));
  const parts: string[] = [];

  if (hours) parts.push(`${hours.toLocaleString("zh-CN")} 小时`);
  if (minutes) parts.push(`${minutes} 分钟`);
  if (remainder || parts.length === 0) {
    parts.push(`${remainder.toLocaleString("zh-CN", { maximumFractionDigits: 1 })} 秒`);
  }

  return `${seconds < 0 ? "−" : ""}${parts.join(" ")}`;
}
