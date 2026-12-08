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
import type { Block, CourseV2, EvidenceItem } from "../../types/csl";
import { harnessErrorMessage, HarnessRequestError } from "./harnessRequest";

type Preview = components["schemas"]["HarnessPreviewView"];
type Decision = components["schemas"]["HarnessPreviewDecision"];

const EVIDENCE_SUPPORT_LABEL: Record<EvidenceItem["support"], string> = {
  supported: "AI 初步判断：原文支持这条说法",
  partial: "AI 初步判断：原文只支持一部分",
  unsupported: "AI 初步判断：原文没有提供足够依据",
  uncertain: "AI 初步判断：目前还无法判断",
  unreviewed: "这条说法还没有核对",
};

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
    <details open={!svg} className="border-t border-border px-5 text-sm"><summary className="min-h-11 cursor-pointer content-center">查看图示代码</summary><pre className="mb-4 max-w-full overflow-x-auto rounded-md bg-secondary p-4 font-mono text-sm leading-[1.9]"><code>{code}</code></pre></details>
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
    case "quiz": content = <section className="space-y-4 rounded-lg border border-primary/25 bg-primary/5 p-5 text-base leading-[1.9] [overflow-wrap:anywhere]"><h5 className="flex items-center gap-2 font-medium text-primary"><MessageSquareText size={19} aria-hidden="true" />学习检查</h5><div className="text-[18px]"><Markdown>{block.question}</Markdown></div><label className="block space-y-2 text-sm"><span>我的作答</span><Textarea aria-label="我的作答" className="min-h-32 bg-card text-base leading-[1.9]" placeholder="先用自己的话作答，再展开提示或参考要点。" /><span className="block text-[13px] leading-[1.9] text-muted-foreground">作答只保留在本页，刷新后会清空；需要时可以自行复制保存。</span></label>{block.hint && <details className="border-t border-border"><summary className="min-h-11 cursor-pointer content-center text-sm">查看提示</summary><p className="pb-3 text-sm leading-[1.9] whitespace-pre-wrap text-muted-foreground">{block.hint}</p></details>}{block.pass_rule && <details className="border-t border-border"><summary className="min-h-11 cursor-pointer content-center text-sm">查看参考要点与自我检查标准</summary><p className="pb-3 text-sm leading-[1.9] whitespace-pre-wrap text-muted-foreground">{block.pass_rule}</p></details>}</section>; break;
    case "flashcards": content = <div className="grid gap-4 sm:grid-cols-2">{block.cards.map((card, index) => <details key={index} className="rounded-lg border border-border p-5 text-base leading-[1.9] [overflow-wrap:anywhere]"><summary className="cursor-pointer list-none"><span className="mb-3 flex items-center gap-2 text-[13px] text-muted-foreground"><Layers size={15} aria-hidden="true" />记忆卡 · 点击查看答案</span><span>{card.front}</span></summary><p className="mt-4 border-t border-border pt-4 text-muted-foreground">{card.back}</p></details>)}</div>; break;
  }
  return <div className="min-w-0 space-y-3">{content}{!!block.evidence_ids?.length && <details className="text-[13px] text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：关联资料编号</summary><p className="break-all">{block.evidence_ids.join("、")}</p></details>}{block.exemplary && <p className="text-[13px] text-muted-foreground">作者标注：教学示例</p>}</div>;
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
            throw new HarnessRequestError(response.status, data?.detail?.code || "preview_unavailable", data?.detail?.message || `课程预览暂时无法打开（HTTP ${response.status}）`);
          }
          const bytes = await response.arrayBuffer();
          const digest = await crypto.subtle.digest("SHA-256", bytes);
          const hash = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
          if (hash !== preview.candidate_hash) throw new HarnessRequestError(409, "candidate_changed", "这版课程内容已更新，请关闭预览并重新打开");
          const value: CourseV2 = JSON.parse(new TextDecoder().decode(bytes));
          if (value.version !== 2 || value.id !== preview.revision_id || !Array.isArray(value.sections)) throw new Error("课程内容与版本记录不一致，请回到学习计划页刷新后再打开。");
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
    {loading && <p role="status" className="rounded-lg border border-border bg-card p-6 text-sm text-muted-foreground">正在确认课程版本并读取内容…</p>}
    {!loading && !course && <Button variant="outline" className="min-h-11 justify-self-start" onClick={() => setReload((value) => value + 1)}>重新读取课程</Button>}
    {course && <>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3 rounded-lg border border-border bg-card px-5 py-4">
        <div className="flex flex-wrap items-center gap-3"><Eye size={20} className="text-primary" aria-hidden="true" /><Badge variant="secondary">{readOnly ? "只读查看" : "课程预览"}</Badge><span className="text-[13px] text-muted-foreground">{course.sections.length} 节 · {course.sections.reduce((total, section) => total + section.blocks.length, 0)} 项内容</span></div>
        <p className="text-[13px] leading-[1.9] text-muted-foreground">{readOnly ? "你可以在本页阅读和作答；作答不会保存，也不会切换课程版本。" : "确认后，这版课程会发布并成为当前版本；如果已有确认版，原版本仍可使用。退回会保存你的修改意见，原版本不变。"}</p>
      </div>
      <div className="grid min-w-0 items-start gap-6 lg:grid-cols-[224px_minmax(0,1fr)]">
        <nav aria-label="完整课程目录" className="min-w-0 rounded-lg border border-border bg-card lg:sticky lg:top-0">
          <div className="flex items-center justify-between gap-3 border-b border-border px-5 py-4"><h3 className="text-sm font-semibold">完整目录</h3><span className="text-[13px] text-muted-foreground">{course.sections.length} 节</span></div>
          <ol className="grid gap-1 p-3 sm:grid-cols-2 lg:grid-cols-1">{course.sections.map((section, index) => <li key={section.id}><a className="flex min-h-11 items-baseline gap-3 rounded-md px-3 py-3 text-sm leading-[1.8] text-foreground outline-none hover:bg-secondary focus-visible:ring-[3px] focus-visible:ring-ring/40" href={`#candidate-${section.id}`}><span className="text-[13px] text-primary tabular-nums">{String(index + 1).padStart(2, "0")}</span><span className="min-w-0 break-words">{section.heading}</span></a></li>)}</ol>
          <a className="mx-5 mb-5 inline-flex min-h-11 items-center gap-2 text-[13px] text-primary underline underline-offset-4" href="#candidate-sources"><BookOpen size={16} aria-hidden="true" />来源与原文依据</a>
        </nav>
        <article className="min-w-0 rounded-lg border border-border bg-card" aria-label="候选课程正文">
          <div className="mx-auto box-content max-w-[38em] space-y-10 px-5 py-8 font-sans text-[18px] leading-[1.9] sm:px-10 sm:py-10">
            <header className="space-y-4"><h3 className="text-[28px] leading-[1.5] font-semibold break-words text-balance">{course.title}</h3><p className="text-[13px] leading-[1.9] text-muted-foreground">{course.sections.flatMap((section) => section.blocks).filter((block) => block.type === "quiz").length} 道学习检查 · 作答只保留在本页，刷新后会清空</p></header>
            {readOnly && <details className="border-y border-border py-4 text-sm leading-[1.9]"><summary className="flex min-h-10 cursor-pointer list-none items-center justify-between gap-3 font-medium"><span className="flex items-center gap-2"><FileCheck2 size={18} aria-hidden="true" />课程检查说明</span><ChevronDown size={16} aria-hidden="true" /></summary><div className="mt-4 space-y-3 text-muted-foreground"><p>先自己阅读并作答，再查看参考要点。可以留意讲解是否说明原理、适用范围和限制，例子是否能帮助理解，以及练习是否能检查这节课的学习目标。</p><p>如需人工检查，请分别记录“通过／需要修改／无法判断”和理由。目前没有真人审阅结论；系统和 AI 的意见只供参考。</p></div></details>}
            {course.sections.map((section, index) => <section id={`candidate-${section.id}`} key={section.id} className="min-w-0 scroll-mt-6 space-y-6 border-t border-border pt-7"><h4 className="flex items-baseline gap-3 text-xl leading-[1.6] font-semibold [overflow-wrap:anywhere]"><span className="text-[13px] font-medium text-primary tabular-nums">{String(index + 1).padStart(2, "0")}</span>{section.heading}</h4>{section.blocks.map((block, index) => <PreviewBlock key={index} block={block} />)}</section>)}
            <section id="candidate-sources" className="min-w-0 scroll-mt-6 border-t border-border pt-7 text-sm leading-[1.9]">
              <h4 className="mb-5 text-xl font-semibold">来源与原文依据</h4>
              <p className="mb-5 text-[13px] text-muted-foreground">系统和 AI 的检查只能作为参考。即使能在原文中找到出处，也请留意课程说法是否符合原文的范围、条件和语气。</p>
              <ul className="space-y-6">{course.meta.evidence.map((evidence) => <li key={evidence.id} className="space-y-3 [overflow-wrap:anywhere]"><p className="text-base">{evidence.point}</p>{evidence.quote && <blockquote className="border-y border-border py-4 text-base leading-[1.9]">{evidence.quote}</blockquote>}<p className="text-[13px] text-muted-foreground">{evidence.quote_status === "matched" ? "这段原文已在来源中找到" : "暂时没能在来源中找到这段原文"} · {EVIDENCE_SUPPORT_LABEL[evidence.support]}</p><details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：资料编号</summary><p>原文编号：{evidence.id} · 来源编号：{evidence.source_id}</p></details></li>)}</ul>
              <ul className="mt-8 space-y-5 border-t border-border pt-6">{course.meta.sources.map((source, index) => <li key={index} className="[overflow-wrap:anywhere]"><a href={source.url} target="_blank" rel="noopener noreferrer" className="text-primary underline underline-offset-4">[{source.id ?? index + 1}] {source.title}<ArrowUpRight size={14} className="ml-1 inline" aria-hidden="true" /></a><p className="mt-1 text-[13px] text-muted-foreground">{source.url}</p></li>)}</ul>
            </section>
            <details className="border-t border-border pt-5 text-[13px]"><summary className="min-h-11 cursor-pointer content-center text-muted-foreground">技术详情：版本校验与内部编号</summary><p className="mt-2 break-all font-mono text-muted-foreground">SHA-256：{preview.candidate_hash}</p><p className="mt-2 break-all text-muted-foreground">Revision：{preview.revision_id}</p><p className="mt-2 break-all text-muted-foreground">Task：{taskId}</p></details>
            {!readOnly && <section className="space-y-5 border-t border-border pt-7 text-sm"><h4 className="text-xl font-semibold">你来决定是否采用</h4><label className="block space-y-2">记录人姓名或称呼<Input className="min-h-11 bg-card" maxLength={2000} value={decidedBy} readOnly={busy !== null} onChange={(event) => { setDecidedBy(event.target.value); setChecked(false); }} autoComplete="name" /></label><label className="block space-y-2">说明你的决定<Textarea maxLength={2000} value={reason} readOnly={busy !== null} onChange={(event) => { setReason(event.target.value); setChecked(false); }} placeholder="说明为什么采用这版课程，或希望修改哪些内容" className="min-h-28 bg-card text-base leading-[1.9]" /></label><label className="flex min-h-11 cursor-pointer items-start gap-3 py-3 leading-[1.9]"><input type="checkbox" className="mt-1 size-5 shrink-0 accent-primary" disabled={busy !== null} checked={checked} onChange={(event) => setChecked(event.target.checked)} /><span>我已读完这版课程，并了解确认后会发布课程、切换为当前版本。</span></label></section>}
          </div>
          <div className="flex flex-wrap items-center gap-3 border-t border-border bg-secondary/30 px-5 py-4 text-[13px] text-muted-foreground sm:px-10"><Eye size={17} aria-hidden="true" /><span>本次预览结束 · 本页不会批改、记录进度或写入笔记</span></div>
        </article>
      </div>
    </>}
    {error && <p role="alert" className="rounded-lg border border-destructive/30 bg-destructive/5 p-4 text-sm leading-[1.9] whitespace-pre-wrap text-destructive [overflow-wrap:anywhere]">{error}</p>}
  </>;

  if (embedded) return <div className="space-y-6">{contents}</div>;

  return <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
    <DialogContent className="[&>button:last-child]:grid [&>button:last-child]:size-11 [&>button:last-child]:place-items-center [&>button:last-child]:top-2 [&>button:last-child]:right-2 sm:max-w-[min(1180px,calc(100%-3rem))]" onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }} onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}>
      <DialogHeader className="pr-10 text-left"><DialogTitle className="text-xl">{readOnly ? "课程预览（只读）" : "课程预览"}</DialogTitle><DialogDescription className="font-sans text-[13px] leading-[1.9]">{readOnly ? "你可以阅读和试做练习；作答不会保存，也不会切换课程版本。" : "确认后，这版课程会发布并成为当前版本；如果已有确认版，原版本仍可使用。退回会保存你的修改意见，原版本不变。"}</DialogDescription></DialogHeader>
      {contents}
      <DialogFooter className="border-t border-border pt-5"><Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={onClose}>{readOnly ? "关闭预览" : "暂不决定"}</Button>{!readOnly && <><Button variant="destructive" className="min-h-11" disabled={busy !== null || !course || !decidedBy.trim() || !reason.trim()} onClick={() => void decide("rejected")}>{busy === "rejected" ? "正在保存…" : "退回并保存修改意见"}</Button><Button className="min-h-11" disabled={busy !== null || !course || !checked || !decidedBy.trim() || !reason.trim()} onClick={() => void decide("confirmed")}>{busy === "confirmed" ? "正在发布…" : "发布并设为当前版本"}</Button></>}</DialogFooter>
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
    <div className="mx-auto w-full max-w-[1240px] space-y-6 px-4 py-7 sm:px-8 sm:py-10"><header className="flex flex-wrap items-end justify-between gap-5"><div><h1 className="text-[28px] leading-[1.4] font-semibold">课程预览（只读）</h1><p className="mt-2 text-[13px] leading-[1.9] text-muted-foreground">查看课程内容、参考资料和练习。这里不会保存作答或学习进度。</p></div><Button variant="outline" asChild><Link to={`/studio?task=${taskId}#harness-tasks`}><ArrowLeft size={16} aria-hidden="true" />返回学习计划</Link></Button></header>{error ? <p role="alert" className="rounded-lg border border-destructive/30 bg-destructive/5 p-5 text-sm text-destructive">{error}</p> : !preview ? <p role="status" className="p-6 text-sm text-muted-foreground">正在读取课程信息…</p> : <HarnessPreview taskId={taskId} preview={preview} readOnly embedded onClose={() => {}} />}</div>
  </main>;
}
