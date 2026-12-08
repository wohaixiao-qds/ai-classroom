import { useState } from "react";

import { Button } from "../../components/ui/button";
import type { components } from "../../types/api.gen";
import { harnessErrorMessage, harnessRequest } from "./harnessRequest";
import { outlineMetadataText } from "./outlineText";

type Research = components["schemas"]["CurriculumResearchView"];
type Snapshot = components["schemas"]["CurriculumSnapshotView"];
const kinds = { knowledge: "背景知识", capability: "需要具备的能力", method: "学习方法", experience: "实践经验" };
const ADMISSION_STATUS: Record<string, string> = {
  ready: "等待整理", running: "正在整理", candidate_saved: "内容已保存，等待检查",
  awaiting_review: "等待检查", accepted: "已通过检查", needs_revision: "需要修改",
  retry_wait: "等待继续", blocked: "暂时无法继续", invalidated: "内容有更新，需要重新检查",
};
const CONTENT_VERDICT: Record<string, string> = {
  supported: "有资料依据", partial: "部分内容有依据", unsupported: "部分内容尚无资料依据",
  uncertain: "暂时无法判断", unreviewed: "尚未完成核对",
};

function contentVerdict(value: string | null) {
  return value ? CONTENT_VERDICT[value] ?? "结果待核对" : "尚无结果";
}

function learnerIssueMessage(issue: string) {
  const text = issue.toLocaleLowerCase();
  if (text.includes("local_resource_exhausted") || text.includes("budget_exhausted")) {
    return "这次资料整理已达到当前可用资源上限，结果可能还不完整。先查看已整理的资料和待核对内容；如需继续，请先确认可用资源。";
  }
  if (text.includes("no_progress") || text.includes("连续两轮无新增") || text.includes("两次修订审查无同源净进展")) {
    return "资料整理连续几次没有新的进展，系统已暂停重复处理。先查看已找到的资料和待核对内容，再决定是否调整学习范围。";
  }
  if (text.includes("author_response_incomplete") || text.includes("review_unavailable") || text.includes("review_incomplete")) {
    return "本次资料整理或核对没有完整完成，课程计划可能还不完整。先查看已保存的资料和进度，再决定是否需要继续检查。";
  }
  if (text.includes("未提交报告") || text.includes("report_validation_rejected")) {
    return "课程资料报告还没有通过检查，暂时不能确认这份课程计划。先查看下面已整理的资料和待核对内容，再决定是否调整学习范围。";
  }
  return "课程资料整理或核对没有完成，当前课程计划可能不完整。请先查看已保存的资料和待核对内容；具体技术原因可在下方查看。";
}

