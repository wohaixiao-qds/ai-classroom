import { WalletCards } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import type { components } from "../types/api.gen";
import { costJSON, costMessage, costRequest, CostRequestError, finishCostPending, type CostDecision } from "../lib/costRequest";
import { formatDuration } from "../lib/formatDuration";
import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog";
import { Input } from "./ui/input";
import { Textarea } from "./ui/textarea";
import { LegacyCostHandoff } from "./LegacyCostHandoff";
import { LegacyCostSources } from "./LegacyCostSources";

type Account = components["schemas"]["CostAccountView"];
type Scope = components["schemas"]["CostScopeView"];
type Status = components["schemas"]["CostStatusView"];
type Monitoring = components["schemas"]["CostMonitoringView"];
type Request = components["schemas"]["CostRequestView"];
type Authorization = components["schemas"]["CostAuthorizationRequest"];
type Reconcile = components["schemas"]["CostReconcileRequest"];
type Dimension = components["schemas"]["CostBalanceView"]["dimension"];
type Metering = components["schemas"]["CostMeteringBoundary"];
type TailRisk = components["schemas"]["CostActivityTailRiskReceipt"];
const BASE = "/api/v1/cost";
const LEVELS = { deployment: "整套 AI 服务", user: "你的账户", scope: "当前任务或对话" };
const DIMENSIONS: { key: Dimension; label: string }[] = [
  { key: "model_requests", label: "模型请求次数" }, { key: "tool_requests", label: "工具请求次数" },
  { key: "active_microseconds", label: "AI 运行时间" }, { key: "cash_micros", label: "费用金额" },
  { key: "input_tokens", label: "输入 token 数" }, { key: "output_tokens", label: "输出 token 数" },
  { key: "cache_read_tokens", label: "缓存读取 token 数" }, { key: "cache_write_tokens", label: "缓存写入 token 数" },
];
const REQUIRED_DIMENSIONS: Dimension[] = ["model_requests", "active_microseconds"];
const labelFor = (dimension: string) => DIMENSIONS.find((item) => item.key === dimension)?.label ?? dimension;
const time = (value: string | null | undefined) => value ? new Date(value).toLocaleString("zh-CN", { hour12: false, timeZone: "Asia/Shanghai" }) : "未记录";
const errorText = (error: unknown) => error instanceof Error ? error.message : "请求未完成，请保留输入并重试。";
const percent = (value: number | null | undefined) => value == null ? "未核验" : value.toLocaleString("zh-CN", { style: "percent", maximumFractionDigits: 2 });
const REVIEW_STATES = { none: "无需复核", scheduled: "已安排复核", pending_review: "到期待复核", resolved: "已处理" };
const REASON_LABELS: Record<string, string> = {
  account_not_authorized: "该账户尚未设置可用资源",
  period_not_authorized: "当前周期尚未设置可用资源",
  scope_not_enabled: "这项课程或对话还没有启用统一资源管理",
  completion_plan_stale: "课程计划有更新，需要重新检查",
  account_obligations_stale: "各账户的课程预留量需要重新计算",
  upper_bound_invalid: "当前可用上限无法确认",
  completion_step_stale: "下一步课程需要重新核对",
  step_inflight: "有一项课程工作正在处理",
  cash_projection_stale: "费用估算正在更新",
  future_obligations_stale: "后续课程所需资源正在重新计算",
  dimension_not_authorized: "这类资源还没有设置可用量",
  cash_currency_conflict: "费用使用了不同币种，暂时不能合并计算",
  future_cash_unknown: "后续工作的费用暂时无法估算",
  limit_exceeded: "当前可用资源不足",
  activity_tail_unproven: "运行结束时间尚待核对",
  cash_bound_unknown: "费用金额尚待核对",
  price_unknown: "实际费用未知",
  price_ambiguous: "计价方式不明确",
  price_evidence_unverified: "计价依据尚未核实",
  price_contract_incomplete: "计价条件还不完整",
  quota_authority_required: "还需要核实服务套餐的可用额度",
  ledger_busy: "资源记录暂时繁忙，请稍后刷新",
  scope_binding_changed: "课程或对话信息已更新",
  resource_policy_binding_changed: "资源使用规则已更新",
};
function amount(dimension: string, value: number | null | undefined): string {
  if (value == null) return "未核验";
  if (dimension === "active_microseconds") return formatDuration(value / 1_000_000);
  const numeric = dimension === "cash_micros" ? value / 1_000_000 : value;
  return numeric.toLocaleString("zh-CN", { maximumFractionDigits: dimension === "cash_micros" ? 6 : 0 });
}
function scaledIntegerToInput(value: number): string {
  const scaled = BigInt(value);
  const whole = scaled / 1_000_000n;
  const fraction = String(scaled % 1_000_000n).padStart(6, "0").replace(/0+$/u, "");
  return fraction ? `${whole}.${fraction}` : String(whole);
}
function parseScaledInput(value: string, label: string): number {
  const match = /^(\d+)(?:\.(\d{1,6}))?$/u.exec(value);
  if (!match) throw new Error(`${label}须为非负数字，最多可有 6 位小数。`);
  const fraction = (match[2] ?? "").padEnd(6, "0");
  const scaled = BigInt(match[1]) * 1_000_000n + BigInt(fraction || "0");
  if (scaled > BigInt(Number.MAX_SAFE_INTEGER)) throw new Error(`${label}超出可准确表示的范围。`);
  return Number(scaled);
}
function inputValue(dimension: Dimension, value: number): string {
  return dimension === "active_microseconds" || dimension === "cash_micros"
    ? scaledIntegerToInput(value)
    : String(value);
}
function periodText(start: string, end: string, lifetime: boolean): string {
  return lifetime ? "全程累计" : `${time(start)} 至 ${time(end)}`;
}
function timezoneText(value: string): string {
  return value === "Asia/Shanghai" ? "北京时间" : value;
}
function requestAmounts(dimension: Request["dimensions"][number]): string {
  const values = `预占 ${amount(dimension.dimension, dimension.reserved)} · 确认 ${amount(dimension.dimension, dimension.confirmed)} · 估算 ${amount(dimension.dimension, dimension.estimated)} · 未知 ${amount(dimension.dimension, dimension.unknown)}`;
  if (dimension.dimension !== "cash_micros" || dimension.status !== "unknown") return values;
  return [dimension.reserved, dimension.confirmed, dimension.estimated, dimension.unknown].some((value) => value !== 0)
    ? `金额待核验；${values}`
    : "金额未知；未取得可量化金额，不代表零费用";
}
function pendingLoad<T>(key: string): T | null {
  try { return JSON.parse(sessionStorage.getItem(key) ?? "null") as T | null; } catch { return null; }
}
function pendingSave(key: string, value: unknown) {
  if (value === null) finishCostPending(key);
  else sessionStorage.setItem(key, JSON.stringify(value));
}
function reconciliationIndex(scopeKey: string) { return `cost-reconcile-index:${scopeKey}`; }
function saveReconciliation(request: Request, body: Reconcile | null) {
  const indexKey = reconciliationIndex(request.scope_key);
  const ids = (pendingLoad<string[]>(indexKey) ?? []).filter((id) => id !== request.request_id);
  pendingSave(`cost-reconcile:${request.request_id}`, body);
  pendingSave(indexKey, body ? [...ids, request.request_id] : ids);
}

