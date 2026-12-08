import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Button } from "../../components/ui/button";
import type { components } from "../../types/api.gen";
import { HarnessRequestError, harnessErrorMessage, harnessRequest, jsonRequest } from "./harnessRequest";
import { learnerNextStep } from "./learnerNextStep";
import { outlineMetadataText, outlinePrerequisiteItems } from "./outlineText";

type Detail = components["schemas"]["HarnessTaskDetail"];
type View = components["schemas"]["OutlineCourseView"];
type Authorization = components["schemas"]["OutlineCourseAuthorization"];

function errorDetails(cause: unknown): string {
  if (cause instanceof HarnessRequestError) return `HTTP ${cause.status} · ${cause.code}: ${cause.message}`;
  return cause instanceof Error ? cause.message : String(cause);
}

/** One explicit authorization; polling and reload only read the same linked course. */
export function OutlineCourse({ taskId, onChildRead }: {
  taskId: string;
  onChildRead?: (parentTaskId: string, child: Detail) => void;
}) {
  const [view, setView] = useState<View | null>(null);
  const [child, setChild] = useState<Detail | null>(null);
  const [readError, setReadError] = useState<unknown>(null);
  const [actionError, setActionError] = useState<unknown>(null);
  const [retryCount, setRetryCount] = useState(0);
  const [checked, setChecked] = useState(false);
  const [name, setName] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [resourcePolicy, setResourcePolicy] = useState<"cost-control-v1" | "hy4-autonomy-v1">("cost-control-v1");
  const url = `/api/v1/harness/tasks/${taskId}/outline-course`;
  useEffect(() => {
    let stopped = false;
    let reading = false;
    const controller = new AbortController();
    async function read() {
      if (stopped || reading) return;
      reading = true;
      try {
        const value = await harnessRequest<View>(`${url}?resource_policy_version=${resourcePolicy}`, { signal: controller.signal });
        if (!stopped) { setView(value); setReadError(null); setActionError(null); }
        if (!stopped && value.child_task_id) {
          const detail = await harnessRequest<Detail>(`/api/v1/harness/tasks/${value.child_task_id}`, { signal: controller.signal });
          if (!stopped) { setChild(detail); onChildRead?.(taskId, detail); }
        }
      }
      catch (cause) { if (!stopped) setReadError(cause); }
      finally { reading = false; }
    }
    void read();
    const timer = setInterval(() => { if (!document.hidden) void read(); }, 5000);
    return () => { stopped = true; controller.abort(); clearInterval(timer); };
  }, [url, taskId, onChildRead, resourcePolicy, retryCount]);
  async function authorize() {
    if (!view || busy) return;
    setBusy(true); setActionError(null);
    const request: Authorization = { expected_handoff_hash: view.handoff_hash, confirmed: true,
      confirmed_by: name.trim(), reason: reason.trim(), resource_policy_version: resourcePolicy };
    try { setView(await harnessRequest<View>(url, jsonRequest(request))); }
    catch (cause) { setActionError(cause); }
    finally { setBusy(false); }
  }
  return <section id={`first-course-preparation-${taskId}`} aria-label="开始第一课" className="scroll-mt-6 space-y-4 rounded-lg border border-primary/30 p-4">
    <h4 tabIndex={-1} className="font-semibold focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">下一步：准备第一课</h4>
    {!view && !readError && <p role="status">正在读取第一课的安排…</p>}
    {!view && readError !== null && <div role="alert" className="space-y-2 text-sm">
      <p>暂时无法读取第一课的安排。你可以重试；如果问题仍在，请展开技术详情。</p>
      <Button type="button" variant="outline" className="min-h-11" onClick={() => setRetryCount((count) => count + 1)}>重新读取安排</Button>
      <details><summary className="min-h-11 cursor-pointer">技术详情：查看请求错误</summary><p className="break-words">{errorDetails(readError)}</p></details>
    </div>}
    {view && <>
      {readError !== null && <div role="status" className="space-y-2 rounded-lg bg-muted/40 p-3 text-sm">
        <p>暂时没有读到最新进度，下面显示的是最近一次读取到的安排。</p>
        <Button type="button" variant="outline" className="min-h-11" onClick={() => setRetryCount((count) => count + 1)}>重新读取进度</Button>
        <details><summary className="min-h-11 cursor-pointer">技术详情：查看请求错误</summary><p className="break-words">{errorDetails(readError)}</p></details>
      </div>}
      {actionError !== null && <div role="alert" className="space-y-2 rounded-lg border border-warning/30 p-3 text-sm">
        <p>{actionError instanceof HarnessRequestError && actionError.costDecision ? harnessErrorMessage(actionError) : "这次操作还没有收到明确结果。正在读取最新状态，请先不要重复提交。"}</p>
        <details><summary className="min-h-11 cursor-pointer">技术详情：查看操作错误</summary><p className="break-words">{errorDetails(actionError)}</p></details>
        <Button type="button" variant="outline" className="min-h-11" onClick={() => setRetryCount((count) => count + 1)}>重新读取当前状态</Button>
      </div>}
      <p className="text-sm leading-relaxed text-muted-foreground">课程范围和学习目标已显示在上方。确认后会整理资料、编写课程内容并进行检查；完成后你仍会先预览，再决定是否采用。</p>
      <details className="rounded-lg border border-border px-3">
        <summary className="min-h-11 cursor-pointer content-center font-medium">第一课的学习目标、练习与检查方式</summary>
        <div className="space-y-3 pb-3 text-sm leading-relaxed [overflow-wrap:anywhere]">
          <div><p className="font-medium">完整学习目标</p><p>{outlineMetadataText(view.contract.goal)}</p></div>
          <div><p className="font-medium">课程范围</p><ul className="list-disc pl-5">{view.contract.scope.included.map((item, index) => <li key={`${item}-${index}`}>{outlineMetadataText(item)}</li>)}</ul>
            {(view.contract.scope.excluded?.length ?? 0) > 0 && <><p className="mt-2 font-medium">本课暂不讲</p><ul className="list-disc pl-5">{view.contract.scope.excluded?.map((item, index) => <li key={`${item}-${index}`}>{outlineMetadataText(item)}</li>)}</ul></>}</div>
          <div><p className="font-medium">可以这样练习</p><ul className="list-disc pl-5">{view.contract.operations.map((op) => <li key={op.id}>{outlineMetadataText(op.action)}<span className="block text-muted-foreground">练习后可以对照：{outlineMetadataText(op.evidence_of_mastery)}</span></li>)}</ul></div>
          <div><p className="font-medium">学到什么程度算掌握</p><ul className="list-disc pl-5">{view.contract.pass_criteria.map((criterion) => <li key={criterion.id}>{outlineMetadataText(criterion.description)}</li>)}</ul></div>
          {(view.contract.prerequisites ?? []).length > 0 && <div className="rounded-lg border border-border bg-muted/20 p-3"><p className="font-medium">开始前可以了解</p><ul className="mt-1 list-disc pl-5">{(view.contract.prerequisites ?? []).flatMap((p, index) => outlinePrerequisiteItems([p.name]).map((item, itemIndex) => <li key={`${p.name}-${index}-${itemIndex}`}>{item}{p.status === "confirmed" ? "（你已确认了解）" : ""}</li>))}</ul>
            {(view.contract.prerequisites ?? []).some((p) => p.status !== "confirmed") && <p className="mt-2 text-sm text-muted-foreground">这些是学习建议，不会阻止你开始。熟悉的内容可以跳过，不熟悉的再按需补充。</p>}</div>}
          {view.contract.applicability.conditions.length > 0 && <div><p className="font-medium">适合哪些学习情况</p><ul className="list-disc pl-5">{view.contract.applicability.conditions.map((item, index) => <li key={`${item}-${index}`}>{outlineMetadataText(item)}</li>)}</ul></div>}
          {(view.contract.applicability.limitations?.length ?? 0) > 0 && <div><p className="font-medium">学习前值得留意</p><ul className="list-disc pl-5">{view.contract.applicability.limitations?.map((item, index) => <li key={`${item}-${index}`}>{outlineMetadataText(item)}</li>)}</ul></div>}
          {view.authorized_changes.length > 0 && <div><p className="font-medium">本课计划中的补充说明</p><ul className="list-disc pl-5">{view.authorized_changes.map((change) => <li key={change}>{outlineMetadataText(change)}</li>)}</ul></div>}
        </div>
      </details>
      <details className="rounded-lg border border-border px-3">
        <summary className="min-h-11 cursor-pointer content-center font-medium">AI 服务与费用说明</summary>
        <div className="space-y-2 pb-3 text-sm [overflow-wrap:anywhere]">
          <p>这门课会使用 AI 来整理资料、编写课程内容并进行检查。目前无法确认实际费用。</p>
          <p>{view.resource_policy.version === "cost-control-v1"
            ? "选择稍后开始后，第一课计划会先保存，不会马上运行。之后查看 AI 可用资源，完成授权后再决定是否开始。"
            : "选择现在开始后，第一课会立即开始准备，最多准备 2.5 小时；AI 请求最多 360 次。"}</p>
          <details><summary className="min-h-11 cursor-pointer">技术详情：模型与资源记录</summary><p>AI 模型：{String(view.model_policy.model)}。{view.resource_policy.version === "cost-control-v1" ? "可用额度由 AI 可用资源中的账户和本次任务授权共同决定。" : "最长运行 2.5 小时、最多 360 次请求。"}</p>
            <p className="break-all text-xs text-muted-foreground">关联计划编号 {view.parent_task_id} · 课程编号 {view.node_id}<br />大纲版本与确认记录 {String(view.binding.revision_id)} · {String(view.binding.decision_id)}<br />学习内容核对记录：{String(view.binding.contract_mapping_hash)} / {view.contract_hash} / {view.handoff_hash}<br />原学习要求记录 {view.original_contract_hash}<br />模型与资源规则记录：{view.model_policy_hash} · {view.resource_policy_hash}</p></details>
        </div>
      </details>
      {view.child_task_id ? <div role="status" className="space-y-2">
        <p>{child?.task.task_id === view.child_task_id ? learnerNextStep(child) : "第一课计划已保存，正在读取准备进度。"}</p>
        {view.dispatch_error && <div className="space-y-1 text-destructive">
          <p>第一课计划已保存，但还没有开始准备。打开课程准备进度，查看原因和下一步。</p>
          <details className="text-sm text-muted-foreground"><summary className="min-h-11 cursor-pointer">查看技术错误信息</summary><p className="break-words">{view.dispatch_error}</p></details>
        </div>}
        <Link className="mr-4 inline-flex min-h-11 items-center text-primary underline underline-offset-4" to={`/studio?task=${view.child_task_id}#harness-tasks`}>查看课程准备进度</Link>
        {child?.task.task_id === view.child_task_id && child.preview
          ? <Link className="inline-flex min-h-11 items-center text-primary underline underline-offset-4" to={`/harness/${view.child_task_id}/preview`}>预览第一课正文</Link>
          : null}
      </div> : <div className="space-y-3">
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">你想怎么开始？</legend>
          <div className="grid gap-2 sm:grid-cols-2">
            <label className={`flex min-h-24 cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm ${resourcePolicy === "cost-control-v1" ? "border-primary bg-primary/5" : "border-border"}`}>
              <input type="radio" name={`course-start-${taskId}`} value="cost-control-v1" checked={resourcePolicy === "cost-control-v1"} disabled={busy}
                onChange={() => { setResourcePolicy("cost-control-v1"); setView(null); setChecked(false); setReadError(null); setActionError(null); }} className="mt-1 size-4 accent-primary" />
              <span><strong className="block">稍后开始</strong><span className="mt-1 block leading-relaxed text-muted-foreground">先保存第一课计划，不会马上运行。保存后可查看可用资源，再决定是否开始。</span></span>
            </label>
            <label className={`flex min-h-24 cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm ${resourcePolicy === "hy4-autonomy-v1" ? "border-primary bg-primary/5" : "border-border"}`}>
              <input type="radio" name={`course-start-${taskId}`} value="hy4-autonomy-v1" checked={resourcePolicy === "hy4-autonomy-v1"} disabled={busy}
                onChange={() => { setResourcePolicy("hy4-autonomy-v1"); setView(null); setChecked(false); setReadError(null); setActionError(null); }} className="mt-1 size-4 accent-primary" />
              <span><strong className="block">现在开始准备</strong><span className="mt-1 block leading-relaxed text-muted-foreground">确认后立即开始准备；最长 2.5 小时，最多发出 360 次 AI 请求。实际费用暂时无法确认。</span></span>
            </label>
          </div>
        </fieldset>
        {resourcePolicy === "cost-control-v1" && <Link className="inline-flex min-h-11 items-center rounded-md px-1 text-sm font-medium text-primary underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring" to={`/studio?task=${encodeURIComponent(taskId)}#studio-cost-status`}>查看可用资源</Link>}
        <label className="block space-y-1 text-sm">你的姓名（用于记录这次决定）<input aria-label="本课启动记录人" value={name} onChange={(e) => setName(e.target.value)} autoComplete="name" className="block min-h-11 w-full rounded border bg-background p-2" /></label>
        <label className="block space-y-1 text-sm">这次开始准备的原因<textarea aria-label="本课启动理由" value={reason} onChange={(e) => setReason(e.target.value)} className="block min-h-24 w-full rounded border bg-background p-2" placeholder="例如：我看过课程目标，想先准备一份可预览的内容。" /></label>
        <label className="flex min-h-11 items-start gap-2 text-sm leading-relaxed"><input type="checkbox" className="mt-1 shrink-0" checked={checked} onChange={(e) => setChecked(e.target.checked)} /><span>我已看过上方课程计划，同意按所选方式开始准备。完成后仍需我预览；这一步不会发布课程。</span></label>
        <Button className="min-h-11" onClick={() => { void authorize(); }} disabled={busy || !checked || !name.trim() || !reason.trim()}>{busy ? "正在保存…" : resourcePolicy === "cost-control-v1" ? "保存第一课安排" : "确认并开始准备第一课"}</Button>
        <p className="text-xs leading-relaxed text-muted-foreground">{resourcePolicy === "cost-control-v1"
          ? "确认后会先保存第一课计划。查看可用资源并完成授权后，再决定是否开始准备。"
          : "确认后会立即开始准备第一课；完成后你仍需预览，再决定是否采用课程内容。"}</p>
      </div>}
    </>}
  </section>;
}
