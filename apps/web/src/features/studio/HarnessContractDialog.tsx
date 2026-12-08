import { useRef, useState } from "react";

import { Button } from "../../components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../../components/ui/dialog";
import { Input } from "../../components/ui/input";
import { Textarea } from "../../components/ui/textarea";
import type { components } from "../../types/api.gen";
import { HarnessRequestError, harnessErrorMessage, harnessRequest, jsonRequest } from "./harnessRequest";

type Contract = components["schemas"]["LearningContract"];
type CreateConfirmation = Omit<components["schemas"]["HarnessTaskCreate"], "project_key">;
type RevisionConfirmation = Omit<components["schemas"]["HarnessRevisionRequest"], "plan">;
type Review = components["schemas"]["HarnessContractReview"];

function blankDraft(): Contract {
  return {
    contract_id: crypto.randomUUID(), version: 1, goal: "",
    scope: { included: [""], excluded: [] },
    operations: [{ id: "operation-1", action: "", evidence_of_mastery: "" }],
    pass_criteria: [{ id: "criterion-1", description: "", required: true }],
    depth: "basic", prerequisites: [],
    evidence_requirements: [{ id: "evidence-1", description: "", required: true, source_types: [], evidence_ids: [] }],
    applicability: { conditions: [], limitations: [] }, approval: null,
  };
}

function cleanLines(values: string[]) {
  return values.map((value) => value.trim()).filter(Boolean);
}

function textLines(value: string) {
  return value.split(/\r?\n/);
}

function ListField({ label, hint, placeholder, values, onChange }: {
  label: string;
  hint: string;
  placeholder: string;
  values: string[];
  onChange: (values: string[]) => void;
}) {
  return <label className="block space-y-1.5 text-sm">
    <span className="font-medium">{label}</span>
    <span className="block leading-relaxed text-muted-foreground">{hint}</span>
    <Textarea rows={3} value={values.join("\n")} placeholder={placeholder} onChange={(event) => onChange(textLines(event.target.value))} />
  </label>;
}

function Values({ items, empty = "无" }: { items: string[]; empty?: string }) {
  return items.length ? <ul className="list-disc space-y-1 pl-5">{items.map((item, index) => <li className="whitespace-pre-wrap [overflow-wrap:anywhere]" key={index}>{item}</li>)}</ul> : <p className="text-muted-foreground">{empty}</p>;
}

