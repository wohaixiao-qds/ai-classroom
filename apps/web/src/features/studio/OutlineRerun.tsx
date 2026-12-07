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
    <summary className="min-h-11 cursor-pointer font-medium">按原学习需求重新生成大纲</summary>
    <div className="space-y-3 pt-2">
      <p>重新研究、编排和独立审查，再由你确认新大纲。原大纲、第一课和历史费用保留。</p>
      {loading && <p role="status">正在核对原学习需求与来源…</p>}
      {error && <p role="alert" className="text-destructive">{error}</p>}
      <Button type="button" variant="outline" disabled={busy || loading} onClick={() => {
        setLoading(true); setView(null); setChecked(false); setRefresh((value) => value + 1);
      }}>重新核对</Button>
      {view && <>
        <p><strong>主题：</strong>{view.topic}</p>
        <p><strong>学习目标：</strong>{view.contract.goal}</p>
        <p><strong>范围：</strong>{view.contract.scope.included.join("；")}</p>
        <p>沿用已确认的学习需求和来源纠正记录。使用统一成本政策，建立新任务时额度为零；配置并明确授权后才能开始。新结果仍须重新确认。</p>
        <details><summary className="min-h-11 cursor-pointer text-muted-foreground">来源与版本</summary>
          <p>原任务 {view.source_task_id}<br />原版本 {view.source_revision_id}<br />来源核对 {view.binding_hash}</p>
          <p>原需求确认 {String(view.binding.confirmation_hash)}<br />有效来源 {String(view.binding.effective_provenance_hash)}</p>
          <p>模型 {String(view.model_policy.model)} · 资源政策 {String(view.resource_policy.version)} · 现金费用未知</p>
        </details>
        {view.rerun_task_id ? <div role="status" className="space-y-2">
          <p>已建立同一重跑任务 · {harnessStatusLabel(view.rerun_status ?? "ready")}。刷新不会新建或重新派发。</p>
          <Link className="text-primary underline" to={`/studio?task=${view.rerun_task_id}#harness-tasks`}>查看重跑任务</Link>
        </div> : <div className="space-y-3">
          <label className="block">记录署名<input aria-label="重跑记录署名" value={name} onChange={(event) => setName(event.target.value)} className="mt-1 min-h-11 w-full rounded border bg-background p-2" /></label>
          <label className="block">重新生成说明<textarea aria-label="重新生成说明" value={reason} onChange={(event) => setReason(event.target.value)} className="mt-1 w-full rounded border bg-background p-2" /></label>
          <label className="flex items-start gap-2"><input type="checkbox" className="mt-1 shrink-0" checked={checked} onChange={(event) => setChecked(event.target.checked)} />已核对原需求，建立同主题的新大纲任务；本次创建不增加额度、不开始生成。</label>
          <Button type="button" className="max-w-full whitespace-normal" disabled={busy || loading || !checked || !name.trim() || !reason.trim()} onClick={() => { void create(); }}>{busy ? "正在建立…" : "建立零额度重跑任务"}</Button>
        </div>}
      </>}
    </div>
  </details>;
}