function MeteringBoundary({ value }: { value: Metering | null | undefined }) {
  if (!value) return null;
  return <section aria-label="资源记录起点" className="min-w-0 space-y-1 rounded-lg border border-primary/30 bg-primary/5 p-3 text-sm"><p className="font-medium">资源用量从 {time(value.cutover_at)}（北京时间）开始统计</p><p>这里只统计这个时间之后的用量，并非整个月的完整记录。</p><details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：记录范围</summary><p>{value.note}</p><p className="break-all">计量世代 {value.generation_id} · 各层同时约束同一次使用，不相加；新执行批次不会重置用量。</p></details></section>;
}

function ActivityTailRisk({ value }: { value: TailRisk | null | undefined }) {
  if (!value) return null;
  return <section aria-label="活动尾片风险决定" className="min-w-0 space-y-2 rounded-lg border border-warning/40 bg-warning/5 p-3 text-sm [overflow-wrap:anywhere]">
    <p className="font-medium">有 {value.request_ids.length} 条运行时间记录按人工确认的方案处理。</p>
    <p>{value.semantics}</p>
    <details className="text-xs"><summary className="min-h-11 cursor-pointer content-center">技术详情：查看这项决定</summary><div className="space-y-2"><p>{value.actor} · {time(value.recorded_at)}（北京时间）</p><p>{value.reason}</p><p>Task {value.task_id} · Revision {value.revision_id} · Run {value.budget_run_id}</p><ul>{value.request_ids.map((id) => <li key={id}>{id}</li>)}</ul>{value.corrections.map((item) => <p key={item.original_id}>输入修正：{item.original_id} → {item.request_id}；{item.reason}</p>)}<p>不可变收据 {value.event_key}</p></div></details>
  </section>;
}

