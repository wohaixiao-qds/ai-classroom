import { ArrowDown, ArrowLeft, ArrowRight, ArrowUpRight, ChevronDown } from "lucide-react";
import { useCallback, useRef, useState, type ReactNode } from "react";
import { useFocusWorkspace } from "../../components/FocusWorkspace";
import { Button } from "../../components/ui/button";
import type { components } from "../../types/api.gen";
import { OutlineCourse } from "./OutlineCourse";
import { OutlineRerun } from "./OutlineRerun";
import { harnessStatusLabel } from "./harnessStatus";
import { outlineDisplayTitle, outlineFieldLabel, outlineLearnerText, outlineMetadataLabel, outlineMetadataText, outlinePrerequisiteItems } from "./outlineText";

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

export function SystemOutline({ view, contractMapping, decisionStatus, displayTitle }: {
  view: View;
  contractMapping?: ContractMapping | null;
  decisionStatus?: "ready" | "confirmed" | "rejected";
  displayTitle?: string | null;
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
    const confirmedPrerequisites = outlinePrerequisiteItems(node.prerequisites.filter((item) => item.status === "confirmed").map((item) => item.name));
    const suggestedPrerequisites = outlinePrerequisiteItems(node.prerequisites.filter((item) => item.status !== "confirmed").map((item) => item.name));
    const generationStatus = node.id === courses[0]?.id && firstChild
      ? firstChild.preview ? "课程内容已准备好 · 可先预览" : `课程内容准备中 · ${harnessStatusLabel(firstChild.task.status)}`
      : "课程内容还未开始准备";
    return <li key={node.id} className="min-w-0">
      <details open={reading && selected === node.id} className={node.role === "group" ? "studio-outline-group" : "studio-outline-row"}>
        <summary data-first-course-summary={position === 0 ? "true" : undefined} onClick={(event) => { event.preventDefault(); openNode(node, event.currentTarget); }}>
          {position !== undefined && !reading && <span className="studio-outline-number">{position + 1}</span>}
          <span className="min-w-0"><strong>{reading && position !== undefined ? `第 ${position + 1} 课` : node.title}</strong>{node.role !== "group" && <small hidden={overview && node.id !== courses[0]?.id}>{overview ? "查看课程内容与学习方式" : generationStatus}</small>}</span>{overview ? <ArrowUpRight size={15} aria-hidden="true" /> : <ChevronDown size={15} aria-hidden="true" />}
        </summary>
        <div className="studio-outline-content space-y-4 text-sm leading-7 [overflow-wrap:anywhere]">
          {node.id === courses[0]?.id && decisionStatus === "confirmed" && contractMapping?.task_id && <Button type="button" variant="outline" className="w-full justify-between" onClick={() => {
            const target = document.getElementById(`first-course-preparation-${contractMapping.task_id}`);
            target?.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "center" });
            target?.querySelector<HTMLElement>("h4")?.focus({ preventScroll: true });
          }}>下一步：查看第一课准备选项<ArrowDown size={16} aria-hidden="true" /></Button>}
          <div className="rounded-lg bg-muted/30 p-3"><p className="font-medium">本课会带你了解</p><ul className="mt-1 list-disc pl-5">{node.scope.included.map((item, index) => <li key={`${item}-${index}`}>{outlineLearnerText(item)}</li>)}</ul></div>
          <details><summary className="min-h-11 cursor-pointer font-medium">完整学习目标（含术语与公式）</summary><div className="space-y-2 pt-2"><p>{outlineMetadataText(node.goal)}</p><p className="text-sm text-muted-foreground">这是课程安排目标；学完后会用练习检查掌握情况。</p></div></details>
          {(node.prerequisite_ids.length > 0 || node.prerequisites.length > 0) && <div className="rounded-lg border border-border bg-muted/20 p-3"><p className="font-medium">开始前可以了解</p>
            {node.prerequisite_ids.length > 0 && <p className="mt-1">建议先学这些课程：{node.prerequisite_ids.map(name).join("、")}</p>}
            {confirmedPrerequisites.length > 0 && <p className="mt-1">你已确认了解：{confirmedPrerequisites.join("、")}</p>}
            {suggestedPrerequisites.length > 0 && <><p className="mt-1 text-sm text-muted-foreground">这些是学习建议，不会阻止你开始。熟悉的内容可以跳过，不熟悉的再按需补充。</p><ul className="mt-2 list-disc space-y-1 pl-5">{suggestedPrerequisites.map((item, index) => <li key={`${item}-${index}`}>{item}</li>)}</ul></>}</div>}
          <details><summary className="min-h-11 cursor-pointer font-medium">查看练习方式与掌握标准</summary><div className="space-y-3 pt-2"><div><p className="font-medium">可以这样练习</p><ul className="list-disc space-y-1 pl-5">{node.operations.map((operation) => <li key={operation.id}>{outlineLearnerText(operation.action)}<span className="block text-muted-foreground">练习后可以对照：{outlineLearnerText(operation.evidence_of_mastery)}</span></li>)}</ul></div><div><p className="font-medium">学到什么程度算掌握</p><ul className="list-disc space-y-1 pl-5">{node.pass_criteria.map((criterion) => <li key={criterion.id}>{outlineLearnerText(criterion.description)}{criterion.required ? "" : "（选做）"}</li>)}</ul></div></div></details>
          <details><summary className="min-h-11 cursor-pointer font-medium">为什么这样安排</summary><div className="space-y-3 pt-2"><details><summary className="min-h-11 cursor-pointer">课程设计说明</summary><p className="pt-2">{outlineMetadataText(node.why)}</p></details><dl className="space-y-3">{(["concepts", "methods", "experiences"] as const).map((key) => <div key={key}>
            <dt className="font-medium">{{ concepts: "要理解的概念", methods: "建议的学习方法", experiences: "可参考的实践经验" }[key]}</dt>
            <dd>{outlineMetadataText(node[key].plan)}{node[key].delegated_to.length > 0 && <p className="text-muted-foreground">相关课程：{node[key].delegated_to.map(name).join("；")}</p>}</dd>
          </div>)}</dl>
          {node.applicability.conditions.length > 0 && <div><p className="font-medium">适合哪些学习情况</p><ul className="list-disc pl-5">{node.applicability.conditions.map((item, index) => <li key={`${item}-${index}`}>{outlineLearnerText(item)}</li>)}</ul></div>}
          {((node.applicability.limitations?.length ?? 0) > 0 || node.known_gaps.length > 0 || (node.scope.excluded?.length ?? 0) > 0) && <details><summary className="min-h-11 cursor-pointer font-medium">本课不包含什么、还有什么待补充</summary>{node.scope.excluded?.length ? <div><p className="font-medium">本课暂不讲</p><ul className="list-disc pl-5">{node.scope.excluded.map((item, index) => <li key={`${item}-${index}`}>{outlineLearnerText(item)}</li>)}</ul></div> : null}{[...(node.applicability.limitations ?? []), ...node.known_gaps].length > 0 && <div><p className="mt-2 font-medium">学习前值得留意</p><ul className="list-disc pl-5">{[...(node.applicability.limitations ?? []), ...node.known_gaps].map((item, index) => <li key={`${item}-${index}`}>{outlineLearnerText(item)}</li>)}</ul></div>}</details>}
          </div></details>
          <details><summary className="min-h-11 cursor-pointer font-medium">参考资料与原文（{sources.length} 条）</summary><div className="space-y-3">{sources.map((source) => <div key={String(source.entry_id)} className="rounded-lg bg-muted/30 p-3">
            <p>{outlineMetadataText(String(source.statement))}</p><p className="text-muted-foreground">{outlineMetadataText(String(source.applicability))}</p>
            {Array.isArray(source.evidence) && source.evidence.map((value, index) => {
              const evidence = value as Record<string, unknown>;
              return <details key={index} className="mt-2"><summary className="min-h-11 cursor-pointer text-primary">查看原文摘录</summary><a className="underline" href={String(evidence.url)} target="_blank" rel="noreferrer">打开公开来源网页</a><blockquote className="mt-2 whitespace-pre-wrap border-y border-border py-3">{String(evidence.text)}</blockquote><details className="mt-2 text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">查看原文位置与校验信息</summary><p>网页地址：{String(evidence.url)}</p><p>原文位置：{String(evidence.start)}–{String(evidence.end)} 字符</p><p className="break-all">SHA-256：{String(evidence.sha256)}</p></details></details>;
            })}
          </div>)}</div></details>
          <details><summary className="min-h-11 cursor-pointer text-muted-foreground">技术详情：内部课程编号</summary><p>课程编号：{node.id} · 层级：{node.depth}</p><p>关联目标编号：{node.requirement_ids.join("；")}</p></details>
          {node.id === courses[0]?.id && decisionStatus === "confirmed" && contractMapping?.task_id && <OutlineCourse taskId={contractMapping.task_id} onChildRead={onChildRead} />}
          {node.role === "course" && !(node.id === courses[0]?.id && decisionStatus === "confirmed") && <details className="rounded-lg border border-border p-3">
            <summary className="min-h-11 cursor-pointer font-medium">本课学习目标与检查方式</summary>
            <div className="space-y-3 pt-2">
              <p role="status" className="text-sm text-muted-foreground">
                {contract ? "这里展示的是课程计划。实际掌握情况会在学习后核对。"
                  : "这门课的学习要求还在准备中。"}
              </p>
              {contract && <>
                <div><p className="font-medium">课程目标</p><p className="mt-1">{outlineMetadataText(contract.goal)}</p></div>
                <div><p className="font-medium">课程范围</p><ul className="list-disc pl-5">{contract.scope.included.map((item, index) => <li key={`${item}-${index}`}>{outlineMetadataText(item)}</li>)}</ul>
                  {(contract.scope.excluded?.length ?? 0) > 0 && <><p className="mt-2 font-medium">本课暂不讲</p><ul className="list-disc pl-5">{contract.scope.excluded?.map((item, index) => <li key={`${item}-${index}`}>{outlineLearnerText(item)}</li>)}</ul></>}</div>
                <div><p className="font-medium">可以这样练习</p>
                  <ul className="list-disc space-y-1 pl-5">{contract.operations.map((item) =>
                    <li key={item.id}>{outlineLearnerText(item.action)}<span className="block text-muted-foreground">练习后可以对照：{outlineLearnerText(item.evidence_of_mastery)}</span></li>)}</ul>
                  <p className="mt-3 font-medium">学到什么程度算掌握</p><ul className="list-disc space-y-1 pl-5">{contract.pass_criteria.map((item) =>
                    <li key={item.id}>{outlineLearnerText(item.description)}{item.required ? "" : "（选做）"}</li>)}</ul></div>
                {(mapped.provenance.prerequisite_course_ids.length > 0 || (contract.prerequisites ?? []).length > 0) && <div><p className="font-medium">开始前可以了解</p>
                  <ul className="list-disc pl-5">{mapped.provenance.prerequisite_course_ids.map((id) => <li key={id}>建议先学：{name(id)}</li>)}
                  {(contract.prerequisites ?? []).map((item, index) => <li key={`${item.name}-${index}`}>{outlineLearnerText(item.name)}</li>)}</ul>
                  {(contract.prerequisites ?? []).length > 0 && <p className="text-sm text-muted-foreground">这些内容只是供你参考的学习建议，不代表你还不会；有不熟悉的再决定是否补充即可。</p>}</div>}
                <div><p className="font-medium">老师会怎样判断你学会了</p>
                  <ul className="list-disc space-y-1 pl-5">{contract.evidence_requirements.map((item) =>
                    <li key={item.id}>{outlineLearnerText(item.description)}{item.required ? "（会检查）" : "（补充参考）"}</li>)}</ul></div>
                {contract.applicability.conditions.length > 0 && <div><p className="font-medium">适合哪些学习情况</p><ul className="list-disc pl-5">{contract.applicability.conditions.map((item, index) => <li key={`${item}-${index}`}>{outlineLearnerText(item)}</li>)}</ul></div>}
                {(contract.applicability.limitations?.length ?? 0) > 0 && <div><p className="font-medium">学习前值得留意</p><ul className="list-disc pl-5">{contract.applicability.limitations?.map((item, index) => <li key={`${item}-${index}`}>{outlineLearnerText(item)}</li>)}</ul></div>}
                <details className="text-xs text-muted-foreground">
                  <summary className="min-h-11 cursor-pointer">技术详情：目标关联、检查依据与版本记录</summary>
                  <p>父节点：{mapped.provenance.parent_id ?? "无"}</p>
                  <p>整体目标/节点目标ID：{mapped.provenance.requirement_ids.join("；")}</p>
                  <p>操作ID：{mapped.provenance.operation_ids.join("；")}</p>
                  <p>验收ID：{mapped.provenance.pass_criterion_ids.join("；")}</p>
                  <p>证据要求ID：{mapped.provenance.evidence_requirement_ids.join("；")}</p>
                  <ul>{contract.evidence_requirements.map((item) => <li key={item.id}>{item.id} · {(item.source_types ?? []).map(outlineMetadataLabel).join("、") || "未指定资料类型"} · {(item.evidence_ids ?? []).join("、") || "未关联具体来源"}</li>)}</ul>
                  <p>研究来源ID：{mapped.provenance.source_ids.join("；")}</p>
                  <p>Task / Revision：{mapped.provenance.task_id} / {mapped.provenance.revision_id}</p>
                  <p>定位 / 调研报告 / 大纲 / 编排候选 / 审查报告：
                    {mapped.provenance.intent_hash} / {mapped.provenance.research_report_hash} / {mapped.provenance.outline_hash} / {mapped.provenance.compose_candidate_hash} / {mapped.provenance.review_candidate_hash}</p>
                  <p>映射规则 {mapped.provenance.mapping_rules_version} · {mapped.provenance.mapping_rules_hash}</p>
                  <p>契约草案hash：{mapped.contract_hash ?? "未生成"}</p>
                </details>
              </>}
              {mapped?.field_errors?.length ? <details className="text-sm text-warning">
                <summary className="min-h-11 cursor-pointer">技术详情：查看字段检查原因</summary>
                <ul className="list-disc space-y-1 pl-5">{mapped.field_errors.map((error) => <li key={error}>{error}</li>)}</ul>
              </details> : null}
            </div>
          </details>}
        </div>
      </details>
    </li>;
  }

  return <section aria-label="学习课程计划" className="studio-system-outline min-w-0 space-y-4" data-reading={reading || undefined} data-overview={overview || undefined}>
    <div hidden={reading} className="space-y-2"><h3 className="text-xl font-semibold">{outlineDisplayTitle(displayTitle || outline?.title || "正在准备课程计划")}</h3><p role="status" className="text-sm text-muted-foreground">{decisionStatus === "confirmed" ? "计划已确认。你可以先查看第一课的目标，再决定是否开始准备课程。" : decisionStatus === "rejected" ? "你已请我们修改上一版。修改完成并重新检查后，会再请你审阅。" : contractMapping?.status === "complete" ? "课程安排和各课学习目标已准备好，请阅读后决定是否采用。" : "课程安排还在准备中。"}</p></div>
    {outline ? <>
      {reading && <nav aria-label="课程阅读导航" className="studio-focus-course-nav">
        <Button type="button" variant="ghost" onClick={() => { setSelected(null); enter("outline", "课程安排与进度"); }}>查看全部目录</Button>
        {position >= 0 && <div className="flex flex-wrap items-center gap-2"><span className="text-sm text-muted-foreground">第 {position + 1} / {courses.length} 课</span>
          <Button type="button" variant="outline" disabled={position === 0} onClick={() => { const node = courses[position - 1]; if (node) openNode(node); }}><ArrowLeft size={16} aria-hidden="true" />上一课</Button>
          <Button type="button" variant="outline" disabled={position === courses.length - 1} onClick={() => { const node = courses[position + 1]; if (node) openNode(node); }}>下一课<ArrowRight size={16} aria-hidden="true" /></Button>
        </div>}
      </nav>}
      <div hidden={overview || reading}><OutlineDisclosure title="课程安排说明" className="text-sm leading-7"><p className="whitespace-pre-wrap">{outlineLearnerText(outline.overview)}</p></OutlineDisclosure></div>
      <p hidden={overview || reading} className="text-sm text-muted-foreground">共 {courses.length} 课。点开任一课程，可以查看学习目标、内容范围和参考资料。</p>
      <ol className="studio-outline-list">{outline.reading_order.map((id, index) => {
        const node = nodes.get(id);
        if (!node) return null;
        const parent = node.parent_id ? nodes.get(node.parent_id) : null;
        const previous = index > 0 ? nodes.get(outline.reading_order[index - 1]) : null;
        const startsGroup = parent && previous?.parent_id !== parent.id;
        return <li key={id} className="min-w-0" hidden={overview ? !previewIds.has(id) : reading && id !== selected && !(startsGroup && parent.id === selected)}>{startsGroup && <ol className="studio-outline-group-list" hidden={overview || (reading && parent.id !== selected)}>{chapter(parent)}</ol>}<ol hidden={reading && parent?.id === selected}>{chapter(node, node.role === "course" ? courses.findIndex((course) => course.id === node.id) : undefined)}</ol></li>;
      })}</ol>
      <div hidden={overview || reading}><OutlineDisclosure title="这份计划适合哪些情况、还没覆盖什么" className="text-sm leading-7">
        <p>适用范围：{outline.version_conditions.map(outlineLearnerText).join("；")}</p>
        {outline.known_gaps.length > 0 && <p className="text-warning">还需补充：{outline.known_gaps.map(outlineLearnerText).join("；")}</p>}
      </OutlineDisclosure></div>
      <p hidden={overview || reading} className="text-sm text-muted-foreground">{decisionStatus === "confirmed" ? "你已确认这份课程计划。" : decisionStatus === "rejected" ? "你已请我们修改上一版；修改完成后会重新检查，再请你审阅。" : "这份课程计划还没有确认。"} 第一课的正文进度会显示在课程下方。确认计划后，正文不会自动生成，学习进度也不会自动记录。</p>
      {decisionStatus === "confirmed" && contractMapping?.task_id && <div hidden={overview || reading}><OutlineRerun key={contractMapping.task_id} taskId={contractMapping.task_id} /></div>}
    </> : <p className="text-sm text-muted-foreground">课程目录正在整理，准备好后会显示在这里。</p>}
    <Button hidden={!overview} type="button" variant="ghost" className="studio-outline-all" onClick={(event) => { setSelected(null); enter("outline", "课程安排与进度", event.currentTarget); }}>{outline ? `查看完整课程目录 · 共 ${courses.length} 课` : "查看课程准备进度"}<ArrowUpRight size={16} aria-hidden="true" /></Button>
    {(view.findings.length > 0 || view.issues.length > 0) && <button hidden={!overview} type="button" className="studio-outline-entry text-warning" onClick={(event) => { setSelected(null); enter("outline", "课程安排与进度", event.currentTarget); }}>有 {view.findings.length} 处需要修改{view.issues.length > 0 ? ` · 准备过程中遇到 ${view.issues.length} 个问题` : ""}<ArrowUpRight size={15} aria-hidden="true" /></button>}
    {view.findings.length > 0 && <div hidden={overview || reading} className="space-y-2"><h5 className="text-sm font-medium">需要补充或修改的地方</h5>{view.findings.map((finding, index) => <OutlineDisclosure key={String(finding.issue_id ?? index)} title={`${finding.node_id ? name(String(finding.node_id)) : "整体目标"} · ${outlineFieldLabel(String(finding.field))} · ${finding.responsible_work_key === "curriculum_research" ? "资料整理" : "课程安排"}`} className="rounded-lg border border-warning/30 p-3 text-sm leading-7">
      <p>目前的说法：{outlineMetadataText(String(finding.assertion))}</p><p>需要改进的地方：{outlineMetadataText(String(finding.defect))}</p><p>需要补充的依据：{outlineMetadataText(String(finding.evidence_target))}</p><p>建议怎么改：{outlineMetadataText(String(finding.repair_action))}</p><p>修改位置：{outlineMetadataText(String(finding.repair_target))}</p>
    </OutlineDisclosure>)}</div>}
    <div hidden={overview || reading}><OutlineDisclosure title="技术详情：检查、修改与运行记录" className="text-sm"><div className="space-y-3 [overflow-wrap:anywhere]">
      <p>编排累计 {view.author_turns}/{view.author_turn_limit} 作者轮；独立审查 {view.review_items.length} 项。</p>
      {view.issues.map((issue, index) => <p key={index} className="text-warning">{issue}</p>)}
      {view.review_items.map((item) => <p key={item.id}>{item.id} · {item.verdict}：{outlineMetadataText(item.reason)}</p>)}
      {view.issue_progress.map((row, index) => <p key={index}>审查 {index + 1}：已解决 {Array.isArray(row.resolved) ? row.resolved.length : 0}；持续 {Array.isArray(row.persisted) ? row.persisted.length : 0}；新发现 {Array.isArray(row.newly_detected) ? row.newly_detected.length : 0}；复发 {Array.isArray(row.recurred) ? row.recurred.length : 0}。</p>)}
      {view.review_batches.map((row, index) => <p key={index}>请求 {index + 1}：{Array.isArray(row.requested_ids) ? row.requested_ids.join("、") : ""}；复用 {Array.isArray(row.reused_ids) ? row.reused_ids.length : 0} 项；{row.valid ? "完整" : "未完整"}。</p>)}
      {view.observations.map((row, index) => <div key={index}><p>行动：{String(row.tool)}</p><pre className="whitespace-pre-wrap text-xs">{JSON.stringify(row.action)}</pre><p>真实观察：{String(row.observation_preview)}</p></div>)}
      {(view.learning_history ?? []).map((episode, index) => <details key={index}><summary className="min-h-11 cursor-pointer">复盘记录 · {episode.status === "not_needed" ? "成功过程已归档" : "有待验证的改进建议"}</summary><div className="space-y-2"><p>本次结果：{String(episode.business_outcome)}；复盘记录不会改变原来的检查结论。</p><p>{Array.isArray(episode.facts) ? episode.facts.join("；") : ""}</p><p>待核实的原因：{Array.isArray(episode.hypotheses) ? episode.hypotheses.join("；") || "没有新增原因判断" : "没有新增原因判断"}</p><p>可供参考的改进建议：{Array.isArray(episode.lesson_ids) ? episode.lesson_ids.join("；") || "没有新增" : "没有新增"}</p></div><details><summary className="min-h-11 cursor-pointer">查看内部运行编号</summary><p>Attempt：{String(episode.attempt_id)}</p></details></details>)}
      <p className="text-xs">候选 {view.candidate_hash ?? "尚未交付"}<br />目录 {view.outline_hash}<br />接受报告 {view.research_candidate_hash}</p>
    </div></OutlineDisclosure></div>
  </section>;
}
