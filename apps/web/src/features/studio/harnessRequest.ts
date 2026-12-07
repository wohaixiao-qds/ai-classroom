import { costJSON, costMessage, CostRequestError, responseError, type CostDecision } from "../../lib/costRequest";

/** Harness transport errors retain the shared cost decision and original status. */
export class HarnessRequestError extends CostRequestError {
  constructor(status: number, code: string, message: string, costDecision: CostDecision | null = null) {
    super(status, code, message, costDecision);
    this.name = "HarnessRequestError";
  }
}
export async function harnessRequest<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, { cache: "no-store", ...init });
  if (!response.ok) {
    const error = await responseError(response);
    throw new HarnessRequestError(error.status, error.code, error.message, error.costDecision);
  }
  return response.json() as Promise<T>;
}
export const jsonRequest = costJSON;
export function harnessErrorMessage(cause: unknown): string {
  if (cause instanceof HarnessRequestError && cause.costDecision) return costMessage(cause.costDecision);
  if (cause instanceof HarnessRequestError && cause.status === 409) return `状态冲突：${cause.message}。请核对刷新后的状态，再决定下一步。`;
  return cause instanceof Error ? cause.message : "请求未完成，请保留当前内容并重试。";
}
