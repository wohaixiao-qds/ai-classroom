import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import { ArrowRight, CheckCircle2, ChevronDown, CircleAlert, LoaderCircle, MessageSquareText, RotateCw } from "lucide-react";

import type { components } from "../../types/api.gen";
import { CostDecisionPanel, CostScopePanel } from "../../components/CostPanel";
import { CostRequestError, finishCostPending, isTerminalCostDecision, readCostPending, responseError, writeCostPending, type CostDecision } from "../../lib/costRequest";
import { Button } from "../../components/ui/button";
import { Textarea } from "../../components/ui/textarea";
import { Collapse } from "../../components/Collapse";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "../../components/ui/dialog";
import "./reader.css";
import { normalizeBold } from "../../utils/md";
import { cn } from "../../lib/utils";

/** 分数与判定同时呈现，保留具体反馈作为主要内容。 */
function ScoreResult({ score, passed }: { score: number; passed: boolean }) {
  return <div className={cn("reader-checkpoint-dialog-score", passed ? "text-success" : "text-warning")}>
    <strong>{score}</strong><span>分 · {passed ? "通过" : "未通过"}</span>
  </div>;
}

/** 三段反馈行(✓对/✗缺/→下一步,配 GRADE_OUTPUT_SPEC 三行制)。
 *  无标记行(旧 trace 回放/服务异常路径)→ 返回 null,调用方回退整段 markdown。 */
function parseFeedback(comment: string): { icon: "good" | "gap" | "next"; text: string }[] | null {
  const rows = comment
    .split("\n")
    .map((l) => l.trim())
    .map((l) => {
      if (l.startsWith("✓")) return { icon: "good" as const, text: l.replace(/^✓\s*/, "") };
      if (l.startsWith("✗")) return { icon: "gap" as const, text: l.replace(/^✗\s*/, "") };
      if (l.startsWith("→")) return { icon: "next" as const, text: l.replace(/^→\s*/, "") };
      return null;
    })
    .filter((r): r is { icon: "good" | "gap" | "next"; text: string } => r !== null);
  return rows.length > 0 ? rows : null;
}

/** 复述检查点弹层:复述文本 → POST /grade 百分制批改。
 *  score≥70 判 pass(答案+精准版都保留进笔记);<70 判 fail——重新复述,
 *  或「问 AI 老师」带着检查点上下文答疑,学过一轮后再复述保底 70。
 *  批改文本按 markdown 渲染；共用 Dialog 保持焦点管理和键盘关闭行为。 */
