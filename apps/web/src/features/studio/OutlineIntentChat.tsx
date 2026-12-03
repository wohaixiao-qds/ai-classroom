import { LoaderCircle, Send, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";

import { Button } from "../../components/ui/button";
import { Textarea } from "../../components/ui/textarea";
import type { components } from "../../types/api.gen";
import { harnessErrorMessage, harnessRequest, jsonRequest } from "./harnessRequest";

type Session = components["schemas"]["OutlineChatSession"];
type SendRequest = components["schemas"]["OutlineChatSend"];
const STORAGE = "outline-intent-chat-v1";
const BASE = "/api/v1/harness/outlines/chats";
const labels: Record<string, string> = {
  topic: "学习主题", learning_goal: "学习目标", audience_background: "已有基础",
  included: "包含范围", excluded: "明确排除", outcomes: "可检查的学习表现",
  prerequisites: "先修与未知", mainline_preference: "主线偏好", technical_versions: "技术版本",
  environment_conditions: "环境条件", depth: "建议深度", time_preference: "时间偏好",
};
const origins = { user_statement: "用户陈述", assistant_suggestion: "助手建议", unknown: "未确定" };

function stored(): { sessionId?: string; createKey?: string; pending?: SendRequest } {
  try { return JSON.parse(localStorage.getItem(STORAGE) ?? "{}"); } catch { return {}; }
}

function remember(value: ReturnType<typeof stored>) {
  localStorage.setItem(STORAGE, JSON.stringify(value));
}

function describe(value: unknown): string {
  if (value === null || value === "" || (Array.isArray(value) && value.length === 0)) return "未确定";
  if (Array.isArray(value)) return value.map(describe).join("；");
  if (typeof value === "object") return Object.entries(value as Record<string, unknown>)
    .filter(([key]) => key !== "id").map(([key, item]) =>
      `${({ action: "能力", evidence_of_mastery: "检查方式", name: "先修", status: "掌握状态", reason: "说明" } as Record<string, string>)[key] ?? key}：${describe(item)}`).join("；");
  return ({ basic: "基础", intermediate: "中等", advanced: "深入", unknown: "未知", confirmed: "用户已确认掌握" } as Record<string, string>)[String(value)] ?? String(value);
}

export function OutlineIntentChat() {
  const [session, setSession] = useState<Session | null>(null);
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(Boolean(stored().sessionId));
  const [sending, setSending] = useState(false);
  const [uncertain, setUncertain] = useState(Boolean(stored().pending));
  const lock = useRef(false);
  const active = session?.messages.find((m) => m.status === "running" || m.status === "correcting");
  const sessionId = session?.session_id;
  const activeRequestId = active?.request_id;
  const unsettled = session?.messages.some((m) => m.attempts.some((a) => a.status === "started"));
  const busy = Boolean(active) || sending;
  const attempts = session?.messages.flatMap((m) => m.attempts) ?? [];
  const unknown = attempts.filter((a) => !a.usage_complete).length;
  const known = (key: keyof components["schemas"]["OutlineChatUsage"]) =>
    attempts.reduce((sum, a) => sum + (a.usage[key] ?? 0), 0).toLocaleString("zh-CN");

  function accept(next: Session) {
    setSession(next);
    const state = stored();
    if (state.pending && next.messages.some((m) => m.request_id === state.pending?.request_id)) {
      delete state.pending;
      remember(state);
      setUncertain(false);
    }
  }

  useEffect(() => {
    const id = stored().sessionId;
    if (!id) return;
    let cancelled = false;
    harnessRequest<Session>(`${BASE}/${id}`).then((next) => {
      if (!cancelled) accept(next);
    }).catch((cause) => { if (!cancelled) setError(harnessErrorMessage(cause)); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (!sessionId || (!activeRequestId && !unsettled)) return;
    let cancelled = false;
    const timer = setInterval(() => {
      harnessRequest<Session>(`${BASE}/${sessionId}`).then((next) => {
        if (!cancelled) accept(next);
      }).catch((cause) => { if (!cancelled) setError(harnessErrorMessage(cause)); });
    }, 1500);
    return () => { cancelled = true; clearInterval(timer); };
  }, [sessionId, activeRequestId, unsettled]);

  async function send(replay = false) {
    if (lock.current || busy || (!replay && (!text.trim() || uncertain))) return;
    lock.current = true;
    setSending(true);
    setError("");
    try {
      let current = session;
      if (!current) {
        const state = stored();
        state.createKey ??= crypto.randomUUID();
        remember(state);
        current = await harnessRequest<Session>(BASE, jsonRequest({ idempotency_key: state.createKey }));
        remember({ ...state, sessionId: current.session_id });
        setSession(current);
      }
      const request = replay ? stored().pending : {
        request_id: crypto.randomUUID(), expected_version: current.version, text: text.trim(),
      };
      if (!request) return;
      remember({ ...stored(), pending: request });
      setUncertain(true);
      const next = await harnessRequest<Session>(`${BASE}/${current.session_id}/messages`, jsonRequest(request));
      accept(next);
      setText("");
    } catch (cause) {
      setError(harnessErrorMessage(cause));
    } finally {
      lock.current = false;
      setSending(false);
    }
  }

  async function stop() {
    if (!active || !session) return;
    setSending(true);
    setError("");
    try {
      accept(await harnessRequest<Session>(`${BASE}/${session.session_id}/messages/${active.request_id}/stop`, jsonRequest({})));
    } catch (cause) { setError(harnessErrorMessage(cause)); }
    finally { setSending(false); }
  }

  return <div className="mt-4 min-w-0 space-y-4">
    <p className="max-w-3xl text-sm leading-relaxed text-muted-foreground">
      先聊想学什么、为什么学。回复会整理定位；你可以随时修改范围。聊天不会创建调研任务。
    </p>
    <details className="rounded-lg border border-border p-3 text-sm text-muted-foreground">
      <summary className="cursor-pointer py-1">本次聊天的模型与调用边界</summary>
      <p className="mt-2 break-words leading-relaxed">仅 workbuddy/hy4flash-free；每条消息一次正常请求，完整响应的结构格式错误最多纠正一次，共最多 2 次应用尝试。单次上限 240 秒、16,384 输出 tokens；其余参数沿 provider defaults。SDK 重试、应用备用与跨渠道 fallback 关闭。Relay 内层尝试不可据此推断。聊天用量与确认后的 Task 分开。</p>
    </details>
    {loading && <p role="status" className="text-sm text-muted-foreground">恢复已保存对话…</p>}
    <div aria-live="polite" aria-busy={busy} className="max-h-[36rem] space-y-4 overflow-y-auto">
      {session?.messages.map((message) => <div key={message.request_id} className="space-y-3">
        <div className="ml-auto max-w-3xl rounded-xl bg-muted p-4">
          <p className="mb-1 text-sm text-muted-foreground">你 · 第 {message.sequence} 条</p>
          <p className="whitespace-pre-wrap break-words text-base leading-relaxed">{message.text}</p>
        </div>
        {message.reply && <div className="max-w-3xl rounded-xl border border-border p-4">
          <p className="mb-2 text-sm text-muted-foreground">定位助手</p>
          <div className="chat-md min-w-0 break-words text-base leading-relaxed"><ReactMarkdown>{message.reply}</ReactMarkdown></div>
        </div>}
        {(message.status === "running" || message.status === "correcting") && <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground"><LoaderCircle className="size-4 motion-safe:animate-spin" aria-hidden="true" />{message.status === "correcting" ? "结构格式纠正中（唯一一次）…" : "正在整理本轮定位…"}</p>}
        {message.error && <p role="alert" className="break-words text-sm leading-relaxed text-destructive">{message.error}</p>}
        {message.attempts.some((a) => a.diagnostic) && <details className="text-sm text-muted-foreground"><summary className="cursor-pointer py-2">本轮调用诊断</summary>{message.attempts.filter((a) => a.diagnostic).map((a) => <p key={a.number} className="break-words">尝试 {a.number}：{a.diagnostic}</p>)}</details>}
      </div>)}
    </div>
    <form onSubmit={(event) => { event.preventDefault(); void send(); }} className="grid max-w-3xl gap-2">
      <label htmlFor="outline-intent-message" className="text-sm font-medium">学习需求或范围修改</label>
      <Textarea id="outline-intent-message" value={text} maxLength={6000} readOnly={busy || loading}
        onChange={(event) => setText(event.target.value)} className="min-h-24 text-base"
        placeholder="例如：我想系统理解 RAG，重点是后端检索与效果判断，暂不讲前端。" />
      <div className="flex flex-wrap gap-2">
        <Button type="submit" className="min-h-11" disabled={!text.trim() || busy || loading || uncertain}><Send aria-hidden="true" />发送并整理定位</Button>
        {active && <Button type="button" variant="outline" className="min-h-11" disabled={sending} onClick={() => void stop()}><Square aria-hidden="true" />停止本轮</Button>}
        {uncertain && !busy && <Button type="button" variant="outline" className="min-h-11" onClick={() => void send(true)}>核对并重放原发送</Button>}
      </div>
      {uncertain && <p className="text-sm text-muted-foreground">原发送身份已保留；重放沿同一请求，不重复消耗已登记的模型尝试。</p>}
    </form>
    {error && <p role="alert" className="break-words text-sm text-destructive">{error}</p>}
    {session && <details open className="max-w-4xl rounded-xl border border-border p-4">
      <summary className="cursor-pointer py-1 font-medium">已整理的学习定位 · 版本 {session.version} · {session.ready ? "可阅读确认摘要" : "草案待补充"}</summary>
      <dl className="mt-4 grid gap-4">
        {Object.entries(session.draft).filter(([, value]) => value !== null).map(([key, value]) => {
          const sources = session.sources[key as keyof typeof session.sources] ?? [];
          const values = Array.isArray(value) && value.length ? value : [value];
          return <div key={key} className="min-w-0"><dt className="text-sm font-medium">{labels[key] ?? key}</dt>
            {values.map((item, index) => {
              const source = sources[index];
              return <dd key={index} className="mt-2 break-words text-base leading-relaxed">{describe(item)}
                <span className="mt-1 block text-sm text-muted-foreground">{source ? origins[source.kind] : "未确定"}{source && ` · 来源：${source.message_ids.map((id) => `第 ${session.messages.find((m) => m.request_id === id)?.sequence ?? "?"} 条用户消息`).join("、")}`}</span>
              </dd>;
            })}
          </div>;
        })}
      </dl>
      {!session.draft.audience_background && <p className="mt-3 text-sm text-muted-foreground">已有基础：未知，不自动假定零基础。</p>}
      {session.missing.length > 0 && <p className="mt-3 text-sm text-muted-foreground">待明确：{session.missing.join("、")}</p>}
      <p className="mt-3 text-sm text-muted-foreground">{session.unavailable_reason}</p>
      <Button type="button" disabled className="mt-3 min-h-11">确认定位并开始调研</Button>
    </details>}
    {attempts.length > 0 && <p className="max-w-4xl break-words text-sm leading-relaxed text-muted-foreground">
      定位聊天用量：{session?.messages.length} 条用户消息 / {attempts.length} 次应用尝试（格式纠正 {attempts.filter((a) => a.kind === "format_correction").length} 次）；已知输入 {known("input_tokens")} / 输出 {known("output_tokens")} / 缓存读 {known("cache_read_input_tokens")} / 缓存写 {known("cache_creation_input_tokens")} tokens；活动 {attempts.reduce((sum, a) => sum + a.active_seconds, 0).toFixed(1)} 秒；{unknown} 次用量未完整结算。费用未知。
    </p>}
  </div>;
}
