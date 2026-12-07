import { useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";
import Markdown from "react-markdown";
import { ArrowUpLeft, BookOpen, Brain, Check, ChevronRight, Copy, History, MessageCircleQuestion, MessagesSquare, Pencil, Plus, Search, Send, Square, X } from "lucide-react";
import type { components } from "../../types/api.gen";
import type { Course, CourseV2 } from "../../types/csl";
import { linkifyUrls } from "../../utils/linkify";
import { normalizeBold } from "../../utils/md";
import { cn } from "../../lib/utils";
import { Collapse } from "../../components/Collapse";
import { Button } from "../../components/ui/button";
import { Textarea } from "../../components/ui/textarea";
import { CostDecisionPanel, CostScopePanel } from "../../components/CostPanel";
import { costDecisionOf, CostRequestError, finishCostPending, isTerminalCostDecision, readCostPending, responseError, writeCostPending, type CostDecision } from "../../lib/costRequest";
import "./chat.css";

/** 对进度源的最小结构依赖:幻灯片(usePlayback)与书页(滚动 spy)各给一个适配器。
 *  不再 import usePlayback 类型——reader 形态不该反向依赖播放器。 */
export interface ProgressLike {
  state: { page: number };
  jumpToPage: (n: number) => void;
}

/** 答疑种子:带上下文自动发送。两类来源——批改联动(带检查点)/划词提问(纯文本) */
export interface ChatSeed {
  text: string;
  checkpoint?: {
    question: string;
    pass_rule: string | null;
    answer: string;
    verdict: string;
    gaps?: string[]; // 上次复述的结构化缺失点(T2),答疑老师针对性引导
  };
}

interface Msg {
  role: "user" | "assistant";
  text: string;
  costDecision?: CostDecision;
  incomplete?: boolean;
  thinking?: string; // 思考过程(流式实时拼;不落会话历史,刷新后不回放)
  tools?: { name: string; args: Record<string, unknown> }[];
}

/** 会话类型从 OpenAPI 生成产物派生(边界铁律 2),不再手抄 */
type SessionInfo = components["schemas"]["SessionInfo"];
type SessionDetail = components["schemas"]["SessionDetailResponse"];

/** 用户气泡 + hover 快捷操作(仿 ZCode):复制(成功闪 ✓)/编辑(内容填回输入框,
 *  改完重发——不截断历史,等于「基于这句重问一遍」) */
function UserBubble({ text, onEdit }: { text: string; onEdit: () => void }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1200);
    } catch {
      /* 剪贴板权限被拒就算了 */
    }
  };
  return (
    <div className="group/msg course-chat-user">
      <p className="course-chat-user-text">
        {text}
      </p>
      <div className="pointer-events-none absolute top-full right-0 mt-0.5 flex gap-0.5 opacity-0 transition-opacity group-hover/msg:pointer-events-auto group-hover/msg:opacity-100 group-focus-within/msg:pointer-events-auto group-focus-within/msg:opacity-100">
        <button
          type="button"
          onClick={() => void copy()}
          title="复制"
          className="flex size-5 items-center justify-center rounded text-muted-foreground outline-none transition-colors hover:bg-secondary hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring/40"
        >
          {copied ? <Check size={12} className="text-success" /> : <Copy size={12} />}
        </button>
        <button
          type="button"
          onClick={onEdit}
          title="编辑后重发"
          className="flex size-5 items-center justify-center rounded text-muted-foreground outline-none transition-colors hover:bg-secondary hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring/40"
        >
          <Pencil size={12} />
        </button>
      </div>
    </div>
  );
}

// linkifyUrls 已提炼共享(utils/linkify.tsx,答疑消息区与课件正文块同用一份);
// 本地 URL_RE 常量随之删除

/** 思考过程块(仿 ZCode):思考流式期间自动展开跟着长,答案文本开始落就自动
 *  折叠成一行,随时点开回看。仅当轮可看——不落会话历史,与工具调用同待遇。
 *  open 态用 manual ?? !settled 派生(不走 effect 折叠),用户手动开合优先于自动。 */