/** All approval-relevant fields are visible before a user can confirm. */
export function HarnessContractView({ contract }: { contract: Contract }) {
  return <dl className="space-y-4 text-sm leading-relaxed">
    <div><dt className="font-medium">学完后希望会什么</dt><dd className="mt-1 whitespace-pre-wrap [overflow-wrap:anywhere]">{contract.goal}</dd></div>
    <div className="grid min-w-0 gap-4 sm:grid-cols-2">
      <div><dt className="font-medium">这次会学</dt><dd className="mt-1"><Values items={contract.scope.included} /></dd></div>
      {(contract.scope.excluded?.length ?? 0) > 0 && <div><dt className="font-medium">这次暂不安排</dt><dd className="mt-1"><Values items={contract.scope.excluded ?? []} /></dd></div>}
    </div>
    <div><dt className="font-medium">可以怎样练习</dt><dd><ul className="mt-1 space-y-2">{contract.operations.map((operation) => <li key={operation.id} className="[overflow-wrap:anywhere]"><span className="font-medium">{operation.action}</span><p className="text-muted-foreground">练习后可以对照：{operation.evidence_of_mastery}</p></li>)}</ul></dd></div>
    <div><dt className="font-medium">做到这些就算掌握</dt><dd><ul className="mt-1 space-y-2">{contract.pass_criteria.map((criterion) => <li key={criterion.id} className="[overflow-wrap:anywhere]">{criterion.required ? "需要做到" : "可以选做"} · {criterion.description}</li>)}</ul></dd></div>
    <div><dt className="font-medium">学习深度</dt><dd className="mt-1">{{ basic: "入门", intermediate: "进阶", advanced: "深入" }[contract.depth]}</dd></div>
    {(contract.prerequisites?.length ?? 0) > 0 && <div><dt className="font-medium">开始前可以了解</dt><dd><ul className="mt-1 space-y-2">{contract.prerequisites?.map((prerequisite, index) => <li key={index} className="[overflow-wrap:anywhere]">{prerequisite.name} · {prerequisite.status === "confirmed" ? "已确认" : "尚未确认"}<p className="text-muted-foreground">{prerequisite.reason}</p></li>)}</ul></dd></div>}
    <div><dt className="font-medium">学习中会参考</dt><dd><ul className="mt-1 space-y-3">{contract.evidence_requirements.map((requirement) => <li key={requirement.id} className="[overflow-wrap:anywhere]">{requirement.required ? "需要准备" : "补充参考"} · {requirement.description}{(requirement.source_types?.length ?? 0) > 0 && <p className="text-muted-foreground">资料类别：{requirement.source_types?.join("、")}</p>}{(requirement.evidence_ids?.length ?? 0) > 0 && <p className="text-muted-foreground">指定资料编号：{requirement.evidence_ids?.join("、")}</p>}</li>)}</ul></dd></div>
    {contract.applicability.conditions.length > 0 && <div><dt className="font-medium">适合这些学习情况</dt><dd className="mt-1"><Values items={contract.applicability.conditions} /></dd></div>}
    {(contract.applicability.limitations?.length ?? 0) > 0 && <div><dt className="font-medium">学习前值得留意</dt><dd className="mt-1"><Values items={contract.applicability.limitations ?? []} /></dd></div>}
    <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">内部编号与版本</summary><p className="break-all font-mono">{contract.contract_id} · 版本 {contract.version}</p><ul>{contract.operations.map((operation) => <li key={operation.id}>练习：{operation.id}</li>)}</ul><ul>{contract.pass_criteria.map((criterion) => <li key={criterion.id}>掌握标准：{criterion.id}</li>)}</ul><ul>{contract.evidence_requirements.map((requirement) => <li key={requirement.id}>资料要求：{requirement.id}</li>)}</ul></details>
    {contract.approval && <div className="text-muted-foreground"><dt className="font-medium">确认记录</dt><dd className="mt-1 [overflow-wrap:anywhere]">{contract.approval.confirmed_by} · {contract.approval.confirmed_at}</dd></div>}
  </dl>;
}