export function CostDecisionPanel({ decision }: { decision: CostDecision | null | undefined }) {
  if (!decision) return null;
  return <section aria-label="资源使用检查结果" className="min-w-0 space-y-3 rounded-lg border border-warning/40 bg-warning/5 p-3 text-sm" role="status">
    <p className="font-medium">{costMessage(decision)}</p>
    {decision.evaluation_complete === false && <p>其余条件尚待核验；当前结果不代表其他账户或维度已经通过。</p>}
    {(decision.blockers ?? []).length > 0 && <ul className="space-y-3">{decision.blockers?.map((blocker, index) => <li key={`${blocker.account_id}-${blocker.dimension}-${index}`} className="min-w-0 space-y-1 border-t border-warning/20 pt-2">
      <p className="font-medium">{blocker.dimension ? `${labelFor(blocker.dimension)} · ` : ""}{REASON_LABELS[blocker.reason_code] ?? "当前条件需要处理"}</p>
      <p className="[overflow-wrap:anywhere]">{blocker.resolution}</p>
      {blocker.activity_tail && <div className="space-y-2 rounded-lg bg-background/70 p-3 [overflow-wrap:anywhere]">
        <p className="font-medium">历史运行记录需要受控核对</p>
        <p>{blocker.activity_tail.missing_complete_final ? "这条请求缺少完整可信的结束计量，需要运维核查原始记录。普通估算或增加额度不能解除阻塞。" : "已找到同请求的完整计量证据，需要按服务端提供的证据核账。"}</p>
        <p className="text-xs text-muted-foreground">请求 {blocker.activity_tail.request_id} · 原任务 {blocker.activity_tail.source_task_id ?? "未记录"} · 状态 {blocker.activity_tail.source_task_status ?? "未记录"}</p>
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          <a className="inline-flex min-h-11 items-center text-primary underline underline-offset-4" href={blocker.activity_tail.request_path} target="_blank" rel="noreferrer">查看原请求与证据</a>
          {blocker.activity_tail.source_task_path && <a className="inline-flex min-h-11 items-center text-primary underline underline-offset-4" href={blocker.activity_tail.source_task_path}>查看来源任务</a>}
          {blocker.activity_tail.risk_snapshot_path && <a className="inline-flex min-h-11 items-center text-primary underline underline-offset-4" href={blocker.activity_tail.risk_snapshot_path} target="_blank" rel="noreferrer">查看受控核账快照</a>}
        </div>
        {blocker.activity_tail.risk_unavailable_reason && <p className="text-xs text-muted-foreground">{blocker.activity_tail.risk_unavailable_reason}</p>}
        <p>{blocker.activity_tail.resolution}</p>
        <p className="text-xs text-muted-foreground">以上入口只读取记录。尾片风险决定需要核对精确任务、版本、执行批次和证据后，由获授权的运维人员处理。</p>
      </div>}
      {blocker.reason_code === "activity_tail_unproven" && !blocker.activity_tail && <p className="text-xs text-muted-foreground">请由运维人员核查完整结束计量及受控处置条件。{blocker.source_key ? `原记录：${blocker.source_key}` : ""}</p>}
      {blocker.dimension && [blocker.required, blocker.available, blocker.shortfall].some((value) => value != null) && <p className="tabular-nums">所需 {amount(blocker.dimension, blocker.required)} · 可用 {amount(blocker.dimension, blocker.available)} · 缺口 {amount(blocker.dimension, blocker.shortfall)}</p>}
      {(blocker.period_start || blocker.period_end) && <p className="text-xs text-muted-foreground">资源所属周期：{time(blocker.period_start)} 至 {time(blocker.period_end)}</p>}
      <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：原因编号</summary><code>{blocker.reason_code}</code></details>
      {blocker.account_id && <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">对应账户</summary><p className="break-all">{blocker.account_id}</p></details>}
    </li>)}</ul>}
    <ActivityTailRisk value={decision.activity_tail_risk} />
  </section>;
}

function AccountCard({ account, onAuthorize }: { account: Account; onAuthorize: () => void }) {
  const balances = account.balances.filter((balance) => balance.allowance !== null || [balance.confirmed, balance.estimated, balance.inflight, balance.unknown, balance.protected].some((value) => value > 0));
  return <section className="min-w-0 space-y-3 rounded-xl border border-border bg-background p-4" aria-label={`${LEVELS[account.level]}资源`}>
    <div className="flex flex-wrap items-center justify-between gap-3"><div><h4 className="font-medium">{LEVELS[account.level]}</h4><p className="mt-1 text-sm text-muted-foreground">{account.cycle === "lifetime" ? "全程累计" : account.cycle === "month" ? "每月更新" : "每日更新"}{account.currency && ` · ${account.currency}`}</p></div><Button type="button" variant="outline" className="min-h-11" onClick={onAuthorize}>增加可用资源</Button></div>
    <p className="break-words text-xs text-muted-foreground">{periodText(account.period_start, account.period_end, account.cycle === "lifetime")} · {timezoneText(account.timezone)}</p>
    {balances.length > 0 ? <ul className="grid min-w-0 gap-3 sm:grid-cols-2">{balances.map((balance) => {
      const used = [
        { label: "已确认", value: balance.confirmed },
        { label: "估算", value: balance.estimated },
        { label: "处理中", value: balance.inflight },
        { label: "待核对", value: balance.unknown },
        { label: "为完成课程保留", value: balance.protected },
      ].filter((item) => item.value > 0);
      const available = !balance.protection_fresh ? "可用量正在更新" : balance.allowance === null ? "尚未设置上限" : balance.available === null ? "可用量待核对" : `还能用 ${amount(balance.dimension, balance.available)} / ${amount(balance.dimension, balance.allowance)}`;
      return <li key={balance.dimension} className="min-w-0 space-y-2 rounded-lg border border-border bg-card p-3">
        <div><h5 className="text-sm font-medium">{labelFor(balance.dimension)}</h5><p className="mt-1 font-semibold tabular-nums">{available}</p></div>
        <p className="text-xs leading-relaxed text-muted-foreground">{used.length ? used.map((item) => `${item.label} ${amount(balance.dimension, item.value)}`).join(" · ") : "目前还没有用量记录。"}</p>
        <details className="text-xs"><summary className="min-h-11 cursor-pointer content-center">查看完整用量</summary><dl className="grid grid-cols-2 gap-x-3 gap-y-2 pt-2 tabular-nums"><div><dt className="text-muted-foreground">已授权</dt><dd>{balance.allowance === null ? "未设置" : amount(balance.dimension, balance.allowance)}</dd></div><div><dt className="text-muted-foreground">已确认</dt><dd>{amount(balance.dimension, balance.confirmed)}</dd></div><div><dt className="text-muted-foreground">估算</dt><dd>{amount(balance.dimension, balance.estimated)}</dd></div><div><dt className="text-muted-foreground">处理中</dt><dd>{amount(balance.dimension, balance.inflight)}</dd></div><div><dt className="text-muted-foreground">待核对</dt><dd>{amount(balance.dimension, balance.unknown)}</dd></div><div><dt className="text-muted-foreground">为完成课程保留</dt><dd>{amount(balance.dimension, balance.protected)}</dd></div><div><dt className="text-muted-foreground">还能用</dt><dd>{balance.protection_fresh && balance.available !== null ? amount(balance.dimension, balance.available) : "待核对"}</dd></div><div><dt className="text-muted-foreground">待复核</dt><dd>{balance.pending_review_count ?? 0} 项</dd></div></dl></details>
        {balance.unknown > 0 && <p className="text-xs text-warning">有用量待核对；{(balance.pending_review_count ?? 0) > 0 && `${balance.pending_review_count} 项已到期复核；`}最长等待 {balance.oldest_unknown_seconds == null ? "时间未记录" : formatDuration(balance.oldest_unknown_seconds)}。</p>}
      </li>;
    })}</ul> : <p className="rounded-lg bg-muted/40 p-3 text-sm text-muted-foreground">还没有设置资源上限。需要时可以增加模型请求次数或 AI 运行时间。</p>}
    <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：查看完整待核对指标</summary><p className="pb-2">各项资源分别计算。没有可计算的上限时，比例显示为“未核验”；待复核的用量仍会保留在占用中。</p><ul className="space-y-2 pb-2">{account.balances.map((balance) => <li key={balance.dimension} className="break-words border-t border-border pt-2"><p className="font-medium">{labelFor(balance.dimension)}</p><p className="tabular-nums">占上限 {percent(balance.unknown_ratio)} · 最久待核对 {balance.oldest_unknown_seconds == null ? "未记录" : formatDuration(balance.oldest_unknown_seconds)} · 待复核 {balance.pending_review_count ?? 0} 项</p></li>)}</ul></details>
    {(account.authorizations?.length ?? 0) > 0 && <details className="text-xs"><summary className="min-h-11 cursor-pointer content-center">最近 {account.authorizations?.length} 次资源调整</summary><ul className="space-y-2">{account.authorizations?.map((receipt) => <li key={receipt.authorization_id} className="space-y-1 border-t border-border pt-2"><p>{time(receipt.authorized_at)} · {receipt.actor}</p><p className="break-words">{receipt.reason}</p><p>{Object.entries(receipt.increments).map(([dimension, value]) => `${labelFor(dimension)} +${amount(dimension, value)}`).join("；")}</p></li>)}</ul></details>}
    <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：账户编号与时区</summary><p className="break-all">{account.account_id} · 版本 {account.version} · 时区 {account.timezone}</p></details>
  </section>;
}

function AuthorizationDialog({ account, onClose, onChanged }: { account: Account; onClose: () => void; onChanged: () => void }) {
  const prefix = useId();
  const storageKey = `cost-authorization:${account.account_id}`;
  const [inputs, setInputs] = useState<Partial<Record<Dimension, string>>>({});
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [pending, setPending] = useState<Authorization | null>(() => pendingLoad(storageKey));
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState("");
  const [decision, setDecision] = useState<CostDecision | null>(null);
  const [notice, setNotice] = useState("");
  async function submit() {
    if (busy) return;
    setError(""); setNotice(""); setDecision(null); setConflict(false);
    let request = pending;
    try {
      if (!request) {
        if (!reason.trim() || !confirmed) throw new Error("请填写理由并确认本次增量。");
        const increments: Authorization["increments"] = {};
        for (const { key, label } of DIMENSIONS) {
          const raw = inputs[key]?.trim();
          if (!raw) continue;
          if (key === "active_microseconds" || key === "cash_micros") {
            increments[key] = parseScaledInput(raw, label);
            continue;
          }
          if (!/^\d+$/.test(raw)) throw new Error(`${label}须为非负整数。`);
          const parsed = Number(raw);
          if (!Number.isSafeInteger(parsed)) throw new Error(`${label}超出可准确表示的范围。`);
          increments[key] = parsed;
        }
        if (!Object.keys(increments).length) throw new Error("请至少填写一个资源维度；填写 0 表示明确声明零增量。");
        request = { idempotency_key: crypto.randomUUID(), expected_version: account.version, reason: reason.trim(), increments };
        pendingSave(storageKey, request); setPending(request);
      }
      setBusy(true);
      const receipt = await costRequest<components["schemas"]["CostAuthorizationReceipt"]>(`${BASE}/accounts/${encodeURIComponent(account.account_id)}/authorizations`, costJSON(request));
      pendingSave(storageKey, null); setPending(null); setConfirmed(false); setInputs({}); setReason("");
      setNotice(receipt.created ? "资源增量已记录；请核对各层限制后再决定是否继续。" : "同一资源增量已记录，未重复追加。");
      onChanged();
    } catch (cause) {
      setError(errorText(cause));
      if (cause instanceof CostRequestError) { setDecision(cause.costDecision); setConflict(cause.status === 409 || cause.status === 422); }
      onChanged();
    } finally { setBusy(false); }
  }
  return <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}><DialogContent className="max-h-[85dvh] overflow-y-auto sm:max-w-2xl" onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }} onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}>
    <DialogHeader><DialogTitle>申请资源增量</DialogTitle><DialogDescription>只向所选{LEVELS[account.level]}账户追加明确数额。其他层限制仍须同时满足；提交不会创建执行批次或自动继续。现金授权本身不代表现金硬控已启用。</DialogDescription></DialogHeader>
    <p className="break-words text-xs text-muted-foreground">{periodText(account.period_start, account.period_end, account.cycle === "lifetime")} · 账户版本 {account.version}</p>
    {pending && <p role="status" className="text-sm">原提交的请求身份与完整内容已保留。结果未核对前，仅可重放原提交。</p>}
    <div className="grid gap-3 sm:grid-cols-2">{DIMENSIONS.map(({ key, label }) => <label htmlFor={`${prefix}-${key}`} key={key} className="space-y-1 text-sm"><span>{key === "active_microseconds" ? `${label}（秒）` : key === "cash_micros" ? `${label}${account.currency ? `（${account.currency}）` : ""}` : label}</span><Input id={`${prefix}-${key}`} inputMode={key === "active_microseconds" || key === "cash_micros" ? "decimal" : "numeric"} value={pending ? pending.increments[key] == null ? "" : inputValue(key, pending.increments[key]) : inputs[key] ?? ""} disabled={busy || Boolean(pending)} onChange={(event) => { setInputs((old) => ({ ...old, [key]: event.target.value })); setConfirmed(false); }} placeholder={key === "cash_micros" ? "按币种填写，最多 6 位小数" : "不声明该维可留空，0 为显式零值"} /></label>)}</div>
    <p className="text-xs text-muted-foreground">运行时间按秒填写。费用按所选账户币种填写，例如 CNY 账户可填 12.50；最多支持 6 位小数。</p>
    <label htmlFor={`${prefix}-reason`} className="space-y-1 text-sm"><span>追加理由</span><Textarea id={`${prefix}-reason`} value={pending?.reason ?? reason} maxLength={4000} disabled={busy || Boolean(pending)} onChange={(event) => { setReason(event.target.value); setConfirmed(false); }} /></label>
    {!pending && <label className="flex min-h-11 items-start gap-3 text-sm leading-6"><input className="mt-1 size-5 accent-primary" type="checkbox" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} /><span>我明确授权本账户以上资源增量，保留本计量世代用量与未知占用。</span></label>}
    {notice && <p role="status" className="text-sm text-primary">{notice}</p>}{error && <p role="alert" className="text-sm text-destructive">{error}</p>}<CostDecisionPanel decision={decision} />
    {conflict && pending && <Button type="button" variant="outline" disabled={busy} onClick={() => { setInputs(Object.fromEntries(Object.entries(pending.increments).map(([key, value]) => [key, inputValue(key as Dimension, value)]))); setReason(pending.reason); pendingSave(storageKey, null); setPending(null); setConflict(false); setConfirmed(false); onChanged(); }}>保留输入，按最新账户重新准备</Button>}
    <DialogFooter><Button type="button" variant="outline" disabled={busy} onClick={onClose}>关闭</Button><Button type="button" disabled={busy || (!pending && (!confirmed || !reason.trim()))} onClick={() => void submit()}>{busy ? "正在提交…" : pending ? "核对并重放原提交" : "确认追加所填增量"}</Button></DialogFooter>
  </DialogContent></Dialog>;
}

