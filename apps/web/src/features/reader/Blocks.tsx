import { Children, cloneElement, isValidElement, useEffect, useState } from "react";
import type { ReactElement, ReactNode } from "react";
import Markdown from "react-markdown";
import { AlertTriangle, CheckCircle2, Info, Layers, Lightbulb, MessageSquareText, RotateCw } from "lucide-react";
import { AnimatePresence } from "motion/react";

import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { cn } from "../../lib/utils";
import type { Block } from "../../types/csl";
import { linkifyUrls } from "../../utils/linkify";
import { normalizeBold } from "../../utils/md";
import { CheckpointOverlay } from "./CheckpointOverlay";
import "./reader.css";

export interface CheckpointAskPayload {
  question: string;
  pass_rule: string | null;
  answer: string;
  verdict: string;
  gaps?: string[]; // 上次复述的结构化缺失点(T2);空/缺省=无错因记录
}

/** 正文中的「源[N]」优先打开本节对应的原文摘录；没有摘录时回到页尾来源清单。
 *  点击后展开所在章节并高亮目标，便于直接核对课程内容与出处。
 *  簇匹配:模型常连写「源[1][2][3]」——「源」字后的标号串整体捕获逐个链化
 *  (旧版只吃「源[1]」,跟写的 [2][3] 落空成灰字)。 */
const SRC_CLUSTER_RE = /源\s*((?:\[\d+\]|[\d]+)(?:[\s,，、和与及]*(?:\[\d+\]|\d+))*)/g;

function jumpToSource(n: string, sectionId: string, e: React.MouseEvent) {
  e.preventDefault();
  const evidenceSection = document.getElementById(`evidence-${encodeURIComponent(sectionId)}`);
  if (evidenceSection instanceof HTMLDetailsElement) evidenceSection.open = true;
  const excerpt = evidenceSection
    ? Array.from(evidenceSection.querySelectorAll<HTMLElement>("[data-source-id]"))
        .find((item) => item.dataset.sourceId === n)
    : undefined;
  const el = excerpt ?? document.getElementById(`src-${n}`);
  if (!el) return;
  const bounds = el.getBoundingClientRect();
  const nearby = bounds.top >= -window.innerHeight && bounds.bottom <= window.innerHeight * 2;
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  el.scrollIntoView({ behavior: nearby && !reduceMotion ? "smooth" : "instant", block: "center" });
  el.classList.add("rounded", "bg-primary/10", "ring-2", "ring-primary/40");
  window.setTimeout(() => {
    el.classList.remove("rounded", "bg-primary/10", "ring-2", "ring-primary/40");
  }, 1600);
}

function linkifySources(children: ReactNode, sectionId: string): ReactNode {
  const walk = (node: ReactNode, keyBase: string): ReactNode[] => {
    if (typeof node === "string") {
      const out: ReactNode[] = [];
      let last = 0;
      let i = 0;
      for (const m of node.matchAll(SRC_CLUSTER_RE)) {
        // 源标记之间的普通文本段:裸 URL 也链化(课件正文常直接甩地址,不链化
        // 长链会被容器右缘切断=「链接没给全」;与答疑消息区同用一份 linkifyUrls)
        if (m.index > last) out.push(...linkifyUrls(node.slice(last, m.index), `${keyBase}-t${i}`));
        // 来源编号逐个链化为可点上标，跳转仍按真实来源 id。
        out.push(
          <sup key={`${keyBase}-sup${i++}`} className="reader-source-marker">
            原文
            {Array.from(m[1].matchAll(/\d+/g)).map((num) => (
              <a
                key={`${keyBase}-${i++}`}
                href={`#src-${num[0]}`}
                className="text-primary outline-none decoration-dotted underline-offset-2 hover:underline"
                title="查看对应的原文摘录"
                aria-label={`查看第 ${num[0]} 条原文摘录`}
                onClick={(e) => jumpToSource(num[0], sectionId, e)}
              >
                {`[${num[0]}]`}
              </a>
            ))}
          </sup>,
        );
        last = m.index + m[0].length;
      }
      if (last < node.length) out.push(...linkifyUrls(node.slice(last), `${keyBase}-tend`));
      return out;
    }
    // 容器(strong/em/code…)递归:源标记偶尔嵌在强调里
    const el = node as ReactElement<{ children?: ReactNode }>;
    if (isValidElement(node) && el.props.children != null) {
      return [
        cloneElement(
          el,
          el.props,
          ...Children.toArray(el.props.children).flatMap((c, j) => walk(c, `${keyBase}-${j}`)),
        ),
      ];
    }
    return [node];
  };
  return <>{Children.toArray(children).flatMap((c, j) => walk(c, `s${j}`))}</>;
}

