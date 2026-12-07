import { useCallback, useEffect, useId, useState } from "react";
import type { components } from "../types/api.gen";
import { costJSON, costRequest, CostRequestError, readCostPending, writeCostPending } from "../lib/costRequest";
import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog";
import { Textarea } from "./ui/textarea";

type Page = components["schemas"]["CostLegacySourcePage"];
type Source = components["schemas"]["CostLegacySourceView"];
type Reconcile = components["schemas"]["CostLegacyReconciliationRequest"];
type Receipt = components["schemas"]["CostLegacyReconciliationReceipt"];
type Dimension = components["schemas"]["CostBalanceView"]["dimension"];
type Pending = { sourceKey: string; request: Reconcile };
const LABELS: Record<Dimension, string> = {
  model_requests: "模型请求（次）", tool_requests: "工具请求（次）", active_microseconds: "活动时间（秒）", cash_micros: "现金（微单位）",
  input_tokens: "输入 tokens", output_tokens: "输出 tokens", cache_read_tokens: "缓存读取 tokens", cache_write_tokens: "缓存写入 tokens",
};
const STATES = { confirmed: "已确认", estimated: "显式估算", unknown: "待核实" };
const SOURCE_KINDS: Record<string, string> = {
  provider_attempt: "原请求", historical_aggregate: "原活动累计", unresolved_activity: "未核实活动片",
};
const errorMessage = (error: unknown) => error instanceof Error ? error.message : "请求未完成，请保留原提交后重试。";
const valueText = (dimension: string, value: number | null | undefined) => value == null ? "未知" : (dimension === "active_microseconds" ? value / 1_000_000 : value).toLocaleString("zh-CN", { maximumFractionDigits: 6 });

function SourceDialog({ taskId, source, previewHash, pending, onPending, onClose, onComplete, onRefresh }: {
  taskId: string; source: Source | null; previewHash: string | undefined; pending: Pending | null;
  onPending: (value: Pending | null) => void; onClose: () => void;
  onComplete: (receipt: Receipt) => void; onRefresh: () => void;
}) {
  const prefix = useId();
  const [optionIndex, setOptionIndex] = useState("");
  const [dimensions, setDimensions] = useState<Dimension[]>([]);
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState("");
  const option = optionIndex === "" ? undefined : source?.options[Number(optionIndex)];
  async function submit() {
    if (busy) return;
    setBusy(true); setError(""); setConflict(false);
    try {
      let body = pending;
      if (!body) {
        if (!source || !previewHash || !option || !dimensions.length || !reason.trim() || !confirmed) throw new Error("请选择服务端提供的处置方式、维度，并确认核账理由。");
        body = { sourceKey: source.source_key, request: {
          expected_version_hash: source.version_hash, expected_preview_hash: previewHash,
          action: option.action, dimensions, reason: reason.trim(), idempotency_key: crypto.randomUUID(),
        } };
        onPending(body);
      }
      const receipt = await costRequest<Receipt>(`/api/v1/cost/legacy/${encodeURIComponent(taskId)}/sources/${encodeURIComponent(body.sourceKey)}/reconciliations`, costJSON(body.request));
      onPending(null); onComplete(receipt);
    } catch (cause) {
      setError(errorMessage(cause));
      if (cause instanceof CostRequestError) setConflict([409, 422].includes(cause.status));
    } finally { setBusy(false); }
  }
  return <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}><DialogContent className="max-h-[85dvh] overflow-y-auto sm:max-w-2xl" onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }} onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}>
    <DialogHeader><DialogTitle>核对旧账来源</DialogTitle><DialogDescription>只采用服务端提供的原始证据或保留已有保守估算。核账保留原周期，不能填写用量、改周期或将未知项归零。</DialogDescription></DialogHeader>
    <p className="break-all text-xs text-muted-foreground">来源 {pending?.sourceKey ?? source?.source_key}</p>
    {pending ? <div role="status" className="space-y-1 text-sm"><p>原提交已保留，只可核对并重放相同内容。</p><p>{pending.request.action === "server_observation" ? "采用服务端原始证据" : "保留原保守估算"} · {pending.request.dimensions.map((dimension) => LABELS[dimension]).join("、")}</p></div> : <>
      <label htmlFor={`${prefix}-option`} className="space-y-1 text-sm"><span>服务端允许的处置</span><select id={`${prefix}-option`} className="min-h-11 w-full rounded-md border border-input bg-card px-3" value={optionIndex} disabled={busy} onChange={(event) => { setOptionIndex(event.target.value); setDimensions([]); setConfirmed(false); }}><option value="">请选择，不自动结案</option>{source?.options.map((item, index) => <option key={`${item.action}-${index}`} value={index}>{item.description}</option>)}</select></label>
      {option && <fieldset className="space-y-2 text-sm"><legend>本次核对维度</legend>{option.dimensions.map((dimension) => <label key={dimension} className="flex min-h-11 items-center gap-2"><input type="checkbox" className="size-5 accent-primary" checked={dimensions.includes(dimension)} disabled={busy} onChange={(event) => { setDimensions((old) => event.target.checked ? [...old, dimension] : old.filter((item) => item !== dimension)); setConfirmed(false); }} />{LABELS[dimension]}</label>)}</fieldset>}
    </>}
    <label htmlFor={`${prefix}-reason`} className="space-y-1 text-sm"><span>核账理由</span><Textarea id={`${prefix}-reason`} value={pending?.request.reason ?? reason} maxLength={4000} disabled={busy || Boolean(pending)} onChange={(event) => { setReason(event.target.value); setConfirmed(false); }} /></label>
    {!pending && <label className="flex min-h-11 items-start gap-3 text-sm leading-6"><input type="checkbox" className="mt-1 size-5 accent-primary" checked={confirmed} disabled={busy} onChange={(event) => setConfirmed(event.target.checked)} /><span>确认仅处理所选维度，并保留原周期与其他未知项；不增加资源或自动执行。</span></label>}
    {error && <p role="alert" className="break-words text-sm text-destructive">{error}</p>}
    {conflict && pending && <Button type="button" variant="outline" disabled={busy} onClick={() => { onPending(null); onClose(); onRefresh(); }}>保留历史提交，重新读取当前证据</Button>}
    <DialogFooter><Button type="button" variant="outline" disabled={busy} onClick={onClose}>关闭</Button><Button type="button" disabled={busy || (!pending && (!option || !dimensions.length || !confirmed || !reason.trim()))} onClick={() => void submit()}>{busy ? "正在核账…" : pending ? "核对并重放原提交" : "确认所选核账"}</Button></DialogFooter>
  </DialogContent></Dialog>;
}

