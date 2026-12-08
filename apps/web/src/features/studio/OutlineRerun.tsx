import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Button } from "../../components/ui/button";
import type { components } from "../../types/api.gen";
import { harnessErrorMessage, harnessRequest, jsonRequest } from "./harnessRequest";
import { harnessStatusLabel } from "./harnessStatus";

type View = components["schemas"]["OutlineRerunView"];
type Authorization = components["schemas"]["OutlineRerunAuthorization"];

/** A fresh generation chain, explicitly linked to its confirmed learning requirements. */
export function OutlineRerun({ taskId }: { taskId: string }) {
  const [view, setView] = useState<View | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [checked, setChecked] = useState(false);
  const [name, setName] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const url = `/api/v1/harness/tasks/${taskId}/outline-rerun`;
  useEffect(() => {
    let stopped = false;
    void harnessRequest<View>(url).then((value) => {
      if (!stopped) { setView(value); setError(null); }
    }).catch((cause: unknown) => {
      if (!stopped) setError(harnessErrorMessage(cause));
    }).finally(() => { if (!stopped) setLoading(false); });
    return () => { stopped = true; };
  }, [url, refresh]);
  async function create() {
    if (!view || busy) return;
    const request: Authorization = { source_revision_id: view.source_revision_id,
      expected_binding_hash: view.binding_hash, confirmed: true,
      authorized_by: name.trim(), reason: reason.trim() };
    setBusy(true); setError(null);
    try { setView(await harnessRequest<View>(url, jsonRequest(request))); }
    catch (cause) { setError(harnessErrorMessage(cause)); }
    finally { setBusy(false); }
  }
  return <details className="min-w-0 rounded-lg border border-border p-3 text-sm [overflow-wrap:anywhere]">
    <summary className="min-h-11 cursor-pointer font-medium">重新整理课程安排</summary>
    <div className="space-y-3 pt-2">
      <p>保留你已经确认的学习目标和范围，重新查找资料并安排课程。新版本完成后仍需你审阅；旧版本和记录会保留。</p>
      {loading && <p role="status">正在核对已确认的学习计划…</p>}
      {error && <p role="alert" className="text-destructive">{error}</p>}
      <Button type="button" variant="outline" disabled={busy || loading} onClick={() => {
        setLoading(true); setView(null); setChecked(false); setRefresh((value) => value + 1);
      }}>重新读取学习计划</Button>
      {view && <>
        <p><strong>学习主题：</strong>{view.topic}</p>
        <p><strong>学习目标：</strong>{view.contract.goal}</p>
        <p><strong>本次学习内容：</strong>{view.contract.scope.included.join("；")}</p>
        <p className="rounded-md bg-muted/40 p-3 leading-relaxed">这一步只会保存新的课程计划，不会增加可用资源，也不会马上开始。开始前需要完成资源授权并手动继续；新课程安排完成后，还要由你审阅。</p>
        <details><summary className="min-h-11 cursor-pointer text-muted-foreground">技术详情：查看原计划版本记录</summary>
          <p>原任务 {view.source_task_id}<br />原版本 {view.source_revision_id}<br />来源核对 {view.binding_hash}</p>
          <p>原需求确认 {String(view.binding.confirmation_hash)}<br />有效来源 {String(view.binding.effective_provenance_hash)}</p>
          <p>模型 {String(view.model_policy.model)} · 资源政策版本 {String(view.resource_policy.version)} · 费用金额未知</p>
        </details>
        {view.rerun_task_id ? <div role="status" className="space-y-2">
          <p>新的课程计划已保存，当前状态：{harnessStatusLabel(view.rerun_status ?? "ready")}。</p>
          <Link className="text-primary underline" to={`/studio?task=${view.rerun_task_id}#harness-tasks`}>查看课程准备进度</Link>
        </div> : <div className="space-y-3">
          <label className="block">你的姓名或署名<input aria-label="记录人署名" value={name} onChange={(event) => setName(event.target.value)} className="mt-1 min-h-11 w-full rounded border bg-background p-2" /></label>
          <label className="block">希望这次课程安排有哪些变化？<textarea aria-label="重新规划说明" value={reason} onChange={(event) => setReason(event.target.value)} className="mt-1 w-full rounded border bg-background p-2" /></label>
          <label className="flex items-start gap-2"><input type="checkbox" className="mt-1 shrink-0" checked={checked} onChange={(event) => setChecked(event.target.checked)} />我确认沿用原学习计划。保存后不会马上开始；开始前还需完成资源授权并手动继续。</label>
          <Button type="button" className="max-w-full whitespace-normal" disabled={busy || loading || !checked || !name.trim() || !reason.trim()} onClick={() => { void create(); }}>{busy ? "正在保存课程计划…" : "保存新的课程安排"}</Button>
        </div>}
      </>}
    </div>
  </details>;
}
