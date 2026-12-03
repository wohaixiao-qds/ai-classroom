import type { components } from "../../types/api.gen";

type View = components["schemas"]["OutlineCandidateView"];
type Node = components["schemas"]["OutlineNode"];

export function SystemOutline({ view }: { view: View }) {
  const outline = view.outline;
  const nodes = new Map(outline?.nodes.map((node) => [node.id, node]) ?? []);
  const name = (id: string) => nodes.get(id)?.title ?? id;

  function chapter(node: Node, position?: number) {
    const sources = view.sources.filter((source) => node.source_ids.includes(String(source.entry_id)));
    return <li key={node.id} className="min-w-0">
      <details className="rounded-xl border border-border bg-background">
        <summary className="min-h-12 cursor-pointer px-4 py-3 text-sm font-medium leading-relaxed">
          {position !== undefined && <span className="mr-2 text-muted-foreground">{position + 1}.</span>}
          {node.title}<span className="ml-2 text-xs font-normal text-muted-foreground">{node.role === "group" ? "篇章分组" : "课程规划 · 正文尚未生成"}</span>
        </summary>
        <div className="space-y-4 border-t border-border px-4 py-4 text-sm leading-7 [overflow-wrap:anywhere]">
          <p><strong>本节学什么：</strong>{node.goal}</p>
          <p><strong>为什么这样安排：</strong>{node.why}</p>
          <p><strong>先修课程：</strong>{node.prerequisite_ids.map(name).join("；") || "无课程先修"}</p>
          {node.prerequisites.length > 0 && <p><strong>所需基础：</strong>{node.prerequisites.map((p) => `${p.name}（${p.status === "confirmed" ? "已确认" : "尚未确认"}：${p.reason}）`).join("；")}</p>}
          <div><p><strong>本节范围：</strong>{node.scope.included.join("；")}</p><p className="text-muted-foreground">不在本节展开：{node.scope.excluded?.join("；") || "未额外排除"}</p></div>
          <dl className="space-y-3">{(["concepts", "methods", "experiences"] as const).map((key) => <div key={key}>
            <dt className="font-medium">{{ concepts: "概念安排", methods: "实施方法", experiences: "公开经验" }[key]}</dt>
            <dd>{node[key].plan}{node[key].delegated_to.length > 0 && <p className="text-muted-foreground">关联章节：{node[key].delegated_to.map(name).join("；")}</p>}</dd>
          </div>)}</dl>
          <div><p className="font-medium">学习操作与检查方式</p><ul className="list-disc space-y-1 pl-5">{node.operations.map((operation) => <li key={operation.id}>{operation.action}；可观察表现：{operation.evidence_of_mastery}</li>)}</ul><ul className="mt-2 list-disc pl-5">{node.pass_criteria.map((criterion) => <li key={criterion.id}>{criterion.description}{criterion.required ? "" : "（可选）"}</li>)}</ul></div>
          <p><strong>适用条件：</strong>{node.applicability.conditions.join("；") || "见整体定位"}</p>
          <p><strong>限制与未知：</strong>{[...(node.applicability.limitations ?? []), ...node.known_gaps].join("；") || "本节点未额外登记，以来源与独立审查为准"}</p>
          <details><summary className="min-h-11 cursor-pointer font-medium">研究依据与真实来源（{sources.length} 条）</summary><div className="space-y-3">{sources.map((source) => <div key={String(source.entry_id)} className="rounded-lg bg-muted/30 p-3">
            <p>{String(source.statement)}</p><p className="text-muted-foreground">{String(source.applicability)}</p>
            {Array.isArray(source.evidence) && source.evidence.map((value, index) => {
              const evidence = value as Record<string, unknown>;
              return <details key={index} className="mt-2"><summary className="min-h-11 cursor-pointer text-primary">原文窗口 · {String(evidence.url)}</summary><a className="underline" href={String(evidence.url)} target="_blank" rel="noreferrer">打开公开来源</a><blockquote className="mt-2 whitespace-pre-wrap border-l-2 border-border pl-3">{String(evidence.text)}</blockquote><p className="text-xs text-muted-foreground">字符 {String(evidence.start)}–{String(evidence.end)} · 来源 SHA-256 {String(evidence.sha256)}</p></details>;
            })}
          </div>)}</div></details>
          <details><summary className="min-h-11 cursor-pointer text-muted-foreground">目标关联与节点身份</summary><p>节点 {node.id}；深度 {node.depth}</p><p>{node.requirement_ids.join("；")}</p><p>这些是大纲输入，单课契约映射尚未开放；不表示学习者已掌握。</p></details>
        </div>
      </details>
    </li>;
  }

  return <section aria-label="学习大纲候选" className="min-w-0 space-y-4 rounded-xl border border-primary/30 bg-primary/5 p-4 sm:p-5">
    <div className="space-y-2"><p className="text-xs font-medium tracking-wide text-primary">系统课程 · 学习大纲</p><h4 className="text-lg font-semibold">{outline?.title ?? "正在准备学习目录"}</h4><p role="status" className="text-sm text-muted-foreground">{view.status_text}</p></div>
    {outline ? <>
      <details className="text-sm leading-7"><summary className="min-h-11 cursor-pointer font-medium">编排说明与整体范围</summary><p className="whitespace-pre-wrap">{outline.overview}</p></details>
      <p className="text-sm text-muted-foreground">{outline.reading_order.length} 节 · 按学习顺序展开查看。目录保存、独立审查通过和用户确认分别记录。</p>
      <ol className="space-y-3">{outline.reading_order.map((id, index) => {
        const node = nodes.get(id);
        if (!node) return null;
        const parent = node.parent_id ? nodes.get(node.parent_id) : null;
        const previous = index > 0 ? nodes.get(outline.reading_order[index - 1]) : null;
        return <li key={id} className="min-w-0 space-y-2">{parent && previous?.parent_id !== parent.id && <ol className="pt-3">{chapter(parent)}</ol>}<ol className={parent ? "border-l-2 border-primary/20 pl-3 sm:pl-5" : ""}>{chapter(node, index)}</ol></li>;
      })}</ol>
      <p className="text-sm leading-7">版本与条件：{outline.version_conditions.join("；")}</p>
      {outline.known_gaps.length > 0 && <p className="text-sm text-warning">已知缺口：{outline.known_gaps.join("；")}</p>}
      <p className="text-sm text-muted-foreground">用户尚未确认 · 正文尚未生成。单课契约映射及确认入口将在后续切片开放。</p>
    </> : <p className="text-sm text-muted-foreground">尚无已保存目录；真实候选保存后会在此显示。刷新、展开与轮询只读取现有成果。</p>}
    {view.findings.length > 0 && <div className="space-y-2"><h5 className="text-sm font-medium">需修订的具体问题</h5>{view.findings.map((finding, index) => <details key={String(finding.issue_id ?? index)} className="rounded-lg border border-warning/30 p-3 text-sm leading-7">
      <summary className="cursor-pointer font-medium">{finding.node_id ? name(String(finding.node_id)) : "整体目标"} · {String(finding.field)} · {finding.responsible_work_key === "curriculum_research" ? "回系统调研" : "回大纲编排"}</summary><p>原断言：{String(finding.assertion)}</p><p>缺陷：{String(finding.defect)}</p><p>需要的证据：{String(finding.evidence_target)}</p><p>修复方向：{String(finding.repair_action)}</p><p>定位：{String(finding.repair_target)}</p>
    </details>)}</div>}
    <details className="text-sm"><summary className="min-h-11 cursor-pointer text-muted-foreground">审查、返修与运行诊断</summary><div className="space-y-3 [overflow-wrap:anywhere]">
      <p>编排累计 {view.author_turns}/{view.author_turn_limit} 作者轮；独立审查 {view.review_items.length} 项。</p>
      {view.issues.map((issue, index) => <p key={index} className="text-warning">{issue}</p>)}
      {view.review_items.map((item) => <p key={item.id}>{item.id} · {item.verdict}：{item.reason}</p>)}
      {view.issue_progress.map((row, index) => <p key={index}>审查 {index + 1}：已解决 {Array.isArray(row.resolved) ? row.resolved.length : 0}；持续 {Array.isArray(row.persisted) ? row.persisted.length : 0}；新发现 {Array.isArray(row.newly_detected) ? row.newly_detected.length : 0}；复发 {Array.isArray(row.recurred) ? row.recurred.length : 0}。</p>)}
      {view.review_batches.map((row, index) => <p key={index}>请求 {index + 1}：{Array.isArray(row.requested_ids) ? row.requested_ids.join("、") : ""}；复用 {Array.isArray(row.reused_ids) ? row.reused_ids.length : 0} 项；{row.valid ? "完整" : "未完整"}。</p>)}
      {view.observations.map((row, index) => <div key={index}><p>行动：{String(row.tool)}</p><pre className="whitespace-pre-wrap text-xs">{JSON.stringify(row.action)}</pre><p>真实观察：{String(row.observation_preview)}</p></div>)}
      {(view.learning_history ?? []).map((episode, index) => <details key={index}><summary className="min-h-11 cursor-pointer">Attempt {String(episode.attempt_id).slice(0, 8)} · {episode.status === "not_needed" ? "成功轨迹归档" : "复盘候选教训"}</summary><p>业务结果：{String(episode.business_outcome)}；归档不改变验收结论。</p><p>{Array.isArray(episode.facts) ? episode.facts.join("；") : ""}</p><p>待验证原因：{Array.isArray(episode.hypotheses) ? episode.hypotheses.join("；") || "未新增归因" : "未新增归因"}</p><p>候选教训：{Array.isArray(episode.lesson_ids) ? episode.lesson_ids.join("；") || "无" : "无"}</p></details>)}
      <p className="text-xs">候选 {view.candidate_hash ?? "尚未交付"}<br />目录 {view.outline_hash}<br />接受报告 {view.research_candidate_hash}</p>
    </div></details>
  </section>;
}
