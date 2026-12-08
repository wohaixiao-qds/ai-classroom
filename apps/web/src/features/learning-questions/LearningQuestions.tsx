import { useEffect, useState } from "react";
import { Link } from "react-router-dom";

import { Button } from "../../components/ui/button";
import type { components } from "../../types/api.gen";

type LearningQuestion = components["schemas"]["LearningQuestion"];
type WishlistItem = components["schemas"]["WishlistItem"];

type LearningQuestionsProps = {
  courseId?: string;
  unassigned?: boolean;
  onSaved?: () => void;
  sections?: readonly { id: string; heading: string }[];
};

/** 把答疑中发现的话题交给学习者选择，不自动开始新的课程生成。 */
export function LearningQuestions({
  courseId,
  unassigned = false,
  onSaved,
  sections,
}: LearningQuestionsProps) {
  const [open, setOpen] = useState(false);
  const [questions, setQuestions] = useState<LearningQuestion[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [showWishlistLink, setShowWishlistLink] = useState(false);
  const [busy, setBusy] = useState<ReadonlySet<string>>(new Set());
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    if (!open || (!courseId && !unassigned)) return;
    const controller = new AbortController();
    const params = new URLSearchParams(
      unassigned ? { unassigned: "true" } : { course_id: courseId! },
    );
    void fetch(`/api/v1/learning-questions?${params}`, { signal: controller.signal })
      .then((response) => {
        if (!response.ok) throw new Error("request-failed");
        return response.json() as Promise<LearningQuestion[]>;
      })
      .then((items) => {
        if (controller.signal.aborted) return;
        // 后端查询之外再约束展示范围，历史缺来源的记录不得猜测归入当前课。
        setQuestions(items.filter((item) =>
          unassigned ? item.course_id === null : item.course_id === courseId,
        ));
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setError("暂时没能读取这些话题，请检查网络后重试。");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [open, courseId, unassigned, refresh]);

  async function operate(question: LearningQuestion, action: "save" | "dismiss") {
    if (busy.has(question.id)) return;
    setBusy((previous) => new Set(previous).add(question.id));
    setError(null);
    setNotice(null);
    setShowWishlistLink(false);
    try {
      const response = await fetch(
        `/api/v1/learning-questions/${encodeURIComponent(question.id)}/${action}`,
        { method: "POST" },
      );
      if (!response.ok) throw new Error("request-failed");
      if (action === "save") {
        const saved = await response.json() as WishlistItem;
        setQuestions((previous) => previous?.map((item) => item.id === question.id
          ? { ...item, status: "saved", wishlist_id: saved.id }
          : item) ?? null);
        setNotice(saved.job
          ? "已加入待学清单，已有相关课程任务。"
          : "已加入待学清单，可以继续安排学习。");
        setShowWishlistLink(true);
        onSaved?.();
      } else {
        setQuestions((previous) => previous?.filter((item) => item.id !== question.id) ?? null);
        setNotice("已移除这条问题。");
        setShowWishlistLink(false);
      }
    } catch {
      setError("这次操作没有完成，请检查网络后重试。");
    } finally {
      setBusy((previous) => {
        const next = new Set(previous);
        next.delete(question.id);
        return next;
      });
    }
  }

  return (
    <details
      className="my-8 min-w-0 rounded-xl border border-border font-sans"
      onToggle={(event) => {
        if (event.target !== event.currentTarget) return;
        const expanded = event.currentTarget.open;
        if (expanded) {
          setLoading(true);
          setError(null);
          setNotice(null);
          setShowWishlistLink(false);
        }
        setOpen(expanded);
      }}
    >
      <summary className="min-h-11 cursor-pointer px-4 py-3 text-base font-medium">
        {unassigned ? "还没整理进课程的话题" : "继续探索相关话题"}
        {questions !== null && <span className="ml-2 text-sm font-normal text-muted-foreground">{questions.length} 个</span>}
      </summary>
      <div className="min-w-0 space-y-4 border-t border-border p-4">
        <p className="text-sm leading-relaxed text-muted-foreground">
          {unassigned
            ? "这些话题还没有整理进课程。加入待学清单后，可以到学习计划安排后续学习；是否继续由你决定。"
            : "这里收集了你在答疑时发现的相关话题。感兴趣就加入待学清单，之后继续学习；暂时不需要的可以移除。搜索结果只是线索，不代表本课内容有缺漏或其中的说法已经核实。"}
        </p>
        <div className="flex flex-wrap items-center gap-3">
          <Button
            variant="outline"
            className="min-h-11"
            disabled={loading || busy.size > 0}
            onClick={() => {
              setLoading(true);
              setError(null);
              setNotice(null);
              setShowWishlistLink(false);
              setRefresh((value) => value + 1);
            }}
          >
            {loading ? "正在更新…" : "刷新列表"}
          </Button>
          {loading && <span role="status" className="text-sm text-muted-foreground">正在找回这些话题…</span>}
        </div>
        {error && <p role="alert" className="break-words text-sm text-destructive">{error}</p>}
        {notice && <p role="status" className="flex flex-wrap items-center gap-x-2 text-sm text-success">
          <span>{notice}</span>
          {showWishlistLink && <Link className="font-medium text-primary underline underline-offset-4" to="/studio#harness-wishlist" viewTransition>打开待学清单</Link>}
        </p>}
        {!loading && !error && questions?.length === 0 && (
          <p className="text-sm text-muted-foreground">{unassigned
            ? "目前没有还没整理进课程的话题。"
            : "暂时没有相关话题。遇到不懂或想深入的内容时，可以先向老师提问。"}</p>
        )}
        <ul className="space-y-3">
          {questions?.map((question) => {
            const sectionIndex = sections?.findIndex((section) => section.id === question.page_id) ?? -1;
            const section = sectionIndex >= 0 ? sections?.[sectionIndex] : undefined;
            const timestamp = question.created_at ? Date.parse(question.created_at) : NaN;
            return (
              <li key={question.id} className="min-w-0 space-y-3 rounded-lg border border-border p-4">
                <p className="break-words text-base leading-relaxed">{question.question}</p>
                <div className="flex flex-wrap gap-x-3 gap-y-1 break-words text-sm text-muted-foreground">
                  {section
                    ? <a className="text-primary underline" href={`#sec-${sectionIndex}`}>来自第 {sectionIndex + 1} 节 · {section.heading}</a>
                    : question.page_id && <span>原课程位置暂时不可用</span>}
                  {Number.isFinite(timestamp) && <time dateTime={question.created_at!}>{new Date(timestamp).toLocaleString("zh-CN")}</time>}
                  {unassigned && <span>还没记录来自哪一节课</span>}
                  {question.status === "saved" && <span className="text-success">已加入待学清单</span>}
                </div>
                {question.detail && (
                  <details className="text-sm text-muted-foreground">
                    <summary className="min-h-11 cursor-pointer py-3">为什么会出现这个话题？</summary>
                    <p className="whitespace-pre-wrap break-words leading-relaxed">{question.detail}</p>
                  </details>
                )}
                <div className="flex flex-wrap gap-2">
                  <Button
                    variant="outline"
                    className="min-h-11"
                    disabled={loading || busy.has(question.id) || question.status === "saved"}
                    onClick={() => void operate(question, "save")}
                  >
                    {question.status === "saved" ? "已加入待学清单" : busy.has(question.id) ? "正在保存…" : "加入待学清单"}
                  </Button>
                  <Button
                    variant="ghost"
                    className="min-h-11"
                    disabled={loading || busy.has(question.id)}
                    onClick={() => void operate(question, "dismiss")}
                  >移除话题</Button>
                </div>
              </li>
            );
          })}
        </ul>
      </div>
    </details>
  );
}