function ReconciliationDialog({ request, onClose, onChanged }: { request: Request; onClose: () => void; onChanged: () => void }) {
  const prefix = useId();
  const storageKey = `cost-reconcile:${request.request_id}`;
  const [dimension, setDimension] = useState<Dimension>(request.dimensions.find((item) => item.unknown > 0)?.dimension ?? request.dimensions[0]?.dimension ?? "model_requests");
  const [disposition, setDisposition] = useState<Reconcile["disposition"] | "">("");
  const [eventKey, setEventKey] = useState("");
  const [reason, setReason] = useState("");
  const [pending, setPending] = useState<Reconcile | null>(() => pendingLoad(storageKey));
  const [busy, setBusy] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [decision, setDecision] = useState<CostDecision | null>(null);
  const dimensionRow = request.dimensions.find((item) => item.dimension === dimension);
  const evidence = request.evidence?.filter((item) => item.complete_dimensions.includes(dimension)) ?? [];
  const selectedEvidence = evidence.find((item) => item.event_key === eventKey);
  async function submit() {
    if (busy) return;
    setError(""); setNotice(""); setDecision(null); setConflict(false);
    try {
      let body = pending;
      if (!body) {
        if (!disposition || !reason.trim() || !dimensionRow) throw new Error("请选择处置方式并说明依据。");
        if (disposition === "confirmed" && !selectedEvidence) throw new Error("请选择服务端已验证的同请求完整用量证据。");
        const value = disposition === "confirmed" ? selectedEvidence?.values[dimension] : disposition === "estimated" ? dimensionRow.confirmed + dimensionRow.unknown : 0;
        if (value == null || !Number.isSafeInteger(value) || value < 0) throw new Error("证据缺少可准确表示的用量。");
        body = { idempotency_key: crypto.randomUUID(), expected_version: request.version, dimension, amount: value, disposition, evidence: { source_event_key: disposition === "confirmed" ? eventKey : null, note: reason.trim() }, reason: reason.trim() };
        saveReconciliation(request, body); setPending(body);
      }
      setBusy(true);
      const receipt = await costRequest<components["schemas"]["CostReconcileReceipt"]>(`${BASE}/requests/${encodeURIComponent(request.request_id)}/reconciliations`, costJSON(body));
      saveReconciliation(request, null); setPending(null); setDisposition(""); setEventKey(""); setReason(""); setNotice(receipt.created ? "核账结果已记录；费用保留在请求原周期，未自动继续。" : "已取得原核账回执，未重复处理。"); onChanged();
    } catch (cause) {
      setError(errorText(cause));
      if (cause instanceof CostRequestError) { setDecision(cause.costDecision); setConflict(cause.status === 409 || cause.status === 422); }
      onChanged();
    } finally { setBusy(false); }
  }
  return <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}><DialogContent className="max-h-[85dvh] overflow-y-auto sm:max-w-2xl" onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }} onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}>
    <DialogHeader><DialogTitle>核对未知或未发送请求</DialogTitle><DialogDescription>确认费用须引用服务端不可变证据；显式估算保留原保守占用；未发送证明由服务端核查，不以超时或浏览器断连作为退款依据。</DialogDescription></DialogHeader>
    <p className="break-all text-xs text-muted-foreground">请求 {request.request_id} · 版本 {request.version}</p>
    {pending && <p role="status" className="text-sm">原核账内容已保留，只重放同一请求。维度 {labelFor(pending.dimension)}，处置 {pending.disposition}，数额 {amount(pending.dimension, pending.amount)}。</p>}
    {!pending && <>
      <label htmlFor={`${prefix}-dimension`} className="space-y-1 text-sm"><span>核对维度</span><select id={`${prefix}-dimension`} className="min-h-11 w-full rounded-md border border-input bg-card px-3" value={dimension} disabled={busy} onChange={(event) => { const match = request.dimensions.find((item) => item.dimension === event.target.value); if (match) setDimension(match.dimension); setEventKey(""); }}>{request.dimensions.map((item) => <option key={item.dimension} value={item.dimension}>{labelFor(item.dimension)} · {requestAmounts(item)}</option>)}</select></label>
      <label htmlFor={`${prefix}-disposition`} className="space-y-1 text-sm"><span>处置方式</span><select id={`${prefix}-disposition`} className="min-h-11 w-full rounded-md border border-input bg-card px-3" value={disposition} disabled={busy} onChange={(event) => { const value = event.target.value; if (value === "" || value === "confirmed" || value === "estimated" || value === "not_sent") setDisposition(value); }}><option value="">请选择，不自动结案</option><option value="confirmed">按完整证据确认实际用量</option><option value="estimated">按原未知总量显式估算结案</option><option value="not_sent" disabled={request.state !== "reserved" || Boolean(request.dispatched_at)}>证明整个请求未发送，释放全部维度</option></select></label>
      {disposition === "confirmed" && <label htmlFor={`${prefix}-evidence`} className="space-y-1 text-sm"><span>同请求的不可变完整证据</span><select id={`${prefix}-evidence`} className="min-h-11 w-full rounded-md border border-input bg-card px-3" value={eventKey} disabled={busy} onChange={(event) => setEventKey(event.target.value)}><option value="">选择服务端证据</option>{evidence.map((item) => <option key={item.event_key} value={item.event_key}>{item.source} · {time(item.created_at)} · {amount(dimension, item.values[dimension])}</option>)}</select>{!evidence.length && <span className="block text-muted-foreground">当前没有此维度的已验证完整证据；等待服务端核实，或明确选择估算处置。</span>}</label>}
      {disposition === "estimated" && dimensionRow && <p className="text-sm">将按 {amount(dimension, dimensionRow.confirmed + dimensionRow.unknown)} 显式估算结案；这不代表实际用量已经核实。</p>}
      {disposition === "not_sent" && <p className="text-sm text-warning">此操作针对整个 provider attempt，会同时释放该请求全部维度。服务端仅在无发送记录时接受。</p>}
    </>}
    <label htmlFor={`${prefix}-reason`} className="space-y-1 text-sm"><span>核账理由与证据说明</span><Textarea id={`${prefix}-reason`} value={pending?.reason ?? reason} maxLength={4000} disabled={busy || Boolean(pending)} onChange={(event) => setReason(event.target.value)} /></label>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}{notice && <p role="status" className="text-sm text-primary">{notice}</p>}<CostDecisionPanel decision={decision} />
    {conflict && pending && <Button type="button" variant="outline" disabled={busy} onClick={() => { setReason(pending.reason); saveReconciliation(request, null); setPending(null); setConflict(false); setDisposition(""); onChanged(); }}>保留理由，复读最新请求后重新准备</Button>}
    <DialogFooter><Button type="button" variant="outline" disabled={busy} onClick={onClose}>关闭</Button><Button type="button" disabled={busy || (!pending && (!disposition || !reason.trim()))} onClick={() => void submit()}>{busy ? "正在核账…" : pending ? "核对并重放原核账" : "提交所选核账处置"}</Button></DialogFooter>
  </DialogContent></Dialog>;
}

