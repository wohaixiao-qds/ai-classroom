import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import { ArrowLeft, ArrowUpRight, BookOpen, ChevronDown, Eye, FileCheck2, Layers, MessageSquareText } from "lucide-react";
import { Link, useParams } from "react-router-dom";

import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../../components/ui/dialog";
import { Input } from "../../components/ui/input";
import { Textarea } from "../../components/ui/textarea";
import type { components } from "../../types/api.gen";
import type { Block, CourseV2 } from "../../types/csl";
import { harnessErrorMessage, HarnessRequestError } from "./harnessRequest";

type Preview = components["schemas"]["HarnessPreviewView"];
type Decision = components["schemas"]["HarnessPreviewDecision"];

const proseClass = "prose max-w-none font-sans text-[18px] leading-[1.9] text-foreground [overflow-wrap:anywhere] prose-p:my-0 prose-p:leading-[1.9] prose-p:text-foreground prose-strong:font-semibold prose-strong:text-foreground prose-a:text-primary prose-a:underline prose-a:underline-offset-4 prose-code:rounded prose-code:bg-secondary prose-code:px-1 prose-code:font-mono prose-code:text-[14px] prose-code:text-primary prose-code:before:content-[''] prose-code:after:content-['']";

function Diagram({ code, caption }: { code: string; caption: string | null }) {
  const [svg, setSvg] = useState<string | null>(null);
  const id = useRef(`candidate-diagram-${crypto.randomUUID()}`);
  useEffect(() => {
    let alive = true;
    const renderId = `${id.current}-${crypto.randomUUID()}`;
    void (async () => {
      try {
        const mermaid = (await import("mermaid")).default;
        mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "neutral" });
        const rendered = await mermaid.render(renderId, code);
        if (alive) setSvg(rendered.svg);
      } catch { /* The exact diagram source remains available on rendering failure. */ }
      finally { document.getElementById(`d${renderId}`)?.remove(); }
    })();
    return () => { alive = false; };
  }, [code]);
  return <figure className="min-w-0 overflow-hidden rounded-lg border border-border bg-card">
    {svg && <div className="overflow-x-auto p-5 [&_svg]:max-w-full" dangerouslySetInnerHTML={{ __html: svg }} />}
    {caption && <figcaption className="border-t border-border px-5 py-3 text-[13px] leading-[1.9] text-muted-foreground">{caption}</figcaption>}
    <details open={!svg} className="border-t border-border px-5 text-sm"><summary className="min-h-11 cursor-pointer content-center">示意图源代码</summary><pre className="mb-4 max-w-full overflow-x-auto rounded-md bg-secondary p-4 font-mono text-sm leading-[1.9]"><code>{code}</code></pre></details>
  </figure>;
}

