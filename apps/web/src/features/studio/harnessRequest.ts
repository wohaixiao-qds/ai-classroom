/** Harness transport errors remain actionable without exposing server internals. */
export class HarnessRequestError extends Error {
  status: number;
  code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "HarnessRequestError";
    this.status = status;
    this.code = code;
  }
}

export async function harnessRequest<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, { cache: "no-store", ...init });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail: unknown = data?.detail;
    let message = `请求失败（HTTP ${response.status}）`;
    let code = `http_${response.status}`;
    if (typeof detail === "string") message = detail;
    else if (detail && typeof detail === "object" && "message" in detail && typeof detail.message === "string") {
      message = detail.message;
      if ("code" in detail && typeof detail.code === "string") code = detail.code;
    } else if (Array.isArray(detail)) {
      message = detail.map((issue: unknown) => {
        if (!issue || typeof issue !== "object" || !("msg" in issue)) return "请求字段无效";
        const location = "loc" in issue && Array.isArray(issue.loc) ? issue.loc.join(".") : "请求";
        return `${location}：${String(issue.msg)}`;
      }).join("；");
    }
    throw new HarnessRequestError(response.status, code, message);
  }
  return data as T;
}

export function jsonRequest(body: unknown): RequestInit {
  return { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

export function harnessErrorMessage(cause: unknown): string {
  if (cause instanceof HarnessRequestError && cause.status === 409) return `状态冲突：${cause.message}。请核对刷新后的状态，再决定下一步。`;
  return cause instanceof Error ? cause.message : "请求未完成，请保留当前内容并重试。";
}