function ReconciliationRequestDialog({ scopeKey, requestId, onClose, onChanged }: { scopeKey: string; requestId: string; onClose: () => void; onChanged: () => void }) {
  const [request, setRequest] = useState<Request | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    try {
      const result = await costRequest<Request>(`${BASE}/requests/${encodeURIComponent(requestId)}`, { signal });
      if (result.scope_key !== scopeKey) throw new Error("该请求不属于当前任务或会话，请返回原资源范围核对。");
      if (!signal?.aborted) { setRequest(result); setError(""); }
    } catch (cause) { if (!signal?.aborted) setError(errorText(cause)); }
    finally { if (!signal?.aborted) setLoading(false); }
  }, [scopeKey, requestId]);
  useEffect(() => { const controller = new AbortController(); void load(controller.signal); return () => controller.abort(); }, [load]);
  if (request) return <ReconciliationDialog request={request} onClose={onClose} onChanged={() => { void load(); onChanged(); }} />;
  return <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}><DialogContent><DialogHeader><DialogTitle>读取原核账请求</DialogTitle><DialogDescription>按原请求身份读取当前记录；待提交内容不受最近请求列表或结算状态影响。</DialogDescription></DialogHeader>
    {loading && <p role="status" className="text-sm">正在读取原请求…</p>}{error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    <DialogFooter><Button type="button" variant="outline" onClick={onClose}>关闭</Button><Button type="button" disabled={loading} onClick={() => void load()}>重新读取</Button></DialogFooter>
  </DialogContent></Dialog>;
}

function AccountList({ accounts, onAuthorize }: { accounts: Account[]; onAuthorize: (id: string) => void }) {
  return <div className="grid min-w-0 gap-3">{accounts.map((account) => <AccountCard key={account.account_id} account={account} onAuthorize={() => onAuthorize(account.account_id)} />)}{!accounts.length && <p className="text-sm text-muted-foreground">尚无可显示的已配置账户；读取页面不会配置账户或授予额度。</p>}</div>;
}

function RequestList({ requests, runId, onReconcile }: { requests: Request[]; runId?: string | null; onReconcile: (id: string) => void }) {
  const [onlyRun, setOnlyRun] = useState(false);
  const visible = runId && onlyRun ? requests.filter((request) => request.budget_run_id === runId) : requests;
  return <details className="min-w-0 rounded-lg border border-border px-3"><summary className="min-h-11 cursor-pointer content-center text-sm font-medium">最近请求与核账（{requests.length}）</summary><div className="space-y-3 pb-3">
    <p className="text-xs text-muted-foreground">有界显示最近请求。迟到结算仍属于请求原周期；创建或恢复执行批次不会授予额度。</p>
    {runId && <label className="flex min-h-11 items-center gap-2 text-sm"><input type="checkbox" className="size-5 accent-primary" checked={onlyRun} onChange={(event) => setOnlyRun(event.target.checked)} />只看当前执行批次</label>}
    {!visible.length && <p className="text-sm text-muted-foreground">当前筛选下没有请求。</p>}
    {visible.map((request) => <section key={request.request_id} className="min-w-0 space-y-2 rounded-lg border border-border p-3 text-sm"><div className="flex flex-wrap items-center justify-between gap-2"><p className="font-medium">{request.kind} · {{ reserved: "已预占，待发送", dispatching: "已取得发送权", unknown: "用量待核验", settled: "已结算", released: "已证明未发送" }[request.state]}</p>{(request.state === "reserved" || request.dimensions.some((dimension) => dimension.unknown > 0)) && request.dimensions.length > 0 && <Button type="button" variant="outline" onClick={() => onReconcile(request.request_id)}>核对本请求</Button>}</div><p className="text-xs text-muted-foreground">{time(request.created_at)} · {request.route.model ?? "模型未记录"}{request.route.provider ? ` · ${request.route.provider}` : ""}</p>
      <ul className="space-y-1 text-xs tabular-nums">{request.dimensions.map((dimension) => <li key={dimension.dimension}>{labelFor(dimension.dimension)}：{requestAmounts(dimension)}</li>)}</ul>
      <p className="text-xs text-muted-foreground">{REVIEW_STATES[request.review_state ?? "none"]} · 复核 {request.review_count} 次 · 最近 {time(request.review_at)} · 待复核时间 {time(request.review_due_at)}</p>
      {(request.unknown_since || request.dimensions.some((dimension) => dimension.unknown > 0)) && <p className="text-xs text-muted-foreground">未知占用起于 {time(request.unknown_since)}</p>}
      {request.review_reason && <p role={request.review_state === "pending_review" ? "status" : undefined} className="break-words rounded border border-warning/30 bg-warning/5 p-2 text-xs">{request.review_reason}</p>}
      <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">请求标识与发生周期</summary><p className="break-all">{request.request_id} · 版本 {request.version}</p>{request.budget_run_id && <p className="break-all">执行批次 {request.budget_run_id}</p>}<ul className="space-y-1">{request.accounts.map((account) => <li key={account.account_id} className="break-words">{LEVELS[account.level]} · {periodText(account.period_start, account.period_end, account.level === "scope")}{account.currency ? ` · ${account.currency}` : ""}</li>)}</ul></details>
    </section>)}
  </div></details>;
}

