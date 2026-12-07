import { ArrowLeft, ArrowRight, ArrowUpRight, ChevronDown } from "lucide-react";
import { useCallback, useRef, useState, type ReactNode } from "react";
import { useFocusWorkspace } from "../../components/FocusWorkspace";
import { Button } from "../../components/ui/button";
import type { components } from "../../types/api.gen";
import { OutlineCourse } from "./OutlineCourse";
import { OutlineRerun } from "./OutlineRerun";
import { harnessStatusLabel } from "./harnessStatus";
import { outlineMetadataLabel, outlineMetadataText } from "./outlineText";

type View = components["schemas"]["OutlineCandidateView"];
type Node = components["schemas"]["OutlineNode"];
type ContractMapping = components["schemas"]["SystemOutlineContractMappingView"];
type TaskDetail = components["schemas"]["HarnessTaskDetail"];

function OutlineDisclosure({ title, children, className = "" }: { title: string; children: ReactNode; className?: string }) {
  const { active, enter } = useFocusWorkspace();
  const details = useRef<HTMLDetailsElement>(null);
  const focused = active?.id === "outline";
  return <>
    <button type="button" hidden={focused} className="studio-outline-entry" onClick={(event) => {
      if (details.current) details.current.open = true;
      enter("outline", title, event.currentTarget);
    }}>{title}<ArrowUpRight size={15} aria-hidden="true" /></button>
    <details ref={details} hidden={!focused} className={className}><summary className="min-h-11 cursor-pointer content-center font-medium">{title}</summary>{children}</details>
  </>;
}