/** Candidate exercises stay in this page; they never call grading or progress APIs. */
function PreviewBlock({ block }: { block: Block }) {
  let content;
  switch (block.type) {
    case "p": content = <div className={proseClass}><Markdown>{block.text}</Markdown></div>; break;
    case "callout": content = <aside className="rounded-lg border border-border bg-secondary/50 px-5 py-4 text-base leading-[1.9] [overflow-wrap:anywhere]"><Markdown>{block.text}</Markdown></aside>; break;
    case "code": content = <figure className="min-w-0 overflow-hidden rounded-lg border border-border"><div className="border-b border-border bg-secondary/50 px-4 py-2 font-mono text-[13px] text-muted-foreground">{block.language}</div><pre className="max-w-full overflow-x-auto bg-secondary/50 p-5 font-mono text-sm leading-[1.9]"><code>{block.code}</code></pre>{block.caption && <figcaption className="border-t border-border px-5 py-3 text-[13px] leading-[1.9] text-muted-foreground">{block.caption}</figcaption>}</figure>; break;
    case "diagram": content = <Diagram code={block.code} caption={block.caption} />; break;
    case "table": content = <figure className="min-w-0"><div className="max-w-full overflow-x-auto rounded-lg border border-border"><table className="w-full border-collapse text-left text-sm leading-[1.9]"><thead><tr>{block.header.map((heading, index) => <th className="min-w-28 border-b border-border bg-secondary/50 px-4 py-3 font-medium" key={index}>{heading}</th>)}</tr></thead><tbody>{block.rows.map((row, index) => <tr key={index}>{row.map((cell, column) => <td className="border-b border-border px-4 py-3 align-top [overflow-wrap:anywhere]" key={column}>{cell}</td>)}</tr>)}</tbody></table></div>{block.caption && <figcaption className="mt-3 text-[13px] leading-[1.9] text-muted-foreground">{block.caption}</figcaption>}</figure>; break;
    case "quiz": content = <section className="space-y-4 rounded-lg border border-primary/25 bg-primary/5 p-5 text-base leading-[1.9] [overflow-wrap:anywhere]"><h5 className="flex items-center gap-2 font-medium text-primary"><MessageSquareText size={19} aria-hidden="true" />学习检查</h5><div className="text-[18px]"><Markdown>{block.question}</Markdown></div><label className="block space-y-2 text-sm"><span>我的作答</span><Textarea aria-label={`${block.id} 作答`} className="min-h-32 bg-card text-base leading-[1.9]" placeholder="先用自己的话作答，再展开提示或参考要点。" /><span className="block text-[13px] leading-[1.9] text-muted-foreground">仅保留在当前页面，刷新即清空；可自行复制保存。</span></label>{block.hint && <details className="border-t border-border"><summary className="min-h-11 cursor-pointer content-center text-sm">查看提示</summary><p className="pb-3 text-sm leading-[1.9] whitespace-pre-wrap text-muted-foreground">{block.hint}</p></details>}{block.pass_rule && <details className="border-t border-border"><summary className="min-h-11 cursor-pointer content-center text-sm">查看参考要点与判分标准</summary><p className="pb-3 text-sm leading-[1.9] whitespace-pre-wrap text-muted-foreground">{block.pass_rule}</p></details>}</section>; break;
    case "flashcards": content = <div className="grid gap-4 sm:grid-cols-2">{block.cards.map((card, index) => <details key={index} className="rounded-lg border border-border p-5 text-base leading-[1.9] [overflow-wrap:anywhere]"><summary className="cursor-pointer list-none"><span className="mb-3 flex items-center gap-2 text-[13px] text-muted-foreground"><Layers size={15} aria-hidden="true" />闪卡 · 点击查看答案</span><span>{card.front}</span></summary><p className="mt-4 border-t border-border pt-4 text-muted-foreground">{card.back}</p></details>)}</div>; break;
  }
  return <div className="min-w-0 space-y-3">{content}{!!block.evidence_ids?.length && <p className="text-[13px] leading-[1.9] text-muted-foreground [overflow-wrap:anywhere]">关联证据：{block.evidence_ids.join("、")}</p>}{block.exemplary && <p className="text-[13px] text-muted-foreground">作者声明：教学示例</p>}</div>;
}

