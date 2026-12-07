import { useRef, useState } from "react";

import { Button } from "../../components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "../../components/ui/dialog";
import { Input } from "../../components/ui/input";
import { Textarea } from "../../components/ui/textarea";
import type { components } from "../../types/api.gen";
import { harnessErrorMessage, harnessRequest, jsonRequest } from "./harnessRequest";

type Contract = components["schemas"]["LearningContract"];
type CreateConfirmation = Omit<components["schemas"]["HarnessTaskCreate"], "project_key">;
type RevisionConfirmation = Omit<components["schemas"]["HarnessRevisionRequest"], "plan">;
type Review = components["schemas"]["HarnessContractReview"];

function blankDraft() {
  return {
    contract_id: crypto.randomUUID(), version: 1, goal: "",
    scope: { included: [""], excluded: [] },
    operations: [{ id: "operation-1", action: "", evidence_of_mastery: "" }],
    pass_criteria: [{ id: "criterion-1", description: "", required: true }],
    depth: "basic", prerequisites: [],
    evidence_requirements: [{ id: "evidence-1", description: "", required: true, source_types: [], evidence_ids: [] }],
    applicability: { conditions: [""], limitations: [] }, approval: null,
  };
}

function Values({ items, empty = "无" }: { items: string[]; empty?: string }) {
  return items.length ? <ul className="list-disc space-y-1 pl-5">{items.map((item, index) => <li className="whitespace-pre-wrap [overflow-wrap:anywhere]" key={index}>{item}</li>)}</ul> : <p className="text-muted-foreground">{empty}</p>;
}

