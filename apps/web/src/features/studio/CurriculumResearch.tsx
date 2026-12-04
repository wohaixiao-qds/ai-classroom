import { useState } from "react";

import { Button } from "../../components/ui/button";
import type { components } from "../../types/api.gen";
import { harnessErrorMessage, harnessRequest } from "./harnessRequest";
import { outlineMetadataText } from "./outlineText";

type Research = components["schemas"]["CurriculumResearchView"];
type Snapshot = components["schemas"]["CurriculumSnapshotView"];
const kinds = { knowledge: "领域知识", capability: "必要能力", method: "方法路径", experience: "公开经验" };

export function CurriculumResearch({ taskId, research }: { taskId: string; research: Research }) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const progressHistory = research.progress_history ?? [];
  const learningHistory = research.learning_history ?? (research.learning ? [research.learning] : []);

  async function read(url: string, offset = 0) {
    setError("");
    setLoading(true);
    try {
      setSnapshot(await harnessRequest<Snapshot>(`/api/v1/harness/tasks/${taskId}/curriculum-snapshot?${new URLSearchParams({ url, offset: String(offset), length: "4000" })}`));
    } catch (cause) { setError(harnessErrorMessage(cause)); }
    finally { setLoading(false); }
  }

  return <section aria-label="独立系统调研报告" className="studio-research-report min-w-0 space-y-4">
    <h4 className="font-medium">系统课程调研 · 独立报告</h4>
    <p className="break-words text-sm text-muted-foreground">阶段：{research.phase}；作者轮次 {research.author_turns}/{research.author_turn_limit}；{research.sources.length} 份真实来源。报告与大纲分别保存、分别审查。</p>
    {!research.policy_compatible && <p role="status" className="text-sm text-warning">历史调研执行政策已有变化；原接受成果仍按原字节与收据只读复用。重新执行调研仍须合法兼容判断。</p>}
    <p className="break-words text-sm">Store 状态：{research.admission.status}；程序 Gate：{research.admission.gate_passed === true ? "已通过" : research.admission.gate_passed === false ? "未通过" : "未登记"}；语义接受：{research.admission.semantic_verdict ?? "未登记"}；当前待审 {research.pending_review_count} 项。</p>
    {research.policy_correction && <details className="rounded-lg border border-border p-3 text-sm">
      <summary className="min-h-11 cursor-pointer font-medium">原检查点的审查政策兼容决定</summary>
      <p className="break-words">{String(research.policy_correction.compatibility_decision)}</p>
      <p>历史检查级停滞计数 {String(research.policy_correction.legacy_no_progress)} 保留；新判断来自具体问题历史回算，不清作者轮数、不追加资源。</p>
      <p className="break-all">旧政策：{String(research.policy_correction.from_policy_hash)}<br />新政策：{String(research.policy_correction.to_policy_hash)}<br />收据：{String(research.policy_correction.receipt_hash)}</p>
    </details>}
    {(research.issue_progress ?? []).length > 0 && <details className="rounded-lg border border-border p-3 text-sm">
      <summary className="min-h-11 cursor-pointer font-medium">具体问题变化（检查 ID 与问题身份分开）</summary>
      {(research.issue_progress ?? []).map((row, index) => <div key={index} className="mt-3 space-y-1 break-words">
        <p className="break-all">审查 {index + 1} · 候选 {String(row.candidate_hash)}</p>
        <p>已解决 {Array.isArray(row.resolved) ? row.resolved.length : 0}；仍存在 {Array.isArray(row.persisted) ? row.persisted.length : 0}；新发现 {Array.isArray(row.newly_detected) ? row.newly_detected.length : 0}；同错复发 {Array.isArray(row.recurred) ? row.recurred.length : 0}。</p>
        <p>净改善 {String(row.net_improvement)}；有效进展 {row.progress === true ? "有" : "无"}；具体问题连续无进展 {String(row.no_progress)}。</p>
        <p className="text-muted-foreground">新发现不自动归因为作者新引入，具体断言和证据须核对。</p>
      </div>)}
    </details>}
    {(research.review_batches ?? []).length > 0 && <details className="rounded-lg border border-border p-3 text-sm">
      <summary className="min-h-11 cursor-pointer font-medium">增量审查的实际输入与复用</summary>
      {(research.review_batches ?? []).map((batch, index) => <p key={index} className="mt-2 break-all">请求 {index + 1}：{Array.isArray(batch.requested_ids) ? batch.requested_ids.join("、") : "未记录"}；证据正文上下文 {Array.isArray(batch.entry_context_ids) ? batch.entry_context_ids.length : 0} 条；{batch.valid === true ? "完整有效" : "未完整通过"}；输入 hash {String(batch.input_hash)}</p>)}
    </details>}
    {progressHistory.length > 0 && <details className="rounded-lg bg-muted/30 p-3">
      <summary className="min-h-11 cursor-pointer text-sm font-medium">逐轮实际进展（{progressHistory.length} 轮）</summary>
      <ol className="space-y-3">{progressHistory.map((progress) => <li key={progress.turn} className="break-words text-sm leading-relaxed">
        <p>第 {progress.turn} 轮 · {progress.tools.join("、") || "未调用工具"}：新增来源 {progress.new_sources}，线索 {progress.new_leads}，正文 {progress.new_characters} 字符；报告{progress.report_changed ? "已变更" : "未变更"}。</p>
        {(progress.react_steps ?? []).length > 0 ? <ul className="my-2 space-y-3 border-y border-border py-3">{(progress.react_steps ?? []).map((step, index) => <li key={index}>
          <p>行动：{step.tool}；目标：{step.action.goal ?? "行动协议未通过，未执行"}</p>
          <p>反馈依据：{outlineMetadataText(step.action.based_on ?? "未提交")}</p>
          <p>预期产物：{outlineMetadataText(step.action.expected_output ?? "未提交")}（预期不等于已完成）</p>
          <p className="whitespace-pre-wrap">实际观察：{step.observation_preview}</p>
          {step.error && <p className="text-warning">错误：{step.error}</p>}
        </li>)}</ul> : <p className="text-muted-foreground">历史轮次未记录 ReAct 行动摘要，不能追认为已按新协议执行。</p>}
        <p className="text-muted-foreground">下一步：{progress.next_action}</p>
      </li>)}</ol>
    </details>}
    {research.issues.length > 0 && <div role="status" className="space-y-2 text-sm text-warning">{research.issues.map((issue, index) => <p key={index} className="break-words">{issue}</p>)}</div>}
    {(research.recalled_lessons ?? []).length > 0 && <details className="rounded-lg border border-border p-3">
      <summary className="min-h-11 cursor-pointer text-sm font-medium">本次带入的同类教训（{research.recalled_lessons?.length} 条）</summary>
      <p className="text-sm text-muted-foreground">候选教训是待验证资料，不是研究来源、通过凭据或系统强规则。</p>
      {(research.recalled_lessons ?? []).map((lesson) => <div key={lesson.id} className="mt-3 space-y-1 text-sm">
        <p className="break-all">{lesson.id} · {lesson.status === "approved" ? "已审核" : "候选待验证"}</p>
        <p className="whitespace-pre-wrap break-words">{outlineMetadataText(lesson.text)}</p>
        <p className="break-all text-xs text-muted-foreground">来源 Attempt：{String(lesson.origin.attempt_id ?? lesson.origin.worker_attempt_id ?? "unknown")}</p>
      </div>)}
    </details>}
    {learningHistory.map((learning, index) => <details key={learning.attempt_id ?? index} className="rounded-lg border border-border p-3">
      <summary className="min-h-11 cursor-pointer text-sm font-medium">Attempt {learning.attempt_id?.slice(0, 8) ?? "未知"} · 复盘与轨迹归档 · {({ generated: "已生成候选教训", facts_only: "仅事实摘要", not_needed: "成功轨迹已归档" } as Record<string, string>)[learning.status] ?? learning.status}</summary>
      <div className="space-y-2 text-sm leading-relaxed">
        <p>业务结果：{learning.business_outcome}；复盘不修改原验收结论。</p>
        <p className="break-all">轨迹：{learning.episode_ref}<br />SHA-256：{learning.episode_hash}</p>
        <p>程序保存的事实：{learning.facts.map(outlineMetadataText).join("；")}</p>
        <p>待验证原因：{learning.hypotheses.map(outlineMetadataText).join("；") || "未提出额外归因"}</p>
        {learning.next_action && <p>下次动作：{learning.next_action}</p>}
        {learning.applies_when && <p>适用：{learning.applies_when}</p>}
        {learning.not_applicable_when && <p>不适用：{learning.not_applicable_when}</p>}
        <p className="break-all">候选教训：{learning.lesson_ids.join("、") || "未新增"}</p>
        {learning.diagnostic && <p>复盘诊断：{learning.diagnostic}</p>}
        <details><summary className="cursor-pointer py-2">复盘真实模型收据（{learning.request_receipts.length} 次）</summary><pre className="whitespace-pre-wrap break-all text-xs">{JSON.stringify(learning.request_receipts, null, 2)}</pre></details>
      </div>
    </details>)}
    {research.report ? <>
      <h5 className="font-medium">{research.report.title}</h5>
      <p className="whitespace-pre-wrap text-sm leading-relaxed">{outlineMetadataText(research.report.overview)}</p>
      <p className="break-all text-xs text-muted-foreground">报告 SHA-256：{research.report_hash}</p>
      <div className="space-y-2">{research.report.entries.map((entry) => <details key={entry.id} className="rounded-lg border border-border p-3">
        <summary className="cursor-pointer break-words py-1 text-sm font-medium">{kinds[entry.kind]} · {entry.id} · {entry.statement}</summary>
        <div className="mt-3 space-y-2 text-sm leading-relaxed">
          <p>性质：{entry.basis === "source_fact" ? "来源事实（语义以审查为准）" : "教学设计判断"}</p>
          <p className="break-words">关联目标：{entry.requirement_ids.join("、")}；先修：{entry.prerequisite_ids.join("、") || "无条目先修"}</p>
          <p className="break-words">适用与限制：{outlineMetadataText(entry.applicability)}</p>
          <p className="break-all">真实摘录：{entry.excerpt_ids.join("、")}</p>
          <div className="flex flex-wrap gap-2">{entry.excerpt_ids.map((id) => {
            const excerpt = research.excerpts.find((item) => item.id === id);
            return excerpt && <Button key={id} type="button" variant="outline" className="h-auto min-h-11 max-w-full whitespace-normal break-all text-left" disabled={loading} onClick={() => void read(excerpt.url, excerpt.start)}>查看摘录 {id}（{excerpt.start}–{excerpt.end}）</Button>;
          })}</div>
          {entry.experience && <dl className="space-y-2">{Object.entries(entry.experience).map(([key, value]) => <div key={key}><dt className="text-muted-foreground">{({ public_actor: "公开作者/团队", published_at: "公开时间", scenario: "场景", action: "措施", result: "结果", limitations: "限制" } as Record<string, string>)[key] ?? key}</dt><dd className="break-words">{value}</dd></div>)}</dl>}
        </div>
      </details>)}</div>
      <p className="text-sm leading-relaxed">版本与条件：{research.report.version_conditions.map(outlineMetadataText).join("；")}</p>
      <p className="text-sm leading-relaxed">报告已知缺口：{research.report.known_gaps.map(outlineMetadataText).join("；") || "作者未登记其他缺口，以独立审查为准"}</p>
    </> : <p className="text-sm text-muted-foreground">尚无已保存的独立报告；当前执行状态见上方阶段与停止原因。</p>}
    {research.review_items.length > 0 && <details className="rounded-lg bg-muted/30 p-3"><summary className="cursor-pointer py-1 text-sm font-medium">实际审查结果（{research.review_items.length} 项）</summary><div className="mt-2 space-y-2">{research.review_items.map((item) => <p key={item.id} className="break-words text-sm leading-relaxed">{item.id} / {outlineMetadataText(item.field)} · {item.verdict}：{outlineMetadataText(item.reason)}</p>)}</div></details>}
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