function MonitoringPanel({ view }: { view: Monitoring }) {
  return <details className="min-w-0 rounded-lg border border-border px-3"><summary className="min-h-11 cursor-pointer content-center text-sm font-medium">SQLite 写入监控 · {view.alert ? "达到初始告警条件" : "未达到初始告警条件"}</summary><div className="space-y-2 pb-3 text-xs">
    <p className="text-muted-foreground">自 {time(view.started_at)} 本进程启动后观测共享写入；进程重启后指标重新累计，账本和待复核状态持久保留。</p>
    <p>当前阈值尚未实测校准：每窗口 {view.window_seconds} 秒、至少 {view.minimum_transactions} 次事务；等待 p95 参考阈值 {view.wait_p95_threshold_ms} 毫秒、busy 比率 {percent(view.busy_ratio_threshold)}，按连续 {view.consecutive_windows} 个完整窗口判断。</p>
    {view.alert && <p role="status" className="rounded border border-warning/40 bg-warning/5 p-2">共享写入连续窗口达到初始告警条件，请结合实际负载与锁等待日志核查。</p>}
    <div className="max-w-full overflow-x-auto rounded border border-border"><table className="w-full min-w-[750px] text-right tabular-nums"><caption className="sr-only">最近有界窗口内的共享 SQLite 写入与活动分片指标。</caption><thead className="bg-muted/50"><tr>{["窗口", "事务数", "busy / 失败", "busy 比率", "等待 p95", "活动片 / 心跳", "活动写入/秒", "窗口判定"].map((label) => <th key={label} className="whitespace-nowrap px-2 py-2 font-medium first:text-left">{label}</th>)}</tr></thead><tbody>{view.windows.map((window) => <tr key={window.window} className="border-t border-border"><th scope="row" className="px-2 py-2 text-left font-normal">{window.complete ? "已结束" : "进行中"} · {window.window}</th><td className="px-2 py-2">{window.transactions}</td><td className="px-2 py-2">{window.busy} / {window.failed}</td><td className="px-2 py-2">{percent(window.busy_ratio)}</td><td className="px-2 py-2">{window.wait_p95_ms == null ? "未核验" : `${window.wait_p95_ms} 毫秒${window.wait_p95_censored ? "（截断值）" : ""}`}</td><td className="px-2 py-2">{window.activity_slices} / {window.activity_heartbeats}</td><td className="px-2 py-2">{window.activity_writes_per_second == null ? "窗口未结束" : window.activity_writes_per_second.toLocaleString("zh-CN", { maximumFractionDigits: 3 })}</td><td className="px-2 py-2">{window.transactions < view.minimum_transactions ? "样本未足" : window.degraded ? "达到参考阈值" : "未达到参考阈值"}</td></tr>)}</tbody></table></div>
  </div></details>;
}

function ScopeSetup({ scopeKey, view, onChanged }: { scopeKey: string; view: Scope | null; onChanged: () => void }) {
  const prefix = useId();
  const [cycle, setCycle] = useState<components["schemas"]["CostConfigureRequest"]["cycle"] | "">("");
  const [currency, setCurrency] = useState("");
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const storageKey = `cost-enable:${scopeKey}`;
  const [pending, setPending] = useState<components["schemas"]["CostEnableRequest"] | null>(() => pendingLoad(storageKey));
  const [conflict, setConflict] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [decision, setDecision] = useState<CostDecision | null>(null);
  const colon = scopeKey.indexOf(":");
  const path = `${BASE}/scopes/${scopeKey.slice(0, colon)}/${encodeURIComponent(scopeKey.slice(colon + 1))}`;
  const needsConfiguration = !view || new Set(view.accounts.map((account) => account.level)).size < 3;
  const missingAuthority = (view?.accounts ?? []).flatMap((account) => {
    const dimensions = REQUIRED_DIMENSIONS.filter((dimension) => !account.balances.some((balance) => balance.dimension === dimension && balance.allowance !== null));
    return dimensions.length ? [{ account, dimensions }] : [];
  });
  async function configure() {
    if (busy || !cycle) return;
    setBusy(true); setError(""); setNotice(""); setDecision(null);
    try {
      const body: components["schemas"]["CostConfigureRequest"] = { cycle, currency: currency.trim().toUpperCase() || null };
      await costRequest<components["schemas"]["CostConfigureResult"]>(`${path}/configuration`, costJSON(body));
      setNotice("账户已配置，授权仍为零。请在各层账户填写明确资源增量，再决定是否启用。");
      onChanged();
    } catch (cause) { setError(errorText(cause)); if (cause instanceof CostRequestError) setDecision(cause.costDecision); }
    finally { setBusy(false); }
  }
  async function enable() {
    if (busy || (!pending && (!view || !confirmed || !reason.trim() || needsConfiguration || missingAuthority.length > 0))) return;
    setBusy(true); setError(""); setNotice(""); setDecision(null); setConflict(false);
    try {
      const body = pending ?? { expected_work_version: view!.work_version, idempotency_key: crypto.randomUUID(), reason: reason.trim() };
      pendingSave(storageKey, body); setPending(body);
      const receipt = await costRequest<components["schemas"]["CostEnableResult"]>(`${path}/enable`, costJSON(body));
      pendingSave(storageKey, null); setPending(null); setConfirmed(false); setReason("");
      setNotice(receipt.created ? "统一账户控制已启用；尚未派发工作，请返回原入口决定是否继续。" : "已取得原启用回执，未重复派发或追加资源。");
      onChanged();
    } catch (cause) { setError(errorText(cause)); if (cause instanceof CostRequestError) { setDecision(cause.costDecision); setConflict(cause.status === 409 || cause.status === 422); } }
    finally { setBusy(false); }
  }
  return <details className="min-w-0 rounded-lg border border-border px-3"><summary className="min-h-11 cursor-pointer content-center text-sm font-medium">配置与启用统一账户</summary><div className="space-y-3 pb-3 text-sm">
    <p className="text-muted-foreground">配置只建立零授权账户。部署、用户和本范围都需明确授权模型次数与活动时间；启用不会增加资源或自动执行。旧费用是否承接以固定接管收据为准，冻结政策兼容由任务入口核对。</p>
    {needsConfiguration && <><div className="grid gap-3 sm:grid-cols-2"><label htmlFor={`${prefix}-cycle`} className="space-y-1"><span>部署与用户账户周期</span><select id={`${prefix}-cycle`} className="min-h-11 w-full rounded-md border border-input bg-card px-3" value={cycle} disabled={busy || Boolean(pending)} onChange={(event) => { const value = event.target.value; if (value === "" || value === "day" || value === "month") setCycle(value); }}><option value="">请选择周期</option><option value="day">每日（北京时间）</option><option value="month">每月（北京时间）</option></select></label><label htmlFor={`${prefix}-currency`} className="space-y-1"><span>币种（尚无现金授权可留空）</span><Input id={`${prefix}-currency`} value={currency} maxLength={12} disabled={busy || Boolean(pending)} placeholder="例如 CNY" onChange={(event) => setCurrency(event.target.value)} /></label></div><Button type="button" variant="outline" disabled={busy || !cycle || Boolean(pending)} onClick={() => void configure()}>{busy ? "正在处理…" : "按所选周期配置零授权账户"}</Button></>}
    {missingAuthority.length > 0 && <div role="status" className="space-y-2 rounded-lg border border-warning/40 bg-warning/5 p-3"><p className="font-medium">启用前还需声明以下可用资源</p><ul className="space-y-1">{missingAuthority.map(({ account, dimensions }) => <li key={account.account_id}>{LEVELS[account.level]}：{dimensions.map(labelFor).join("、")}</li>)}</ul><p>请在下方对应账户点击“增加可用资源”。填写 0 可明确声明零额度；留空表示尚未授权。</p></div>}
    {(pending || !view?.enabled) && <><label htmlFor={`${prefix}-reason`} className="space-y-1"><span>启用理由</span><Textarea id={`${prefix}-reason`} value={pending?.reason ?? reason} maxLength={4000} disabled={busy || Boolean(pending)} onChange={(event) => { setReason(event.target.value); setConfirmed(false); }} /></label>{!pending && <label className="flex min-h-11 items-start gap-3 leading-6"><input className="mt-1 size-5 accent-primary" type="checkbox" checked={confirmed} disabled={busy} onChange={(event) => setConfirmed(event.target.checked)} /><span>按已配置账户启用统一控制，保留本计量世代用量与未知占用。</span></label>}{pending && <p role="status">原启用请求已保留；结果未核对前只重放原提交。若工作版本已变化，请刷新并核对原回执后再准备新请求。</p>}<Button type="button" disabled={busy || (!pending && (!view || !confirmed || !reason.trim() || needsConfiguration || missingAuthority.length > 0))} onClick={() => void enable()}>{busy ? "正在处理…" : pending ? "核对并重放原启用" : "确认启用，不派发工作"}</Button></>}
    {conflict && pending && <Button type="button" variant="outline" disabled={busy} onClick={() => { setReason(pending.reason); pendingSave(storageKey, null); setPending(null); setConflict(false); setConfirmed(false); onChanged(); }}>保留理由，按最新版本重新准备</Button>}
    {notice && <p role="status" className="text-primary">{notice}</p>}{error && <p role="alert" className="text-destructive">{error}</p>}<CostDecisionPanel decision={decision} />
  </div></details>;
}