export function SystemOutline({ view, contractMapping, decisionStatus }: {
  view: View;
  contractMapping?: ContractMapping | null;
  decisionStatus?: "ready" | "confirmed" | "rejected";
}) {
  const outline = view.outline;
  const { active, enter } = useFocusWorkspace();
  const overview = active === null;
  const [selected, setSelected] = useState<string | null>(null);
  const [courseProgress, setCourseProgress] = useState<{ parentTaskId: string; child: TaskDetail } | null>(null);
  const onChildRead = useCallback((parentTaskId: string, child: TaskDetail) => {
    setCourseProgress({ parentTaskId, child });
  }, []);
  const firstChild = courseProgress?.parentTaskId === contractMapping?.task_id ? courseProgress?.child : null;
  const reading = active?.id === "outline" && Boolean(outline?.nodes.some((node) => node.id === selected && node.title === active.title));
  const nodes = new Map(outline?.nodes.map((node) => [node.id, node]) ?? []);
  const courses = outline?.reading_order.map((id) => nodes.get(id)).filter((node): node is Node => node?.role === "course") ?? [];
  const previewIds = new Set(courses.slice(0, 3).map((node) => node.id));
  const name = (id: string) => nodes.get(id)?.title ?? id;
  const position = courses.findIndex((node) => node.id === selected);
  function openNode(node: Node, trigger?: HTMLElement) {
    setSelected(node.id);
    enter("outline", node.title, trigger);
  }

  function chapter(node: Node, position?: number) {
    const sources = view.sources.filter((source) => node.source_ids.includes(String(source.entry_id)));
    const mapped = contractMapping?.contracts?.find((item) => item.node_id === node.id);
    const contract = mapped?.contract;
    const generationStatus = node.id === courses[0]?.id && firstChild
      ? firstChild.preview ? "正文候选已生成 · 可只读预览" : `正文生成 · ${harnessStatusLabel(firstChild.task.status)}`
      : "课程规划 · 正文尚未生成";
    return <li key={node.id} className="min-w-0">
      <details open={reading && selected === node.id} className={node.role === "group" ? "studio-outline-group" : "studio-outline-row"}>
        <summary onClick={(event) => { event.preventDefault(); openNode(node, event.currentTarget); }}>
          {position !== undefined && <span className="studio-outline-number">{position + 1}</span>}
          <span className="min-w-0"><strong>{node.title}</strong>{node.role !== "group" && <small hidden={overview}>{generationStatus}</small>}</span>{overview ? <ArrowUpRight size={15} aria-hidden="true" /> : <ChevronDown size={15} aria-hidden="true" />}
        </summary>
        <div className="studio-outline-content space-y-4 text-sm leading-7 [overflow-wrap:anywhere]">
          <p><strong>本节学什么：</strong>{node.goal}</p>
          <p><strong>为什么这样安排：</strong>{node.why}</p>
          <p><strong>先修课程：</strong>{node.prerequisite_ids.map(name).join("；") || "无课程先修"}</p>
          {node.prerequisites.length > 0 && <p><strong>所需基础：</strong>{node.prerequisites.map((p) => `${p.name}（${p.status === "confirmed" ? "已确认" : "尚未确认"}：${outlineMetadataText(p.reason)}）`).join("；")}</p>}
          <div><p><strong>本节范围：</strong>{node.scope.included.map(outlineMetadataText).join("；")}</p><p className="text-muted-foreground">不在本节展开：{node.scope.excluded?.map(outlineMetadataText).join("；") || "未额外排除"}</p></div>
          <dl className="space-y-3">{(["concepts", "methods", "experiences"] as const).map((key) => <div key={key}>
            <dt className="font-medium">{{ concepts: "概念安排", methods: "实施方法", experiences: "公开经验" }[key]}</dt>
            <dd>{outlineMetadataText(node[key].plan)}{node[key].delegated_to.length > 0 && <p className="text-muted-foreground">关联章节：{node[key].delegated_to.map(name).join("；")}</p>}</dd>
          </div>)}</dl>
          <div><p className="font-medium">学习操作与检查方式</p><ul className="list-disc space-y-1 pl-5">{node.operations.map((operation) => <li key={operation.id}>{operation.action}；可观察表现：{operation.evidence_of_mastery}</li>)}</ul><ul className="mt-2 list-disc pl-5">{node.pass_criteria.map((criterion) => <li key={criterion.id}>{criterion.description}{criterion.required ? "" : "（可选）"}</li>)}</ul></div>
          <p><strong>适用条件：</strong>{node.applicability.conditions.map(outlineMetadataText).join("；") || "见整体定位"}</p>
          <p><strong>限制与未知：</strong>{[...(node.applicability.limitations ?? []), ...node.known_gaps].map(outlineMetadataText).join("；") || "本节点未额外登记，以来源与独立审查为准"}</p>
          <details><summary className="min-h-11 cursor-pointer font-medium">研究依据与真实来源（{sources.length} 条）</summary><div className="space-y-3">{sources.map((source) => <div key={String(source.entry_id)} className="rounded-lg bg-muted/30 p-3">
            <p>{String(source.statement)}</p><p className="text-muted-foreground">{outlineMetadataText(String(source.applicability))}</p>
            {Array.isArray(source.evidence) && source.evidence.map((value, index) => {
              const evidence = value as Record<string, unknown>;
              return <details key={index} className="mt-2"><summary className="min-h-11 cursor-pointer text-primary">原文窗口 · {String(evidence.url)}</summary><a className="underline" href={String(evidence.url)} target="_blank" rel="noreferrer">打开公开来源</a><blockquote className="mt-2 whitespace-pre-wrap border-y border-border py-3">{String(evidence.text)}</blockquote><p className="text-xs text-muted-foreground">字符 {String(evidence.start)}–{String(evidence.end)} · 来源 SHA-256 {String(evidence.sha256)}</p></details>;
            })}
          </div>)}</div></details>
          <details><summary className="min-h-11 cursor-pointer text-muted-foreground">目标关联与节点身份</summary><p>节点 {node.id}；深度 {node.depth}</p><p>{node.requirement_ids.join("；")}</p><p>这些是大纲输入；不表示学习者已掌握。</p></details>
          {node.id === courses[0]?.id && decisionStatus === "confirmed" && contractMapping?.task_id && <OutlineCourse taskId={contractMapping.task_id} onChildRead={onChildRead} />}
          {node.role === "course" && <details className="rounded-lg border border-border p-3">
            <summary className="min-h-11 cursor-pointer font-medium">将交给单课的学习要求</summary>
            <div className="space-y-3 pt-2">
              <p role="status" className="text-sm text-muted-foreground">
                {contract ? "已按现有学习契约结构生成草案；尚未确认，也不表示已掌握。"
                  : mapped?.field_errors?.join("；") || contractMapping?.status_text || "映射尚未就绪。"}
              </p>
              {contract && <>
                <p><strong>学习目标：</strong>{contract.goal}</p>
                <div><p><strong>范围：</strong>{contract.scope.included.map(outlineMetadataText).join("；")}</p>
                  <p className="text-muted-foreground">不包含：{contract.scope.excluded?.map(outlineMetadataText).join("；") || "未额外排除"}</p></div>
                <div><p className="font-medium">操作与验收</p>
                  <ul className="list-disc space-y-1 pl-5">{contract.operations.map((item) =>
                    <li key={item.id}>{item.action}；可观察表现：{item.evidence_of_mastery}</li>)}</ul>
                  <ul className="list-disc space-y-1 pl-5">{contract.pass_criteria.map((item) =>
                    <li key={item.id}>{item.description}{item.required ? "" : "（可选）"}</li>)}</ul></div>
                <div><p className="font-medium">先修与基础状态</p>
                  <p>{mapped.provenance.prerequisite_course_ids.map(name).join("；") || "无课程先修"}</p>
                  {(contract.prerequisites ?? []).map((item, index) => <p key={`${item.name}-${index}`}>
                    {item.name}（{item.status === "confirmed" ? "已确认" : "尚未确认"}：{outlineMetadataText(item.reason)}）</p>)}</div>
                <div><p className="font-medium">所需证据</p>
                  <ul className="list-disc space-y-1 pl-5">{contract.evidence_requirements.map((item) =>
                    <li key={item.id}>{item.description}{item.required ? "（必需）" : "（可选）"}
                      {(item.source_types ?? []).length > 0 && <span className="text-muted-foreground"> · 来源类型：{(item.source_types ?? []).map(outlineMetadataLabel).join("、")}</span>}
                      {(item.evidence_ids ?? []).length > 0 && <span className="text-muted-foreground"> · 证据：{(item.evidence_ids ?? []).join("、")}</span>}</li>)}</ul></div>
                <div><p><strong>适用条件：</strong>{contract.applicability.conditions.map(outlineMetadataText).join("；")}</p>
                  <p><strong>限制与未知：</strong>{(contract.applicability.limitations ?? []).map(outlineMetadataText).join("；") || "未登记额外限制"}</p></div>
                <details className="text-xs text-muted-foreground">
                  <summary className="min-h-11 cursor-pointer">目标关联与版本来源</summary>
                  <p>父节点：{mapped.provenance.parent_id ?? "无"}</p>
                  <p>整体目标/节点目标ID：{mapped.provenance.requirement_ids.join("；")}</p>
                  <p>操作ID：{mapped.provenance.operation_ids.join("；")}</p>
                  <p>验收ID：{mapped.provenance.pass_criterion_ids.join("；")}</p>
                  <p>证据要求ID：{mapped.provenance.evidence_requirement_ids.join("；")}</p>
                  <p>研究来源ID：{mapped.provenance.source_ids.join("；")}</p>
                  <p>Task / Revision：{mapped.provenance.task_id} / {mapped.provenance.revision_id}</p>
                  <p>定位 / 调研报告 / 大纲 / 编排候选 / 审查报告：
                    {mapped.provenance.intent_hash} / {mapped.provenance.research_report_hash} / {mapped.provenance.outline_hash} / {mapped.provenance.compose_candidate_hash} / {mapped.provenance.review_candidate_hash}</p>
                  <p>映射规则 {mapped.provenance.mapping_rules_version} · {mapped.provenance.mapping_rules_hash}</p>
                  <p>契约草案hash：{mapped.contract_hash ?? "未生成"}</p>
                </details>
              </>}
              {mapped?.field_errors?.map((error) => <p key={error} role="alert" className="text-sm text-destructive">{error}</p>)}
            </div>
          </details>}
        </div>
      </details>
    </li>;
  }

  return <section aria-label="学习大纲候选" className="studio-system-outline min-w-0 space-y-4" data-reading={reading || undefined} data-overview={overview || undefined}>
    <div hidden={reading} className="space-y-2"><h3 className="text-xl font-semibold">{outline?.title ?? "正在准备学习目录"}</h3><p role="status" className="text-sm text-muted-foreground">{decisionStatus === "confirmed" ? "用户已确认此版本 · 单课契约草案可读" : decisionStatus === "rejected" ? "用户已拒绝旧版本 · 等待具名返修与重新审查" : contractMapping?.status === "complete" ? "目录独立审查通过 · 单课契约草案已生成 · 等待用户审阅" : view.status_text}</p></div>
    {outline ? <>
      {reading && <nav aria-label="课程阅读导航" className="studio-focus-course-nav">
        <Button type="button" variant="ghost" onClick={() => { setSelected(null); enter("outline", "学习大纲与进度"); }}>查看全部目录</Button>
        {position >= 0 && <div className="flex flex-wrap items-center gap-2"><span className="text-sm text-muted-foreground">第 {position + 1} / {courses.length} 课</span>
          <Button type="button" variant="outline" disabled={position === 0} onClick={() => { const node = courses[position - 1]; if (node) openNode(node); }}><ArrowLeft size={16} aria-hidden="true" />上一课</Button>
          <Button type="button" variant="outline" disabled={position === courses.length - 1} onClick={() => { const node = courses[position + 1]; if (node) openNode(node); }}>下一课<ArrowRight size={16} aria-hidden="true" /></Button>
        </div>}
      </nav>}
      <div hidden={overview || reading}><OutlineDisclosure title="编排说明与整体范围" className="text-sm leading-7"><p className="whitespace-pre-wrap">{outline.overview}</p></OutlineDisclosure></div>
      <p hidden={overview || reading} className="text-sm text-muted-foreground">{courses.length} 课 · 点击课程通栏阅读目标、范围与学习要求。</p>
      <ol className="studio-outline-list">{outline.reading_order.map((id, index) => {
        const node = nodes.get(id);
        if (!node) return null;
        const parent = node.parent_id ? nodes.get(node.parent_id) : null;
        const previous = index > 0 ? nodes.get(outline.reading_order[index - 1]) : null;
        const startsGroup = parent && previous?.parent_id !== parent.id;
        return <li key={id} className="min-w-0" hidden={overview ? !previewIds.has(id) : reading && id !== selected && !(startsGroup && parent.id === selected)}>{startsGroup && <ol className="studio-outline-group-list" hidden={overview || (reading && parent.id !== selected)}>{chapter(parent)}</ol>}<ol hidden={reading && parent?.id === selected}>{chapter(node, node.role === "course" ? courses.findIndex((course) => course.id === node.id) : undefined)}</ol></li>;
      })}</ol>
      <div hidden={overview || reading}><OutlineDisclosure title="版本条件与已知缺口" className="text-sm leading-7">
        <p>版本与条件：{outline.version_conditions.map(outlineMetadataText).join("；")}</p>
        {outline.known_gaps.length > 0 && <p className="text-warning">已知缺口：{outline.known_gaps.map(outlineMetadataText).join("；")}</p>}
      </OutlineDisclosure></div>
      <p hidden={overview || reading} className="text-sm text-muted-foreground">{decisionStatus === "confirmed" ? "用户已确认此版本" : decisionStatus === "rejected" ? "旧版本已拒绝，修订版须重新审查和确认" : "用户尚未确认"} · 正文状态见各课生成进度。大纲确认不会自动创建课程或写入学习记录。</p>
      {decisionStatus === "confirmed" && contractMapping?.task_id && <div hidden={overview || reading}><OutlineRerun key={contractMapping.task_id} taskId={contractMapping.task_id} /></div>}
    </> : <p className="text-sm text-muted-foreground">尚无已保存目录；真实候选保存后会在此显示。刷新、展开与轮询只读取现有成果。</p>}
    <Button hidden={!overview} type="button" variant="ghost" className="studio-outline-all" onClick={(event) => { setSelected(null); enter("outline", "学习大纲与进度", event.currentTarget); }}>{outline ? `查看完整目录 · 共 ${courses.length} 课` : "编排与运行详情"}<ArrowUpRight size={16} aria-hidden="true" /></Button>
    {(view.findings.length > 0 || view.issues.length > 0) && <button hidden={!overview} type="button" className="studio-outline-entry text-warning" onClick={(event) => { setSelected(null); enter("outline", "学习大纲与进度", event.currentTarget); }}>有 {view.findings.length} 项需修订问题{view.issues.length > 0 ? ` · ${view.issues.length} 条运行提示` : ""}<ArrowUpRight size={15} aria-hidden="true" /></button>}
    {view.findings.length > 0 && <div hidden={overview || reading} className="space-y-2"><h5 className="text-sm font-medium">需修订的具体问题</h5>{view.findings.map((finding, index) => <OutlineDisclosure key={String(finding.issue_id ?? index)} title={`${finding.node_id ? name(String(finding.node_id)) : "整体目标"} · ${String(finding.field)} · ${finding.responsible_work_key === "curriculum_research" ? "回系统调研" : "回大纲编排"}`} className="rounded-lg border border-warning/30 p-3 text-sm leading-7">
      <p>原断言：{String(finding.assertion)}</p><p>缺陷：{String(finding.defect)}</p><p>需要的证据：{String(finding.evidence_target)}</p><p>修复方向：{String(finding.repair_action)}</p><p>定位：{String(finding.repair_target)}</p>
    </OutlineDisclosure>)}</div>}
    <div hidden={overview || reading}><OutlineDisclosure title="审查、返修与运行诊断" className="text-sm"><div className="space-y-3 [overflow-wrap:anywhere]">
      <p>编排累计 {view.author_turns}/{view.author_turn_limit} 作者轮；独立审查 {view.review_items.length} 项。</p>
      {view.issues.map((issue, index) => <p key={index} className="text-warning">{issue}</p>)}
      {view.review_items.map((item) => <p key={item.id}>{item.id} · {item.verdict}：{outlineMetadataText(item.reason)}</p>)}
      {view.issue_progress.map((row, index) => <p key={index}>审查 {index + 1}：已解决 {Array.isArray(row.resolved) ? row.resolved.length : 0}；持续 {Array.isArray(row.persisted) ? row.persisted.length : 0}；新发现 {Array.isArray(row.newly_detected) ? row.newly_detected.length : 0}；复发 {Array.isArray(row.recurred) ? row.recurred.length : 0}。</p>)}
      {view.review_batches.map((row, index) => <p key={index}>请求 {index + 1}：{Array.isArray(row.requested_ids) ? row.requested_ids.join("、") : ""}；复用 {Array.isArray(row.reused_ids) ? row.reused_ids.length : 0} 项；{row.valid ? "完整" : "未完整"}。</p>)}
      {view.observations.map((row, index) => <div key={index}><p>行动：{String(row.tool)}</p><pre className="whitespace-pre-wrap text-xs">{JSON.stringify(row.action)}</pre><p>真实观察：{String(row.observation_preview)}</p></div>)}
      {(view.learning_history ?? []).map((episode, index) => <details key={index}><summary className="min-h-11 cursor-pointer">Attempt {String(episode.attempt_id).slice(0, 8)} · {episode.status === "not_needed" ? "成功轨迹归档" : "复盘候选教训"}</summary><p>业务结果：{String(episode.business_outcome)}；归档不改变验收结论。</p><p>{Array.isArray(episode.facts) ? episode.facts.join("；") : ""}</p><p>待验证原因：{Array.isArray(episode.hypotheses) ? episode.hypotheses.join("；") || "未新增归因" : "未新增归因"}</p><p>候选教训：{Array.isArray(episode.lesson_ids) ? episode.lesson_ids.join("；") || "无" : "无"}</p></details>)}
      <p className="text-xs">候选 {view.candidate_hash ?? "尚未交付"}<br />目录 {view.outline_hash}<br />接受报告 {view.research_candidate_hash}</p>
    </div></OutlineDisclosure></div>
  </section>;
}