export function HarnessPreview({ taskId, preview, onClose, onDecision, readOnly = false, embedded = false }: {
  taskId: string;
  preview: Preview;
  onClose: () => void;
  onDecision?: (decision: Decision) => Promise<void>;
  readOnly?: boolean;
  /** The direct read-only route has its own page layout rather than a second dialog. */
  embedded?: boolean;
}) {
  const [course, setCourse] = useState<CourseV2 | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<"confirmed" | "rejected" | null>(null);
  const [decidedBy, setDecidedBy] = useState("");
  const [reason, setReason] = useState("");
  const [checked, setChecked] = useState(false);
  const [reload, setReload] = useState(0);
  const requestIdentity = useRef<{ signature: string; key: string } | null>(null);
  const inFlight = useRef(false);

  useEffect(() => {
    const controller = new AbortController();
    queueMicrotask(() => {
      if (controller.signal.aborted) return;
      setLoading(true); setCourse(null); setError(""); setChecked(false);
      void (async () => {
        try {
          const response = await fetch(`/api/v1/harness/tasks/${encodeURIComponent(taskId)}/preview`, { signal: controller.signal, cache: "no-store" });
          if (!response.ok) {
            const data = await response.json().catch(() => null);
            throw new HarnessRequestError(response.status, data?.detail?.code || "preview_unavailable", data?.detail?.message || `候选预览不可用（HTTP ${response.status}）`);
          }
          const bytes = await response.arrayBuffer();
          const digest = await crypto.subtle.digest("SHA-256", bytes);
          const hash = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
          if (hash !== preview.candidate_hash) throw new HarnessRequestError(409, "candidate_changed", "当前候选已变化，请关闭预览并刷新任务");
          const value: CourseV2 = JSON.parse(new TextDecoder().decode(bytes));
          if (value.version !== 2 || value.id !== preview.revision_id || !Array.isArray(value.sections)) throw new Error("候选课程结构或版本身份无效，请检查任务。");
          if (!controller.signal.aborted) setCourse(value);
        } catch (cause) { if (!controller.signal.aborted) setError(harnessErrorMessage(cause)); }
        finally { if (!controller.signal.aborted) setLoading(false); }
      })();
    });
    return () => controller.abort();
  }, [taskId, preview.candidate_hash, preview.revision_id, reload]);

  // Deep-link targets appear only after the exact candidate bytes have loaded.
  useEffect(() => {
    if (!embedded || !course) return;
    const targetId = window.location.hash.slice(1);
    if (targetId !== "candidate-sources" && !course.sections.some((section) => targetId === `candidate-${section.id}`)) return;
    document.getElementById(targetId)?.scrollIntoView({ block: "start" });
  }, [course, embedded]);

  async function decide(decision: "confirmed" | "rejected") {
    if (readOnly || !onDecision || inFlight.current || !course || !decidedBy.trim() || !reason.trim() || (decision === "confirmed" && !checked)) return;
    inFlight.current = true; setBusy(decision); setError("");
    const body = { expected_revision_id: preview.revision_id, expected_owner_epoch: preview.owner_epoch, expected_candidate_hash: preview.candidate_hash, decided_by: decidedBy.trim(), reason: reason.trim(), decision };
    const signature = JSON.stringify(body);
    if (requestIdentity.current?.signature !== signature) requestIdentity.current = { signature, key: crypto.randomUUID() };
    try { await onDecision({ ...body, idempotency_key: requestIdentity.current.key }); }
    catch (cause) { setError(harnessErrorMessage(cause)); }
    finally { inFlight.current = false; setBusy(null); }
  }

  const contents = <>
    {loading && <p role="status" className="rounded-lg border border-border bg-card p-6 text-sm text-muted-foreground">正在核验并读取候选的确切字节…</p>}
    {!loading && !course && <Button variant="outline" className="min-h-11 justify-self-start" onClick={() => setReload((value) => value + 1)}>重新读取候选</Button>}
    {course && <>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3 rounded-lg border border-border bg-card px-5 py-4">
        <div className="flex flex-wrap items-center gap-3"><Eye size={20} className="text-primary" aria-hidden="true" /><Badge variant="secondary">{readOnly ? "只读验课" : "候选预览"}</Badge><span className="text-[13px] text-muted-foreground">{course.sections.length} 节 · {course.sections.reduce((total, section) => total + section.blocks.length, 0)} 块</span></div>
        <p className="text-[13px] leading-[1.9] text-muted-foreground">{readOnly ? "仅阅读与本页作答，不记录学习进度或切换课程版本。" : "打开预览不会切换当前课程；请先阅读，再决定是否接受。"}</p>
      </div>
      <div className="grid min-w-0 items-start gap-6 lg:grid-cols-[224px_minmax(0,1fr)]">
        <nav aria-label="完整课程目录" className="min-w-0 rounded-lg border border-border bg-card lg:sticky lg:top-0">
          <div className="flex items-center justify-between gap-3 border-b border-border px-5 py-4"><h3 className="text-sm font-semibold">完整目录</h3><span className="text-[13px] text-muted-foreground">{course.sections.length} 节</span></div>
          <ol className="grid gap-1 p-3 sm:grid-cols-2 lg:grid-cols-1">{course.sections.map((section, index) => <li key={section.id}><a className="flex min-h-11 items-baseline gap-3 rounded-md px-3 py-3 text-sm leading-[1.8] text-foreground outline-none hover:bg-secondary focus-visible:ring-[3px] focus-visible:ring-ring/40" href={`#candidate-${section.id}`}><span className="text-[13px] text-primary tabular-nums">{String(index + 1).padStart(2, "0")}</span><span className="min-w-0 break-words">{section.heading}</span></a></li>)}</ol>
          <a className="mx-5 mb-5 inline-flex min-h-11 items-center gap-2 text-[13px] text-primary underline underline-offset-4" href="#candidate-sources"><BookOpen size={16} aria-hidden="true" />来源与原文依据</a>
        </nav>
        <article className="min-w-0 rounded-lg border border-border bg-card" aria-label="候选课程正文">
          <div className="mx-auto box-content max-w-[38em] space-y-10 px-5 py-8 font-sans text-[18px] leading-[1.9] sm:px-10 sm:py-10">
            <header className="space-y-4"><h3 className="text-[28px] leading-[1.5] font-semibold break-words text-balance">{course.title}</h3><p className="text-[13px] leading-[1.9] text-muted-foreground">{course.sections.flatMap((section) => section.blocks).filter((block) => block.type === "quiz").length} 道学习检查 · 练习仅当前页面生效</p></header>
            {readOnly && <details className="border-y border-border py-4 text-sm leading-[1.9]"><summary className="flex min-h-10 cursor-pointer list-none items-center justify-between gap-3 font-medium"><span className="flex items-center gap-2"><FileCheck2 size={18} aria-hidden="true" />人工验课指引</span><ChevronDown size={16} aria-hidden="true" /></summary><div className="mt-4 space-y-3 text-muted-foreground"><p>先阅读并独立作答，再展开参考要点。记录讲解是否说明机制、适用条件与限制，例子能否迁移，以及题目与判分是否检验学习目标。</p><p>每项填写“通过／需修改／无法判断”，写明具体节、块和理由。作者与另一位真人分别独立填写，保留原始答案和分歧；当前页面没有任何真人通过结论，程序与模型意见仅供核查。</p></div></details>}
            {course.sections.map((section, index) => <section id={`candidate-${section.id}`} key={section.id} className="min-w-0 scroll-mt-6 space-y-6 border-t border-border pt-7"><h4 className="flex items-baseline gap-3 text-xl leading-[1.6] font-semibold [overflow-wrap:anywhere]"><span className="text-[13px] font-medium text-primary tabular-nums">{String(index + 1).padStart(2, "0")}</span>{section.heading}</h4>{section.blocks.map((block, index) => <PreviewBlock key={index} block={block} />)}</section>)}
            <section id="candidate-sources" className="min-w-0 scroll-mt-6 border-t border-border pt-7 text-sm leading-[1.9]">
              <h4 className="mb-5 text-xl font-semibold">来源与原文依据</h4>
              <p className="mb-5 text-[13px] text-muted-foreground">程序门槛与模型审查不代替人工判断。摘录定位只确认出处，仍需核对断言的范围、条件与语气。</p>
              <ul className="space-y-6">{course.meta.evidence.map((evidence) => <li key={evidence.id} className="space-y-3 [overflow-wrap:anywhere]"><p className="text-base">{evidence.point}</p>{evidence.quote && <blockquote className="border-y border-border py-4 text-base leading-[1.9]">{evidence.quote}</blockquote>}<p className="text-[13px] text-muted-foreground">{evidence.id} · 来源 {evidence.source_id} · {evidence.quote_status === "matched" ? "摘录已定位" : "摘录待核对"} · 原料审查 {evidence.support}</p></li>)}</ul>
              <ul className="mt-8 space-y-5 border-t border-border pt-6">{course.meta.sources.map((source, index) => <li key={index} className="[overflow-wrap:anywhere]"><a href={source.url} target="_blank" rel="noopener noreferrer" className="text-primary underline underline-offset-4">[{source.id ?? index + 1}] {source.title}<ArrowUpRight size={14} className="ml-1 inline" aria-hidden="true" /></a><p className="mt-1 text-[13px] text-muted-foreground">{source.url}</p></li>)}</ul>
            </section>
            <details className="border-t border-border pt-5 text-[13px]"><summary className="min-h-11 cursor-pointer content-center text-muted-foreground">已核验的候选身份</summary><p className="mt-2 break-all font-mono text-muted-foreground">SHA-256：{preview.candidate_hash}</p><p className="mt-2 break-all text-muted-foreground">Revision：{preview.revision_id}</p></details>
            {!readOnly && <section className="space-y-5 border-t border-border pt-7 text-sm"><h4 className="text-xl font-semibold">候选决定</h4><label className="block space-y-2">确认或拒绝的操作人<Input className="min-h-11 bg-card" maxLength={2000} value={decidedBy} readOnly={busy !== null} onChange={(event) => { setDecidedBy(event.target.value); setChecked(false); }} autoComplete="name" /></label><label className="block space-y-2">决定理由<Textarea maxLength={2000} value={reason} readOnly={busy !== null} onChange={(event) => { setReason(event.target.value); setChecked(false); }} placeholder="说明确认内容或拒绝原因" className="min-h-28 bg-card text-base leading-[1.9]" /></label><label className="flex min-h-11 cursor-pointer items-start gap-3 py-3 leading-[1.9]"><input type="checkbox" className="mt-1 size-5 shrink-0 accent-primary" disabled={busy !== null} checked={checked} onChange={(event) => setChecked(event.target.checked)} /><span>我已预览这份确切候选，确认将其设为当前课程版本。</span></label></section>}
          </div>
          <div className="flex flex-wrap items-center gap-3 border-t border-border bg-secondary/30 px-5 py-4 text-[13px] text-muted-foreground sm:px-10"><Eye size={17} aria-hidden="true" /><span>候选阅读结束 · 本页不会批改、记录进度或写入笔记</span></div>
        </article>
      </div>
    </>}
    {error && <p role="alert" className="rounded-lg border border-destructive/30 bg-destructive/5 p-4 text-sm leading-[1.9] whitespace-pre-wrap text-destructive [overflow-wrap:anywhere]">{error}</p>}
  </>;

  if (embedded) return <div className="space-y-6">{contents}</div>;

  return <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
    <DialogContent className="[&>button:last-child]:grid [&>button:last-child]:size-11 [&>button:last-child]:place-items-center [&>button:last-child]:top-2 [&>button:last-child]:right-2 sm:max-w-[min(1180px,calc(100%-3rem))]" onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }} onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}>
      <DialogHeader className="pr-10 text-left"><DialogTitle className="text-xl">{readOnly ? "候选课程 · 只读验课" : "候选课程预览"}</DialogTitle><DialogDescription className="font-sans text-[13px] leading-[1.9]">{readOnly ? "阅读与练习只在本页，不会确认候选或切换活动版本。" : "确认将切换活动版本；拒绝保留原确认版与全部账本。"}</DialogDescription></DialogHeader>
      {contents}
      <DialogFooter className="border-t border-border pt-5"><Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={onClose}>{readOnly ? "关闭预览" : "暂不决定"}</Button>{!readOnly && <><Button variant="destructive" className="min-h-11" disabled={busy !== null || !course || !decidedBy.trim() || !reason.trim()} onClick={() => void decide("rejected")}>{busy === "rejected" ? "提交中…" : "拒绝候选"}</Button><Button className="min-h-11" disabled={busy !== null || !course || !checked || !decidedBy.trim() || !reason.trim()} onClick={() => void decide("confirmed")}>{busy === "confirmed" ? "确认中…" : "确认并切换版本"}</Button></>}</DialogFooter>
    </DialogContent>
  </Dialog>;
}

