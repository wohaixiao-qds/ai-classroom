import { useId, useState } from "react";
import type { components } from "../types/api.gen";
import { costJSON, costRequest, CostRequestError, readCostPending, writeCostPending } from "../lib/costRequest";
import { Button } from "./ui/button";
import { Textarea } from "./ui/textarea";

type Preview = components["schemas"]["CostLegacyPreview"];
type ImportRequest = components["schemas"]["CostLegacyImportRequest"];
type ImportReceipt = components["schemas"]["CostLegacyImportReceipt"];
type HandoffRequest = components["schemas"]["CostResourceHandoffRequest"];
type HandoffReceipt = components["schemas"]["CostResourceHandoffReceipt"];

const message = (error: unknown) => error instanceof Error ? error.message : "请求未完成，请保留原提交后重试。";

/** Each explicit action retains its exact identity across an ambiguous HTTP result. */
export function LegacyCostHandoff({ taskId, enabled = false, readOnly = false, onChanged }: { taskId: string; enabled?: boolean; readOnly?: boolean; onChanged: () => void }) {
  const prefix = useId();
  const storage = `cost-legacy:${taskId}`;
  const [cycle, setCycle] = useState<ImportRequest["cycle"] | "">("");
  const [preview, setPreview] = useState<Preview | null>(null);
  const [needsPreview, setNeedsPreview] = useState(false);
  const [imported, setImported] = useState<ImportReceipt | null>(() => readCostPending(`${storage}:receipt`));
  const [handedOff, setHandedOff] = useState<HandoffReceipt | null>(() => readCostPending(`${storage}:handoff-receipt`));
  const [pendingImport, setPendingImport] = useState<ImportRequest | null>(() => readCostPending(`${storage}:import`));
  const [pendingHandoff, setPendingHandoff] = useState<HandoffRequest | null>(() => readCostPending(`${storage}:handoff`));
  const [importReason, setImportReason] = useState("");
  const [handoffReason, setHandoffReason] = useState("");
  const [confirmImport, setConfirmImport] = useState(false);
  const [confirmHandoff, setConfirmHandoff] = useState(false);
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState<"import" | "handoff" | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const base = `/api/v1/cost/legacy/${encodeURIComponent(taskId)}`;
  const frozen = busy || Boolean(pendingImport) || Boolean(pendingHandoff);

  async function loadPreview() {
    if (frozen || (enabled && !readOnly) || !cycle) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await costRequest<Preview>(`${base}/preview`, costJSON({ cycle }));
      setPreview(result); setNeedsPreview(false); setConfirmImport(false); setConfirmHandoff(false);
      setNotice("只读预览已取得；尚未导入、授权或切换政策。");
    } catch (cause) { setError(message(cause)); }
    finally { setBusy(false); }
  }

  async function importUsage() {
    if (readOnly || busy || (!pendingImport && (enabled || !preview || !confirmImport || !importReason.trim()))) return;
    setBusy(true); setError(""); setNotice(""); setConflict(null);
    try {
      const body: ImportRequest = pendingImport ?? {
        cycle: preview!.cycle, expected_preview_hash: preview!.preview_hash,
        reason: importReason.trim(), idempotency_key: crypto.randomUUID(),
      };
      writeCostPending(`${storage}:import`, body); setPendingImport(body);
      const result = await costRequest<ImportReceipt>(`${base}/import`, costJSON(body));
      writeCostPending(`${storage}:receipt`, result); setImported(result);
      setPreview(result.snapshot); setNeedsPreview(false); setConfirmHandoff(false);
      writeCostPending(`${storage}:import`, null); setPendingImport(null); setConfirmImport(false);
      setNotice(result.created ? "历史用量已导入；未解决事项仍保留，未增加额度或启用控制。" : "已取得原导入回执，未重复计费。");
      onChanged();
    } catch (cause) {
      setError(message(cause));
      if (cause instanceof CostRequestError && [409, 422].includes(cause.status)) setConflict("import");
    } finally { setBusy(false); }
  }

  async function handoffPolicy() {
    if (readOnly || busy || (!pendingHandoff && (enabled || !readyImport || !confirmHandoff || !handoffReason.trim()))) return;
    setBusy(true); setError(""); setNotice(""); setConflict(null);
    try {
      const body: HandoffRequest = pendingHandoff ?? {
        import_receipt_key: readyImport!.receipt_key, expected_receipt_hash: readyImport!.receipt_hash,
        expected_owner_epoch: readyImport!.snapshot.expected_owner_epoch,
        expected_manifest_hash: readyImport!.snapshot.manifest_hash,
        expected_behavior_hash: readyImport!.snapshot.behavior_hash,
        reason: handoffReason.trim(), idempotency_key: crypto.randomUUID(),
      };
      writeCostPending(`${storage}:handoff`, body); setPendingHandoff(body);
      const result = await costRequest<HandoffReceipt>(`${base}/handoff`, costJSON(body));
      writeCostPending(`${storage}:handoff-receipt`, result); setHandedOff(result);
      writeCostPending(`${storage}:handoff`, null); setPendingHandoff(null); setConfirmHandoff(false);
      setNotice(result.created ? "政策交接已记录。请核对账户与未知占用，再另行决定启用和继续。" : "已取得原政策交接回执，未重复执行。");
      onChanged();
    } catch (cause) {
      setError(message(cause));
      if (cause instanceof CostRequestError && [409, 422].includes(cause.status)) setConflict("handoff");
    } finally { setBusy(false); }
  }

  const current = preview ?? imported?.snapshot;
  const readyImport = !needsPreview && imported
    && (!preview || preview.preview_hash === imported.snapshot.preview_hash)
    && (!cycle || cycle === imported.snapshot.cycle) ? imported : null;
  if (enabled && !readOnly && !pendingImport && !pendingHandoff && !imported && !handedOff) return null;
  return <details className="min-w-0 rounded-lg border border-border px-3"><summary className="min-h-11 cursor-pointer content-center text-sm font-medium">{readOnly ? "切换前旧账 · 只读审计" : "旧任务的历史用量与政策交接"}</summary><div className="space-y-4 pb-3 text-sm">
    <p className="text-muted-foreground">{readOnly ? "切换前旧费用已退出本次有效账本，仅保留只读审计。不需要导入、补证或历史核账；原课程、成果与真人确认保留。" : "仅用于沿用旧文件账的任务。三个动作分别确认；历史次数、失败和未知用量会保留。原有执行上限不转换为账户授权，交接也不会启动生成或接受课程。"}</p>
    <section className="space-y-2" aria-label="预览历史用量">
      <p className="font-medium">1. 预览历史用量</p>
      <label htmlFor={`${prefix}-cycle`} className="block space-y-1"><span>{readOnly ? "旧账审计周期（不导入）" : "部署与用户的计费周期"}</span><select id={`${prefix}-cycle`} className="min-h-11 w-full rounded-md border border-input bg-card px-3" value={cycle} disabled={frozen || (enabled && !readOnly)} onChange={(event) => { const value = event.target.value; if (value === "" || value === "day" || value === "month") { setCycle(value); setPreview(null); setNeedsPreview(true); setConfirmImport(false); setConfirmHandoff(false); } }}><option value="">请选择审计周期</option><option value="day">每日（北京时间）</option><option value="month">每月（北京时间）</option></select></label>
      <Button type="button" variant="outline" disabled={frozen || (enabled && !readOnly) || !cycle} onClick={() => void loadPreview()}>{busy ? "正在处理…" : "取得只读交接预览"}</Button>
      {current && <><p>读取 {current.observations.length} 份旧账，识别 {current.sources.length} 项历史来源。活动时间只采用可核实的原始累计，不虚构逐阶段时间。</p>{!readOnly && current.blockers.length > 0 && <div role="status" className="space-y-2 rounded border border-warning/40 bg-warning/5 p-2"><p>以下证据尚未闭合，不能据此启用消费：</p><ul className="list-inside list-disc space-y-1">{current.blockers.map((item, index) => <li key={index} className="break-words">{item.reason_code}</li>)}</ul></div>}<details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">精确交接依据与历史来源</summary><pre className="max-h-80 overflow-auto whitespace-pre-wrap break-all">{JSON.stringify(current, null, 2)}</pre></details></>}
    </section>
    {!readOnly && <><section className="space-y-2" aria-label="导入历史用量">
      <p className="font-medium">2. 导入可核实用量，保留未知项</p>
      <label htmlFor={`${prefix}-import-reason`} className="block space-y-1"><span>导入理由</span><Textarea id={`${prefix}-import-reason`} value={pendingImport?.reason ?? importReason} maxLength={4000} disabled={frozen} onChange={(event) => { setImportReason(event.target.value); setConfirmImport(false); }} /></label>
      {!pendingImport && <label className="flex min-h-11 items-start gap-3 leading-6"><input className="mt-1 size-5 accent-primary" type="checkbox" checked={confirmImport} disabled={busy || enabled || Boolean(pendingHandoff) || !preview} onChange={(event) => setConfirmImport(event.target.checked)} /><span>已核对所选预览，同意将原用量导入同一权威账并保留全部未知事项。</span></label>}
      {pendingImport && <p role="status">原导入内容已保留，网络结果不明时只重放原提交。</p>}
      <Button type="button" variant="outline" disabled={busy || Boolean(pendingHandoff) || (!pendingImport && (enabled || !preview || !confirmImport || !importReason.trim()))} onClick={() => void importUsage()}>{pendingImport ? "核对并重放原导入" : "确认导入，不追加额度"}</Button>
      {imported && <><p role="status">已保留导入回执；新增来源 {imported.imported_source_keys.length} 项，待核实 {imported.pending.length} 项。</p>{imported.pending.length > 0 && <ul className="space-y-1 rounded border border-warning/40 bg-warning/5 p-2">{imported.pending.map((item, index) => <li key={index} className="break-words">{item.reason_code}{item.dimension ? ` · ${item.dimension}` : ""}{item.source_key ? ` · 来源 ${item.source_key}` : ""}</li>)}</ul>}</>}
    </section>
    <section className="space-y-2" aria-label="交接资源政策">
      <p className="font-medium">3. 交接为统一资源政策</p>
      <p className="text-muted-foreground">服务端重新核对原清单、执行代码、精确检查点和 owner 版本。未闭合的受控用量仍会阻止交接；模型政策、原文档与内容审查规则继续保留。</p>
      <label htmlFor={`${prefix}-handoff-reason`} className="block space-y-1"><span>政策交接理由</span><Textarea id={`${prefix}-handoff-reason`} value={pendingHandoff?.reason ?? handoffReason} maxLength={4000} disabled={frozen || Boolean(handedOff)} onChange={(event) => { setHandoffReason(event.target.value); setConfirmHandoff(false); }} /></label>
      {!pendingHandoff && !handedOff && <label className="flex min-h-11 items-start gap-3 leading-6"><input className="mt-1 size-5 accent-primary" type="checkbox" checked={confirmHandoff} disabled={busy || enabled || Boolean(pendingImport) || !readyImport} onChange={(event) => setConfirmHandoff(event.target.checked)} /><span>明确授权上述资源政策交接，保留历史，不增加额度、不自动继续。</span></label>}
      {imported && !readyImport && !pendingHandoff && !handedOff && <p role="status">已保留历史导入回执。交接依据已重新准备，需读取新预览并对相同预览重新导入后才能交接。</p>}
      {pendingHandoff && <p role="status">原政策交接内容已保留，请核对并重放原提交。</p>}
      {(pendingHandoff || !handedOff) && <Button type="button" variant="outline" disabled={busy || Boolean(pendingImport) || (!pendingHandoff && (enabled || !readyImport || !confirmHandoff || !handoffReason.trim()))} onClick={() => void handoffPolicy()}>{pendingHandoff ? "核对并重放原政策交接" : "确认政策交接，不派发工作"}</Button>}
      {handedOff && <p role="status" className="break-all text-primary">已有政策交接回执：{handedOff.receipt_hash}。启用和执行须在原任务入口另行决定。</p>}
    </section>
    {conflict && <Button type="button" variant="outline" disabled={busy} onClick={() => { if (conflict === "import" && pendingImport) { setImportReason(pendingImport.reason); writeCostPending(`${storage}:import`, null); setPendingImport(null); } else if (conflict === "handoff" && pendingHandoff) { setHandoffReason(pendingHandoff.reason); writeCostPending(`${storage}:handoff`, null); setPendingHandoff(null); } setPreview(null); setNeedsPreview(true); setConfirmImport(false); setConfirmHandoff(false); setConflict(null); }}>保留理由，重新读取交接依据</Button>}</>}
    {notice && <p role="status" className="text-primary">{notice}</p>}{error && <p role="alert" className="break-words text-destructive">{error}</p>}
  </div></details>;
}