export function HarnessContractDialog(props: {
  initialContract?: Contract;
  onClose: () => void;
} & ({
  mode: "create";
  onSubmit: (confirmation: CreateConfirmation, projectKey: string) => Promise<void>;
} | {
  mode: "new_revision";
  onSubmit: (confirmation: RevisionConfirmation) => Promise<void>;
})) {
  const { initialContract, onClose, mode } = props;
  const [draft, setDraft] = useState<Contract>(() => initialContract ? { ...initialContract, version: initialContract.version + 1, approval: null } : blankDraft());
  const [advanced, setAdvanced] = useState(false);
  const [advancedText, setAdvancedText] = useState("");
  const [review, setReview] = useState<Review | null>(null);
  const [confirmedBy, setConfirmedBy] = useState("");
  const [reason, setReason] = useState("");
  const projectKey = "local-classroom";
  const [resourcePolicy, setResourcePolicy] = useState<CreateConfirmation["resource_policy_version"]>("cost-control-v1");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState<"review" | "submit" | null>(null);
  const [error, setError] = useState("");
  const [advancedErrorDetail, setAdvancedErrorDetail] = useState("");
  const requestIdentity = useRef<{ signature: string; key: string } | null>(null);
  const inFlight = useRef(false);

  function editDraft(update: (current: Contract) => Contract) {
    setDraft((current) => ({ ...update(current), approval: null }));
    setReview(null); setConfirmed(false); setError(""); setAdvancedErrorDetail("");
  }

  function toggleAdvanced() {
    if (inFlight.current) return;
    if (!advanced) {
      setAdvancedText(JSON.stringify(draft, null, 2));
      setAdvanced(true); setReview(null); setConfirmed(false); setError(""); setAdvancedErrorDetail("");
      return;
    }
    if (advancedText === JSON.stringify(draft, null, 2)) {
      setAdvanced(false); setReview(null); setConfirmed(false); setError("");
      return;
    }
    void inspectContract(true);
  }

  async function inspectContract(returnToForm = false) {
    if (inFlight.current) return;
    inFlight.current = true; setBusy("review"); setError(""); setAdvancedErrorDetail(""); setReview(null); setConfirmed(false);
    try {
      const query = mode === "create" ? `?resource_policy_version=${resourcePolicy}` : "";
      if (advanced) {
        const source: unknown = JSON.parse(advancedText);
        if (!source || typeof source !== "object" || Array.isArray(source)) throw new Error("学习要求格式不正确，请检查后再试。");
        const result = await harnessRequest<Review>(`/api/v1/harness/contracts/preview${query}`, jsonRequest({ ...source, approval: null }));
        setReview(result);
        if (returnToForm) { setDraft(result.contract); setAdvanced(false); }
        return;
      }
      const candidate = draft;
      const normalized: Contract = {
        ...candidate,
        goal: candidate.goal.trim(),
        scope: { included: cleanLines(candidate.scope.included), excluded: cleanLines(candidate.scope.excluded ?? []) },
        operations: candidate.operations.map((item) => ({ ...item, action: item.action.trim(), evidence_of_mastery: item.evidence_of_mastery.trim() })),
        pass_criteria: candidate.pass_criteria.map((item) => ({ ...item, description: item.description.trim() })),
        prerequisites: (candidate.prerequisites ?? []).map((item) => ({ ...item, name: item.name.trim(), reason: item.reason.trim() })),
        evidence_requirements: candidate.evidence_requirements.map((item) => ({ ...item, description: item.description.trim() })),
        applicability: { conditions: cleanLines(candidate.applicability.conditions), limitations: cleanLines(candidate.applicability.limitations ?? []) },
        approval: null,
      };
      const incompleteOperation = normalized.operations.find((item) => !item.action || !item.evidence_of_mastery);
      const incompleteCriterion = normalized.pass_criteria.find((item) => !item.description);
      const incompleteEvidence = normalized.evidence_requirements.find((item) => !item.description);
      const incompletePrerequisite = normalized.prerequisites?.find((item) => !item.name || !item.reason);
      if (!normalized.goal) throw new Error("先写下你希望学会什么。");
      if (normalized.scope.included.length === 0) throw new Error("至少写一项这次想学的内容。");
      if (normalized.operations.length === 0 || incompleteOperation) throw new Error("请把练习方式和练习后的检查标准都补完整；不需要的项目可以删除。");
      if (normalized.pass_criteria.length === 0 || incompleteCriterion) throw new Error("请补全每条掌握标准，或删除不需要的空项。");
      if (normalized.evidence_requirements.length === 0 || incompleteEvidence) throw new Error("请补全学习中会参考的资料说明，或删除不需要的空项。");
      if (incompletePrerequisite) throw new Error("请补全开始前需要了解的内容，或删除不需要的空项。");
      const result = await harnessRequest<Review>(`/api/v1/harness/contracts/preview${query}`, jsonRequest(normalized));
      setReview(result);
    } catch (cause) {
      if (advanced) {
        setAdvancedErrorDetail(cause instanceof Error ? cause.message : String(cause));
        if (cause instanceof SyntaxError) setError("JSON 格式有误，请修正语法后再检查。");
        else if (cause instanceof HarnessRequestError && cause.status === 422) setError("这份 JSON 缺少必要内容或不符合学习计划要求。请展开技术详情查看具体字段。");
        else if (cause instanceof HarnessRequestError && cause.status === 409) setError("学习计划状态已变化，请刷新后重试。");
        else if (cause instanceof HarnessRequestError && cause.status >= 500) setError("检查服务暂时无法完成，请稍后重试。");
        else if (cause instanceof TypeError) setError("暂时无法连接检查服务，请稍后重试。");
        else if (cause instanceof HarnessRequestError) setError("暂时无法检查这份学习计划，请稍后重试；详细原因见技术详情。");
        else setError(harnessErrorMessage(cause));
      } else setError(cause instanceof SyntaxError ? "这段 JSON 还不能读取。修正格式后，再切回普通填写。" : harnessErrorMessage(cause));
    }
    finally { inFlight.current = false; setBusy(null); }
  }

  async function submit() {
    if (inFlight.current || !review || !confirmed || !confirmedBy.trim() || !reason.trim() || (mode === "create" && !projectKey.trim())) return;
    inFlight.current = true; setBusy("submit"); setError("");
    const confirmation = { contract: review.contract, expected_contract_hash: review.contract_hash, confirmed: true as const, confirmed_by: confirmedBy.trim(), reason: reason.trim() };
    const payload = { ...confirmation, ...(mode === "create" ? { resource_policy_version: resourcePolicy, expected_resource_policy_hash: review.resource_policy_hash } : {}) };
    const signature = JSON.stringify({ ...payload, project_key: mode === "create" ? projectKey.trim() : null });
    if (requestIdentity.current?.signature !== signature) requestIdentity.current = { signature, key: crypto.randomUUID() };
    try {
      const request = { ...confirmation, idempotency_key: requestIdentity.current.key };
      if (props.mode === "create") {
        await props.onSubmit({ ...request, resource_policy_version: resourcePolicy, expected_resource_policy_hash: review.resource_policy_hash }, projectKey.trim());
      } else {
        await props.onSubmit(request);
      }
    } catch (cause) { setError(harnessErrorMessage(cause)); }
    finally { inFlight.current = false; setBusy(null); }
  }

  return <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose(); }}>
    <DialogContent className="max-h-[90dvh] overflow-y-auto [&>button:last-child]:grid [&>button:last-child]:size-11 [&>button:last-child]:place-items-center [&>button:last-child]:top-2 [&>button:last-child]:right-2 sm:max-w-4xl" onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }} onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}>
      <DialogHeader className="pr-10"><DialogTitle>{mode === "create" ? "手动填写学习计划" : "修改学习计划"}</DialogTitle><DialogDescription className="text-sm leading-relaxed">{mode === "create" ? "用日常语言写清楚学习目标、想学的内容和练习方式。检查内容并确认后，计划才会建立；建立后不会自动开始生成课程。" : "调整目标、内容或练习标准。检查并确认后会保存为新版本，原有记录会保留；不会自动开始生成课程。"}</DialogDescription></DialogHeader>
      {mode === "create" && <details className="rounded-xl border border-border px-4">
        <summary className="min-h-11 cursor-pointer content-center text-sm font-medium">高级设置：运行额度</summary>
        <div className="space-y-2 pb-4">
          <label className="block space-y-1.5 text-sm"><span className="font-medium">选择运行额度的安排方式</span><select className="min-h-11 w-full rounded-md border border-input bg-background px-3 py-2" value={resourcePolicy} disabled={busy !== null} onChange={(event) => { setResourcePolicy(event.target.value as typeof resourcePolicy); setReview(null); setConfirmed(false); }}><option value="cost-control-v1">使用统一额度管理（现在不增加额度）</option><option value="legacy-default">沿用项目当前额度设置</option><option value="hy4-autonomy-v1">使用旧版额度（最多 2.5 小时、360 次 AI 请求）</option></select></label>
          <p className="text-sm leading-relaxed text-muted-foreground">这会影响计划之后能否运行以及可用资源。建立计划本身不会开始生成课程；开始前仍会显示实际可用额度。</p>
        </div>
      </details>}
      {!advanced && <fieldset aria-label="填写学习计划" disabled={busy !== null} className="min-w-0 space-y-5 rounded-xl border border-border p-4">
        <label className="block space-y-1.5 text-sm"><span className="font-medium">学完后，你希望自己会什么？</span><span className="block text-muted-foreground">描述一个具体结果，例如：“能解释检索增强生成如何工作，并判断回答有没有依据”。</span><Textarea rows={3} value={draft.goal} placeholder="写下你希望学会或能独立完成的事情" readOnly={busy !== null} onChange={(event) => editDraft((current) => ({ ...current, goal: event.target.value }))} /></label>
        <ListField label="这次想学的内容" hint="每行写一项。" placeholder="例如：检索、答案生成、效果评估" values={draft.scope.included} onChange={(included) => editDraft((current) => ({ ...current, scope: { ...current.scope, included } }))} />
        <ListField label="这次暂时不学的内容（选填）" hint="如果有明确的边界，每行写一项；没有可以留空。" placeholder="例如：模型训练、GPU 部署" values={draft.scope.excluded ?? []} onChange={(excluded) => editDraft((current) => ({ ...current, scope: { ...current.scope, excluded } }))} />
        <label className="block space-y-1.5 text-sm"><span className="font-medium">希望学到什么深度</span><select className="min-h-11 w-full rounded-md border border-input bg-background px-3 py-2" value={draft.depth} disabled={busy !== null} onChange={(event) => editDraft((current) => ({ ...current, depth: event.target.value as Contract["depth"] }))}><option value="basic">入门：能说清基本概念</option><option value="intermediate">进阶：能运用并解释取舍</option><option value="advanced">深入：能分析复杂情况</option></select></label>

        <fieldset className="space-y-3"><legend className="font-medium">你想怎么练习？</legend><p className="text-sm text-muted-foreground">写下要做的练习，以及练习后可以用什么来检查。</p>{draft.operations.map((operation, index) => <div key={operation.id} className="grid gap-2 rounded-lg bg-muted/30 p-3 sm:grid-cols-2"><label className="block space-y-1 text-sm"><span>练习方式 {index + 1}</span><Input className="min-h-11" value={operation.action} readOnly={busy !== null} placeholder="例如：根据场景画出一次检索流程" onChange={(event) => editDraft((current) => ({ ...current, operations: current.operations.map((item) => item.id === operation.id ? { ...item, action: event.target.value } : item) }))} /></label><label className="block space-y-1 text-sm"><span>练习后看什么</span><Input className="min-h-11" value={operation.evidence_of_mastery} readOnly={busy !== null} placeholder="例如：能指出每一步使用的数据和目的" onChange={(event) => editDraft((current) => ({ ...current, operations: current.operations.map((item) => item.id === operation.id ? { ...item, evidence_of_mastery: event.target.value } : item) }))} /></label><Button type="button" variant="ghost" className="min-h-11 justify-self-start text-muted-foreground" disabled={busy !== null || draft.operations.length === 1} onClick={() => editDraft((current) => ({ ...current, operations: current.operations.filter((item) => item.id !== operation.id) }))}>删除这项练习</Button></div>)}<Button type="button" variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => editDraft((current) => ({ ...current, operations: [...current.operations, { id: `operation-${crypto.randomUUID()}`, action: "", evidence_of_mastery: "" }] }))}>添加一种练习</Button></fieldset>

        <fieldset className="space-y-3"><legend className="font-medium">做到什么程度算掌握？</legend>{draft.pass_criteria.map((criterion, index) => <div key={criterion.id} className="flex flex-wrap items-center gap-2"><label className="min-w-0 flex-1 space-y-1 text-sm"><span>掌握标准 {index + 1}</span><Input className="min-h-11" value={criterion.description} readOnly={busy !== null} placeholder="例如：能用自己的话讲清三个关键步骤" onChange={(event) => editDraft((current) => ({ ...current, pass_criteria: current.pass_criteria.map((item) => item.id === criterion.id ? { ...item, description: event.target.value } : item) }))} /></label><label className="flex min-h-11 items-center gap-2 px-2 text-sm"><input type="checkbox" className="size-5 accent-primary" checked={criterion.required} disabled={busy !== null} onChange={(event) => editDraft((current) => ({ ...current, pass_criteria: current.pass_criteria.map((item) => item.id === criterion.id ? { ...item, required: event.target.checked } : item) }))} />需要做到</label><Button type="button" variant="ghost" className="min-h-11" disabled={busy !== null || draft.pass_criteria.length === 1} onClick={() => editDraft((current) => ({ ...current, pass_criteria: current.pass_criteria.filter((item) => item.id !== criterion.id) }))}>删除</Button></div>)}<Button type="button" variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => editDraft((current) => ({ ...current, pass_criteria: [...current.pass_criteria, { id: `criterion-${crypto.randomUUID()}`, description: "", required: true }] }))}>添加一条掌握标准</Button></fieldset>

        <fieldset className="space-y-3"><legend className="font-medium">学习中会参考哪些资料？</legend>{draft.evidence_requirements.map((requirement, index) => <div key={requirement.id} className="flex flex-wrap items-center gap-2"><label className="min-w-0 flex-1 space-y-1 text-sm"><span>资料说明 {index + 1}</span><Input className="min-h-11" value={requirement.description} readOnly={busy !== null} placeholder="例如：能核对关键结论的公开文档或论文" onChange={(event) => editDraft((current) => ({ ...current, evidence_requirements: current.evidence_requirements.map((item) => item.id === requirement.id ? { ...item, description: event.target.value } : item) }))} /></label><label className="flex min-h-11 items-center gap-2 px-2 text-sm"><input type="checkbox" className="size-5 accent-primary" checked={requirement.required} disabled={busy !== null} onChange={(event) => editDraft((current) => ({ ...current, evidence_requirements: current.evidence_requirements.map((item) => item.id === requirement.id ? { ...item, required: event.target.checked } : item) }))} />需要准备</label><Button type="button" variant="ghost" className="min-h-11" disabled={busy !== null || draft.evidence_requirements.length === 1} onClick={() => editDraft((current) => ({ ...current, evidence_requirements: current.evidence_requirements.filter((item) => item.id !== requirement.id) }))}>删除</Button></div>)}<Button type="button" variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => editDraft((current) => ({ ...current, evidence_requirements: [...current.evidence_requirements, { id: `evidence-${crypto.randomUUID()}`, description: "", required: true, source_types: [], evidence_ids: [] }] }))}>添加资料说明</Button></fieldset>

        <details className="rounded-lg border border-border px-3"><summary className="min-h-11 cursor-pointer content-center text-sm font-medium">可选：先修内容与适用情况</summary><div className="space-y-4 pb-4">
          {draft.prerequisites?.map((item, index) => <div key={index} className="grid gap-2 rounded-lg bg-muted/30 p-3 sm:grid-cols-2"><label className="block space-y-1 text-sm"><span>开始前建议了解</span><Input className="min-h-11" value={item.name} readOnly={busy !== null} onChange={(event) => editDraft((current) => ({ ...current, prerequisites: current.prerequisites?.map((value, i) => i === index ? { ...value, name: event.target.value } : value) }))} /></label><label className="block space-y-1 text-sm"><span>目前的了解情况</span><select className="min-h-11 w-full rounded-md border border-input bg-background px-3 py-2" value={item.status} disabled={busy !== null} onChange={(event) => editDraft((current) => ({ ...current, prerequisites: current.prerequisites?.map((value, i) => i === index ? { ...value, status: event.target.value as typeof item.status } : value) }))}><option value="confirmed">已具备</option><option value="unknown">还不确定</option></select></label><label className="block space-y-1 text-sm sm:col-span-2"><span>为什么需要了解</span><Input className="min-h-11" value={item.reason} readOnly={busy !== null} onChange={(event) => editDraft((current) => ({ ...current, prerequisites: current.prerequisites?.map((value, i) => i === index ? { ...value, reason: event.target.value } : value) }))} /></label><Button type="button" variant="ghost" className="min-h-11 justify-self-start" disabled={busy !== null} onClick={() => editDraft((current) => ({ ...current, prerequisites: current.prerequisites?.filter((_, i) => i !== index) }))}>删除这项内容</Button></div>)}
          <Button type="button" variant="outline" className="min-h-11" disabled={busy !== null} onClick={() => editDraft((current) => ({ ...current, prerequisites: [...(current.prerequisites ?? []), { name: "", status: "unknown", reason: "" }] }))}>添加先修内容</Button>
          <ListField label="适合哪些学习情况（选填）" hint="每行写一种情况。" placeholder="例如：已经了解基础统计概念" values={draft.applicability.conditions} onChange={(conditions) => editDraft((current) => ({ ...current, applicability: { ...current.applicability, conditions } }))} />
          <ListField label="学习前值得留意的限制（选填）" hint="每行写一项；没有可以留空。" placeholder="例如：示例主要针对文本问答场景" values={draft.applicability.limitations ?? []} onChange={(limitations) => editDraft((current) => ({ ...current, applicability: { ...current.applicability, limitations } }))} />
        </div></details>
      </fieldset>}
      <details open={advanced} className="rounded-xl border border-border px-4">
        <summary aria-disabled={busy !== null} className="min-h-11 cursor-pointer content-center text-sm font-medium" onClick={(event) => { event.preventDefault(); toggleAdvanced(); }}>{advanced ? "切回普通填写（会先检查内容）" : "高级设置：直接编辑 JSON"}</summary>
        {advanced && <div className="space-y-2 pb-4"><p className="text-sm leading-relaxed text-muted-foreground">只有需要调整内部字段或已有编号时才需要编辑。普通填写可以跳过这项。</p><Textarea aria-label="高级学习计划 JSON" className="min-h-64 min-w-0 font-mono text-sm" value={advancedText} readOnly={busy !== null} spellCheck={false} onChange={(event) => { setAdvancedText(event.target.value); setReview(null); setConfirmed(false); setError(""); setAdvancedErrorDetail(""); }} /></div>}
      </details>
      <Button type="button" variant="outline" className="min-h-11 justify-self-start" disabled={busy !== null || (advanced && !advancedText.trim())} onClick={() => void inspectContract()}>{busy === "review" ? "正在检查…" : "检查学习计划"}</Button>
      {review && <section aria-label="待确认的完整契约" className="min-w-0 space-y-4 rounded-xl border border-border p-4">
        <h3 className="font-medium">请检查实际要保存的学习计划</h3>
        <p className="text-sm leading-relaxed text-muted-foreground">确认前请看一遍目标、内容、练习和资料要求。保存计划后仍需另行继续，课程不会自动开始生成。</p>
        <HarnessContractView contract={review.contract} />
        <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">技术详情：校验编号</summary><p className="break-all font-mono">学习计划：{review.contract_hash}</p>{mode === "create" && <p className="break-all font-mono">资源方案：{review.resource_policy_hash}</p>}</details>
        <label className="block space-y-1.5 text-sm"><span>确认人姓名（用于记录）</span><Input value={confirmedBy} readOnly={busy !== null} className="min-h-11" maxLength={2000} autoComplete="name" onChange={(event) => { setConfirmedBy(event.target.value); setConfirmed(false); }} /></label>
        <label className="block space-y-1.5 text-sm"><span>{mode === "create" ? "建立这份计划的原因" : "这次修改的原因"}</span><Textarea value={reason} readOnly={busy !== null} maxLength={2000} onChange={(event) => { setReason(event.target.value); setConfirmed(false); }} placeholder={mode === "create" ? "例如：准备系统学习这个主题" : "说明学习目标、内容或练习要求有哪些调整"} /></label>
        {mode === "create" && <details className="text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer">查看资源方案细节</summary><p>当前方案：{String(review.resource_policy?.version ?? "legacy-default")}。{resourcePolicy === "cost-control-v1" ? "建立计划时不会分配资源额度。" : "建立计划采用当前页面显示的旧版资源设置；实际运行仍按项目设置和授权状态处理。"}</p></details>}
        <label className="flex min-h-11 cursor-pointer items-start gap-3 py-3 text-sm leading-relaxed"><input type="checkbox" className="mt-1 size-5 shrink-0 accent-primary" checked={confirmed} disabled={busy !== null} onChange={(event) => setConfirmed(event.target.checked)} /><span>{mode === "create" ? "我已检查学习目标、内容和资源方案，确认建立这份计划。" : "我已检查新计划，确认保存为一个新版本；这不会增加资源额度，也不会切换当前确认版。"}</span></label>
      </section>}
      {error && <div><p role="alert" className="whitespace-pre-wrap text-sm text-destructive [overflow-wrap:anywhere]">{error}</p>{advancedErrorDetail && <details className="mt-2 text-xs text-muted-foreground"><summary className="min-h-11 cursor-pointer content-center">技术详情：查看原始错误</summary><pre className="whitespace-pre-wrap break-words pb-2 font-mono">{advancedErrorDetail}</pre></details>}</div>}
      <DialogFooter><Button type="button" variant="outline" className="min-h-11" disabled={busy !== null} onClick={onClose}>取消</Button><Button type="button" className="min-h-11" disabled={busy !== null || !review || !confirmed || !confirmedBy.trim() || !reason.trim() || (mode === "create" && !projectKey.trim())} onClick={() => void submit()}>{busy === "submit" ? "正在保存…" : mode === "create" ? "确认并建立学习计划" : "确认并保存新版本"}</Button></DialogFooter>
    </DialogContent>
  </Dialog>;
}
