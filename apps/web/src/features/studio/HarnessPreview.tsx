import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import { useParams } from "react-router-dom";

import { Button } from "../../components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../../components/ui/dialog";
import { Input } from "../../components/ui/input";
import { Textarea } from "../../components/ui/textarea";
import type { components } from "../../types/api.gen";
import type { Block, CourseV2 } from "../../types/csl";
import { harnessErrorMessage, HarnessRequestError } from "./harnessRequest";

type Preview = components["schemas"]["HarnessPreviewView"];
type Decision = components["schemas"]["HarnessPreviewDecision"];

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
  return <figure className="min-w-0 overflow-hidden rounded-xl border border-border p-3">
    {svg && <div className="overflow-x-auto [&_svg]:max-w-full" dangerouslySetInnerHTML={{ __html: svg }} />}
    {caption && <figcaption className="mt-2 text-sm text-muted-foreground">{caption}</figcaption>}
    <details open={!svg} className="mt-2 text-sm"><summary className="min-h-11 cursor-pointer content-center">示意图源代码</summary><pre className="max-w-full overflow-x-auto rounded-lg bg-secondary p-3 text-sm"><code>{code}</code></pre></details>
  </figure>;
}

/** Preview deliberately has no grading, progress, Tutor or note-writing actions. */
function PreviewBlock({ block }: { block: Block }) {
  let content;
  switch (block.type) {
    case "p": content = <div className="prose max-w-none text-base leading-relaxed [overflow-wrap:anywhere]"><Markdown>{block.text}</Markdown></div>; break;
    case "callout": content = <aside className="rounded-xl border-l-2 border-primary bg-primary/5 p-4 text-base leading-relaxed [overflow-wrap:anywhere]"><Markdown>{block.text}</Markdown></aside>; break;
    case "code": content = <figure className="min-w-0 overflow-hidden rounded-xl border border-border"><pre className="max-w-full overflow-x-auto bg-secondary p-4 font-mono text-sm leading-relaxed"><code>{block.code}</code></pre>{block.caption && <figcaption className="p-3 text-sm text-muted-foreground">{block.caption}</figcaption>}</figure>; break;
    case "diagram": content = <Diagram code={block.code} caption={block.caption} />; break;
    case "table": content = <figure className="min-w-0"><div className="max-w-full overflow-x-auto rounded-xl border border-border"><table className="w-full border-collapse text-left text-sm"><thead><tr>{block.header.map((heading, index) => <th className="border-b border-border bg-secondary p-3 font-medium" key={index}>{heading}</th>)}</tr></thead><tbody>{block.rows.map((row, index) => <tr key={index}>{row.map((cell, column) => <td className="border-b border-border p-3 align-top [overflow-wrap:anywhere]" key={column}>{cell}</td>)}</tr>)}</tbody></table></div>{block.caption && <figcaption className="mt-2 text-sm text-muted-foreground">{block.caption}</figcaption>}</figure>; break;
    case "quiz": content = <section className="space-y-3 rounded-xl border border-border p-4 text-base [overflow-wrap:anywhere]"><h5 className="font-medium">学习检查 · {block.id}</h5><div className="whitespace-pre-wrap"><Markdown>{block.question}</Markdown></div><label className="block space-y-2 text-sm"><span>我的作答（仅保留在当前页面，刷新即清空；请自行复制保存）</span><Textarea aria-label={`${block.id} 作答`} className="min-h-32" placeholder="先独立作答，再展开提示或判分依据。" /></label>{block.hint && <details><summary className="min-h-11 cursor-pointer content-center text-sm">查看提示</summary><p className="whitespace-pre-wrap text-sm text-muted-foreground">{block.hint}</p></details>}{block.pass_rule && <details><summary className="min-h-11 cursor-pointer content-center text-sm">查看参考要点与判分标准</summary><p className="whitespace-pre-wrap text-sm leading-relaxed text-muted-foreground">{block.pass_rule}</p></details>}</section>; break;
    case "flashcards": content = <dl className="space-y-3">{block.cards.map((card, index) => <div key={index} className="rounded-xl border border-border p-4 text-base [overflow-wrap:anywhere]"><dt className="font-medium">{card.front}</dt><dd className="mt-2 text-muted-foreground">{card.back}</dd></div>)}</dl>; break;
  }
  return <div className="min-w-0 space-y-2">{content}{!!block.evidence_ids?.length && <p className="text-xs text-muted-foreground [overflow-wrap:anywhere]">关联证据：{block.evidence_ids.join("、")}</p>}{block.exemplary && <p className="text-xs text-muted-foreground">作者声明：教学示例</p>}</div>;
}

