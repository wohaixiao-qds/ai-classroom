import { useState } from "react";

import { Button } from "../../components/ui/button";
import type { components } from "../../types/api.gen";
import { harnessErrorMessage, harnessRequest } from "./harnessRequest";

type Research = components["schemas"]["CurriculumResearchView"];
type Snapshot = components["schemas"]["CurriculumSnapshotView"];
const kinds = { knowledge: "领域知识", capability: "必要能力", method: "方法路径", experience: "公开经验" };

export function CurriculumResearch({ taskId, research }: { taskId: string; research: Research }) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function read(url: string, offset = 0) {
    setError("");
    setLoading(true);
    try {
      setSnapshot(await harnessRequest<Snapshot>(`/api/v1/harness/tasks/${taskId}/curriculum-snapshot?${new URLSearchParams({ url, offset: String(offset), length: "4000" })}`));
    } catch (cause) { setError(harnessErrorMessage(cause)); }
    finally { setLoading(false); }
  }

  return <section aria-label="独立系统调研报告" className="min-w-0 space-y-4 rounded-xl border border-border p-4">
    <h4 className="font-medium">系统课程调研 · 独立报告</h4>
    <p className="break-words text-sm text-muted-foreground">阶段：{research.phase}；作者轮次 {research.author_turns}/{research.author_turn_limit}；{research.sources.length} 份真实来源。报告保存后仍须完整审查；编排尚未开放。</p>
    {!research.policy_compatible && <p role="alert" className="text-sm text-warning">以下为已保存的历史调研；执行政策已变化，不能据此自动继续。</p>}
    <p className="break-words text-sm">Store 状态：{research.admission.status}；程序 Gate：{research.admission.gate_passed === true ? "已通过" : research.admission.gate_passed === false ? "未通过" : "未登记"}；语义接受：{research.admission.semantic_verdict ?? "未登记"}；当前待审 {research.pending_review_count} 项。</p>
    {research.issues.length > 0 && <div role="status" className="space-y-2 text-sm text-warning">{research.issues.map((issue, index) => <p key={index} className="break-words">{issue}</p>)}</div>}
    {research.report ? <>
      <h5 className="font-medium">{research.report.title}</h5>
      <p className="whitespace-pre-wrap text-sm leading-relaxed">{research.report.overview}</p>
      <p className="break-all text-xs text-muted-foreground">报告 SHA-256：{research.report_hash}</p>
      <div className="space-y-2">{research.report.entries.map((entry) => <details key={entry.id} className="rounded-lg border border-border p-3">
        <summary className="cursor-pointer break-words py-1 text-sm font-medium">{kinds[entry.kind]} · {entry.id} · {entry.statement}</summary>
        <div className="mt-3 space-y-2 text-sm leading-relaxed">
          <p>性质：{entry.basis === "source_fact" ? "来源事实（语义以审查为准）" : "教学设计判断"}</p>
          <p className="break-words">关联目标：{entry.requirement_ids.join("、")}；先修：{entry.prerequisite_ids.join("、") || "无条目先修"}</p>
          <p className="break-words">适用与限制：{entry.applicability}</p>
          <p className="break-all">真实摘录：{entry.excerpt_ids.join("、")}</p>
          <div className="flex flex-wrap gap-2">{entry.excerpt_ids.map((id) => {
            const excerpt = research.excerpts.find((item) => item.id === id);
            return excerpt && <Button key={id} type="button" variant="outline" className="h-auto min-h-11 max-w-full whitespace-normal break-all text-left" disabled={loading} onClick={() => void read(excerpt.url, excerpt.start)}>查看摘录 {id}（{excerpt.start}–{excerpt.end}）</Button>;
          })}</div>
          {entry.experience && <dl className="space-y-2">{Object.entries(entry.experience).map(([key, value]) => <div key={key}><dt className="text-muted-foreground">{({ public_actor: "公开作者/团队", published_at: "公开时间", scenario: "场景", action: "措施", result: "结果", limitations: "限制" } as Record<string, string>)[key] ?? key}</dt><dd className="break-words">{value}</dd></div>)}</dl>}
        </div>
      </details>)}</div>
      <p className="text-sm leading-relaxed">版本与条件：{research.report.version_conditions.join("；")}</p>
      <p className="text-sm leading-relaxed">报告已知缺口：{research.report.known_gaps.join("；") || "作者未登记其他缺口，以独立审查为准"}</p>
    </> : <p className="text-sm text-muted-foreground">尚无已保存的独立报告；当前执行状态见上方阶段与停止原因。</p>}
    {research.review_items.length > 0 && <details className="rounded-lg bg-muted/30 p-3"><summary className="cursor-pointer py-1 text-sm font-medium">实际审查结果（{research.review_items.length} 项）</summary><div className="mt-2 space-y-2">{research.review_items.map((item) => <p key={item.id} className="break-words text-sm leading-relaxed">{item.id} / {item.field} · {item.verdict}：{item.reason}</p>)}</div></details>}
    <div className="space-y-2"><h5 className="text-sm font-medium">已保存原文</h5>{research.sources.map((source) => <div key={source.url} className="min-w-0 rounded-lg border border-border p-3">
      <p className="break-all text-sm">{source.url}</p><p className="mt-1 text-sm text-muted-foreground">{source.characters.toLocaleString("zh-CN")} 字符 · 采集 {source.capture_status}（实际提取正文，不推断远端完整）</p>
      <Button type="button" variant="outline" className="mt-2 min-h-11" disabled={loading} onClick={() => void read(source.url)}>读取已保存原文</Button>
    </div>)}</div>
    {research.last_read && <p className="break-words text-sm text-muted-foreground">最近模型回读：{String(research.last_read.url)}，字符 {String(research.last_read.offset)}–{String(research.last_read.end)} / {String(research.last_read.total)}</p>}
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    {snapshot && <div aria-label="系统调研原文窗口" className="min-w-0 space-y-3 rounded-lg bg-muted/30 p-3">
      <p className="break-all text-sm">{snapshot.url}</p><p className="text-sm text-muted-foreground">字符 {snapshot.offset}–{snapshot.end} / {snapshot.total} · {snapshot.capture_status}</p>
      <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">{snapshot.text}</p>
      <div className="flex flex-wrap gap-2"><Button type="button" variant="outline" className="min-h-11" disabled={loading || snapshot.offset === 0} onClick={() => void read(snapshot.url, Math.max(0, snapshot.offset - 4000))}>上一段</Button><Button type="button" variant="outline" className="min-h-11" disabled={loading || snapshot.end >= snapshot.total} onClick={() => void read(snapshot.url, snapshot.end)}>下一段</Button></div>
    </div>}
  </section>;
}
