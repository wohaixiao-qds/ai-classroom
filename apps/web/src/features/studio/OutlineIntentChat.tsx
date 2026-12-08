import { ArrowUpRight, LoaderCircle, MessageSquare, Send, Square, UserRound } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import { Link, useLocation } from "react-router-dom";

import { CostDecisionPanel, CostScopePanel } from "../../components/CostPanel";
import type { CostDecision } from "../../lib/costRequest";
import { formatDuration } from "../../lib/formatDuration";
import { useFocusWorkspace } from "../../components/FocusWorkspace";
import { Button } from "../../components/ui/button";
import { Textarea } from "../../components/ui/textarea";
import type { components } from "../../types/api.gen";
import { harnessErrorMessage, HarnessRequestError, harnessRequest, jsonRequest } from "./harnessRequest";
import "./intent-focus.css";

type Session = components["schemas"]["OutlineChatSession"];
type SendRequest = components["schemas"]["OutlineChatSend"];
type ConfirmRequest = components["schemas"]["OutlineChatConfirm"];
const STORAGE = "outline-intent-chat-v1";
const BASE = "/api/v1/harness/outlines/chats";
const labels: Record<string, string> = {
  topic: "想学的主题", learning_goal: "希望解决的问题", audience_background: "已有基础",
  included: "这次想学的内容", excluded: "暂不涉及的内容", outcomes: "学完后希望做到什么",
  prerequisites: "需要先会什么", mainline_preference: "更关注的学习主线", technical_versions: "关注的技术版本",
  environment_conditions: "设备与环境", depth: "学习深度", time_preference: "可投入的时间",
};
const fieldLabels: Record<string, string> = {
  action: "练习内容", evidence_of_mastery: "如何判断学会了", name: "先修内容",
  status: "掌握情况", reason: "补充说明",
};
const origins = { user_statement: "你提供的信息", assistant_suggestion: "学习助手建议", unknown: "尚未确认" };
const focusSections = { conversation: "聊天记录", brief: "学习计划", draft: "继续补充" };
type FocusSection = keyof typeof focusSections;

function excerpt(value: string, length = 90): string {
  const compact = value.replace(/\s+/g, " ").trim();
  return compact.length > length ? `${compact.slice(0, length)}…` : compact;
}

function growTextarea(field: HTMLTextAreaElement) {
  field.style.height = "auto";
  field.style.height = `${field.scrollHeight + field.offsetHeight - field.clientHeight}px`;
}

function stored(): { sessionId?: string; createKey?: string; pending?: SendRequest; confirmation?: ConfirmRequest } {
  try { return JSON.parse(localStorage.getItem(STORAGE) ?? "{}"); } catch { return {}; }
}

function remember(value: ReturnType<typeof stored>) {
  localStorage.setItem(STORAGE, JSON.stringify(value));
}

function describe(value: unknown): string {
  if (value === null || value === "" || (Array.isArray(value) && value.length === 0)) return "未确定";
  if (Array.isArray(value)) return value.map(describe).join("；");
  if (typeof value === "object") return Object.entries(value as Record<string, unknown>)
    .filter(([key]) => key !== "id").map(([key, item]) => `${fieldLabels[key] ?? key}：${describe(item)}`).join("；");
  return ({ basic: "基础", intermediate: "中等", advanced: "深入", unknown: "未知", confirmed: "用户已确认掌握" } as Record<string, string>)[String(value)] ?? String(value);
}

function readableField(value: string): string {
  return labels[value] ?? fieldLabels[value] ?? value.replaceAll("_", " ");
}

function optionalNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function OutlineIntentChat({ onTask }: { onTask: (taskId: string, restored?: boolean) => void }) {
  const location = useLocation();
  const workspace = useFocusWorkspace();
  const focused = workspace.active?.id === "intent";
  const [focusSection, setFocusSection] = useState<FocusSection>("conversation");
  const [session, setSession] = useState<Session | null>(null);
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const [costDecision, setCostDecision] = useState<CostDecision | null>(null);
  const costErrorMessage = useCallback((cause: unknown) => {
    if (cause instanceof HarnessRequestError) setCostDecision(cause.costDecision);
    return harnessErrorMessage(cause);
  }, []);
  const [loading, setLoading] = useState(Boolean(stored().sessionId));
  const [sending, setSending] = useState(false);
  const [uncertain, setUncertain] = useState(Boolean(stored().pending));
  const [confirming, setConfirming] = useState(false);
  const [confirmUncertain, setConfirmUncertain] = useState(Boolean(stored().confirmation));
  const [taskPolicy, setTaskPolicy] = useState<"cost-control-v1" | "hy4-autonomy-v1">("cost-control-v1");
  const lock = useRef(false);
  const composer = useRef<HTMLTextAreaElement>(null);
  const active = session?.messages.find((m) => m.status === "running" || m.status === "correcting");
  const sessionId = session?.session_id;
  const activeRequestId = active?.request_id;
  const unsettled = session?.messages.some((m) => m.attempts.some((a) => a.status === "started"));
  const busy = Boolean(active) || sending || confirming;
  const frozen = Boolean(session?.confirmation) || confirmUncertain;
  const displayedResourcePolicy = session?.confirmation ? session.task_resource_policy
    : session?.task_resource_policies?.find((policy) => policy.version === taskPolicy)?.policy ?? session?.task_resource_policy;
  const costTask = displayedResourcePolicy?.version === "cost-control-v1";
  const activeSecondsLimit = optionalNumber(displayedResourcePolicy?.active_seconds);
  const modelRequestLimit = optionalNumber(displayedResourcePolicy?.model_attempts);
  const researchTurnLimit = optionalNumber(displayedResourcePolicy?.research_author_turns);
  const attempts = session?.messages.flatMap((m) => m.attempts) ?? [];
  const unknown = attempts.filter((a) => !a.usage_complete).length;
  const latestMessage = session?.messages.at(-1);
  const known = (key: keyof components["schemas"]["OutlineChatUsage"]) =>
    attempts.reduce((sum, a) => sum + (a.usage[key] ?? 0), 0).toLocaleString("zh-CN");
  const nextAction = !session ? "先说说你想学什么、希望学到什么程度；确认前不会开始整理资料。"
    : session.confirmation?.task_id ? "学习计划已保存，请看下方的课程准备进度。"
      : session.confirmation ? "学习计划已记录，正在确认保存状态。请看下方提示。"
        : !session.ready ? "补充学习目标和范围后，就可以查看并确认学习计划。"
          : taskPolicy === "cost-control-v1"
          ? "确认后会保存学习计划，不会马上整理资料。保存后可查看 AI 可用资源，完成授权后再决定是否开始。课程安排准备好后仍由你审阅。"
            : "确认后会开始整理资料并安排课程；准备好后仍由你审阅课程计划。";

  function openSection(section: FocusSection, trigger: HTMLElement) {
    setFocusSection(section);
    workspace.enter("intent", "学习计划", trigger);
  }

  useLayoutEffect(() => {
    if (focused && focusSection === "draft" && composer.current) growTextarea(composer.current);
  }, [focused, focusSection, text]);

  useEffect(() => {
    if (!focused || focusSection !== "draft") return;
    const field = composer.current;
    if (!field) return;
    let width = 0;
    const observer = new ResizeObserver((entries) => {
      const nextWidth = entries[0]?.contentRect.width;
      if (nextWidth && nextWidth !== width) {
        width = nextWidth;
        growTextarea(field);
      }
    });
    observer.observe(field);
    const frame = requestAnimationFrame(() => field.focus({ preventScroll: true }));
    return () => { observer.disconnect(); cancelAnimationFrame(frame); };
  }, [focused, focusSection]);

  const accept = useCallback((next: Session) => {
    setSession(next);
    setCostDecision(next.cost_decision ?? null);
    const state = stored();
    if (next.confirmation) {
      delete state.confirmation;
      remember(state);
      setConfirmUncertain(false);
      if (next.confirmation.task_id) onTask(next.confirmation.task_id, true);
    }
    if (state.pending && next.messages.some((m) => m.request_id === state.pending?.request_id)) {
      delete state.pending;
      remember(state);
      setUncertain(false);
    }
  }, [onTask]);

  useEffect(() => {
    const id = stored().sessionId;
    if (!id) return;
    let cancelled = false;
    harnessRequest<Session>(`${BASE}/${id}`).then((next) => {
      if (!cancelled) accept(next);
    }).catch((cause) => { if (!cancelled) setError(costErrorMessage(cause)); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [accept, costErrorMessage]);

  useEffect(() => {
    if (!sessionId || (!activeRequestId && !unsettled)) return;
    let cancelled = false;
    const timer = setInterval(() => {
      harnessRequest<Session>(`${BASE}/${sessionId}`).then((next) => {
        if (!cancelled) accept(next);
      }).catch((cause) => { if (!cancelled) setError(costErrorMessage(cause)); });
    }, 1500);
    return () => { cancelled = true; clearInterval(timer); };
  }, [sessionId, activeRequestId, unsettled, accept, costErrorMessage]);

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
      setError(costErrorMessage(cause));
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
    } catch (cause) { setError(costErrorMessage(cause)); }
    finally { setSending(false); }
  }

  async function confirm(replay = false) {
    if (!session || lock.current || busy) return;
    const receipt = session.confirmation;
    const request: ConfirmRequest | undefined = replay ? stored().confirmation ?? (receipt ? {
      expected_version: receipt.version, expected_draft_hash: receipt.draft_hash,
      idempotency_key: receipt.idempotency_key, confirmed: true,
      resource_policy_version: receipt.resource_policy_version as typeof taskPolicy,
      expected_resource_policy_hash: receipt.resource_policy_hash,
    } : undefined) : {
      expected_version: session.version, expected_draft_hash: session.draft_hash,
      idempotency_key: crypto.randomUUID(), confirmed: true,
      resource_policy_version: taskPolicy,
      expected_resource_policy_hash: session.task_resource_policies?.find((policy) => policy.version === taskPolicy)?.policy_hash,
    };
    if (!request) return;
    lock.current = true; setConfirming(true); setError("");
    remember({ ...stored(), confirmation: request }); setConfirmUncertain(true);
    try {
      accept(await harnessRequest<Session>(`${BASE}/${session.session_id}/confirm`, jsonRequest(request)));
    } catch (cause) {
      setError(costErrorMessage(cause));
      // Keep the exact confirmation identity even if its HTTP response was lost.
      try { accept(await harnessRequest<Session>(`${BASE}/${session.session_id}`)); } catch { /* Explicit replay remains available. */ }
      if (cause instanceof HarnessRequestError && cause.status < 500) {
        const state = stored(); delete state.confirmation; remember(state);
        setConfirmUncertain(false);
      }
    } finally { lock.current = false; setConfirming(false); }
  }

  return <div className="studio-intent-chat" data-focused={focused || undefined}>
    {loading && <p role="status" className="text-sm text-muted-foreground">恢复已保存对话…</p>}
    <div className="studio-intent-overview" hidden={focused}>
      <div className="studio-intent-overview-part">
        <div className="studio-intent-overview-heading"><h3>{session ? "学习需求摘要" : loading ? "正在恢复你的需求" : "从一个学习问题开始"}</h3></div>
        {session?.draft.topic && <p className="studio-intent-overview-topic">{excerpt(describe(session.draft.topic), 52)}</p>}
        <p className="studio-intent-overview-goal text-muted-foreground">{session?.draft.learning_goal ? <>学完后希望能：{excerpt(describe(session.draft.learning_goal), 64)}</> : latestMessage ? excerpt(latestMessage.reply || latestMessage.text, 64) : loading ? "你之前的对话会在这里恢复。" : error ? "暂时无法恢复对话；可以重试读取，原内容仍会保留。" : uncertain || confirmUncertain ? "上次操作的结果还没核对，请打开学习计划查看。" : "告诉学习助手你想学什么、已有基础，以及希望解决的问题。"}</p>
        {session && <p className="studio-intent-overview-status">{session.messages.length} 条对话 · {session.confirmation ? "学习计划已确认" : confirmUncertain ? "保存结果待确认" : session.ready ? "可以查看学习计划" : "还需要补充信息"}</p>}
        {text.trim() && <p className="studio-intent-saved-draft">尚未发送：{excerpt(text, 60)}</p>}
        {!frozen && <form onSubmit={(event) => { event.preventDefault(); void send(); }} className="grid gap-2">
          <label htmlFor="outline-intent-overview-message" className="sr-only">想告诉学习助手什么？</label>
          <Textarea id="outline-intent-overview-message" value={text} maxLength={6000} readOnly={busy || loading || uncertain}
            onChange={(event) => setText(event.target.value)} className="min-h-24 text-sm leading-7"
            placeholder="例如：我想系统理解 RAG，重点学后端检索和效果判断，暂时不讲前端。" />
          <div className="flex flex-wrap gap-2">
            <Button type="submit" className="min-h-11" disabled={!text.trim() || busy || loading || uncertain}>{busy ? "正在整理…" : "发送给学习助手"}</Button>
            {active && <Button type="button" variant="outline" className="min-h-11" disabled={sending} onClick={() => void stop()}><Square aria-hidden="true" />停止本轮</Button>}
            {uncertain && !busy && <Button type="button" variant="outline" className="min-h-11" onClick={() => void send(true)}>继续处理这条消息</Button>}
            {confirmUncertain && !busy && !session?.confirmation && <Button type="button" variant="outline" className="min-h-11" onClick={() => void confirm(true)}>继续保存并查看进度</Button>}
          </div>
          <p className="text-xs leading-relaxed text-muted-foreground">这一步只整理学习需求，不会开始调研或生成课程。</p>
        </form>}
        {frozen && <p className="rounded-md bg-primary/5 p-3 text-sm leading-relaxed">学习需求已确认。下方会显示同一任务的大纲和进度，你可以在那里审阅课程安排。</p>}
        <div className="studio-intent-overview-actions">
        <Button type="button" variant="ghost" hidden={!session && !loading && !uncertain && !confirmUncertain} className="studio-intent-overview-link" onClick={(event) => openSection("conversation", event.currentTarget)}>
          {session ? "查看完整聊天记录" : loading ? "查看保存进度" : "查看上次操作进度"}<ArrowUpRight aria-hidden="true" />
        </Button>
        <Button type="button" variant="ghost" hidden={!session} className="studio-intent-overview-link" onClick={(event) => openSection("brief", event.currentTarget)}>查看学习计划<ArrowUpRight aria-hidden="true" /></Button>
        <Button type="button" variant="ghost" hidden={!session} className="studio-intent-overview-link" onClick={(event) => openSection("draft", event.currentTarget)}>{frozen ? "查看已确认需求" : "补充或修改需求"}<ArrowUpRight aria-hidden="true" /></Button>
        </div>
      </div>
      {(busy || uncertain || confirmUncertain) && <p role="status" className="studio-intent-overview-notice">{confirming ? "正在保存你的确认…" : busy ? "学习助手正在整理这条消息…" : confirmUncertain ? "暂时无法确认是否保存成功，请查看学习计划进度。" : "暂时无法确认消息是否已发送，请查看聊天记录。"}</p>}
    </div>
    <div className="studio-intent-full" hidden={!focused}>
    <nav className="studio-intent-focus-nav" aria-label="学习需求视图">
      {(Object.entries(focusSections) as [FocusSection, string][]).map(([key, label]) => <button type="button" key={key} aria-pressed={focusSection === key} onClick={() => setFocusSection(key)}>{label}</button>)}
    </nav>
    {busy && <div role="status" className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground"><span className="flex items-center gap-2"><LoaderCircle className="size-4 motion-safe:animate-spin" aria-hidden="true" />{confirming ? "正在保存你的确认…" : active?.status === "correcting" ? "正在调整回复格式…" : "正在整理你的学习需求…"}</span>{active && focusSection !== "draft" && <Button type="button" variant="outline" className="min-h-11" disabled={sending} onClick={() => void stop()}><Square aria-hidden="true" />停止本轮</Button>}</div>}
    <div hidden={focusSection !== "conversation"}>
    <h3 className="studio-intent-focus-title">和学习助手聊聊</h3>
    <p className="studio-intent-focus-description text-muted-foreground">说说你想学什么、为什么学，以及已有基础。学习助手会帮你整理成学习计划；这一步不会开始调研或生成课程。</p>
    {!session?.messages.length && <p className="text-sm leading-7 text-muted-foreground">还没有聊天记录。切到“继续补充”，写下这次学习想解决的问题。</p>}
    <div aria-live="polite" aria-busy={busy} className="studio-conversation">
      {session?.messages.map((message) => <div key={message.request_id} className="studio-conversation-turn">
        <div className="studio-conversation-user">
          <p className="studio-conversation-label"><UserRound size={14} aria-hidden="true" />你 · 第 {message.sequence} 条</p>
          <p className="whitespace-pre-wrap break-words">{message.text}</p>
        </div>
        {message.reply && <div className="studio-conversation-assistant">
          <p className="studio-conversation-label"><MessageSquare size={14} aria-hidden="true" />学习助手</p>
          <div className="chat-md min-w-0 break-words"><ReactMarkdown>{message.reply}</ReactMarkdown></div>
        </div>}
        {(message.status === "running" || message.status === "correcting") && <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground"><LoaderCircle className="size-4 motion-safe:animate-spin" aria-hidden="true" />{message.status === "correcting" ? "正在调整回复格式…" : "正在整理你的学习需求…"}</p>}
        {message.error && <div role="alert" className="space-y-1 text-sm leading-relaxed text-destructive"><p>这条消息暂时没有完成。请先核对上方的发送状态，再决定是否重试。</p><details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：查看原始错误</summary><p className="break-words">{message.error}</p></details></div>}
        {message.attempts.some((a) => a.diagnostic) && <details className="text-sm text-muted-foreground"><summary className="cursor-pointer py-2">查看本轮技术信息</summary>{message.attempts.filter((a) => a.diagnostic).map((a) => <p key={a.number} className="break-words">第 {a.number} 次请求：{a.diagnostic}</p>)}</details>}
      </div>)}
    </div>
    <Button type="button" variant="outline" className="mt-6 min-h-11" onClick={() => setFocusSection("draft")}>{frozen ? "查看已确认需求" : "继续补充需求"}</Button>
    </div>
    <div hidden={focusSection !== "draft"}>
    <h3 className="studio-intent-focus-title">{frozen ? "已确认的学习需求" : "还有什么想补充？"}</h3>
    <p className="studio-intent-focus-description text-muted-foreground">{frozen ? "这些需求已经确认。原对话仍会保留供你查看。" : "写下学习重点、想做的练习，或还没想清楚的问题。切换页面时，未发送的内容会保留。"}</p>
    <form onSubmit={(event) => { event.preventDefault(); void send(); }} className="studio-intent-composer grid gap-3">
      <label htmlFor="outline-intent-message" className="text-sm font-medium">写给学习助手 <span className="font-normal text-muted-foreground">{text.length}/6000</span></label>
      <Textarea ref={composer} id="outline-intent-message" value={text} maxLength={6000} readOnly={busy || loading || frozen}
        onChange={(event) => setText(event.target.value)} className="min-h-28 text-sm leading-7"
        placeholder="例如：我想系统理解 RAG，重点是后端检索与效果判断，暂不讲前端。" />
      <div className="flex flex-wrap gap-2">
        <Button type="submit" className="min-h-11" disabled={!text.trim() || busy || loading || uncertain || frozen}><Send aria-hidden="true" />发送这条消息</Button>
        {active && <Button type="button" variant="outline" className="min-h-11" disabled={sending} onClick={() => void stop()}><Square aria-hidden="true" />停止本轮</Button>}
      {uncertain && !busy && <Button type="button" variant="outline" className="min-h-11" onClick={() => void send(true)}>继续处理这条消息</Button>}
      </div>
      {uncertain && <p className="text-sm text-muted-foreground">网络结果还不明确。我们保留了这条消息，请先核对发送结果，避免重复提交。</p>}
      {frozen && <p className="text-sm leading-relaxed text-muted-foreground">需求确认后，原对话仍会保留。课程安排准备好后，你可以先通读，再确认采用或提出修改意见。</p>}
    </form>
    </div>
    <div hidden={focusSection !== "brief"}>
    <h3 className="studio-intent-focus-title">整理后的学习计划</h3>
    <p className="studio-intent-focus-description text-muted-foreground">在这里查看学习目标、内容范围和信息来源。确认后会保存这份计划；选择“现在开始”时，会立即整理资料并安排课程。</p>
    {!session && <p className="text-sm leading-7 text-muted-foreground">还没有整理学习计划。请先告诉学习助手你想学什么。</p>}
    {session && <details open className="studio-intent-brief">
      <summary className="cursor-pointer py-1 font-medium">学习计划 · {session.ready ? "可以确认" : "还需补充内容"}</summary>
      <dl className="studio-intent-values">
        {Object.entries(session.draft).filter(([, value]) => value !== null).map(([key, value]) => {
          const sources = session.sources[key as keyof typeof session.sources] ?? [];
          const values = Array.isArray(value) && value.length ? value : [value];
          return <div key={key} className="min-w-0"><dt className="text-sm font-medium">{readableField(key)}</dt>
            {values.map((item, index) => {
              const source = sources[index];
              return <dd key={index} className="mt-2 break-words text-sm leading-7">{describe(item)}
                <span className="mt-1 block text-sm text-muted-foreground">{source ? origins[source.kind] : "尚未确认"}{source && ` · 来自第 ${source.message_ids.map((id) => session.messages.find((m) => m.request_id === id)?.sequence ?? "?" ).join("、")} 条聊天消息`}</span>
              </dd>;
            })}
          </div>;
        })}
      </dl>
      {!session.draft.audience_background && <p className="mt-3 text-sm text-muted-foreground">你的已有基础还没说明，后续内容不会默认按零基础安排。</p>}
      {session.missing.length > 0 && <p className="mt-3 text-sm text-muted-foreground">还需要补充：{session.missing.map(readableField).join("、")}</p>}
      <p className="mt-3 text-sm text-muted-foreground">{error ? "如果上次操作没有完成，可以先核对结果，再决定如何继续。" : nextAction}</p>
      {!session.confirmation && <fieldset className="mt-3 space-y-2" disabled={busy || frozen}>
        <legend className="text-sm font-medium">学习计划准备好后，怎么开始？</legend>
        <div className="grid gap-2 sm:grid-cols-2">
          <label className={`flex min-h-24 cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm ${taskPolicy === "cost-control-v1" ? "border-primary bg-primary/5" : "border-border"}`}>
            <input type="radio" name="outline-start-policy" value="cost-control-v1" checked={taskPolicy === "cost-control-v1"} onChange={() => setTaskPolicy("cost-control-v1")} className="mt-1 size-4 accent-primary" />
            <span><strong className="block">稍后开始</strong><span className="mt-1 block leading-relaxed text-muted-foreground">先保存学习计划，不会立即整理资料。保存后可查看可用资源，再决定是否开始。</span></span>
          </label>
          <label className={`flex min-h-24 cursor-pointer items-start gap-3 rounded-lg border p-3 text-sm ${taskPolicy === "hy4-autonomy-v1" ? "border-primary bg-primary/5" : "border-border"}`}>
            <input type="radio" name="outline-start-policy" value="hy4-autonomy-v1" checked={taskPolicy === "hy4-autonomy-v1"} onChange={() => setTaskPolicy("hy4-autonomy-v1")} className="mt-1 size-4 accent-primary" />
            <span><strong className="block">现在开始整理资料</strong><span className="mt-1 block leading-relaxed text-muted-foreground">确认后立即开始；最多运行 {formatDuration(activeSecondsLimit ?? 9000)}，最多发出 {modelRequestLimit ?? 360} 次 AI 请求。课程计划完成后仍由你审阅。</span></span>
          </label>
        </div>
      </fieldset>}
      {taskPolicy === "cost-control-v1" && <Link className="inline-flex min-h-11 items-center rounded-md px-1 text-sm font-medium text-primary underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring" to={{ pathname: location.pathname, search: location.search, hash: "#studio-cost-status" }}>查看可用资源</Link>}
      <details className="mt-3 text-sm text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">AI 服务与用量详情</summary><p className="break-words leading-7">所用模型：{session.task_model_policy?.model ?? session.policy?.model}。{costTask ? "选择稍后开始后，学习计划会先保存，不会立即运行。你可以查看 AI 可用资源，了解各层账户的用量后再决定是否开始。" : `选择现在开始后，会沿用当前上限：${formatDuration(activeSecondsLimit)}，AI 请求最多 ${modelRequestLimit ?? "尚未核验"} 次；整理资料最多 ${researchTurnLimit ?? "尚未核验"} 轮。`}课程计划会经过资料整理、课程编排和检查；准备好后仍由你审阅决定。</p><p className="break-all text-xs">技术详情：规则版本 {String(displayedResourcePolicy?.version)}</p></details>
      {!session.confirmation && <Button type="button" disabled={!session.can_start || busy || loading || uncertain || confirmUncertain} onClick={() => void confirm()} className="mt-3 min-h-11">{confirming ? "正在保存…" : taskPolicy === "cost-control-v1" ? "保存学习计划" : "保存计划并开始整理资料"}</Button>}
      {confirmUncertain && !busy && !session.confirmation && <Button type="button" variant="outline" className="mt-3 min-h-11" onClick={() => void confirm(true)}>继续保存并查看进度</Button>}
      {session.confirmation && <div role="status" className="mt-3 space-y-2 break-words text-sm">
        <p>学习计划已确认，聊天记录仍会保留。</p>
        <p>进度：{session.confirmation.error ? "暂时无法确认是否保存成功。请查看下方的学习计划进度，再决定下一步。" : ({ creating: "正在保存学习计划", created: costTask ? "学习计划已保存，尚未开始整理资料。" : "学习计划已保存，正在整理资料。", dispatching: "正在确认资料整理是否已经开始。", started: "资料整理已开始，可在下方查看进度。", failed: "暂时没能开始整理资料；你写下的学习需求仍然保留。" })[session.confirmation.status]}</p>
        {session.confirmation.task_id && <p><a href="#studio-current-task" className="text-primary underline underline-offset-4" onClick={(event) => { event.preventDefault(); onTask(session.confirmation!.task_id!); workspace.enter("outline", "课程安排与进度", event.currentTarget); }}>查看课程安排与进度</a></p>}
        {["creating", "created"].includes(session.confirmation.status) && <Button type="button" variant="outline" disabled={busy} className="min-h-11" onClick={() => void confirm(true)}>继续保存并查看进度</Button>}
        {session.confirmation.error && <details className="text-sm text-destructive"><summary className="min-h-11 cursor-pointer">技术详情：查看上次操作错误</summary><p className="break-words">{session.confirmation.error}</p></details>}
        <details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：任务与执行编号</summary>
          <p className="break-all">草案 hash：{session.confirmation.draft_hash}</p>
          <p className="break-all">Revision：{session.confirmation.revision_id ?? "尚未关联"}</p>
          <p className="break-all">BudgetRun：{session.confirmation.budget_run_id ?? "尚未关联"}</p>
          <p className="break-all">首次 Attempt：{session.confirmation.attempt_id ?? "尚未登记"}；PID：{session.confirmation.pid ?? "尚未登记"}（首次派发记录，当前状态以任务为准）</p>
        </details>
      </div>}
    </details>}
    </div>
    {attempts.length > 0 && <details className="studio-chat-usage text-xs leading-6 text-muted-foreground"><summary className="cursor-pointer py-2">查看模型用量详情</summary><p className="break-words">
      {session?.messages.length} 条消息、{attempts.length} 次模型请求（其中格式调整 {attempts.filter((a) => a.kind === "format_correction").length} 次）；已知输入 {known("input_tokens")} / 输出 {known("output_tokens")} / 缓存读取 {known("cache_read_input_tokens")} / 缓存写入 {known("cache_creation_input_tokens")} tokens；运行时间 {formatDuration(attempts.reduce((sum, a) => sum + a.active_seconds, 0))}；{unknown} 次用量尚未完整结算。费用金额未知。
    </p></details>}
    <details className="studio-chat-boundary text-xs text-muted-foreground">
      <summary className="cursor-pointer py-1">技术详情：模型与请求限制</summary>
      <p className="mt-2 break-words leading-relaxed">仅 workbuddy/hy4flash-free；每条消息一次正常请求，完整响应的结构格式错误最多纠正一次，共最多 2 次应用尝试。单次上限 240 秒、16,384 输出 tokens；其余参数沿 provider defaults。SDK 重试、应用备用与跨渠道 fallback 关闭。Relay 内层尝试不可据此推断。聊天用量与确认后的 Task 分开。</p>
    </details>
    </div>
    <CostDecisionPanel decision={costDecision} />
    <CostScopePanel scopeKey={session?.cost_scope_key ?? costDecision?.scope_key} />
    {error && <div role="alert" className="space-y-1 break-words text-sm text-destructive"><p>暂时无法完成这次操作。已输入的内容会保留，请先核对上方状态后再继续。</p><details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：查看原始错误</summary><p>{error}</p></details></div>}
  </div>;
}