function ThinkingBlock({
  text,
  settled,
  waitedSec,
}: {
  text: string;
  settled: boolean;
  waitedSec?: number;
}) {
  const [manual, setManual] = useState<boolean | null>(null);
  const open = manual ?? !settled;
  const boxRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (open) boxRef.current?.scrollTo({ top: 1e9 }); // 思考跟着流滚底
  }, [text, open]);
  return (
    // 实时过程可展开查看；手动开合优先于生成状态。
    <div className="course-chat-thinking">
      <button
        type="button"
        onClick={() => setManual(!open)}
        aria-expanded={open}
        className="flex items-center gap-1.5 text-[13px] text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring/40"
      >
        {settled ? (
          <Brain size={12} />
        ) : (
          <span className="size-1.5 animate-pulse rounded-full bg-muted-foreground" />
        )}
        {settled ? "思考过程" : "思考中"}
        {!settled && waitedSec !== undefined && (
          <span className="font-mono opacity-70"> · {waitedSec}s</span>
        )}
        <ChevronRight size={12} className={cn("transition-transform", open && "rotate-90")} />
      </button>
      {open && (
        <div
          ref={boxRef}
          className="mt-2 max-h-44 overflow-y-auto whitespace-pre-wrap break-words border-t border-dashed border-border pt-2 text-[13px] leading-[1.9] text-muted-foreground"
        >
          {text}
        </div>
      )}
    </div>
  );
}

/** 右侧答疑对话区。
 *  记忆归后端(SQLite):本组件只持 session_id,不再自己攒历史递给后端。
 *  与播放解耦:只读 currentPage 让回答贴进度,不控制暂停/续播。 */
