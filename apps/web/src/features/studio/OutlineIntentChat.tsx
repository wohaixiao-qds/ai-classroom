import { ArrowUpRight, LoaderCircle, MessageSquare, Send, Square, UserRound } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";

import { CostDecisionPanel, CostScopePanel } from "../../components/CostPanel";
import type { CostDecision } from "../../lib/costRequest";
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
  topic: "学习主题", learning_goal: "学习目标", audience_background: "已有基础",
  included: "包含范围", excluded: "明确排除", outcomes: "可检查的学习表现",
  prerequisites: "先修与未知", mainline_preference: "主线偏好", technical_versions: "技术版本",
  environment_conditions: "环境条件", depth: "建议深度", time_preference: "时间偏好",
};
const origins = { user_statement: "用户陈述", assistant_suggestion: "助手建议", unknown: "未确定" };
const focusSections = { conversation: "对话记录", brief: "完整定位", draft: "补充需求" };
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
    .filter(([key]) => key !== "id").map(([key, item]) =>
      `${({ action: "能力", evidence_of_mastery: "检查方式", name: "先修", status: "掌握状态", reason: "说明" } as Record<string, string>)[key] ?? key}：${describe(item)}`).join("；");
  return ({ basic: "基础", intermediate: "中等", advanced: "深入", unknown: "未知", confirmed: "用户已确认掌握" } as Record<string, string>)[String(value)] ?? String(value);
}