export function CurriculumResearch({ taskId, research }: { taskId: string; research: Research }) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const progressHistory = research.progress_history ?? [];
  const learningHistory = research.learning_history ?? (research.learning ? [research.learning] : []);
  const learnerIssues = [...new Set(research.issues.map(learnerIssueMessage))];

  async function read(url: string, offset = 0) {
    setError("");
    setLoading(true);
    try {
      setSnapshot(await harnessRequest<Snapshot>(`/api/v1/harness/tasks/${taskId}/curriculum-snapshot?${new URLSearchParams({ url, offset: String(offset), length: "4000" })}`));
    } catch (cause) { setError(harnessErrorMessage(cause)); }
    finally { setLoading(false); }
  }

  return <section aria-label="课程资料与来源依据" className="studio-research-report min-w-0 space-y-4">
    <h4 className="font-medium">课程资料与来源依据</h4>
    <p className="break-words text-sm text-muted-foreground">已整理 {research.sources.length} 份公开资料。下面列出本课程参考的内容和原文；技术检查过程可在下方展开查看。</p>
    {!research.policy_compatible && <p role="status" className="text-sm text-warning">这批资料沿用原来的检查结果；由于检查规则后来有变化，重新整理前需要先确认旧结果仍可沿用。</p>}
    {research.pending_review_count > 0 && <p role="status" className="text-sm text-warning">仍有 {research.pending_review_count} 项资料尚未完成核对，完成前请结合原文判断。</p>}
    {learnerIssues.length > 0 && <div role="status" className="space-y-2 text-sm text-warning"><p className="font-medium">资料整理暂时没有完成</p><ul className="list-disc space-y-1 pl-5">{learnerIssues.map((issue, index) => <li key={index} className="break-words">{issue}</li>)}</ul></div>}
    <details className="rounded-lg border border-border p-3 text-sm">
      <summary className="min-h-11 cursor-pointer content-center font-medium">{research.issues.length > 0 ? "暂停原因与技术记录" : "整理过程与技术记录（通常无需查看）"}</summary>
      <div className="space-y-4 pt-3">
    <p className="break-words">本轮资料整理进行了 {research.author_turns} 轮；{research.pending_review_count > 0 ? `还有 ${research.pending_review_count} 项内容等待核对。` : "各项检查详情见下方记录。"}</p>
    <p className="break-words">资料整理：{ADMISSION_STATUS[research.admission.status] ?? "状态待核对"}；系统自动检查：{research.admission.gate_passed === true ? "通过" : research.admission.gate_passed === false ? "未通过" : "尚无结果"}；内容核对：{contentVerdict(research.admission.semantic_verdict)}。</p>
    <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：原始检查状态</summary><p className="break-all">资料整理状态：{research.admission.status}<br />内容核对结果：{research.admission.semantic_verdict ?? "未记录"}</p></details>
    {research.policy_correction && <details className="rounded-lg border border-border p-3 text-sm">
      <summary className="min-h-11 cursor-pointer font-medium">技术详情：旧检查规则衔接记录</summary>
      <p className="break-words">{String(research.policy_correction.compatibility_decision)}</p>
      <p>旧规则记录的连续无进展次数：{String(research.policy_correction.legacy_no_progress)}；作者轮数和资源记录均保留。</p>
      <p className="break-all">旧规则校验值：{String(research.policy_correction.from_policy_hash)}<br />新规则校验值：{String(research.policy_correction.to_policy_hash)}<br />记录校验值：{String(research.policy_correction.receipt_hash)}</p>
    </details>}
    {(research.issue_progress ?? []).length > 0 && <details className="rounded-lg border border-border p-3 text-sm">
      <summary className="min-h-11 cursor-pointer font-medium">各轮检查发现的问题变化</summary>
      {(research.issue_progress ?? []).map((row, index) => <div key={index} className="mt-3 space-y-1 break-words">
        <p className="break-all">审查 {index + 1} · 候选 {String(row.candidate_hash)}</p>
        <p>已解决 {Array.isArray(row.resolved) ? row.resolved.length : 0}；仍存在 {Array.isArray(row.persisted) ? row.persisted.length : 0}；新发现 {Array.isArray(row.newly_detected) ? row.newly_detected.length : 0}；同错复发 {Array.isArray(row.recurred) ? row.recurred.length : 0}。</p>
        <p>净改善 {String(row.net_improvement)}；有效进展 {row.progress === true ? "有" : "无"}；具体问题连续无进展 {String(row.no_progress)}。</p>
        <p className="text-muted-foreground">新发现不自动归因为作者新引入，具体断言和证据须核对。</p>
      </div>)}
    </details>}
    {(research.review_batches ?? []).length > 0 && <details className="rounded-lg border border-border p-3 text-sm">
      <summary className="min-h-11 cursor-pointer font-medium">分批检查与复用记录</summary>
      {(research.review_batches ?? []).map((batch, index) => <p key={index} className="mt-2 break-all">请求 {index + 1}：{Array.isArray(batch.requested_ids) ? batch.requested_ids.join("、") : "未记录"}；证据正文上下文 {Array.isArray(batch.entry_context_ids) ? batch.entry_context_ids.length : 0} 条；{batch.valid === true ? "完整有效" : "未完整通过"}；输入 hash {String(batch.input_hash)}</p>)}
    </details>}
    {progressHistory.length > 0 && <details className="rounded-lg bg-muted/30 p-3">
      <summary className="min-h-11 cursor-pointer text-sm font-medium">每轮整理进展（{progressHistory.length} 轮）</summary>
      <ol className="space-y-3">{progressHistory.map((progress) => <li key={progress.turn} className="break-words text-sm leading-relaxed">
        <p>第 {progress.turn} 轮 · {progress.tools.join("、") || "未调用工具"}：新增来源 {progress.new_sources}，线索 {progress.new_leads}，正文 {progress.new_characters} 字符；报告{progress.report_changed ? "已变更" : "未变更"}。</p>
        {(progress.react_steps ?? []).length > 0 ? <ul className="my-2 space-y-3 border-y border-border py-3">{(progress.react_steps ?? []).map((step, index) => <li key={index}>
          <p>行动：{step.tool}；目标：{step.action.goal ?? "行动协议未通过，未执行"}</p>
          <p>反馈依据：{outlineMetadataText(step.action.based_on ?? "未提交")}</p>
          <p>预期产物：{outlineMetadataText(step.action.expected_output ?? "未提交")}（预期不等于已完成）</p>
          <p className="whitespace-pre-wrap">实际观察：{step.observation_preview}</p>
          {step.error && <p className="text-warning">错误：{step.error}</p>}
        </li>)}</ul> : <p className="text-muted-foreground">较早的整理记录没有保存这部分操作详情。</p>}
        <p className="text-muted-foreground">下一步：{progress.next_action}</p>
      </li>)}</ol>
    </details>}
    {research.issues.length > 0 && <details className="rounded-lg border border-warning/30 p-3 text-sm"><summary className="min-h-11 cursor-pointer content-center font-medium">查看原始错误信息（技术详情）</summary><ul className="space-y-2 pt-2">{research.issues.map((issue, index) => <li key={index} className="break-words font-mono text-xs">{issue}</li>)}</ul></details>}
    {(research.recalled_lessons ?? []).length > 0 && <details className="rounded-lg border border-border p-3">
      <summary className="min-h-11 cursor-pointer text-sm font-medium">参考以往的整理经验（{research.recalled_lessons?.length} 条）</summary>
      <p className="text-sm text-muted-foreground">这些是过去整理时留下的建议，尚未确认是否适用于本次，也不能代替公开资料。</p>
      {(research.recalled_lessons ?? []).map((lesson) => <div key={lesson.id} className="mt-3 space-y-1 text-sm">
        <p>{lesson.status === "approved" ? "已核对，可供参考" : "尚未确认是否适用于本次"}</p>
        <p className="whitespace-pre-wrap break-words">{outlineMetadataText(lesson.text)}</p>
        <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：来源记录编号</summary><p className="break-all">建议编号：{lesson.id}<br />运行编号：{String(lesson.origin.attempt_id ?? lesson.origin.worker_attempt_id ?? "未记录")}</p></details>
      </div>)}
    </details>}
    {learningHistory.map((learning, index) => <details key={learning.attempt_id ?? index} className="rounded-lg border border-border p-3">
      <summary className="min-h-11 cursor-pointer text-sm font-medium">整理复盘记录 · {({ generated: "留下改进建议", facts_only: "整理了过程记录", not_needed: "已保存整理过程" } as Record<string, string>)[learning.status] ?? "记录状态待核对"}</summary>
      <div className="space-y-2 text-sm leading-relaxed">
        <p>本次整理过程中确认的情况：{learning.facts.map(outlineMetadataText).join("；") || "没有额外记录"}</p>
        <p>还需要核实的原因：{learning.hypotheses.map(outlineMetadataText).join("；") || "没有提出其他原因"}</p>
        {learning.next_action && <p>下次整理时可以：{learning.next_action}</p>}
        {learning.applies_when && <p>这些建议适用于：{learning.applies_when}</p>}
        {learning.not_applicable_when && <p>这些建议不适用于：{learning.not_applicable_when}</p>}
        {learning.lesson_ids.length > 0 && <p>留下了 {learning.lesson_ids.length} 条待参考建议。</p>}
        {learning.diagnostic && <p>补充说明：{learning.diagnostic}</p>}
        <details><summary className="min-h-11 cursor-pointer">技术详情：运行编号、存档校验与模型记录</summary><p className="break-all">处理结果：{learning.business_outcome}<br />运行编号：{learning.attempt_id ?? "未记录"}<br />存档位置：{learning.episode_ref}<br />SHA-256：{learning.episode_hash}<br />建议编号：{learning.lesson_ids.join("、") || "无"}</p><pre className="whitespace-pre-wrap break-all text-xs">{JSON.stringify(learning.request_receipts, null, 2)}</pre></details>
      </div>
    </details>)}
      </div>
    </details>
    {research.report ? <>
      <h5 className="font-medium">{research.report.title}</h5>
      <p className="text-sm text-muted-foreground">以下摘要由 AI 根据公开资料整理。展开具体条目，可以查看对应来源和原文。</p>
      <p className="whitespace-pre-wrap text-sm leading-relaxed">{outlineMetadataText(research.report.overview)}</p>
      <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">资料报告校验信息</summary><p className="break-all">SHA-256：{research.report_hash}</p></details>
      <div className="space-y-2">{research.report.entries.map((entry) => <details key={entry.id} className="rounded-lg border border-border p-3">
        <summary className="cursor-pointer break-words py-2 text-sm font-medium"><span className="mr-2 text-muted-foreground">{kinds[entry.kind]}</span>{entry.statement}</summary>
        <div className="mt-3 space-y-2 text-sm leading-relaxed">
          <p>这项内容来自：{entry.basis === "source_fact" ? "参考资料，仍需结合原文理解" : "课程设计安排"}</p>
          <p className="break-words">适用范围与限制：{outlineMetadataText(entry.applicability)}</p>
          <div className="flex flex-wrap gap-2">{entry.excerpt_ids.map((id) => {
            const excerpt = research.excerpts.find((item) => item.id === id);
            return excerpt && <Button key={id} type="button" variant="outline" className="h-auto min-h-11 max-w-full whitespace-normal break-all text-left" disabled={loading} onClick={() => void read(excerpt.url, excerpt.start)}>阅读对应原文摘录</Button>;
          })}</div>
          <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：课程目标和资料编号</summary><p>关联目标：{entry.requirement_ids.join("、")}；相关先修项：{entry.prerequisite_ids.join("、") || "无"}；原文摘录编号：{entry.excerpt_ids.join("、") || "未指定"}</p></details>
          {entry.experience && <dl className="space-y-2">{Object.entries(entry.experience).map(([key, value]) => <div key={key}><dt className="text-muted-foreground">{({ public_actor: "公开作者/团队", published_at: "公开时间", scenario: "场景", action: "措施", result: "结果", limitations: "限制" } as Record<string, string>)[key] ?? key}</dt><dd className="break-words">{value}</dd></div>)}</dl>}
        </div>
      </details>)}</div>
      <p className="text-sm leading-relaxed">适用范围：{research.report.version_conditions.map(outlineMetadataText).join("；")}</p>
      <p className="text-sm leading-relaxed">目前还没有覆盖的内容：{research.report.known_gaps.map(outlineMetadataText).join("；") || "暂未登记"}</p>
    </> : <p className="text-sm text-muted-foreground">完整的课程资料报告尚未准备好。已保存的资料仍可在下方查看。</p>}
    <div className="space-y-2"><h5 className="text-sm font-medium">已整理的原始资料</h5>{research.sources.map((source) => <div key={source.url} className="min-w-0 rounded-lg border border-border p-3">
      <p className="break-all text-sm">{source.url}</p><p className="mt-1 text-sm text-muted-foreground">已保存 {source.characters.toLocaleString("zh-CN")} 个字符</p>
      <Button type="button" variant="outline" className="mt-2 min-h-11" disabled={loading} onClick={() => void read(source.url)}>{loading ? "正在读取…" : "阅读保存的原文"}</Button>
    </div>)}</div>
    {error && <div role="alert" className="space-y-1 text-sm text-destructive"><p>这段原文暂时打不开，请稍后再试。</p><details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：查看读取错误</summary><p className="break-words">{error}</p></details></div>}
    {snapshot && <div aria-label="系统调研原文窗口" className="min-w-0 space-y-3 rounded-lg bg-muted/30 p-3">
      <h5 className="font-medium">网页原文</h5><p className="break-all text-sm text-muted-foreground">{snapshot.url}</p><p className="text-sm text-muted-foreground">第 {snapshot.offset}–{snapshot.end} 个字符，共 {snapshot.total} 个</p>
      <p className="whitespace-pre-wrap break-words text-sm leading-relaxed">{snapshot.text}</p>
      <div className="flex flex-wrap gap-2"><Button type="button" variant="outline" className="min-h-11" disabled={loading || snapshot.offset === 0} onClick={() => void read(snapshot.url, Math.max(0, snapshot.offset - 4000))}>上一段</Button><Button type="button" variant="outline" className="min-h-11" disabled={loading || snapshot.end >= snapshot.total} onClick={() => void read(snapshot.url, snapshot.end)}>下一段</Button></div>
    </div>}
  </section>;
}