export function HarnessPreview({ taskId, preview, onClose, onDecision, readOnly = false }: {
  taskId: string;
  preview: Preview;
  onClose: () => void;
  onDecision?: (decision: Decision) => Promise<void>;
  readOnly?: boolean;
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

  return <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
    <DialogContent className="[&>button:last-child]:grid [&>button:last-child]:size-11 [&>button:last-child]:place-items-center [&>button:last-child]:top-2 [&>button:last-child]:right-2 sm:max-w-4xl" onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }} onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}>
      <DialogHeader className="pr-10"><DialogTitle>候选课程预览{readOnly && " · 只读验课"}</DialogTitle><DialogDescription className="text-sm leading-relaxed">{readOnly ? "仅阅读和本页作答。不会确认候选、切换活动版本、批改、记录学习进度或写入笔记。" : "此候选尚未因打开预览而成为当前课程。确认将切换活动版本；拒绝保留原确认版与全部账本。"}</DialogDescription></DialogHeader>
      {loading && <p role="status" className="text-sm text-muted-foreground">正在核验并读取候选的确切字节…</p>}
      {!loading && !course && <Button variant="outline" className="min-h-11 justify-self-start" onClick={() => setReload((value) => value + 1)}>重新读取候选</Button>}
      {course && <article className="min-w-0 space-y-8" aria-label="候选课程正文">
        <h3 className="break-words text-xl font-medium">{course.title}</h3>
        <p className="text-sm text-muted-foreground">{course.sections.length} 节 · {course.sections.reduce((total, section) => total + section.blocks.length, 0)} 块 · {course.sections.flatMap((section) => section.blocks).filter((block) => block.type === "quiz").length} 道学习检查</p>
        <nav aria-label="课程目录" className="grid gap-2 text-sm">{course.sections.map((section) => <a className="min-h-11 content-center text-primary underline underline-offset-4" href={`#${section.id}`} key={section.id}>{section.heading}</a>)}</nav>
        {readOnly && <aside className="space-y-2 rounded-xl border border-border p-4 text-sm leading-relaxed"><h4 className="font-medium">人工验课指引</h4><p>先阅读并独立作答，再展开参考要点。请记录：①讲解是否解释机制、适用条件与限制；②能否把例子迁移到新场景；③题目、参考要点与判分能否检验学习目标。每项填写“通过／需修改／无法判断”及具体节、块、理由。</p><p>作者本人和另一位不同真人分别独立填写，保留原始答案及分歧；当前没有任何真人通过结论。页面中的程序／模型结论仅供核查。</p></aside>}
        {course.sections.map((section) => <section id={section.id} key={section.id} className="min-w-0 scroll-mt-4 space-y-5"><h4 className="border-b border-border pb-2 text-lg font-medium [overflow-wrap:anywhere]">{section.heading}</h4>{section.blocks.map((block, index) => <PreviewBlock key={index} block={block} />)}</section>)}
        <details className="min-w-0 rounded-xl border border-border p-4 text-sm"><summary className="min-h-11 cursor-pointer content-center font-medium">候选来源与原文摘录</summary><ul className="mt-3 space-y-4">{course.meta.evidence.map((evidence) => <li key={evidence.id} className="space-y-1 [overflow-wrap:anywhere]"><p className="font-medium">{evidence.id} · {evidence.point}</p>{evidence.quote && <blockquote className="border-l-2 border-border pl-3 text-muted-foreground">{evidence.quote}</blockquote>}<p className="text-xs text-muted-foreground">来源 {evidence.source_id} · {evidence.quote_status === "matched" ? "摘录已定位" : "摘录待核对"} · 原料审查 {evidence.support}</p></li>)}</ul><ul className="mt-4 space-y-2">{course.meta.sources.map((source, index) => <li key={index} className="[overflow-wrap:anywhere]">来源 {source.id ?? index + 1} · {source.title}<p className="text-muted-foreground">{source.url}</p></li>)}</ul></details>
        <p className="break-all font-mono text-xs text-muted-foreground">已核验候选 SHA-256：{preview.candidate_hash}</p>
        <p className="text-sm text-muted-foreground">程序门槛与模型审查不代替人工内容判断。此预览不会上报学习进度、批改测验或写入笔记。</p>
        {!readOnly && <><label className="block space-y-2 text-sm">确认或拒绝的操作人<Input className="min-h-11" maxLength={2000} value={decidedBy} readOnly={busy !== null} onChange={(event) => { setDecidedBy(event.target.value); setChecked(false); }} autoComplete="name" /></label>
        <label className="block space-y-2 text-sm">决定理由<Textarea maxLength={2000} value={reason} readOnly={busy !== null} onChange={(event) => { setReason(event.target.value); setChecked(false); }} placeholder="说明确认内容或拒绝原因" /></label>
        <label className="flex min-h-11 cursor-pointer items-start gap-3 py-3 text-sm leading-relaxed"><input type="checkbox" className="mt-1 size-5 shrink-0 accent-primary" disabled={busy !== null} checked={checked} onChange={(event) => setChecked(event.target.checked)} /><span>我已预览这份确切候选，确认将其设为当前课程版本。</span></label></>}
      </article>}
      {error && <p role="alert" className="whitespace-pre-wrap text-sm text-destructive [overflow-wrap:anywhere]">{error}</p>}
      <DialogFooter><Button variant="outline" className="min-h-11" disabled={busy !== null} onClick={onClose}>{readOnly ? "关闭预览" : "暂不决定"}</Button>{!readOnly && <><Button variant="destructive" className="min-h-11" disabled={busy !== null || !course || !decidedBy.trim() || !reason.trim()} onClick={() => void decide("rejected")}>{busy === "rejected" ? "提交中…" : "拒绝候选"}</Button><Button className="min-h-11" disabled={busy !== null || !course || !checked || !decidedBy.trim() || !reason.trim()} onClick={() => void decide("confirmed")}>{busy === "confirmed" ? "确认中…" : "确认并切换版本"}</Button></>}</DialogFooter>
    </DialogContent>
  </Dialog>;
}

/** Direct reading uses the same identity and byte verification as the decision dialog. */
export function HarnessPreviewPage() {
  const { taskId = "" } = useParams();
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(true);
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
  return <main className="mx-auto max-w-4xl space-y-4 p-6"><h1 className="text-xl font-medium">候选课程只读预览</h1>{error ? <p role="alert">{error}</p> : !preview ? <p role="status">正在读取预览身份…</p> : <Button className="min-h-11" onClick={() => setOpen(true)}>打开课程</Button>}{preview && open && <HarnessPreview taskId={taskId} preview={preview} readOnly onClose={() => setOpen(false)} />}</main>;
}