/** Direct reading uses the same identity and exact-byte verification without a decision action. */
export function HarnessPreviewPage() {
  const { taskId = "" } = useParams();
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    void (async () => {
      try {
        const response = await fetch(`/api/v1/harness/tasks/${encodeURIComponent(taskId)}`, { signal: controller.signal, cache: "no-store" });
        if (!response.ok) throw new Error(`预览身份读取失败（HTTP ${response.status}）`);
        const detail: components["schemas"]["HarnessTaskDetail"] = await response.json();
        if (!detail.preview) throw new Error("当前任务没有可读取的已核验候选。");
        if (!controller.signal.aborted) setPreview(detail.preview);
      } catch (cause) { if (!controller.signal.aborted) setError(harnessErrorMessage(cause)); }
    })();
    return () => controller.abort();
  }, [taskId]);
  return <main className="h-full overflow-y-auto">
    <div className="mx-auto w-full max-w-[1240px] space-y-6 px-4 py-7 sm:px-8 sm:py-10"><header className="flex flex-wrap items-end justify-between gap-5"><div><h1 className="text-[28px] leading-[1.4] font-semibold">只读验课</h1><p className="mt-2 text-[13px] leading-[1.9] text-muted-foreground">阅读候选的完整内容，核对讲解、来源与学习检查。</p></div><Button variant="outline" asChild><Link to={`/studio?task=${taskId}#harness-tasks`}><ArrowLeft size={16} aria-hidden="true" />返回生成中心</Link></Button></header>{error ? <p role="alert" className="rounded-lg border border-destructive/30 bg-destructive/5 p-5 text-sm text-destructive">{error}</p> : !preview ? <p role="status" className="p-6 text-sm text-muted-foreground">正在读取预览身份…</p> : <HarnessPreview taskId={taskId} preview={preview} readOnly embedded onClose={() => {}} />}</div>
  </main>;
}