export function OutlineIntentChat({ onTask }: { onTask: (taskId: string, restored?: boolean) => void }) {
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
  const attempts = session?.messages.flatMap((m) => m.attempts) ?? [];
  const unknown = attempts.filter((a) => !a.usage_complete).length;
  const latestMessage = session?.messages.at(-1);
  const known = (key: keyof components["schemas"]["OutlineChatUsage"]) =>
    attempts.reduce((sum, a) => sum + (a.usage[key] ?? 0), 0).toLocaleString("zh-CN");

  function openSection(section: FocusSection, trigger: HTMLElement) {
    setFocusSection(section);
    workspace.enter("intent", "学习需求", trigger);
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
        <div className="studio-intent-overview-heading"><h3>{session ? "当前学习定位" : loading ? "正在恢复学习需求" : "从一个学习问题开始"}</h3>{session && <span>版本 {session.version}</span>}</div>
        {session?.draft.topic && <p className="studio-intent-overview-topic">{excerpt(describe(session.draft.topic), 64)}</p>}
        <p className="text-muted-foreground">{session?.draft.learning_goal ? excerpt(describe(session.draft.learning_goal)) : latestMessage ? excerpt(latestMessage.reply || latestMessage.text) : loading ? "已保存的对话与定位会在这里恢复。" : error ? "已保存对话尚未恢复，错误与原请求核对入口保留在下方。" : uncertain || confirmUncertain ? "上次请求尚待核对，请打开学习需求查看原发送或确认状态。" : "写下想学的主题、已有基础和希望解决的问题，再一起整理目标与范围。"}</p>
        {session && <p className="studio-intent-overview-status">{session.messages.length} 条消息 · {session.confirmation ? "定位已确认" : confirmUncertain ? "确认待核对" : session.ready ? "可阅读确认摘要" : "草案待补充"}</p>}
        {text.trim() && <p className="studio-intent-saved-draft">未发送草稿：{excerpt(text, 60)}</p>}
        <div className="studio-intent-overview-actions">
        <Button type="button" variant="ghost" className="studio-intent-overview-link" onClick={(event) => openSection(session ? "conversation" : "draft", event.currentTarget)}>
          {session ? "展开对话记录" : loading ? "查看恢复状态" : uncertain || confirmUncertain ? "查看待核对请求" : text.trim() ? "继续编辑学习需求" : "编写学习需求"}<ArrowUpRight aria-hidden="true" />
        </Button>
        <Button type="button" variant="ghost" hidden={!session} className="studio-intent-overview-link" onClick={(event) => openSection("brief", event.currentTarget)}>完整定位<ArrowUpRight aria-hidden="true" /></Button>
        <Button type="button" variant="ghost" hidden={!session} className="studio-intent-overview-link" onClick={(event) => openSection("draft", event.currentTarget)}>{frozen ? "需求记录" : "补充学习需求"}<ArrowUpRight aria-hidden="true" /></Button>
        </div>
      </div>
      {(busy || uncertain || confirmUncertain) && <p role="status" className="studio-intent-overview-notice">{confirming ? "正在记录定位确认…" : busy ? "正在整理本轮定位…" : confirmUncertain ? "原确认待核对，请进入完整定位查看。" : "原发送待核对，请进入补充需求查看。"}</p>}
    </div>
    <div className="studio-intent-full" hidden={!focused}>
    <nav className="studio-intent-focus-nav" aria-label="学习需求视图">
      {(Object.entries(focusSections) as [FocusSection, string][]).map(([key, label]) => <button type="button" key={key} aria-pressed={focusSection === key} onClick={() => setFocusSection(key)}>{label}</button>)}
    </nav>
    {busy && <div role="status" className="flex flex-wrap items-center gap-3 text-sm text-muted-foreground"><span className="flex items-center gap-2"><LoaderCircle className="size-4 motion-safe:animate-spin" aria-hidden="true" />{confirming ? "正在记录定位确认…" : active?.status === "correcting" ? "结构格式纠正中（唯一一次）…" : "正在整理本轮定位…"}</span>{active && focusSection !== "draft" && <Button type="button" variant="outline" className="min-h-11" disabled={sending} onClick={() => void stop()}><Square aria-hidden="true" />停止本轮</Button>}</div>}
    <div hidden={focusSection !== "conversation"}>
    <h3 className="studio-intent-focus-title">需求对话</h3>
    <p className="studio-intent-focus-description text-muted-foreground">先聊想学什么、为什么学。回复会整理定位；你可以随时修改范围。聊天不会创建调研任务。</p>
    {!session?.messages.length && <p className="text-sm leading-7 text-muted-foreground">还没有对话记录。从“补充需求”开始，写下这次学习想解决的问题。</p>}
    <div aria-live="polite" aria-busy={busy} className="studio-conversation">
      {session?.messages.map((message) => <div key={message.request_id} className="studio-conversation-turn">
        <div className="studio-conversation-user">
          <p className="studio-conversation-label"><UserRound size={14} aria-hidden="true" />你 · 第 {message.sequence} 条</p>
          <p className="whitespace-pre-wrap break-words">{message.text}</p>
        </div>
        {message.reply && <div className="studio-conversation-assistant">
          <p className="studio-conversation-label"><MessageSquare size={14} aria-hidden="true" />定位助手</p>
          <div className="chat-md min-w-0 break-words"><ReactMarkdown>{message.reply}</ReactMarkdown></div>
        </div>}
        {(message.status === "running" || message.status === "correcting") && <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground"><LoaderCircle className="size-4 motion-safe:animate-spin" aria-hidden="true" />{message.status === "correcting" ? "结构格式纠正中（唯一一次）…" : "正在整理本轮定位…"}</p>}
        {message.error && <p role="alert" className="break-words text-sm leading-relaxed text-destructive">{message.error}</p>}
        {message.attempts.some((a) => a.diagnostic) && <details className="text-sm text-muted-foreground"><summary className="cursor-pointer py-2">本轮调用诊断</summary>{message.attempts.filter((a) => a.diagnostic).map((a) => <p key={a.number} className="break-words">尝试 {a.number}：{a.diagnostic}</p>)}</details>}
      </div>)}
    </div>
    <Button type="button" variant="outline" className="mt-6 min-h-11" onClick={() => setFocusSection("draft")}>{frozen ? "查看需求记录" : "补充学习需求"}</Button>
    </div>
    <div hidden={focusSection !== "draft"}>
    <h3 className="studio-intent-focus-title">{frozen ? "学习需求记录" : "还有哪些想补充的？"}</h3>
    <p className="studio-intent-focus-description text-muted-foreground">{frozen ? "定位已确认，原对话和发送状态仍保留。" : "记下学习重点、实验偏好，或暂时没想清楚的问题。返回概览会保留完整草稿。"}</p>
    <form onSubmit={(event) => { event.preventDefault(); void send(); }} className="studio-intent-composer grid gap-3">
      <label htmlFor="outline-intent-message" className="text-sm font-medium">学习需求或范围修改 <span className="font-normal text-muted-foreground">{text.length}/6000</span></label>
      <Textarea ref={composer} id="outline-intent-message" value={text} maxLength={6000} readOnly={busy || loading || frozen}
        onChange={(event) => setText(event.target.value)} className="min-h-28 text-sm leading-7"
        placeholder="例如：我想系统理解 RAG，重点是后端检索与效果判断，暂不讲前端。" />
      <div className="flex flex-wrap gap-2">
        <Button type="submit" className="min-h-11" disabled={!text.trim() || busy || loading || uncertain || frozen}><Send aria-hidden="true" />发送并整理定位</Button>
        {active && <Button type="button" variant="outline" className="min-h-11" disabled={sending} onClick={() => void stop()}><Square aria-hidden="true" />停止本轮</Button>}
        {uncertain && !busy && <Button type="button" variant="outline" className="min-h-11" onClick={() => void send(true)}>核对并重放原发送</Button>}
      </div>
      {uncertain && <p className="text-sm text-muted-foreground">原发送身份已保留；重放沿同一请求，不重复消耗已登记的模型尝试。</p>}
      {frozen && <p className="text-sm leading-relaxed text-muted-foreground">定位确认后，原对话保留。大纲通过验收后，可在大纲的用户审阅入口确认或提交具名调整意见；当前目录与进度会随真实任务更新。</p>}
    </form>
    </div>
    <div hidden={focusSection !== "brief"}>
    <h3 className="studio-intent-focus-title">完整学习定位</h3>
    <p className="studio-intent-focus-description text-muted-foreground">目标、范围与来源放在一起核对。定位确认后，将沿真实任务继续调研和编排。</p>
    {!session && <p className="text-sm leading-7 text-muted-foreground">尚未整理学习定位，请先补充学习需求。</p>}
    {session && <details open className="studio-intent-brief">
      <summary className="cursor-pointer py-1 font-medium">已整理的学习定位 · 版本 {session.version} · {session.ready ? "可阅读确认摘要" : "草案待补充"}</summary>
      <dl className="studio-intent-values">
        {Object.entries(session.draft).filter(([, value]) => value !== null).map(([key, value]) => {
          const sources = session.sources[key as keyof typeof session.sources] ?? [];
          const values = Array.isArray(value) && value.length ? value : [value];
          return <div key={key} className="min-w-0"><dt className="text-sm font-medium">{labels[key] ?? key}</dt>
            {values.map((item, index) => {
              const source = sources[index];
              return <dd key={index} className="mt-2 break-words text-sm leading-7">{describe(item)}
                <span className="mt-1 block text-sm text-muted-foreground">{source ? origins[source.kind] : "未确定"}{source && ` · 来源：${source.message_ids.map((id) => `第 ${session.messages.find((m) => m.request_id === id)?.sequence ?? "?"} 条用户消息`).join("、")}`}</span>
              </dd>;
            })}
          </div>;
        })}
      </dl>
      {!session.draft.audience_background && <p className="mt-3 text-sm text-muted-foreground">已有基础：未知，不自动假定零基础。</p>}
      {session.missing.length > 0 && <p className="mt-3 text-sm text-muted-foreground">待明确：{session.missing.join("、")}</p>}
      <p className="mt-3 text-sm text-muted-foreground">{session.unavailable_reason}</p>
      {!session.confirmation && <label className="mt-3 block space-y-2 text-sm">任务资源政策<select value={taskPolicy} disabled={busy || frozen} onChange={(event) => setTaskPolicy(event.target.value as typeof taskPolicy)} className="min-h-11 w-full rounded border bg-background p-2"><option value="cost-control-v1">统一成本账户：创建不授额度，之后明确启用并继续</option><option value="hy4-autonomy-v1">原 Hy4 政策：9000 活动秒 / 360 次模型尝试</option></select></label>}
      <details className="mt-3 text-sm text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">{session.confirmation ? "已冻结" : "所选"}任务政策的模型与资源记录</summary><p className="break-words leading-7">任务模型：{session.task_model_policy?.model ?? session.policy?.model}；参数沿 provider defaults，SDK 重试 0、应用备用与跨渠道 fallback 关闭。</p><p className="leading-7">{costTask ? "统一成本政策：创建任务不授予额度。完成部署、用户与任务账户的明确授权及启用后，在生成任务中继续；执行批次不会增加额度。" : `原政策 ${String(displayedResourcePolicy?.version)}：全任务 ${String(displayedResourcePolicy?.active_seconds)} 活动秒 / ${String(displayedResourcePolicy?.model_attempts)} 次模型尝试，系统调研作者最多 ${String(displayedResourcePolicy?.research_author_turns)} 轮。`}聊天用量单列。大纲按实际调研、编排、独立验收阶段推进；通过验收并确认大纲后，可在第一课核对单课学习要求与资源政策。</p></details>
      {!session.confirmation && <Button type="button" disabled={!session.can_start || busy || loading || uncertain || confirmUncertain} onClick={() => void confirm()} className="mt-3 min-h-11">{confirming ? "正在确认…" : taskPolicy === "cost-control-v1" ? "确认定位并建立零额度任务" : "确认定位并开始调研"}</Button>}
      {confirmUncertain && !busy && !session.confirmation && <Button type="button" variant="outline" className="mt-3 min-h-11" onClick={() => void confirm(true)}>核对并重放原确认</Button>}
      {session.confirmation && <div role="status" className="mt-3 space-y-2 break-words text-sm">
        <p>定位版本 {session.confirmation.version} 已确认，原对话保留；修改目标需沿任务版本边界。</p>
        <p>任务状态：{session.confirmation.status === "creating" && session.confirmation.error ? "创建未完成，原确认和错误已保留" : ({ creating: "创建中，可重放原确认核对", created: costTask ? "已创建，等待账户授权、启用及明确继续" : "已创建，尚未完成派发", dispatching: "启动结果待核对，请查看同一任务", started: "已派发，当前状态见任务", failed: "启动失败，Task 与批准已保留" })[session.confirmation.status]}</p>
        {session.confirmation.task_id && <p><a href="#studio-current-task" className="text-primary underline underline-offset-4" onClick={(event) => { event.preventDefault(); onTask(session.confirmation!.task_id!); workspace.enter("outline", "学习大纲与进度", event.currentTarget); }}>查看同一任务的大纲目录与实时进度</a></p>}
        {["creating", "created"].includes(session.confirmation.status) && <Button type="button" variant="outline" disabled={busy} className="min-h-11" onClick={() => void confirm(true)}>{costTask ? "沿原确认核对任务" : "沿原确认核对创建与启动"}</Button>}
        {session.confirmation.error && <p role="alert" className="text-destructive">{session.confirmation.error}</p>}
        <details className="text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">确认与首次执行身份</summary>
          <p className="break-all">草案 hash：{session.confirmation.draft_hash}</p>
          <p className="break-all">Revision：{session.confirmation.revision_id ?? "尚未关联"}</p>
          <p className="break-all">BudgetRun：{session.confirmation.budget_run_id ?? "尚未关联"}</p>
          <p className="break-all">首次 Attempt：{session.confirmation.attempt_id ?? "尚未登记"}；PID：{session.confirmation.pid ?? "尚未登记"}（首次派发记录，当前状态以任务为准）</p>
        </details>
      </div>}
    </details>}
    </div>
    {attempts.length > 0 && <p className="studio-chat-usage break-words text-xs leading-6 text-muted-foreground">
      定位聊天用量：{session?.messages.length} 条用户消息 / {attempts.length} 次应用尝试（格式纠正 {attempts.filter((a) => a.kind === "format_correction").length} 次）；已知输入 {known("input_tokens")} / 输出 {known("output_tokens")} / 缓存读 {known("cache_read_input_tokens")} / 缓存写 {known("cache_creation_input_tokens")} tokens；活动 {attempts.reduce((sum, a) => sum + a.active_seconds, 0).toFixed(1)} 秒；{unknown} 次用量未完整结算。费用未知。
    </p>}
    <details className="studio-chat-boundary text-xs text-muted-foreground">
      <summary className="cursor-pointer py-1">本次聊天的模型与调用边界</summary>
      <p className="mt-2 break-words leading-relaxed">仅 workbuddy/hy4flash-free；每条消息一次正常请求，完整响应的结构格式错误最多纠正一次，共最多 2 次应用尝试。单次上限 240 秒、16,384 输出 tokens；其余参数沿 provider defaults。SDK 重试、应用备用与跨渠道 fallback 关闭。Relay 内层尝试不可据此推断。聊天用量与确认后的 Task 分开。</p>
    </details>
    </div>
    <CostDecisionPanel decision={costDecision} />
    <CostScopePanel scopeKey={session?.cost_scope_key ?? costDecision?.scope_key} />
    {error && <p role="alert" className="break-words text-sm text-destructive">{error}</p>}
  </div>;
}