/** p/callout 共用:markdown 渲染 + 源标记链化 */
function sourceMdComponents(sectionId: string) {
  return {
    p: ({ children }: { children?: ReactNode }) => <p>{linkifySources(children, sectionId)}</p>,
    li: ({ children }: { children?: ReactNode }) => <li>{linkifySources(children, sectionId)}</li>,
  };
}

/** v2 块渲染:节内块按序即版式(P6 书页形态)。quiz 内嵌复述卡,闪卡点按翻面+自评。 */
export function Blocks({
  blocks,
  courseId,
  sectionId,
  onAskTutor,
}: {
  blocks: Block[];
  courseId: string;
  sectionId: string;
  onAskTutor?: (payload: CheckpointAskPayload) => void;
}) {
  let fcCount = 0;
  return (
    <div className="reader-blocks">
      {blocks.map((b, i) => {
        // 闪卡块 id 渲染期合成:<节id>-fc<序>,与后端 flash_lookup 同约定(M4)
        const blockId = b.type === "flashcards" ? `${sectionId}-fc${fcCount++}` : undefined;
        return (
          <BlockView
            key={i}
            block={b}
            courseId={courseId}
            sectionId={sectionId}
            blockId={blockId}
            onAskTutor={onAskTutor}
          />
        );
      })}
    </div>
  );
}