export function CostStatusPanel() {
  const location = useLocation();
  const panelRef = useRef<HTMLDetailsElement>(null);
  const [open, setOpen] = useState(() => location.pathname === "/studio" && location.hash === "#studio-cost-status");
  const [history, setHistory] = useState(false);
  const [view, setView] = useState<Status | null>(null);
  const [selectedAccount, setSelectedAccount] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    try { const result = await costRequest<Status>(`${BASE}/status?history=${history}`, { signal }); if (!signal?.aborted) { setView(result); setError(""); } }
    catch (cause) { if (!signal?.aborted) setError(errorText(cause)); }
    finally { if (!signal?.aborted) setLoading(false); }
  }, [history]);
  useEffect(() => { if (!open) return; const controller = new AbortController(); void load(controller.signal); return () => controller.abort(); }, [open, load]);
  useEffect(() => {
    if (location.pathname !== "/studio" || location.hash !== "#studio-cost-status") return;
    const frame = requestAnimationFrame(() => {
      const panel = panelRef.current;
      if (!panel) return;
      panel.open = true;
      panel.scrollIntoView({ block: "start", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth" });
      panel.querySelector("summary")?.focus({ preventScroll: true });
    });
    return () => cancelAnimationFrame(frame);
  }, [location.hash, location.key, location.pathname]);
  const account = view?.accounts.find((item) => item.account_id === selectedAccount);
  return <details id="studio-cost-status" ref={panelRef} className="scroll-mt-4 min-w-0 rounded-xl border border-border bg-card px-4" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}><summary className="min-h-11 cursor-pointer py-3 text-sm"><span className="flex items-center gap-2 font-medium"><WalletCards size={18} aria-hidden="true" />AI 可用资源</span><span className="mt-1 block pl-[26px] text-muted-foreground">查看各层账户的额度、已用和待核对用量</span></summary><div className="space-y-3 border-t border-border pb-4 pt-3">
    <p className="text-sm text-muted-foreground">整套服务、你的账户和本次课程或对话可能各有上限；每一层都要满足，额度不能合在一起计算。</p>
    <div className="flex flex-wrap items-center gap-3"><label className="flex min-h-11 items-center gap-2 text-sm"><input type="checkbox" className="size-5 accent-primary" checked={history} onChange={(event) => setHistory(event.target.checked)} />包含历史周期</label><Button type="button" variant="ghost" disabled={loading} onClick={() => void load()}>{loading ? "正在读取…" : "刷新账户"}</Button></div>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    {view && <><MeteringBoundary value={view.metering} /><p className="text-sm">{view.cash_status}</p><p className="text-xs text-muted-foreground">已有 {view.enabled_scopes} 个任务或对话启用资源管理</p><details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：资源管理范围</summary><p>{view.coverage}</p></details><AccountList accounts={view.accounts} onAuthorize={setSelectedAccount} /><p className="text-xs text-muted-foreground">{view.evidence_adapters?.length ? `可核查外部证据通道：${view.evidence_adapters.join("、")}。核账仅接受服务端已验证的同请求证据。` : "当前没有可用的外部证据核查通道；仅可引用服务端已有的已验证证据，填写说明不会降低未知占用。"}</p><MonitoringPanel view={view.monitoring} /></>}
    {!view && loading && <p role="status" className="text-sm text-muted-foreground">正在读取已配置账户…</p>}
  </div>{account && <AuthorizationDialog key={account.account_id} account={account} onClose={() => setSelectedAccount(null)} onChanged={() => void load()} />}</details>;
}