export function LegacyCostSources({ taskId, onChanged }: { taskId: string; onChanged: () => void }) {
  const storage = `cost-legacy-reconciliation:${taskId}`;
  const [open, setOpen] = useState(false);
  const [page, setPage] = useState<Page | null>(null);
  const [cursor, setCursor] = useState("");
  const [previous, setPrevious] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [unimported, setUnimported] = useState(false);
  const [selected, setSelected] = useState<Source | null>(null);
  const [pending, setPending] = useState<Pending | null>(() => readCostPending(storage));
  const [replayOpen, setReplayOpen] = useState(false);
  const [receipt, setReceipt] = useState<Receipt | null>(() => readCostPending(`${storage}:receipt`));
  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    try {
      const result = await costRequest<Page>(`/api/v1/cost/legacy/${encodeURIComponent(taskId)}/sources?limit=50${cursor ? `&after_source_key=${encodeURIComponent(cursor)}` : ""}`, { signal });
      if (!signal?.aborted) { setPage(result); setUnimported(false); setError(""); }
    } catch (cause) {
      if (!signal?.aborted) {
        if (cause instanceof CostRequestError && cause.status === 404 && cause.code === "cost_not_configured") {
          setPage(null); setUnimported(true); setError("");
        } else { setUnimported(false); setError(errorMessage(cause)); }
      }
    }
    finally { if (!signal?.aborted) setLoading(false); }
  }, [taskId, cursor]);
  useEffect(() => { if (!open) return; const controller = new AbortController(); void load(controller.signal); return () => controller.abort(); }, [open, load]);
  function savePending(value: Pending | null) {
    if (value === null && pending) writeCostPending(`${storage}:last`, pending);
    writeCostPending(storage, value); setPending(value);
  }
  return <details className="min-w-0 rounded-lg border border-border px-3" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}><summary className="min-h-11 cursor-pointer content-center text-sm font-medium">旧账来源与受控核账{pending ? " · 有待核对原提交" : ""}</summary><div className="space-y-3 pb-3 text-sm">
    <p className="text-muted-foreground">导入后按来源核对，不重复扣费。证据不足的未知用量继续保留；没有可用处置时，需先补齐可靠的原始证据。</p>
    <div className="flex flex-wrap items-center gap-2"><Button type="button" variant="ghost" disabled={loading} onClick={() => void load()}>{loading ? "正在读取…" : "刷新旧账来源"}</Button>{pending && <Button type="button" variant="outline" onClick={() => setReplayOpen(true)}>核对并重放原提交</Button>}</div>
    {error && <p role="alert" className="break-words text-destructive">{error}</p>}
    {unimported && !loading && <p role="status" className="text-muted-foreground">本任务尚未导入旧账来源。可先取得上方只读交接预览；读取和刷新不会导入用量或追加额度。</p>}
    {loading && !page && <p role="status" className="text-muted-foreground">正在读取已导入的旧账来源…</p>}
    {page && <><p className="text-xs text-muted-foreground">上层账户按{page.cycle === "day" ? "日" : "月"}计费；每页最多 50 项。</p>{!page.items.length && <p className="text-muted-foreground">尚无已导入来源。</p>}{page.items.map((source) => <section key={source.source_key} className="min-w-0 space-y-2 rounded border border-border p-3"><div className="flex flex-wrap items-center justify-between gap-2"><p className="font-medium">{SOURCE_KINDS[source.effective.kind] ?? source.effective.kind} · {source.effective.original_id}</p><Button type="button" variant="outline" disabled={Boolean(pending) || !source.options.length} onClick={() => setSelected(source)}>核对本来源</Button></div><ul className="space-y-1 text-xs tabular-nums">{Object.entries(source.effective.dimensions).map(([dimension, entry]) => <li key={dimension}>{LABELS[dimension as Dimension] ?? dimension}：{STATES[entry.status]} · {valueText(dimension, entry.amount)}</li>)}</ul>{source.blockers.length > 0 && <ul className="space-y-1 rounded border border-warning/40 bg-warning/5 p-2 text-xs">{source.blockers.map((item, index) => <li key={index} className="break-words">{item.reason_code}{item.dimension ? ` · ${LABELS[item.dimension]}` : ""}</li>)}</ul>}<details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">原周期、来源与核账回执</summary><p className="break-all">{source.source_key}</p>{source.latest_reconciliation_id && <p className="break-all">最近核账 {source.latest_reconciliation_id}</p>}<ul className="space-y-1">{source.projections.map((item, index) => <li key={index} className="break-words">{{ deployment: "部署", user: "用户", scope: "任务" }[item.level]} · {item.period_start} 至 {item.period_end} · {LABELS[item.dimension]} {valueText(item.dimension, item.amount)} · {STATES[item.status]}</li>)}</ul></details></section>)}<div className="flex flex-wrap items-center gap-2"><Button type="button" variant="outline" disabled={loading || !previous.length} onClick={() => { setCursor(previous[previous.length - 1] ?? ""); setPrevious((old) => old.slice(0, -1)); }}>上一页</Button><Button type="button" variant="outline" disabled={loading || !page.next_source_key} onClick={() => { if (page.next_source_key) { setPrevious((old) => [...old, cursor]); setCursor(page.next_source_key); } }}>下一页</Button></div></>}
    {receipt && <p role="status" className="break-words text-primary">已保留{receipt.created ? "本次" : "原"}核账回执 {receipt.reconciliation_id}；费用仍属于原周期，尚未派发工作。</p>}
  </div>{(selected || (pending && replayOpen)) && <SourceDialog key={pending?.sourceKey ?? selected?.source_key} taskId={taskId} source={selected} previewHash={page?.preview_hash} pending={pending} onPending={savePending} onClose={() => { setSelected(null); setReplayOpen(false); }} onRefresh={() => void load()} onComplete={(result) => { writeCostPending(`${storage}:receipt`, result); setReceipt(result); setSelected(null); setReplayOpen(false); void load(); onChanged(); }} />}</details>;
}