function BlockView({
  block,
  courseId,
  sectionId,
  blockId,
  onAskTutor,
}: {
  block: Block;
  courseId: string;
  sectionId: string;
  blockId?: string;
  onAskTutor?: (payload: CheckpointAskPayload) => void;
}) {
  switch (block.type) {
    case "p":
      // 正文保持 18px / 1.9；长文左对齐，并保留来源链接与中西文间距。
      return (
        <div className="reader-paragraph">
          <Markdown components={sourceMdComponents(sectionId)}>{normalizeBold(block.text)}</Markdown>
        </div>
      );
    case "diagram":
      return <MermaidDiagram code={block.code} caption={block.caption} />;
    case "code":
      return (
        <figure className="reader-code">
          <div className="reader-code-heading">
            <Badge variant="secondary" className="font-mono text-[13px]">
              {block.language}
            </Badge>
          </div>
          <pre>
            <code>{block.code}</code>
          </pre>
          {block.caption && (
            <figcaption>
              {block.caption}
            </figcaption>
          )}
        </figure>
      );
    case "table":
      return (
        <figure>
          <div className="reader-table-scroll">
            <table className="reader-table">
              <thead>
                <tr className="bg-secondary/60">
                  {block.header.map((h, i) => (
                    <th key={i} className="border-b border-border px-3 py-2 text-left font-medium">
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {block.rows.map((row, i) => (
                  <tr key={i} className="border-b border-border/60 last:border-b-0">
                    {row.map((cell, j) => (
                      <td key={j} className="px-3 py-2 align-top">
                        {cell}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {block.caption && (
            <figcaption className="reader-table-caption">{block.caption}</figcaption>
          )}
        </figure>
      );
    case "callout": {
      const cfg = {
        tip: { icon: Lightbulb, ink: "text-primary", label: "要点" },
        warn: {
          icon: AlertTriangle,
          ink: "text-[color:var(--warn-ink)]",
          label: "注意",
        },
        note: { icon: Info, ink: "text-primary", label: "注" },
      }[block.kind];
      const Icon = cfg.icon;
      return (
        <div className="reader-callout" data-kind={block.kind}>
          <Icon size={16} className={cn("mt-1.5 shrink-0", cfg.ink)} />
          <div>
            <strong className="mr-2">{cfg.label}：</strong>
            {linkifySources(block.text, sectionId)}
          </div>
        </div>
      );
    }
    case "quiz":
      return <QuizCard block={block} courseId={courseId} onAskTutor={onAskTutor} />;
    case "flashcards":
      return <FlashCards cards={block.cards} courseId={courseId} blockId={blockId ?? ""} />;
  }
}

/** mermaid 示意图:动态加载(不进主包);渲染失败降级为代码块(P6 验收要求) */
function MermaidDiagram({ code, caption }: { code: string; caption: string | null }) {
  const [svg, setSvg] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let alive = true;
    // Mermaid 按 id 查找并删除旧 SVG；每次 effect 独享 id，避免 StrictMode
    // 重跑或 code 变化时，旧请求清理 React 已插入的新图。
    const renderId = `mmd-${crypto.randomUUID()}`;
    setSvg(null);
    setFailed(false);
    (async () => {
      try {
        const m = (await import("mermaid")).default;
        if (!alive) return;
        m.initialize({ startOnLoad: false, securityLevel: "strict", theme: "neutral", suppressErrorRendering: true });
        const { svg: out } = await m.render(renderId, code);
        if (alive) setSvg(out);
      } catch {
        if (alive) setFailed(true);
      } finally {
        // 只清理本次 Mermaid 临时容器，成图 SVG 归 React 持有。
        document.getElementById(`d${renderId}`)?.remove();
      }
    })();
    return () => {
      alive = false;
    };
  }, [code]);

  return (
    <figure className="reader-diagram">
      {failed ? (
        <pre className="overflow-x-auto p-4 font-mono text-[13px] leading-6 text-muted-foreground">
          <code>{code}</code>
        </pre>
      ) : svg ? (
        <div
          className="anim-rise flex justify-center p-4 [&_svg]:max-w-full"
          dangerouslySetInnerHTML={{ __html: svg }}
        />
      ) : (
        <div className="flex h-32 items-center justify-center text-sm text-muted-foreground">示意图渲染中…</div>
      )}
      {caption && (
        <figcaption>
          {caption}
        </figcaption>
      )}
    </figure>
  );
}

/** 内嵌复述检查点:复用 /grade 全链(批改→落库→排下次复习),通过就地打勾 */
function QuizCard({
  block,
  courseId,
  onAskTutor,
}: {
  block: Extract<Block, { type: "quiz" }>;
  courseId: string;
  onAskTutor?: (payload: CheckpointAskPayload) => void;
}) {
  const [open, setOpen] = useState(false);
  const [passedResult, setPassedResult] = useState<{
    score: number;
    comment: string;
    precise?: string;
    answer: string;
  } | null>(null);
  // 上次复述的错因(T2):回查拿到就在未过态显示「上次漏了」,复习回测先看旧缺口
  const [lastGaps, setLastGaps] = useState<string[]>([]);
  const passed = passedResult !== null;

  // 结果回查(P7):挂载时查最近一次批改——刷新/隔天再来看,通过态不丢
  useEffect(() => {
    void fetch(
      `/api/v1/grade/last?course_id=${encodeURIComponent(courseId)}&page_id=${encodeURIComponent(block.id)}`,
    )
      .then((r) => r.json())
      .then((d: { found: boolean; verdict?: string; score?: number; comment?: string; precise?: string; answer?: string; gaps?: string[] }) => {
        if (d.found && d.verdict === "pass" && d.score !== undefined) {
          setPassedResult({
            score: d.score,
            comment: d.comment ?? "",
            precise: d.precise ?? undefined,
            answer: d.answer ?? "",
          });
        }
        if (d.found && Array.isArray(d.gaps)) {
          setLastGaps(d.gaps.filter((g) => typeof g === "string" && g.trim() !== ""));
        }
      })
      .catch(() => {});
  }, [block.id, courseId]);
  return (
    <div className="reader-checkpoint" data-passed={passed}>
      <h3 className="reader-checkpoint-heading"><MessageSquareText size={20} aria-hidden="true" />试着说说你学到了什么</h3>
      <p className="reader-checkpoint-question">{block.question}</p>
      {block.hint && <p className="reader-checkpoint-hint">提示: {block.hint}</p>}
      {!passed && lastGaps.length > 0 && (
        <div className="mt-2 rounded-[10px] border border-[color:var(--warn-line)] bg-[color:var(--warn-bg)] px-3 py-2 text-[13px] leading-6">
          <p className="font-medium text-[color:var(--warn-ink)]">上次还没提到：</p>
          <ul className="space-y-0.5">
            {lastGaps.map((g, i) => (
              <li key={i} className="break-words text-foreground/80">· {g}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="reader-checkpoint-actions">
        {passed ? (
          <span className="anim-pop inline-flex items-center gap-1.5 text-sm text-success">
            <CheckCircle2 size={15} /> 已通过 · {passedResult.score} 分
          </span>
        ) : (
          <Button size="sm" onClick={() => setOpen(true)}>
            开始回答
          </Button>
        )}
      </div>
      {passedResult && (
        <div className="reader-checkpoint-result">
          <p>
            <span className="font-medium text-foreground/80">我的回答:</span>
            <span className="text-muted-foreground">{passedResult.answer}</span>
          </p>
          {passedResult.precise && (
            <p>
              <span className="font-medium text-foreground/80">参考说法：</span>
              <span className="text-muted-foreground">{passedResult.precise}</span>
            </p>
          )}
        </div>
      )}
      <AnimatePresence>
        {open && (
          <CheckpointOverlay
            question={block.question}
            hint={block.hint}
            courseId={courseId}
            pageId={block.id}
            onPass={(r) => {
              setPassedResult({
                score: r.score,
                comment: r.comment,
                precise: r.precise,
                answer: r.answer,
              });
              setOpen(false);
            }}
            onClose={() => setOpen(false)}
          onAskTutor={(answer, verdict, gaps) => {
            setOpen(false);
            onAskTutor?.({
              question: block.question,
              pass_rule: block.pass_rule,
              answer,
              verdict,
              // 弹层本次批改的错因优先;没批过(「没懂」直问)回落到回查到的历史错因
              gaps: gaps && gaps.length > 0 ? gaps : lastGaps,
            });
          }}
          />
        )}
      </AnimatePresence>
    </div>
  );
}

/** 闪卡:点按翻面;翻后自评「记得/忘了」→ /flash/report,与检查点同一套间隔排期(M4) */
function FlashCards({
  cards,
  courseId,
  blockId,
}: {
  cards: { front: string; back: string }[];
  courseId: string;
  blockId: string;
}) {
  const [flipped, setFlipped] = useState<Set<number>>(new Set());
  const [reported, setReported] = useState<Map<number, boolean>>(new Map());
  const toggle = (i: number) =>
    setFlipped((s) => {
      const n = new Set(s);
      if (n.has(i)) n.delete(i);
      else n.add(i);
      return n;
    });
  const report = (i: number, remembered: boolean) => {
    setReported((m) => new Map(m).set(i, remembered));
    void fetch("/api/v1/flash/report", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ course_id: courseId, block_id: blockId, remembered }),
    }).catch(() => {});
  };
  return (
    <div className="reader-flashcards">
      {cards.map((c, i) => {
        const isFlipped = flipped.has(i);
        const verdict = reported.get(i);
        return (
          <div key={i} className="reader-flashcard">
            <button
              type="button"
              onClick={() => toggle(i)}
              className="reader-flashcard-flip"
              aria-label={isFlipped ? `${c.back}。返回问题` : `${c.front}。查看答案`}
            >
              {/* 正反两面网格同格堆叠(容器高度=较高面),内层 preserve-3d 旋转翻面 */}
              <div
                className={cn(
                  "grid transition-transform duration-(--dur-med) ease-out transform-3d motion-reduce:transition-none",
                  isFlipped && "rotate-y-180",
                )}
              >
                <div className="[grid-area:1/1] backface-hidden" aria-hidden={isFlipped}>
                  <p className="reader-flashcard-label"><Layers size={15} aria-hidden="true" /> 先想一想</p>
                  <p className="reader-flashcard-text">{c.front}</p>
                  {!verdict && (
                    <span className="mt-2 inline-flex items-center gap-1 text-[13px] text-muted-foreground">
                      <RotateCw size={11} /> 点击查看答案
                    </span>
                  )}
                </div>
                <div className="[grid-area:1/1] backface-hidden rotate-y-180" aria-hidden={!isFlipped}>
                  <p className="reader-flashcard-label text-primary"><Layers size={15} aria-hidden="true" /> 参考答案</p>
                  <p className="reader-flashcard-text">{c.back}</p>
                </div>
              </div>
            </button>
            {isFlipped &&
              (verdict === undefined ? (
                <div className="anim-rise mt-2.5 flex gap-2">
                  <Button size="sm" variant="secondary" onClick={() => report(i, true)}>
                    记得了
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => report(i, false)}>
                    忘了
                  </Button>
                </div>
              ) : (
                <p className="anim-rise mt-2.5 text-[13px] text-muted-foreground">
                  {verdict ? "✓ 已记录，之后会安排复习" : "↺ 已记录，明天再复习这张卡"}
                </p>
              ))}
          </div>
        );
      })}
    </div>
  );
}