export function ChatPanel({
  course,
  playback,
  seed,
  onSeedConsumed,
  selectionAsk,
  prefill,
  onPrefillConsumed,
  onClose,
}: {
  course: Course | CourseV2;
  playback: ProgressLike;
  seed?: ChatSeed | null;
  onSeedConsumed?: () => void;
  /** 划词提问的面板内入口(防系统悬浮窗遮盖浮钮):最近一次课件选词+发送回调 */
  selectionAsk?: { text: string; onAsk: () => void } | null;
  /** 划词提问的可编辑通道:模板问题填进输入框(不自动发),用户补话后 Enter 发送 */
  prefill?: string | null;
  onPrefillConsumed?: () => void;
  onClose?: () => void;
}) {
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const pendingKey = `chat-pending:${course.id}`;
  const [pending, setPending] = useState<components["schemas"]["ChatRequest"] | null>(() => readCostPending(pendingKey));
  const [costScope, setCostScope] = useState<string | null>(null);
  const [terminalDecision, setTerminalDecision] = useState<CostDecision | null>(null);
  const askLock = useRef(false);
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [showList, setShowList] = useState(false);
  const historyId = useId();
  const historyButton = useRef<HTMLButtonElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true); // 用户在底部附近才自动跟随;主动上翻阅读时不拽人
  const taRef = useRef<HTMLTextAreaElement | null>(null);
  const askStartRef = useRef(0);
  const [waited, setWaited] = useState(0); // 本轮已等待秒数(活体信号:秒数走=没卡)
  // 答疑计时:glm-5.3 思考肥,首 token 前 20s+ 是常态——静态「思考中…」分不清死活
  useEffect(() => {
    if (!busy) return;
    const t = window.setInterval(() => setWaited((s) => s + 1), 1000);
    return () => window.clearInterval(t);
  }, [busy]);
  useEffect(() => () => abortRef.current?.abort(), []);
  /** 输入框自适应长高:内容超过一行就长到内容高(max-h 封顶后内滚) */
  const autoGrow = (el: HTMLTextAreaElement) => {
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight}px`;
  };
  // 发送/清空后回一行高
  useEffect(() => {
    if (!input && taRef.current) taRef.current.style.height = "auto";
  }, [input]);

  // 划词预填:模板进输入框+聚焦+光标到末尾(想补话就补,不想补直接 Enter)
  useEffect(() => {
    if (prefill == null) return;
    setInput(prefill);
    onPrefillConsumed?.();
    requestAnimationFrame(() => {
      const ta = taRef.current;
      if (ta) {
        ta.focus();
        ta.setSelectionRange(ta.value.length, ta.value.length);
        autoGrow(ta);
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 消费型通道,只在 prefill 变化时触发
  }, [prefill]);

  const units = "pages" in course ? course.pages : course.sections;
  const currentPage = units[playback.state.page]?.id ?? null;
  const currentHeading = "sections" in course ? course.sections[playback.state.page]?.heading : course.pages[playback.state.page]?.title;

  // 批改→答疑联动:种子到达即自动发送(正忙则稍后重试)
  useEffect(() => {
    if (!seed) return;
    const t = window.setInterval(() => {
      if (!busy && !pending) {
        window.clearInterval(t);
        onSeedConsumed?.();
        void ask(seed.text, seed.checkpoint);
      }
    }, 1000);
    return () => window.clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seed, busy, pending]);
  const sessionKey = `classroom-session-${course.id}`;

  /** 把回答里的「课件第N页」变成可点按钮 → 跳到该页(A4)。
   *  支持多页连写:「课件第4页和第5页」「课件第4页、第5页」中每个页码都各自可点。 */
  const CITE_CLUSTER = /(课件第\s*\d+\s*页(?:[、,，和与及\s]*第\s*\d+\s*页)*)/g;

  const linkifyCitations = (nodes: ReactNode[]): ReactNode[] => {
    const out: ReactNode[] = [];
    nodes.forEach((node, k) => {
      if (typeof node !== "string") {
        out.push(node);
        return;
      }
      node.split(CITE_CLUSTER).forEach((seg, j) => {
        if (!/^课件第\s*\d+\s*页/.test(seg)) {
          if (seg) out.push(...linkifyUrls(seg, `${k}-${j}`));
          return;
        }
        // seg 是引用簇(可能含多页):每个「第N页」切成按钮,「课件」「和」「、」留作文字
        const pageRe = /第\s*(\d+)\s*页/g;
        let last = 0;
        let i = 0;
        let m: RegExpExecArray | null = pageRe.exec(seg);
        while (m !== null) {
          if (m.index > last) out.push(seg.slice(last, m.index));
          const pageNo = Number(m[1]);
          out.push(
            <button
              key={`${k}-${j}-${i}`}
              type="button"
              onClick={() => playback.jumpToPage(pageNo - 1)}
              className="text-primary underline decoration-dotted outline-none hover:decoration-solid focus-visible:ring-[3px] focus-visible:ring-ring/40"
              title={`跳到第 ${pageNo} 页`}
            >
              {m[0]}
            </button>,
          );
          last = m.index + m[0].length;
          i += 1;
          m = pageRe.exec(seg);
        }
        if (last < seg.length) out.push(seg.slice(last));
      });
    });
    return out;
  };

  const mdComponents = {
    p: ({ children }: { children?: ReactNode }) => (
      <p>{linkifyCitations(Array.isArray(children) ? children : [children])}</p>
    ),
    li: ({ children }: { children?: ReactNode }) => (
      <li>{linkifyCitations(Array.isArray(children) ? children : [children])}</li>
    ),
    a: ({ children, href }: { children?: ReactNode; href?: string }) => (
      <a href={href} target="_blank" rel="noopener noreferrer">
        {children}
      </a>
    ),
  };

  // 贴底跟随:在渲染提交后滚(DOM 已含最新流式文本)。之前在 SSE 读循环里 scrollTo,
  // React 还没提交新 DOM,滚的是旧高度,永远慢一拍(用户报:发完要手动再滚一次)
  useEffect(() => {
    if (stickRef.current) scrollRef.current?.scrollTo({ top: 1e9 });
  }, [msgs]);

  // 仅恢复服务端已存在的资源范围；旧会话没有 key 时不创建资源账户。
  useEffect(() => {
    const saved = localStorage.getItem(sessionKey);
    setPending(readCostPending(pendingKey)); setTerminalDecision(null);
    setSessionId(saved); setCostScope(saved ? localStorage.getItem(`chat-cost-scope:${saved}`) : null);
    if (!saved) { setMsgs([]); return; }
    const controller = new AbortController();
    void fetch(`/api/v1/sessions/${encodeURIComponent(saved)}`, { signal: controller.signal })
      .then(async (response) => { if (!response.ok) throw await responseError(response); return response.json() as Promise<SessionDetail>; })
      .then((data) => {
        if (controller.signal.aborted) return;
        stickRef.current = true;
        setMsgs(data.turns.map((turn) => ({ role: turn.role as Msg["role"], text: turn.content })));
        if (data.cost_scope_key) { setCostScope(data.cost_scope_key); localStorage.setItem(`chat-cost-scope:${saved}`, data.cost_scope_key); }
      })
      .catch(() => { if (!controller.signal.aborted) localStorage.removeItem(sessionKey); });
    return () => controller.abort();
  }, [sessionKey, pendingKey]);

  async function loadSessions() {
    const d = (await fetch(`/api/v1/sessions?course_id=${course.id}`).then((r) => r.json())) as {
      sessions: SessionInfo[];
    };
    setSessions(d.sessions ?? []);
  }

  async function switchSession(id: string) {
    if (busy || pending) return;
    setCostScope(localStorage.getItem(`chat-cost-scope:${id}`));
    setShowList(false);
    setSessionId(id);
    localStorage.setItem(sessionKey, id);
    const d = (await fetch(`/api/v1/sessions/${encodeURIComponent(id)}`).then((r) => r.json())) as SessionDetail;
    if (d.cost_scope_key) { setCostScope(d.cost_scope_key); localStorage.setItem(`chat-cost-scope:${id}`, d.cost_scope_key); }
    stickRef.current = true;
    setMsgs((d.turns ?? []).map((t) => ({ role: t.role as Msg["role"], text: t.content })));
  }

  function newSession() {
    if (busy || pending) return;
    setCostScope(null);
    setShowList(false);
    setSessionId(null);
    localStorage.removeItem(sessionKey);
    stickRef.current = true;
    setMsgs([]);
  }

  function stop() {
    abortRef.current?.abort();
    setMsgs((m) => [
      ...m,
      { role: "assistant", text: "(已停止读取本轮生成。已显示内容保留；原请求可核对重放，供应商结算仍由服务端处理。)" },
    ]);
  }

  async function ask(override?: string, checkpoint?: ChatSeed["checkpoint"], replay = false) {
    const request: components["schemas"]["ChatRequest"] | null = replay ? pending : {
      request_id: crypto.randomUUID(), course_id: course.id, current_page: currentPage,
      source: "user", question: (override ?? input).trim(), session_id: sessionId, checkpoint: checkpoint ? { ...checkpoint, gaps: checkpoint.gaps ?? [] } : null,
    };
    if (!request?.question || busy || askLock.current || (!replay && pending)) return;
    askLock.current = true;
    const assistant: Msg = { role: "assistant", text: "", tools: [] };
    let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
    setTerminalDecision(null); setBusy(true); askStartRef.current = Date.now(); setWaited(0);
    if (!replay) { if (!override) setInput(""); setMsgs((messages) => [...messages, { role: "user", text: request.question }, assistant]); }
    else setMsgs((messages) => [...messages, assistant]);
    try {
      writeCostPending(pendingKey, request); setPending(request);
      const controller = new AbortController(); abortRef.current = controller;
      const response = await fetch("/api/v1/chat", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(request), signal: controller.signal,
      });
      if (!response.ok) throw await responseError(response);
      if (!response.body) throw new Error("答疑流未建立，原请求已保留。");
      reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "", ended = false;
      while (!ended) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const events = buffer.split("\n\n"); buffer = events.pop() ?? "";
        for (const raw of events) {
          const type = /^event: (.+)$/m.exec(raw)?.[1];
          const data = JSON.parse(/^data: (.+)$/m.exec(raw)?.[1] ?? "{}");
          if (type === "session" && typeof data.session_id === "string") {
            setSessionId(data.session_id); localStorage.setItem(sessionKey, data.session_id);
            if (typeof data.cost_scope_key === "string") { setCostScope(data.cost_scope_key); localStorage.setItem(`chat-cost-scope:${data.session_id}`, data.cost_scope_key); }
          } else if (type === "thinking") assistant.thinking = (assistant.thinking ?? "") + String(data.text ?? "");
          else if (type === "tool_call") assistant.tools?.push({ name: data.name, args: data.args });
          else if (type === "delta") assistant.text += String(data.text ?? "");
          else if (type === "cost") {
            const decision = costDecisionOf(data);
            if (!decision) throw new Error("资源结果无法读取，原请求已保留。");
            assistant.costDecision = decision; setTerminalDecision(decision); assistant.incomplete = true;
            if (decision.scope_key) setCostScope(decision.scope_key);
            ended = true;
          } else if (type === "error") {
            assistant.text += `${assistant.text ? "\n\n" : ""}${String(data.message ?? "本轮未完成")}`;
            assistant.incomplete = true; ended = true;
          } else if (type === "done") {
            ended = true; writeCostPending(pendingKey, null); setPending(null);
          }
          setMsgs((messages) => [...messages]);
          if (ended) break;
        }
      }
      if (!ended) throw new Error("连接在完成回执前结束，原请求已保留。");
    } catch (cause) {
      assistant.incomplete = true;
      if (cause instanceof CostRequestError) {
        assistant.costDecision = cause.costDecision ?? undefined; setTerminalDecision(cause.costDecision);
        if (cause.costDecision?.scope_key) setCostScope(cause.costDecision.scope_key);
      }
      if (!assistant.costDecision && !(cause instanceof Error && cause.name === "AbortError")) {
        assistant.text += `${assistant.text ? "\n\n" : ""}${cause instanceof Error ? cause.message : "连接未完成，原请求已保留。"}`;
      }
      setMsgs((messages) => [...messages]);
    } finally {
      void reader?.cancel().catch(() => {});
      abortRef.current = null; askLock.current = false; setBusy(false);
    }
  }

  return (
    <aside className="course-chat">
      <div className="course-chat-heading">
        <h2><MessagesSquare size={19} aria-hidden="true" />AI 答疑</h2>
        <div className="flex items-center gap-1">
          <Button
            ref={historyButton}
            variant="ghost"
            size="icon-sm"
            disabled={busy || Boolean(pending)}
            onClick={() => {
              setShowList(!showList);
              if (!showList) void loadSessions();
            }}
            title="历史对话"
            aria-label="历史对话"
            aria-controls={historyId}
            aria-expanded={showList}
            className={cn(showList && "lg:bg-primary/10 lg:text-primary")}
          >
            <History size={14} aria-hidden="true" />
          </Button>
          <Button variant="ghost" size="icon-sm" disabled={busy || Boolean(pending)} onClick={newSession} title="开一轮新对话" aria-label="开一轮新对话">
            <Plus size={16} aria-hidden="true" />
          </Button>
          {onClose && <Button variant="ghost" size="icon-sm" className="course-chat-close" onClick={onClose} aria-label="关闭答疑，返回阅读"><X size={17} aria-hidden="true" /></Button>}
        </div>
      </div>

      <div className="course-chat-context"><BookOpen size={15} aria-hidden="true" /><span>当前上下文：{currentHeading || `第 ${playback.state.page + 1} 节`}</span></div>
      <Collapse
        open={showList}
        className={cn(
          "shrink-0 transition-none lg:transition-[grid-template-rows]",
          !showList && "lg:duration-(--dur-fast)",
        )}
      >
        <div
          id={historyId}
          className="course-chat-history"
          onKeyDown={(event) => {
            if (event.key !== "Escape") return;
            event.stopPropagation();
            setShowList(false);
            historyButton.current?.focus({ preventScroll: true });
          }}
        >
          {sessions.length === 0 && <p className="p-4 text-[13px] text-muted-foreground">还没有历史对话</p>}
          {sessions.map((s) => (
            <button
              key={s.id}
              onClick={() => {
                historyButton.current?.focus({ preventScroll: true });
                void switchSession(s.id);
              }}
              className={cn(
                "block w-full px-4 py-3 text-left text-[13px] transition-colors outline-none hover:bg-accent focus-visible:ring-[3px] focus-visible:ring-ring/40",
                s.id === sessionId ? "text-primary" : "text-muted-foreground",
              )}
            >
              <span className="block truncate">{s.title ?? "(空对话)"}</span>
              <span className="font-mono opacity-60">
                {s.asks} 问 · {s.updated_at.slice(5, 16)}
              </span>
            </button>
          ))}
        </div>
      </Collapse>

      <div
        ref={scrollRef}
        onScroll={() => {
          const el = scrollRef.current;
          stickRef.current = !el || el.scrollHeight - el.scrollTop - el.clientHeight < 48;
        }}
        className="course-chat-thread"
      >
        {msgs.length === 0 && (
          <div className="course-chat-empty">
            <MessagesSquare size={30} aria-hidden="true" />
            <h3>哪里还没想明白？</h3>
            <p>可以围绕当前段落提问，也可以请老师用一个具体例子解释。</p>
            <div className="course-chat-prompts">
              {["请解释当前这一节的核心概念", "用一个具体例子再讲一遍"].map((prompt) => <button type="button" key={prompt} onClick={() => { setInput(prompt); taRef.current?.focus(); }}>{prompt}<ArrowUpLeft size={15} aria-hidden="true" /></button>)}
            </div>
          </div>
        )}
        {msgs.map((m, i) => {
          const isLive = busy && i === msgs.length - 1; // 仅"正在生成中"的这条
          return (
            <div key={i} className={m.role === "user" ? "text-right" : ""}>
              {m.role === "assistant" && m.thinking && (
                <ThinkingBlock
                  text={m.thinking}
                  settled={!isLive || m.text.length > 0}
                  waitedSec={isLive ? waited : undefined}
                />
              )}
              {/* 工具调用只在生成中实时展示,答完即隐藏,不留档(↳ 在飞行,设计稿 .tool) */}
              {isLive && m.tools && m.tools.length > 0 && (
                <div className="mb-1 space-y-0.5">
                  {m.tools.map((t, j) => (
                    <p key={j} className="flex items-center gap-1.5 text-[13px] text-muted-foreground">
                      <Search size={13} className="shrink-0 text-primary" aria-hidden="true" />
                      <span className="min-w-0 break-words">正在查:{String(Object.values(t.args)[0])}</span>
                    </p>
                  ))}
                </div>
              )}
              {m.role === "user" ? (
                <UserBubble
                  text={m.text}
                  onEdit={() => {
                    setInput(m.text);
                    requestAnimationFrame(() => {
                      const ta = taRef.current;
                      if (ta) {
                        ta.focus();
                        ta.setSelectionRange(ta.value.length, ta.value.length);
                        autoGrow(ta);
                      }
                    });
                  }}
                />
              ) : m.text || (isLive && !m.thinking) ? (
                // 流式期间保留 data-streaming，正文与工具观察按原 SSE 事件更新。
                <div
                  className="chat-md course-chat-response"
                  data-streaming={isLive && m.text ? "" : undefined}
                >
                  {m.text ? (
                    <Markdown components={mdComponents}>{normalizeBold(m.text)}</Markdown>
                  ) : (
                    <span className="text-muted-foreground">
                      思考中… <span className="font-mono">· {waited}s</span>
                    </span>
                  )}
                </div>
              ) : null}
              {m.incomplete && <p className="text-xs text-muted-foreground">本轮未完成；已显示内容保留。</p>}
              <CostDecisionPanel decision={m.costDecision} />
            </div>
          );
        })}
      </div>

      {/* 划词提问提示条:页面内入口,系统悬浮窗遮不住;点「编辑提问」即预填发送。
          data-sel-ask:mouseup 清理守卫识别自身,防 click 落空。
          提示条保留所选文本，用户编辑问题后再发送。 */}
      {selectionAsk && (
        <div data-sel-ask className="course-chat-selection">
          <MessageCircleQuestion size={14} className="shrink-0 text-primary" />
          <span className="min-w-0 flex-1 truncate text-[13px] text-foreground">
            选中了「{selectionAsk.text}」
          </span>
          <Button
            variant="outline"
            size="sm"
            className="shrink-0 border-[color:color-mix(in_srgb,var(--accent)_35%,transparent)] text-primary hover:bg-transparent"
            onClick={selectionAsk.onAsk}
          >
            <Pencil size={13} aria-hidden="true" />编辑提问
          </Button>
        </div>
      )}

      {/* 输入区:自适应高度 Textarea——长了自动长高(封顶 ~5 行内部滚动),
          Enter 发送 / Shift+Enter 换行;IME 组合中的 Enter 不当发送 */}
      <div className="course-chat-composer">
        {pending && <div className="space-y-2 text-xs text-muted-foreground"><p>原请求身份和内容已保留。核对结果前不会用新身份重试。</p><Button type="button" variant="outline" disabled={busy} onClick={() => void ask(undefined, undefined, true)}>核对并重放原提问</Button>{isTerminalCostDecision(terminalDecision) && <Button type="button" variant="ghost" disabled={busy} onClick={() => { finishCostPending(pendingKey); setPending(null); setTerminalDecision(null); }}>结束原请求，准备新提问</Button>}</div>}
        <div className="max-h-64 min-w-0 overflow-y-auto"><CostScopePanel scopeKey={costScope} /></div>
        <label htmlFor="reader-chat-question" className="course-chat-composer-label">向老师提问</label>
        <div className="course-chat-composer-row">
        <Textarea
          ref={taRef}
          id="reader-chat-question"
          value={input}
          onChange={(e) => {
            setInput(e.target.value);
            autoGrow(e.target);
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void ask();
            }
          }}
          rows={1}
          placeholder="写下你的问题…"
          className="max-h-36 min-h-[76px] resize-none overflow-y-auto bg-card py-3 text-sm leading-[1.9]"
        />
        {busy ? (
          <Button variant="outline" onClick={stop} title="停止生成">
            <Square size={14} aria-hidden="true" />
            停止
          </Button>
        ) : (
          <Button onClick={() => void ask()} disabled={!input.trim() || Boolean(pending)} title="发送">
            <Send size={14} />
            发送
          </Button>
        )}
        </div>
        <p className="course-chat-composer-help">Enter 发送 · Shift + Enter 换行</p>
      </div>
    </aside>
  );
}