/** All approval-relevant fields are visible before a user can confirm. */
export function HarnessContractView({ contract }: { contract: Contract }) {
  return <dl className="space-y-4 text-sm leading-relaxed">
    <div><dt className="font-medium">学习结果</dt><dd className="mt-1 whitespace-pre-wrap [overflow-wrap:anywhere]">{contract.goal}</dd></div>
    <div className="grid min-w-0 gap-4 sm:grid-cols-2">
      <div><dt className="font-medium">包含范围</dt><dd className="mt-1"><Values items={contract.scope.included} /></dd></div>
      <div><dt className="font-medium">排除范围</dt><dd className="mt-1"><Values items={contract.scope.excluded || []} empty="未另列排除项" /></dd></div>
    </div>
    <div><dt className="font-medium">学习操作与掌握证据</dt><dd><ul className="mt-1 space-y-2">{contract.operations.map((operation) => <li key={operation.id} className="[overflow-wrap:anywhere]"><span className="font-medium">{operation.action}</span><p className="text-muted-foreground">掌握证据：{operation.evidence_of_mastery}</p><span className="text-xs text-muted-foreground">{operation.id}</span></li>)}</ul></dd></div>
    <div><dt className="font-medium">通过标准</dt><dd><ul className="mt-1 space-y-2">{contract.pass_criteria.map((criterion) => <li key={criterion.id} className="[overflow-wrap:anywhere]">{criterion.required ? "必需" : "可选"} · {criterion.description}<span className="ml-2 text-xs text-muted-foreground">{criterion.id}</span></li>)}</ul></dd></div>
    <div><dt className="font-medium">掌握深度</dt><dd className="mt-1">{{ basic: "基础", intermediate: "进阶", advanced: "深入" }[contract.depth]}</dd></div>
    <div><dt className="font-medium">先修条件</dt><dd><ul className="mt-1 space-y-2">{(contract.prerequisites || []).map((prerequisite, index) => <li key={index} className="[overflow-wrap:anywhere]">{prerequisite.name} · {prerequisite.status === "confirmed" ? "已确认" : "尚待确认"}<p className="text-muted-foreground">理由：{prerequisite.reason}</p></li>)}</ul>{!contract.prerequisites?.length && <p className="mt-1 text-muted-foreground">未声明先修条件</p>}</dd></div>
    <div><dt className="font-medium">证据要求</dt><dd><ul className="mt-1 space-y-3">{contract.evidence_requirements.map((requirement) => <li key={requirement.id} className="[overflow-wrap:anywhere]">{requirement.required ? "必需" : "可选"} · {requirement.description}<p className="text-muted-foreground">来源类型：{requirement.source_types?.join("、") || "未另列"}</p><p className="text-muted-foreground">指定证据：{requirement.evidence_ids?.join("、") || "未预先指定"}</p><span className="text-xs text-muted-foreground">{requirement.id}</span></li>)}</ul></dd></div>
    <div><dt className="font-medium">适用前提</dt><dd className="mt-1"><Values items={contract.applicability.conditions} /></dd></div>
    <div><dt className="font-medium">适用限制</dt><dd className="mt-1"><Values items={contract.applicability.limitations || []} empty="未另列限制" /></dd></div>
    <div className="text-muted-foreground"><dt className="font-medium">契约身份</dt><dd className="mt-1 break-all font-mono">{contract.contract_id} · 版本 {contract.version}</dd></div>
    {contract.approval && <div className="text-muted-foreground"><dt className="font-medium">用户确认记录</dt><dd className="mt-1 [overflow-wrap:anywhere]">{contract.approval.confirmed_by} · {contract.approval.confirmed_at}</dd></div>}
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
  const [text, setText] = useState(() => JSON.stringify(initialContract ? { ...initialContract, version: initialContract.version + 1, approval: null } : blankDraft(), null, 2));
  const [review, setReview] = useState<Review | null>(null);
  const [confirmedBy, setConfirmedBy] = useState("");
  const [reason, setReason] = useState("");
  const [projectKey, setProjectKey] = useState("local-classroom");
  const [resourcePolicy, setResourcePolicy] = useState<CreateConfirmation["resource_policy_version"]>("cost-control-v1");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState<"review" | "submit" | null>(null);
  const [error, setError] = useState("");
  const requestIdentity = useRef<{ signature: string; key: string } | null>(null);
  const inFlight = useRef(false);

  async function inspectContract() {
    if (inFlight.current) return;
    inFlight.current = true; setBusy("review"); setError(""); setReview(null); setConfirmed(false);
    try {
      const draft: unknown = JSON.parse(text);
      const query = mode === "create" ? `?resource_policy_version=${resourcePolicy}` : "";
      const result = await harnessRequest<Review>(`/api/v1/harness/contracts/preview${query}`, jsonRequest(draft));
      setReview(result);
    } catch (cause) { setError(harnessErrorMessage(cause)); }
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
    <DialogContent className="[&>button:last-child]:grid [&>button:last-child]:size-11 [&>button:last-child]:place-items-center [&>button:last-child]:top-2 [&>button:last-child]:right-2 sm:max-w-3xl" onEscapeKeyDown={(event) => { if (busy) event.preventDefault(); }} onPointerDownOutside={(event) => { if (busy) event.preventDefault(); }}>
      <DialogHeader className="pr-10"><DialogTitle>{mode === "create" ? "确认完整学习契约，建立任务" : "确认新契约，建立候选版本"}</DialogTitle><DialogDescription className="text-sm leading-relaxed">{mode === "create" ? "核对学习契约与资源政策。统一成本政策创建零额度账户；完成明确授权与启用后，另行继续任务。" : "新版本保留历史成果与资源账本；准备期间最近确认版继续可读。创建后需另行继续执行。"}</DialogDescription></DialogHeader>
      {mode === "create" && <label className="block space-y-2 text-sm">资源政策<select className="min-h-11 w-full rounded border bg-background p-2" value={resourcePolicy} disabled={busy !== null} onChange={(event) => { setResourcePolicy(event.target.value as typeof resourcePolicy); setReview(null); setConfirmed(false); }}><option value="cost-control-v1">统一成本账户（创建不发额度）</option><option value="legacy-default">原默认政策（按原配置授权）</option><option value="hy4-autonomy-v1">原 Hy4 9000 秒 / 360 次政策</option></select></label>}
      {mode === "create" && <label className="block space-y-2 text-sm">项目标识<Input value={projectKey} readOnly={busy !== null} maxLength={128} className="min-h-11" onChange={(event) => { setProjectKey(event.target.value); setConfirmed(false); }} /><span className="block text-muted-foreground">同一项目同时最多一个未结束任务。</span></label>}
      <label className="block space-y-2 text-sm">完整学习契约 JSON<Textarea aria-label="完整学习契约 JSON" className="min-h-64 min-w-0 font-mono text-sm" value={text} readOnly={busy !== null} spellCheck={false} onChange={(event) => { setText(event.target.value); setReview(null); setConfirmed(false); setError(""); }} /></label>
      <p className="text-sm text-muted-foreground">请补齐空白字段或粘贴已有草案。核对会校验结构和范围，并计算本次确切契约哈希；不会调用模型或代替用户授权。</p>
      <Button type="button" variant="outline" className="min-h-11 justify-self-start" disabled={busy !== null || !text.trim()} onClick={() => void inspectContract()}>{busy === "review" ? "正在核对…" : "核对契约"}</Button>
      {review && <section aria-label="待确认的完整契约" className="min-w-0 space-y-4 rounded-xl border border-border p-4">
        <h3 className="font-medium">请逐项核对以下完整契约</h3>
        <HarnessContractView contract={review.contract} />
        <p className="break-all font-mono text-xs text-muted-foreground">SHA-256：{review.contract_hash}</p>
        <label className="block space-y-2 text-sm">确认人<Input value={confirmedBy} readOnly={busy !== null} className="min-h-11" maxLength={2000} autoComplete="name" onChange={(event) => { setConfirmedBy(event.target.value); setConfirmed(false); }} /></label>
        <label className="block space-y-2 text-sm">授权理由<Textarea value={reason} readOnly={busy !== null} maxLength={2000} onChange={(event) => { setReason(event.target.value); setConfirmed(false); }} placeholder={mode === "create" ? "说明本次学习契约与初始资源授权" : "说明目标、范围或版本调整的原因"} /></label>
        {mode === "create" && <p className="break-all text-xs text-muted-foreground">资源政策 {String(review.resource_policy?.version ?? "legacy-default")} · {review.resource_policy_hash}。{resourcePolicy === "cost-control-v1" ? "此确认不增加任何资源数额。" : "创建采用已显示的原政策资源数额；共享账户启用时须先完成政策交接。"}</p>}
        <label className="flex min-h-11 cursor-pointer items-start gap-3 py-3 text-sm leading-relaxed"><input type="checkbox" className="mt-1 size-5 shrink-0 accent-primary" checked={confirmed} disabled={busy !== null} onChange={(event) => setConfirmed(event.target.checked)} /><span>{mode === "create" ? "我已核对上述完整契约和资源政策，明确确认建立该任务；额度授权以所选政策为准。" : "我已核对上述完整新契约，明确确认建立新候选版本；本操作不追加资源，也不切换当前确认版。"}</span></label>
      </section>}
      {error && <p role="alert" className="whitespace-pre-wrap text-sm text-destructive [overflow-wrap:anywhere]">{error}</p>}
      <DialogFooter><Button type="button" variant="outline" className="min-h-11" disabled={busy !== null} onClick={onClose}>返回</Button><Button type="button" className="min-h-11" disabled={busy !== null || !review || !confirmed || !confirmedBy.trim() || !reason.trim() || (mode === "create" && !projectKey.trim())} onClick={() => void submit()}>{busy === "submit" ? "提交中…" : mode === "create" ? "确认契约并建立任务" : "确认契约并建立新版本"}</Button></DialogFooter>
    </DialogContent>
  </Dialog>;
}