export function CostScopePanel({ scopeKey, view: suppliedView, runId, onChanged, id, initiallyOpen = false }: { scopeKey: string | null | undefined; view?: Scope | null; runId?: string | null; onChanged?: () => void; id?: string; initiallyOpen?: boolean }) {
  const [open, setOpen] = useState(initiallyOpen);
  const [history, setHistory] = useState(false);
  const [loaded, setLoaded] = useState<Scope | null>(null);
  const [current, setCurrent] = useState<Scope | null>(null);
  const [metering, setMetering] = useState<Metering | null>(null);
  const [unconfiguredScope, setUnconfiguredScope] = useState<string | null>(null);
  const [selectedAccount, setSelectedAccount] = useState<string | null>(null);
  const [selectedRequest, setSelectedRequest] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [refreshingProtection, setRefreshingProtection] = useState(false);
  const [protectionDecision, setProtectionDecision] = useState<CostDecision | null>(null);
  const [protectionNotice, setProtectionNotice] = useState("");
  const load = useCallback(async (signal?: AbortSignal) => {
    if (!scopeKey) return;
    const colon = scopeKey.indexOf(":");
    const kind = scopeKey.slice(0, colon), identity = scopeKey.slice(colon + 1);
    if (colon < 1 || !["task", "conversation", "job"].includes(kind) || !identity) { setError("服务端返回的资源范围无效，请刷新当前任务或会话。"); return; }
    setLoading(true);
    try {
      const path = `${BASE}/scopes/${kind}/${encodeURIComponent(identity)}`;
      const status = await costRequest<Status>(`${BASE}/status`, { signal });
      if (!signal?.aborted) setMetering(status.metering ?? null);
      const [result, setup] = await Promise.all([
        costRequest<Scope>(`${path}?history=${history}&limit=100`, { signal }),
        history ? costRequest<Scope>(`${path}?history=false&limit=1`, { signal }) : Promise.resolve(null),
      ]);
      if (!signal?.aborted) { setLoaded(result); setCurrent(setup ?? result); setUnconfiguredScope(null); setError(""); }
    }
    catch (cause) {
      if (!signal?.aborted) {
        if (cause instanceof CostRequestError && cause.status === 404 && cause.code === "cost_not_configured") {
          setLoaded(null); setCurrent(null); setUnconfiguredScope(scopeKey); setError("");
        } else setError(errorText(cause));
      }
    }
    finally { if (!signal?.aborted) setLoading(false); }
  }, [scopeKey, history]);
  useEffect(() => { if (!open) return; const controller = new AbortController(); void load(controller.signal); return () => controller.abort(); }, [open, load]);
  const unconfigured = unconfiguredScope === scopeKey;
  const view = unconfigured ? null : loaded && loaded.scope_key === scopeKey && loaded.history === history ? loaded : !history && suppliedView && suppliedView.scope_key === scopeKey ? suppliedView : null;
  const setupView: Scope | null = unconfigured ? null : current && current.scope_key === scopeKey && !current.history ? current : !history ? view : suppliedView && suppliedView.scope_key === scopeKey && !suppliedView.history ? suppliedView : null;
  const account = view?.accounts.find((item) => item.account_id === selectedAccount);
  const legacyPending = view?.legacy_pending ?? [];
  const pendingReconciliations = scopeKey ? pendingLoad<string[]>(reconciliationIndex(scopeKey)) ?? [] : [];
  function changed() { void load(); onChanged?.(); }
  async function refreshProtection() {
    if (!setupView?.enabled || refreshingProtection) return;
    setRefreshingProtection(true); setError(""); setProtectionNotice(""); setProtectionDecision(null);
    try {
      const colon = setupView.scope_key.indexOf(":");
      const body: components["schemas"]["CostProtectionRefreshRequest"] = {
        expected_work_version: setupView.work_version,
        reason: "按当前工作版本显式重算必要收尾保护；不派发、不授权、不核销未知占用",
      };
      const result = await costRequest<Scope>(`${BASE}/scopes/${setupView.scope_key.slice(0, colon)}/${encodeURIComponent(setupView.scope_key.slice(colon + 1))}/protection-refresh`, costJSON(body));
      setCurrent(result);
      if (!history) setLoaded(result);
      setProtectionNotice("已按当前工作重算共享账户收尾保护；授权、已用和未知占用未改变。");
      changed();
    } catch (cause) {
      setError(errorText(cause));
      if (cause instanceof CostRequestError) setProtectionDecision(cause.costDecision);
      changed();
    } finally { setRefreshingProtection(false); }
  }
  if (!scopeKey) return null;
  return <details id={id} className="min-w-0 rounded-xl border border-border bg-card px-3" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}><summary className="min-h-11 cursor-pointer content-center text-sm font-medium">本任务或会话的资源账{view ? ` · ${view.enabled ? "已启用统一控制" : "尚未切换政策"}` : ""}</summary><div className="space-y-3 pb-3">
    <p className="text-sm text-muted-foreground">同一范围累计用量与必要收尾保护；执行批次仅记录归属。增量授权与核账成功后，由你决定下一步。</p>
    <div className="flex flex-wrap items-center gap-3"><label className="flex min-h-11 items-center gap-2 text-sm"><input type="checkbox" className="size-5 accent-primary" checked={history} onChange={(event) => setHistory(event.target.checked)} />包含历史周期</label><Button type="button" variant="ghost" disabled={loading || refreshingProtection} onClick={() => { void load(); onChanged?.(); }}>{loading ? "正在读取…" : "刷新资源账"}</Button>{setupView?.enabled && <Button type="button" variant="outline" disabled={loading || refreshingProtection} onClick={() => void refreshProtection()}>{refreshingProtection ? "正在重算…" : "重算收尾保护，不派发"}</Button>}</div>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    {protectionNotice && <p role="status" className="text-sm text-primary">{protectionNotice}</p>}<CostDecisionPanel decision={protectionDecision} />
    <MeteringBoundary value={view?.metering ?? metering} />
    <ActivityTailRisk value={view?.activity_tail_risk} />
    {unconfigured && !loading && !error && <p role="status" className="text-sm text-muted-foreground">本范围尚未配置资源账户。可展开下方配置入口；读取和刷新不会创建账户或授予额度。</p>}
    {pendingReconciliations.length > 0 && <section aria-label="待核对的原核账提交" className="space-y-2 rounded-lg border border-warning/40 bg-warning/5 p-3 text-sm"><p>以下原提交尚未取得回执，可读取原请求并重放；即使请求已结算或移出最近列表，入口仍保留。</p><ul className="space-y-2">{pendingReconciliations.map((id) => <li key={id} className="flex min-w-0 flex-wrap items-center gap-2"><span className="min-w-0 break-all text-xs">{id}</span><Button type="button" variant="outline" onClick={() => setSelectedRequest(id)}>核对并重放原核账</Button></li>)}</ul></section>}
    <ScopeSetup key={scopeKey} scopeKey={scopeKey} view={setupView} onChanged={changed} />
    {scopeKey.startsWith("task:") && <><LegacyCostHandoff key={`legacy:${scopeKey}`} taskId={scopeKey.slice(5)} enabled={Boolean(view?.enabled)} readOnly={Boolean(view?.metering ?? metering)} onChanged={changed} />{!(view?.metering ?? metering) && <LegacyCostSources key={`sources:${scopeKey}`} taskId={scopeKey.slice(5)} onChanged={changed} />}</>}
    {view && <><p className="text-sm">{view.cash_status}</p><p className="text-xs text-muted-foreground">{view.coverage}</p><AccountList accounts={view.accounts} onAuthorize={setSelectedAccount} />
      {legacyPending.length > 0 && <section role="status" aria-label="旧账待核实事项" className="space-y-2 rounded-lg border border-warning/40 bg-warning/5 p-3 text-sm"><p className="font-medium">旧账仍有待核实事项</p><ul className="space-y-2">{legacyPending.map((item, index) => <li key={index} className="break-words"><p>{item.dimension ? `${labelFor(item.dimension)} · ` : ""}{item.resolution}</p><p className="text-xs text-muted-foreground">{item.reason_code}{item.period_start ? ` · ${time(item.period_start)} 至 ${time(item.period_end)}` : ""}</p></li>)}</ul></section>}
      <details className="min-w-0 rounded-lg border border-border px-3"><summary className="min-h-11 cursor-pointer content-center text-sm font-medium">必要收尾保护 · {view.plan_valid ? "当前计划有效" : "当前计划待核验"}</summary><div className="space-y-2 pb-3 text-sm">{view.completion_plan ? <><p className="text-xs text-muted-foreground">计划版本 {view.completion_plan.version} · 工作版本 {view.completion_plan.work_version} · {view.completion_plan.basis.source}</p><ul className="space-y-2">{view.completion_plan.steps.map((step) => <li key={step.step_key} className="break-words rounded border border-border p-2"><p>{step.work_key} · {step.step_key}{step.estimated ? " · 含估计" : ""}</p><p className="text-xs tabular-nums">{Object.entries(step.amounts).map(([dimension, value]) => `${labelFor(dimension)} ${amount(dimension, value)}`).join("；")}</p></li>)}</ul></> : <p>尚无可显示的收尾计划；不视为收尾费用为零。</p>}</div></details>
      <RequestList requests={view.requests} runId={runId} onReconcile={setSelectedRequest} /><p className="text-xs text-muted-foreground">请求最多显示最近 {view.request_limit} 项。</p><details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">资源范围与版本</summary><p className="break-all">{view.scope_key} · 工作版本 {view.work_version} · 计划版本 {view.plan_version}</p></details>
    </>}
    {!view && loading && <p role="status" className="text-sm text-muted-foreground">正在读取该范围的持久账…</p>}
  </div>{account && <AuthorizationDialog key={account.account_id} account={account} onClose={() => setSelectedAccount(null)} onChanged={changed} />}{selectedRequest && <ReconciliationRequestDialog key={`${scopeKey}:${selectedRequest}`} scopeKey={scopeKey} requestId={selectedRequest} onClose={() => setSelectedRequest(null)} onChanged={changed} />}</details>;
}
