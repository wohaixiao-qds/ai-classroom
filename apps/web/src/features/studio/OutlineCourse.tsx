import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Button } from "../../components/ui/button";
import type { components } from "../../types/api.gen";
import { harnessErrorMessage, harnessRequest, jsonRequest } from "./harnessRequest";

import { harnessStatusLabel } from "./harnessStatus";

type Detail = components["schemas"]["HarnessTaskDetail"];
type View = components["schemas"]["OutlineCourseView"];
type Authorization = components["schemas"]["OutlineCourseAuthorization"];

/** One explicit authorization; polling and reload only read the same linked course. */
export function OutlineCourse({ taskId, onChildRead }: {
  taskId: string;
  onChildRead?: (parentTaskId: string, child: Detail) => void;
}) {
  const [view, setView] = useState<View | null>(null);
  const [child, setChild] = useState<Detail | null>(null);
  const [error, setError] = useState<string | null>(null);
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
        if (!stopped) { setView(value); setError(null); }
        if (!stopped && value.child_task_id) {
          const detail = await harnessRequest<Detail>(`/api/v1/harness/tasks/${value.child_task_id}`, { signal: controller.signal });
          if (!stopped) { setChild(detail); onChildRead?.(taskId, detail); }
        }
      }
      catch (cause) { if (!stopped) setError(harnessErrorMessage(cause)); }
      finally { reading = false; }
    }
    void read();
    const timer = setInterval(() => { if (!document.hidden) void read(); }, 5000);
    return () => { stopped = true; controller.abort(); clearInterval(timer); };
  }, [url, taskId, onChildRead, resourcePolicy]);
  async function authorize() {
    if (!view || busy) return;
    setBusy(true); setError(null);
    const request: Authorization = { expected_handoff_hash: view.handoff_hash, confirmed: true,
      confirmed_by: name.trim(), reason: reason.trim(), resource_policy_version: resourcePolicy };
    try { setView(await harnessRequest<View>(url, jsonRequest(request))); }
    catch (cause) { setError(harnessErrorMessage(cause)); }
    finally { setBusy(false); }
  }
  return <section aria-label="生成第一课" className="space-y-3 rounded-lg border border-primary/30 p-4">
    <h4 className="font-semibold">核对学习要求 · 生成这一课</h4>
    {error && <p role="alert" className="text-destructive">{error}</p>}
    {!view ? <p role="status">正在核对父确认与第一课版本…</p> : <>
      <p>{view.title}。独立经过调研、备课与验收，到正文候选预览；最后发布决定由你作出。</p>
      <p><strong>本课模型与资源：</strong>{String(view.model_policy.model)} · Magpie 默认参数 · SDK 重试 0 · 禁备用／跨渠道回退。{view.resource_policy.version === "cost-control-v1" ? "统一成本政策；创建只登记本课身份，不发额度。全课程阶段共用 Task 账户，并受部署与用户账户约束。" : "原政策全链共享 9000 活动秒／360 次模型请求，不占父大纲预算。"}现金费用未知。</p>
      <details><summary className="min-h-11 cursor-pointer font-medium">本轮核对的完整学习要求与父版本</summary>
        <div className="space-y-2 [overflow-wrap:anywhere]">
          <p><strong>目标：</strong>{view.contract.goal}</p>
          <p><strong>范围：</strong>{view.contract.scope.included.join("；")}</p>
          <p><strong>不包含：</strong>{view.contract.scope.excluded?.join("；")}</p>
          <ul>{view.contract.operations.map((op) => <li key={op.id}>{op.action}；{op.evidence_of_mastery}</li>)}</ul>
          <ul>{view.contract.pass_criteria.map((criterion) => <li key={criterion.id}>{criterion.description}</li>)}</ul>
          <p><strong>先修：</strong>{(view.contract.prerequisites ?? []).map((p) => `${p.name}：${p.status === "confirmed" ? "已确认" : "未确认/未知"}（${p.reason}）`).join("；")}。确认生成不表示已经掌握。</p>
          <p>适用条件：{view.contract.applicability.conditions.join("；")}</p>
          <p>限制：{view.contract.applicability.limitations?.join("；")}</p>
          <ul>{view.authorized_changes.map((change) => <li key={change}>{change}</li>)}</ul>
          <p className="text-xs text-muted-foreground">父 Task {view.parent_task_id} · 节点 {view.node_id}<br />父 Revision {String(view.binding.revision_id)} · 确认收据 {String(view.binding.decision_id)}<br />映射 {String(view.binding.contract_mapping_hash)}<br />原草案 {view.original_contract_hash}<br />本课契约 {view.contract_hash}<br />交接 {view.handoff_hash}<br />模型政策 {view.model_policy_hash} · 资源政策 {view.resource_policy_hash}</p>
        </div>
      </details>
      {view.child_task_id ? <div role="status" className="space-y-2">
        <p>本课已关联唯一生成任务 · {harnessStatusLabel(view.child_status ?? "ready")}。刷新不会重新派发，其他六课保持未创建。</p>
        <p className="text-xs text-muted-foreground">任务 {view.child_task_id}</p>
        {view.dispatch_error && <p className="text-destructive">派发未完成：{view.dispatch_error}。请在生成任务中按当前恢复计划明确继续。</p>}
        <Link className="mr-4 text-primary underline" to={`/studio?task=${view.child_task_id}#harness-tasks`}>查看本课生成进度</Link>
        {child?.task.task_id === view.child_task_id && child.preview
          ? <Link className="text-primary underline" to={`/harness/${view.child_task_id}/preview`}>打开本课正文候选预览（只读）</Link>
          : <p>正文候选尚未就绪；本页会自动更新，可先查看生成进度。</p>}
      </div> : <div className="space-y-3">
        <label className="block">本课资源政策<select value={resourcePolicy} disabled={busy} onChange={(event) => { setResourcePolicy(event.target.value as typeof resourcePolicy); setView(null); setChecked(false); }} className="mt-1 min-h-11 w-full rounded border bg-background p-2"><option value="cost-control-v1">统一成本账户（创建不发额度）</option><option value="hy4-autonomy-v1">原 Hy4 9000 秒 / 360 次政策</option></select></label>
        <label className="block">授权记录署名<input aria-label="本课授权记录署名" value={name} onChange={(e) => setName(e.target.value)} className="mt-1 block w-full rounded border p-2" /></label>
        <label className="block">本轮生成授权说明<textarea aria-label="本课生成授权说明" value={reason} onChange={(e) => setReason(e.target.value)} className="mt-1 block w-full rounded border p-2" /></label>
        <label className="flex gap-2"><input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />已核对这份学习要求，授权第一课独立调研与正文生成；保留先修未知，不授权发布。</label>
        <Button onClick={() => { void authorize(); }} disabled={busy || !checked || !name.trim() || !reason.trim()}>{busy ? "正在创建…" : resourcePolicy === "cost-control-v1" ? "确认学习要求并建立零额度任务" : "确认学习要求并生成这一课"}</Button>
      </div>}
    </>}
  </section>;
}