export function CheckpointOverlay({
  question,
  hint,
  courseId,
  pageId,
  onPass,
  onClose,
  onAskTutor,
}: {
  question: string;
  hint: string | null;
  courseId: string;
  pageId: string;
  onPass: (result: { score: number; comment: string; precise?: string; answer: string }) => void;
  /** 可选退出口:阅读器是用户手点的,要能反悔 */
  onClose?: () => void;
  /** 批改→答疑联动(P7 补):没过时把「我的回答+判定」带给答疑面板;
   *  T2 起第三参带本次批改的 gaps 错因(未批过时不传,调用方回落历史错因) */
  onAskTutor?: (answer: string, verdict: string, gaps?: string[]) => void;
}) {
  const [answer, setAnswer] = useState(() => {
    // 草稿持久(P7):关弹层/刷新不丢学员写了一半的回答
    try {
      return localStorage.getItem(`recite-draft-${courseId}:${pageId}`) ?? "";
    } catch {
      return "";
    }
  });
  const [tutored, setTutored] = useState(false); // 问过老师后置 true → 重述保底 70
  const [result, setResult] = useState<{
    verdict: string;
    score: number;
    comment: string;
    precise?: string;
    gaps?: string[];
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const pendingKey = `grade-pending:${courseId}:${pageId}`;
  const [pending, setPending] = useState<components["schemas"]["GradeRequest"] | null>(() => readCostPending(pendingKey));
  const [error, setError] = useState("");
  const [decision, setDecision] = useState<CostDecision | null>(null);
  const [scopeKey, setScopeKey] = useState<string | null>(null);
  const submitLock = useRef(false);
  const [waited, setWaited] = useState(0); // 批改已等待秒数(活体信号:秒数在走=没卡)
  const [compareOpen, setCompareOpen] = useState(true); // B 案:对照区默认展开,可折叠

  // 批改计时:15~20s 的 LLM 等待期,秒数走字告诉学员「还在跑、没死掉」
  useEffect(() => {
    if (!busy) return;
    const t = window.setInterval(() => setWaited((s) => s + 1), 1000);
    return () => window.clearInterval(t);
  }, [busy]);

  async function submit() {
    if ((!pending && !answer.trim()) || busy || submitLock.current) return;
    const request: components["schemas"]["GradeRequest"] = pending ?? {
      request_id: crypto.randomUUID(), course_id: courseId, page_id: pageId, answer, tutored, source: "user",
    };
    submitLock.current = true;
    setBusy(true); setWaited(0); setError(""); setDecision(null);
    try {
      writeCostPending(pendingKey, request); setPending(request);
      const response = await fetch("/api/v1/grade", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request),
      });
      if (!response.ok) throw await responseError(response);
      setResult(await response.json());
      setAnswer(request.answer);
      writeCostPending(pendingKey, null); setPending(null);
    } catch (cause) {
      if (cause instanceof CostRequestError) {
        setDecision(cause.costDecision);
        if (cause.costDecision?.scope_key) setScopeKey(cause.costDecision.scope_key);
      }
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally { submitLock.current = false; setBusy(false); }
  }

  const passed = result?.verdict === "pass";
  const feedbackRows = result ? parseFeedback(result.comment) : null;
  const askTutor = (verdict: string, gaps?: string[]) => {
    onAskTutor?.(answer, verdict, gaps);
    setTutored(true); // 问过老师:下一次复述保底 70(答疑学过一轮)
  };

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose?.(); }}>
      <DialogContent
        className="reader-checkpoint-dialog sm:max-w-[720px]"
        onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }}
        onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}
      >
        <DialogHeader className="mb-5 text-left">
          <DialogTitle className="reader-checkpoint-dialog-heading"><MessageSquareText size={22} aria-hidden="true" />说说你学到了什么</DialogTitle>
          <DialogDescription className="font-sans text-sm leading-[1.9]">用自己的话回想一遍，能帮你发现还没掌握的地方。草稿会自动保存，可以随时回来继续。</DialogDescription>
        </DialogHeader>
        <h3 className="reader-checkpoint-dialog-question">{question}</h3>
        {hint && <p className="mb-6 text-sm text-muted-foreground">可以这样想：{hint}</p>}

        {error && (
          <div role="alert" className="mb-3 space-y-2 text-sm text-destructive">
            <p>这次没有收到批改结果，暂时还不能判断掌握情况。请稍后重试；本次不会计入结果。</p>
            <details className="text-muted-foreground">
              <summary className="min-h-11 cursor-pointer py-2">查看处理详情</summary>
              <p className="break-words">{error}</p>
            </details>
          </div>
        )}
        <CostDecisionPanel decision={decision} />
        <CostScopePanel scopeKey={scopeKey} />
        {!result ? (
          <>
            <Textarea
              value={pending?.answer ?? answer}
              readOnly={busy || Boolean(pending)}
              onChange={(e) => {
                setAnswer(e.target.value);
                try {
                  localStorage.setItem(`recite-draft-${courseId}:${pageId}`, e.target.value);
                } catch {
                  /* 隐私模式存不进就算了 */
                }
              }}
              rows={4}
              placeholder="如果要讲给朋友听，你会怎么解释？"
              className="mb-4 min-h-36 text-base leading-[1.9]"
            />
            {onAskTutor && (
              <div className="mb-3 flex justify-end">
                <Button variant="secondary" size="sm" disabled={busy || Boolean(pending)} onClick={() => askTutor("未提交")}>
                  还不太懂，问 AI 老师
                </Button>
              </div>
            )}
            {pending && <div className="mb-3 space-y-2 text-sm text-muted-foreground"><p>上次提交还没有确认结果。先核对它是否已完成，避免重复记录。</p>{isTerminalCostDecision(decision) && <Button variant="outline" disabled={busy} onClick={() => { finishCostPending(pendingKey); setPending(null); setDecision(null); setError(""); }}>停止确认，重新作答</Button>}</div>}
            <div className="flex flex-wrap justify-end gap-2">
              {onClose && (
                <Button variant="ghost" disabled={busy} onClick={onClose}>
                  稍后再回答
                </Button>
              )}
              <Button onClick={() => void submit()} disabled={busy || (!pending && !answer.trim())}>
                {busy ? (
                  <>
                    <LoaderCircle size={14} className="animate-spin" />
                    AI 老师正在看你的回答 · {waited}s
                  </>
                ) : (
                  pending ? "查看上次批改结果" : "检查我的回答"
                )}
              </Button>
            </div>
          </>
        ) : (
          <>
            {/* 分数与三段反馈并列保留；无结构化标记时回退完整 markdown。 */}
            <div className="mb-6 grid gap-5">
              <ScoreResult score={result.score} passed={passed} />
              {feedbackRows ? (
                <div className="min-w-0 flex-1 space-y-1.5">
                  {feedbackRows.map((r) => (
                    <p key={r.icon} className="flex items-start gap-1.5 text-sm leading-relaxed">
                      {r.icon === "good" && (
                        <CheckCircle2 size={15} className="mt-0.5 shrink-0 text-success" />
                      )}
                      {r.icon === "gap" && (
                        <CircleAlert size={15} className="mt-0.5 shrink-0 text-warning" />
                      )}
                      {r.icon === "next" && (
                        <ArrowRight size={15} className="mt-0.5 shrink-0 text-primary" />
                      )}
                      <span className="min-w-0 break-words">{r.text}</span>
                    </p>
                  ))}
                </div>
              ) : (
                <span className="chat-md min-w-0 flex-1 text-sm leading-relaxed">
                  <Markdown>{normalizeBold(result.comment)}</Markdown>
                </span>
              )}
            </div>
            {/* B:复述对照——左右分栏(窄屏自动堆叠),可折叠 */}
            {result.precise && (
              <div className="mb-4">
                <button
                  type="button"
                  onClick={() => setCompareOpen(!compareOpen)}
                  aria-expanded={compareOpen}
                  className="flex items-center gap-1 text-[13px] text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-[3px] focus-visible:ring-ring/40"
                >
                  <ChevronDown
                    size={13}
                    className={cn("transition-transform", compareOpen && "rotate-180")}
                  />
                  对照我的回答和参考说法{compareOpen ? "" : "（已收起）"}
                </button>
                <Collapse open={compareOpen} className="mt-2">
                  <div className="grid gap-2 sm:grid-cols-2">
                    <div className="rounded-[10px] border border-border bg-background p-3">
                      <p className="mb-2 text-[13px] font-medium text-muted-foreground">我的回答</p>
                      <p className="text-base leading-[1.9] whitespace-pre-wrap break-words">
                        {answer}
                      </p>
                    </div>
                    <div className="rounded-[10px] border border-[color:color-mix(in_srgb,var(--accent)_30%,transparent)] bg-[color:var(--accent-soft)] p-3">
                      <p className="mb-2 flex items-center gap-1 text-[13px] font-medium text-primary">
                        <CheckCircle2 size={14} aria-hidden="true" /> 一种参考说法
                      </p>
                      <span className="chat-md block text-base leading-[1.9]">
                        {/* grader 偶尔把「🎯精准版:」标签抄进字段,UI 已有标签,剥掉防重复 */}
                        <Markdown>
                          {normalizeBold(result.precise.replace(/^\s*🎯?\s*精准版\s*[:：]?\s*/, ""))}
                        </Markdown>
                      </span>
                    </div>
                  </div>
                </Collapse>
              </div>
            )}
            <div className="flex flex-wrap justify-end gap-2">
              {!passed && onAskTutor && (
                <Button variant="secondary" size="sm" onClick={() => askTutor(result.verdict, result.gaps)}>
                  还不太懂，问 AI 老师
                </Button>
              )}
              {!passed && (
                <Button
                  variant="outline"
                  onClick={() => {
                    setResult(null);
                  }}
                >
                  <RotateCw size={15} aria-hidden="true" />再试一次
                </Button>
              )}
              <Button
                onClick={() => {
                  if (!passed) return;
                  try {
                    localStorage.removeItem(`recite-draft-${courseId}:${pageId}`);
                  } catch {
                    /* 同上 */
                  }
                  onPass({
                    score: result.score,
                    comment: result.comment,
                    precise: result.precise,
                    answer,
                  });
                }}
                disabled={!passed}
              >
                继续学习 <ArrowRight size={15} aria-hidden="true" />
              </Button>
            </div>
            {!passed && (
              <p className="mt-4 text-[13px] leading-[1.9] text-muted-foreground">
                达到 70 分，这次回答就算通过。重点是用自己的话讲清要点；没听懂的话，可以先问老师，再试一次。
              </p>
            )}
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
