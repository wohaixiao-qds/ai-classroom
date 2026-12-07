import type { components } from "../types/api.gen";

export type CostDecision = components["schemas"]["CostDecision"];
type Blocker = components["schemas"]["CostBlocker"];

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
function finiteOrNull(value: unknown): boolean {
  return value === undefined || value === null || (typeof value === "number" && Number.isFinite(value));
}
function isBlocker(value: unknown): value is Blocker {
  return record(value) && typeof value.reason_code === "string" && typeof value.resolution === "string"
    && ["account_id", "period_start", "period_end", "dimension", "unit"].every((key) => value[key] == null || typeof value[key] === "string")
    && ["limit", "confirmed", "estimated", "inflight", "unknown", "protected", "required", "available", "shortfall"].every((key) => finiteOrNull(value[key]));
}
function isDecision(value: unknown): value is CostDecision {
  return record(value) && ["allow", "wait", "replan", "deny"].includes(String(value.decision))
    && typeof value.evaluated_at === "string" && typeof value.policy_version === "string"
    && (value.scope_key == null || typeof value.scope_key === "string")
    && (value.evaluation_complete === undefined || typeof value.evaluation_complete === "boolean")
    && Array.isArray(value.blockers) && value.blockers.every(isBlocker);
}
/** HTTP errors and SSE cost events use the same generated decision contract. */
export function costDecisionOf(value: unknown): CostDecision | null {
  if (!record(value)) return null;
  const candidate = value.cost_decision ?? (record(value.detail) ? value.detail.cost_decision : undefined);
  return isDecision(candidate) ? candidate : null;
}
export function costMessage(decision: CostDecision): string {
  const action = { allow: "资源检查通过", wait: "等待资源条件恢复", replan: "需要调整后续工作计划", deny: "资源条件暂不允许继续" }[decision.decision];
  return `${action}${decision.blockers?.[0]?.resolution ? `：${decision.blockers[0].resolution}` : ""}`;
}
export class CostRequestError extends Error {
  readonly status: number;
  readonly code: string;
  readonly costDecision: CostDecision | null;
  constructor(status: number, code: string, message: string, costDecision: CostDecision | null = null) {
    super(message);
    this.name = "CostRequestError";
    this.status = status;
    this.code = code;
    this.costDecision = costDecision;
  }
}
export async function responseError(response: Response): Promise<CostRequestError> {
  const raw = await response.text().catch(() => "");
  let data: unknown;
  try { data = JSON.parse(raw); } catch { data = null; }
  const decision = costDecisionOf(data);
  const detail = record(data) ? data.detail : null;
  let code = `http_${response.status}`;
  let message = `请求失败（HTTP ${response.status}）`;
  if (typeof detail === "string") message = detail;
  else if (record(detail)) {
    if (typeof detail.code === "string") code = detail.code;
    if (typeof detail.message === "string") message = detail.message;
    else if (decision) message = costMessage(decision);
  } else if (Array.isArray(detail)) {
    message = detail.map((issue: unknown) => {
      if (!record(issue) || typeof issue.msg !== "string") return "请求字段无效";
      const location = Array.isArray(issue.loc) ? issue.loc.join(".") : "请求";
      return `${location}：${issue.msg}`;
    }).join("；");
  }
  return new CostRequestError(response.status, code, message, decision);
}
export async function costRequest<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, { cache: "no-store", ...init });
  if (!response.ok) throw await responseError(response);
  return response.json() as Promise<T>;
}
export function costJSON(body: unknown): RequestInit {
  return { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

/** Preserve the exact logical request while its network result is unknown. */
export function readCostPending<T>(key: string): T | null {
  try { return JSON.parse(sessionStorage.getItem(key) ?? "null") as T | null; } catch { return null; }
}
export function writeCostPending(key: string, value: unknown): void {
  if (value === null) sessionStorage.removeItem(key);
  else sessionStorage.setItem(key, JSON.stringify(value));
}

/** Only a durable terminal operation permits a separately prepared new request. */
export function isTerminalCostDecision(decision: CostDecision | null | undefined): boolean {
  return ["blocked", "failed", "cancelled"].includes(String(decision?.retry?.operation_status));
}
export function finishCostPending(key: string): void {
  const original = readCostPending<unknown>(key);
  if (original !== null) writeCostPending(`${key}:last`, original);
  writeCostPending(key, null);
}
