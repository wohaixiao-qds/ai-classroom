"""System outline products/checkpoints; no course generation or publication side effects."""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from app.core import harness_store as store
from app.core.artifacts import atomic_json, file_hash
from app.core.call_budget import HarnessExecutionIdentity
from app.core.harness_resources import cost_control_enabled, review_progress
from app.core.trace import digest
from app.schemas.outline_harness import OutlineReviewItem, SystemOutline
from app.services import research_cost
from app.services.harness_outline_research import requirements

VERSION = "outline-independent-review-v1"


def policy_hash() -> str:
    root = Path(__file__).resolve().parents[1]
    return digest(
        {
            "version": VERSION,
            "model": "workbuddy/hy4flash-free",
            "sdk_retries": 0,
            "backup": False,
            "timeout": 300,
            "author_tokens": 32768,
            "review_tokens": 16384,
            "files": {
                p: hashlib.sha256((root / p).read_bytes()).hexdigest()
                for p in (
                    "services/system_outline.py",
                    "services/outline_provenance.py",
                    "services/system_outline_contracts.py",
                    "agent/system_outline.py",
                    "schemas/outline_harness.py",
                    "core/harness_outline_store.py",
                    "core/react.py",
                    "services/curriculum_learning.py",
                    "services/research_cost.py", "core/cost_business.py",
                )
            },
        }
    )


def accepted_inputs(task_id: str) -> dict[str, Any]:
    snapshot = store.get_runtime_snapshot(task_id)
    manifest = snapshot["revision"]["manifest"]
    if manifest.get("artifact_type") != "system_outline":
        raise ValueError("system_outline required")
    research = next(w for w in snapshot["work_items"] if w["work_key"] == "curriculum_research")
    if research["status"] != "accepted" or research["accepted_hash"] != research["candidate_hash"]:
        raise ValueError("curriculum_research must be accepted before outline composition")
    artifact = json.loads(
        store._verify_artifact(research["accepted_ref"], research["accepted_hash"])
    )
    intent = manifest["outline_intent"]
    if (
        artifact["intent_hash"] != digest(intent)
        or digest(artifact["report"]) != artifact["report_hash"]
    ):
        raise ValueError("accepted research/intent binding changed")
    used = {eid for e in artifact["report"]["entries"] for eid in e["excerpt_ids"]}
    evidence = {}
    for eid in sorted(used):
        reference = artifact["excerpts"][eid]
        page = artifact["source_snapshots"][reference["url"]]
        if hashlib.sha256(page["body"].encode()).hexdigest() != reference["sha256"]:
            raise ValueError("accepted research source bytes changed")
        evidence[eid] = {
            **reference,
            "quote": page["body"][reference["start"] : reference["end"]],
            "text": page["body"][max(0, reference["start"] - 200) : reference["end"] + 200],
        }
    from app.services.outline_provenance import effective

    provenance = effective(task_id)
    if provenance and provenance["version"] == 0 and not manifest.get("outline_rerun"):
        provenance = None
    return {
        **({"effective_provenance": provenance} if provenance else {}),
        "intent": intent,
        "intent_hash": digest(intent),
        "requirements": requirements(intent),
        "research_candidate_hash": research["accepted_hash"],
        "research_report_hash": artifact["report_hash"],
        "report": artifact["report"],
        "evidence": evidence,
    }


def validate_outline(value: dict[str, Any], inputs: dict[str, Any]) -> dict[str, Any]:
    outline = SystemOutline.model_validate(value, strict=True).model_dump(mode="json")
    nodes = {n["id"]: n for n in outline["nodes"]}
    errors = []
    if len(nodes) != len(outline["nodes"]):
        errors.append("nodes.id重复")
    courses = {n["id"] for n in nodes.values() if n["role"] == "course"}
    order = outline["reading_order"]
    if set(order) != courses or len(order) != len(set(order)):
        errors.append("reading_order须无重复且恰好覆盖全部course节点")
    positions = {key: i for i, key in enumerate(order)}
    wanted, covered = set(inputs["requirements"]), set()
    entries = {e["id"]: e for e in inputs["report"]["entries"]}
    for node in nodes.values():
        key = node["id"]
        if len(node["requirement_ids"]) != len(set(node["requirement_ids"])):
            errors.append(key + ".requirement_ids重复")
        if not set(node["requirement_ids"]) <= wanted:
            errors.append(key + ".requirement_ids含未知目标；合法=" + str(sorted(wanted)))
        parent = node["parent_id"]
        if parent and (
            parent not in nodes
            or nodes[parent]["role"] != "group"
            or parent == key
            or nodes[parent]["parent_id"] is not None
        ):
            errors.append(key + ".parent_id须为顶层group，最多篇→课两层")
        if node["role"] == "group":
            if node["parent_id"] or node["prerequisite_ids"]:
                errors.append(key + "：group不作为课程先修或嵌套篇")
            descendants = [n for n in nodes.values() if n["parent_id"] == key]
            if not descendants or not set(node["requirement_ids"]) <= {
                r for n in descendants for r in n["requirement_ids"]
            }:
                errors.append(key + "：组织目标须由下属课程承接")
        else:
            covered.update(node["requirement_ids"])
            if (
                not node["operations"]
                or not node["pass_criteria"]
                or not node["evidence_requirements"]
            ):
                errors.append(key + "：course必须有operations/pass_criteria/evidence_requirements")
            if not node["source_ids"]:
                errors.append(key + ".source_ids须关联已接受报告")
            if any(
                previous not in courses or positions.get(previous, 999) >= positions.get(key, -1)
                for previous in node["prerequisite_ids"]
            ):
                errors.append(key + ".prerequisite_ids须为学习顺序中更早的course；禁止环")
        for section in ("concepts", "methods", "experiences"):
            arrangement = node[section]
            if not set(arrangement["research_entry_ids"]) <= set(node["source_ids"]):
                errors.append(key + "." + section + "引用须列入本节点source_ids")
            if not set(arrangement["delegated_to"]) <= courses - {key}:
                errors.append(key + "." + section + ".delegated_to含未知/自身节点")
        if not set(node["source_ids"]) <= entries.keys():
            errors.append(key + ".source_ids含未知研究entry；合法=" + str(sorted(entries)))
        for field in ("operations", "pass_criteria", "evidence_requirements"):
            ids = [row["id"] for row in node[field]]
            if len(ids) != len(set(ids)):
                errors.append(key + "." + field + ".id重复")
    if wanted - covered:
        errors.append("必需目标未由可出课节点承接：" + str(sorted(wanted - covered)))
    if errors:
        raise ValueError("；".join(errors))
    return outline


def review_claims(outline: dict[str, Any], inputs: dict[str, Any]) -> list[dict[str, Any]]:
    entries = {e["id"]: e for e in inputs["report"]["entries"]}

    def evidence(selected: list[dict[str, Any]]) -> dict[str, Any]:
        return {eid: inputs["evidence"][eid] for e in selected for eid in e["excerpt_ids"]}

    leaves = []
    for node in outline["nodes"]:
        selected = [entries[key] for key in node["source_ids"]]
        leaves.append(
            {
                "id": "node:" + node["id"],
                "node": node,
                "intent": inputs["intent"],
                "research_entries": selected,
                "evidence": evidence(selected),
                "prerequisites": [
                    n for n in outline["nodes"] if n["id"] in node["prerequisite_ids"]
                ],
                "rules_version": VERSION,
            }
        )
    aggregates = [
        {
            "id": "coverage:" + key,
            "requirement": text,
            "nodes": [n for n in outline["nodes"] if key in n["requirement_ids"]],
            "rules_version": VERSION,
        }
        for key, text in inputs["requirements"].items()
    ]
    aggregates.append(
        {
            "id": "outline:organization",
            "intent": inputs["intent"],
            "outline": outline,
            "research_report_hash": inputs["research_report_hash"],
            "rules_version": VERSION,
        }
    )
    claims = [*leaves, *aggregates]
    if "effective_provenance" in inputs:
        for claim in claims:
            if "intent" in claim:
                claim["historical_confirmed_intent"] = claim.pop("intent")
            claim["review_target"] = (
                "只审本check的node/nodes/outline当前字段；historical_confirmed_intent为冻结历史，"
                "其旧reason不是当前候选断言。归属以effective_provenance为准。"
            )
            claim["effective_provenance"] = inputs["effective_provenance"]
    return claims


def findings_for(
    item: dict[str, Any], outline: dict[str, Any], inputs: dict[str, Any]
) -> list[dict[str, Any]]:
    parsed = OutlineReviewItem.model_validate(item, strict=True).model_dump(mode="json")
    if (parsed["verdict"] == "supported") != (not parsed["findings"]):
        raise ValueError("supported必须无findings，非supported必须有具体findings")
    result = []
    for finding in parsed["findings"]:
        if (
            finding["node_id"] is not None
            and finding["node_id"] not in {n["id"] for n in outline["nodes"]}
            or finding["requirement_id"] is not None
            and finding["requirement_id"] not in inputs["requirements"]
            or not set(finding["evidence_ids"]) <= inputs["evidence"].keys()
        ):
            raise ValueError("finding节点/目标/证据ID未知")
        if "effective_provenance" in inputs:
            target = next(
                (node for node in outline["nodes"] if node["id"] == finding["node_id"]),
                outline,
            )
            value: Any = target
            for part in finding["field"].split("."):
                if not isinstance(value, dict) or part not in value:
                    raise ValueError("finding.field不在当前被审节点/大纲中")
                value = value[part]
            candidates = [json.dumps(value, ensure_ascii=False), json.dumps(
                {finding["field"]: value}, ensure_ascii=False
            )]
            if isinstance(value, str):
                candidates.append(value)
            assertion = "".join(finding["assertion"].split())
            if not any(assertion in "".join(text.split()) for text in candidates):
                raise ValueError(
                    "finding.assertion不是当前被审字段原句；研究上下文不能冒充节点断言"
                )
        if finding["responsible_work_key"] == "curriculum_research" and finding["defect"] not in {
            "evidence_missing",
            "factual_conflict",
            "applicability",
        }:
            raise ValueError("目录/组织/目标问题只能回outline_compose")
        anchor = {
            k: finding[k]
            for k in (
                "issue_key",
                "node_id",
                "requirement_id",
                "field",
                "defect",
                "evidence_target",
                "repair_action",
                "repair_target",
                "responsible_work_key",
            )
        }
        result.append(
            {
                **finding,
                "check_id": parsed["id"],
                "issue_id": "issue-" + digest({"check_id": parsed["id"], **anchor})[:24],
                "severity": 3 if parsed["verdict"] == "unsupported" else 1,
            }
        )
    if len({f["issue_id"] for f in result}) != len(result):
        raise ValueError("重复具体问题")
    return result


def verify_review_report(
    report: dict[str, Any], artifact: dict[str, Any], candidate_hash: str
) -> list[dict[str, Any]]:
    outline, inputs = artifact["outline"], artifact["inputs"]
    validate_outline(outline, inputs)
    claims = review_claims(outline, inputs)
    expected = {c["id"]: digest(c) for c in claims}
    if (
        report.get("rules_version") != VERSION
        or report.get("candidate_hash") != candidate_hash
        or report.get("input_hash") != digest(inputs)
        or report.get("checks") != expected
        or report.get("intent_hash") != inputs["intent_hash"]
        or report.get("research_candidate_hash") != inputs["research_candidate_hash"]
    ):
        raise ValueError("review report exact input/candidate/rules binding changed")
    items = report["items"]
    ids = [i["id"] for i in items]
    if set(ids) != expected.keys() or len(ids) != len(set(ids)):
        raise ValueError("review_incomplete:检查缺项/重复/未知ID")
    return [f for item in items for f in findings_for(item, outline, inputs)]


def verify_checkpoint(
    connection: sqlite3.Connection, checkpoint: Any, work: sqlite3.Row, envelope: dict[str, Any]
) -> None:
    revision = store._revision_record(connection, work["revision_id"])
    origin = connection.execute(
        "SELECT * FROM harness_attempts WHERE attempt_id=?", (checkpoint["attempt_id"],)
    ).fetchone()
    binding, context, state = (envelope[k] for k in ("binding", "context", "state"))
    expected = {
        "task_id": revision["task_id"],
        "revision_id": work["revision_id"],
        "work_item_id": work["work_item_id"],
        "attempt_id": checkpoint["attempt_id"],
        "input_fingerprint": work["input_fingerprint"],
        "contract_hash": revision["contract_hash"],
        "context_hash": digest(context),
    }
    if (
        revision["manifest"].get("artifact_type") != "system_outline"
        or work["work_key"] not in {"outline_compose", "outline_review"}
        or envelope["kind"] != work["kind"]
        or origin is None
        or origin["work_item_id"] != work["work_item_id"]
        or binding.get("owner_epoch") != origin["owner_epoch"]
        or binding.get("budget_run_id") != origin["budget_run_id"]
        or any(binding.get(k) != v for k, v in expected.items())
        or checkpoint["input_fingerprint"] != work["input_fingerprint"]
        or context["inputs"]["intent_hash"] != digest(revision["manifest"]["outline_intent"])
        or not store._is_sha256(binding.get("policy_hash"))
        or type(state.get("turns")) is not int
        or state["turns"] < 0
        or (not cost_control_enabled(revision["manifest"])
            and state["turns"] > state["turn_limit"])
        or state.get("outline_hash") != (digest(state["outline"]) if state.get("outline") else None)
    ):
        raise store.HarnessValidationError("outline checkpoint identity/state changed")
    research_cost.bind(state, revision["manifest"], restored=True)
    if state.get("outline"):
        validate_outline(state["outline"], context["inputs"])


def feedback_handoff(
    snapshot: dict[str, Any], work: dict[str, Any], latest: dict[str, Any] | None,
) -> dict[str, str] | None:
    """Admit only a real user's exact rejection root or its attributable descendants."""
    if latest is None:
        return None
    from app.core import cost_checkpoint

    resource = cost_checkpoint.compatibility(work, snapshot["revision"], latest, policy_hash())
    if resource is not None:
        return {"resource_handoff": "explicit", **resource["marker"]}
    from app.services.outline_provenance import handoff

    provenance_marker = handoff(snapshot, work, latest)
    if provenance_marker:
        return provenance_marker
    binding = latest["envelope"]["binding"]
    marker = binding.get("user_feedback_handoff")
    target_policy = policy_hash()
    if binding["policy_hash"] == target_policy and marker is None:
        return None
    receipt = store.read_system_outline_repair_handoff(
        snapshot["task"]["task_id"], work["work_item_id"],
        decision_id=marker.get("decision_id") if isinstance(marker, dict) else None,
    )
    if receipt is None or receipt["to_policy_hash"] != target_policy:
        raise ValueError("outline policy_incompatible; no exact user rejection handoff")
    expected = {
        "task_id": snapshot["task"]["task_id"],
        "revision_id": snapshot["revision"]["revision_id"],
        "work_item_id": work["work_item_id"],
        "budget_run_id": snapshot["task"]["active_budget_run"]["budget_run_id"],
        "input_fingerprint": work["input_fingerprint"],
    }
    if (any(receipt.get(key) != value or binding.get(key) != value
            for key, value in expected.items())
            or receipt["manifest_hash"] != snapshot["revision"]["manifest_hash"]):
        raise ValueError("outline user feedback handoff identity changed")
    root = receipt["from_checkpoint"]
    expected_marker = {"decision_id": receipt["decision_id"],
                       "receipt_hash": receipt["receipt_hash"]}
    is_root = all(latest.get(key) == value for key, value in root.items())
    if is_root:
        if (binding["policy_hash"] != receipt["from_policy_hash"]
                or digest(latest["envelope"]["state"]) != receipt["state_hash"]
                or digest(latest["envelope"]["context"]) != receipt["context_hash"]):
            raise ValueError("outline user rejection root changed")
    else:
        original = json.loads(store._verify_artifact(root["artifact_ref"], root["artifact_hash"]))
        state, prior = latest["envelope"]["state"], original["state"]
        if (binding["policy_hash"] != target_policy or marker != expected_marker
                or state["turn_limit"] != prior["turn_limit"]
                or state["turns"] < prior["turns"]
                or (not cost_control_enabled(snapshot["revision"]["manifest"])
                    and state["turns"] > state["turn_limit"])):
            raise ValueError("outline user feedback descendant changed policy or counters")
    return expected_marker


def stage_state(
    snapshot: dict[str, Any], work: dict[str, Any], latest: dict[str, Any] | None
) -> dict[str, Any]:
    from app.services.curriculum_learning import recall

    feedback_handoff(snapshot, work, latest)
    state = (
        copy.deepcopy(latest["envelope"]["state"])
        if latest
        else {
            "artifact_type": "system_outline_stage",
            "role": work["work_key"],
            "turns": 0,
            "turn_limit": snapshot["revision"]["manifest"]["resource_policy"][
                "research_author_turns"
            ],
            "outline": None,
            "outline_hash": None,
            "phase": "composing",
            "issues": [],
            "history": [],
            "tombstones": [],
            "review_cache": {},
            "issue_progress": [],
            "review_batches": [],
            "findings": [],
            "stagnant_turns": 0,
        }
    )
    from app.core import cost_checkpoint

    if latest is not None:
        projected = cost_checkpoint.project_state(latest, snapshot["revision"], work, policy_hash())
        if projected is not None:
            state = projected
    from app.services.outline_provenance import boundary

    input_boundary = boundary(snapshot["task"]["task_id"], work["work_item_id"])
    if input_boundary and state.get("provenance_input_boundary") != input_boundary:
        state["provenance_input_boundary"] = input_boundary
        state["input_stagnant_turns"] = 0
    state["user_feedback"] = store.read_system_outline_feedback(snapshot["task"]["task_id"])
    manifest = snapshot["revision"]["manifest"]
    research_cost.bind(state, manifest, restored=bool(latest))
    if work["work_key"] == "outline_compose":
        reviewer = next(w for w in snapshot["work_items"] if w["work_key"] == "outline_review")
        prior = store.read_latest_checkpoint(reviewer["work_item_id"])
        if prior and prior["envelope"]["state"].get("findings"):
            state["findings"] = prior["envelope"]["state"]["findings"]
            state["issues"] = [f["field"] + ":" + f["repair_action"] for f in state["findings"]]
        if cost_control_enabled(manifest) and prior:
            reviewer_state = prior["envelope"]["state"]
            candidate_ref = reviewer.get("review_report_ref")
            candidate_hash = reviewer.get("review_report_hash")
            report = (
                json.loads(store._verify_artifact(candidate_ref, candidate_hash))
                if candidate_ref and candidate_hash
                else reviewer_state.get("cost_review_report")
            )
            if report:
                producer_hash = report["candidate_hash"]
                producer_ref = reviewer_state.get("cost_review_candidate_ref")
                # Durable report includes an exact candidate artifact reference.
                if not producer_ref:
                    producer_ref = report.get("cost_candidate_ref")
                if not producer_ref:
                    raise ValueError("complete outline review candidate reference required")
                artifact = json.loads(store._verify_artifact(producer_ref, producer_hash))
                if digest(artifact["outline"]) == state.get("outline_hash"):
                    research_cost.outline_record(
                        state,
                        {
                            "task_id": snapshot["task"]["task_id"],
                            "revision_id": snapshot["revision"]["revision_id"],
                        },
                        {"inputs": artifact["inputs"]},
                        report,
                        artifact,
                        producer_hash,
                        {
                            "kind": "outline-independent-review",
                            "checkpoint": {
                                k: prior[k]
                                for k in ("checkpoint_id", "artifact_ref", "artifact_hash")
                            },
                        },
                    )
    if cost_control_enabled(manifest):
        research_cost.outline_user_feedback(state,
            {"task_id": snapshot["task"]["task_id"],
             "revision_id": snapshot["revision"]["revision_id"]},
            {"inputs": accepted_inputs(snapshot["task"]["task_id"])})
    state["recalled_lessons"] = recall(agent=work["work_key"])
    return state


def request_projection(snapshot: dict[str, Any], work: dict[str, Any]) -> dict[str, Any]:
    from app.agent.system_outline import author_request, review_request
    from app.core.call_budget import model_request_units

    if work["status"] in {"accepted", "awaiting_review", "candidate_saved"}:
        return {"mode": "immutable_delivery_or_reuse", "request_hash": None}
    research = next(w for w in snapshot["work_items"] if w["work_key"] == "curriculum_research")
    if research["status"] != "accepted":
        return {"mode": "waiting_for_research", "request_hash": None}
    state = stage_state(snapshot, work, store.read_latest_checkpoint(work["work_item_id"]))
    if work["work_key"] == "outline_compose":
        if cost_control_enabled(snapshot["revision"]["manifest"]):
            admission = research_cost.outline_decision(state)
            if not admission["allowed"]:
                return {"mode": "business_wait", "request_hash": None,
                        "blocking_reason": admission["reason_code"],
                        "continuation": admission}
        state["turns"] += 1
        request = author_request(state, accepted_inputs(snapshot["task"]["task_id"]))
    else:
        producer = next(w for w in snapshot["work_items"] if w["work_key"] == "outline_compose")
        if producer["status"] not in {"awaiting_review", "accepted"}:
            return {"mode": "waiting_for_delivery", "request_hash": None}
        artifact = json.loads(
            store._verify_artifact(producer["candidate_ref"], producer["candidate_hash"])
        )
        pending, _context, request = review_request(
            state, artifact, producer["candidate_hash"], policy_hash()
        )
        if not pending:
            return {"mode": "complete_cached_review", "request_hash": None}
    return {
        "mode": "model",
        "request_hash": digest(request),
        "model": request["model"],
        "output_tokens": request["max_tokens"],
        "projected_request_units": model_request_units(request),
        "timeout_seconds": 300,
        "sdk_retries": 0,
        "application_backup": False,
    }


class OutlineCheckpoint:
    def __init__(
        self, identity: HarnessExecutionIdentity, owner_token: str, work_plan: dict[str, Any]
    ) -> None:
        self.identity, self.owner_token = identity, owner_token
        self.expected_request_hash = work_plan["source_hashes"].get("outline_request_hash")
        self.request_verified = False
        self.policy = policy_hash()
        revision = store.get_current_revision(identity.task_id)
        self.manifest = revision["manifest"]
        self.cost_enabled = cost_control_enabled(self.manifest)
        work = store.get_work_item(identity.work_item_id)
        self.role = work["work_key"]
        self.inputs = accepted_inputs(identity.task_id)
        self.context = {"inputs": self.inputs}
        self.binding = {
            **identity.safe_record(),
            "attempt_id": identity.attempt_id,
            "input_fingerprint": work["input_fingerprint"],
            "contract_hash": revision["contract_hash"],
            "context_hash": digest(self.context),
            "policy_hash": self.policy,
        }
        latest = store.read_latest_checkpoint(identity.work_item_id)
        from app.services.harness_research_checkpoint import checkpoint_source

        if (
            work_plan["source_hashes"]["checkpoint"] != checkpoint_source(latest)
            or work_plan["source_hashes"].get("outline_policy") != self.policy
        ):
            raise ValueError("outline checkpoint/policy changed after planning")
        self.latest_id = latest["checkpoint_id"] if latest else None
        snapshot = store.get_runtime_snapshot(identity.task_id)
        marker = feedback_handoff(snapshot, work, latest)
        if marker:
            if marker.get("resource_handoff") == "explicit":
                self.binding["resource_policy_handoff"] = {
                    key: value for key, value in marker.items() if key != "resource_handoff"}
            else:
                self.binding["provenance_handoff" if "correction_id" in marker
                             else "user_feedback_handoff"] = marker
        self.state = stage_state(snapshot, work, latest)
        self._cost_previous = copy.deepcopy(self.state)
        if latest and latest["envelope"]["context"] != self.context:
            self.state.setdefault("input_history", []).append(latest["envelope"]["context"])

    def guard(self) -> None:
        store.require_attempt_owner(
            attempt_id=self.identity.attempt_id, owner_token=self.owner_token
        )
        if policy_hash() != self.policy:
            raise ValueError("outline source changed during execution")
        from app.core import cost_checkpoint

        cost_checkpoint.guard(store.get_current_revision(self.identity.task_id),
                              store.get_work_item(self.identity.work_item_id), self.binding)
        if self.binding.get("provenance_handoff"):
            from app.services.outline_provenance import handoff
            snapshot = store.get_runtime_snapshot(self.identity.task_id)
            work = store.get_work_item(self.identity.work_item_id)
            latest = store.read_latest_checkpoint(self.identity.work_item_id)
            if handoff(snapshot, work, latest) != self.binding["provenance_handoff"]:
                raise ValueError("effective provenance handoff changed during execution")
        marker = self.binding.get("user_feedback_handoff")
        if marker:
            receipt = store.read_system_outline_repair_handoff(
                self.identity.task_id, self.identity.work_item_id,
                decision_id=marker["decision_id"],
            )
            if (receipt is None or receipt["receipt_hash"] != marker["receipt_hash"]
                    or receipt["to_policy_hash"] != self.policy):
                raise ValueError("outline user rejection receipt changed during execution")

    def verify_request(self, request: dict[str, Any]) -> None:
        if not self.request_verified:
            if digest(request) != self.expected_request_hash:
                raise ValueError("outline next request changed after recovery preflight")
            self.request_verified = True

    def persist(self) -> None:
        self.guard()
        work = store.get_work_item(self.identity.work_item_id)
        research_cost.validate(self.state, self._cost_previous)
        envelope = {
            "schema_version": 1,
            "kind": work["kind"],
            "binding": self.binding,
            "context": self.context,
            "state": self.state,
        }
        reference = (
            f"{self.identity.task_id}/{self.identity.revision_id}/"
            f"{self.identity.work_item_id}/checkpoints/{self.identity.attempt_id}/{digest(envelope)}.json"
        )
        path = store._ARTIFACT_ROOT / reference
        if not path.exists():
            atomic_json(path, envelope, expected_hash="missing", before_commit=self.guard)
        saved = store.save_checkpoint(
            attempt_id=self.identity.attempt_id,
            owner_token=self.owner_token,
            artifact_ref=reference,
            artifact_hash=file_hash(path),
            expected_latest_checkpoint_id=self.latest_id,
        )
        self.latest_id = saved["checkpoint_id"]
        self._cost_previous = copy.deepcopy(self.state)


def enrich(snapshot: dict[str, Any]) -> dict[str, Any]:
    for work in snapshot["work_items"]:
        if work["work_key"] not in {"outline_compose", "outline_review"}:
            continue
        work.pop("domain_unavailable", None)
        work["outline_policy"] = policy_hash()
        try:
            projection = request_projection(snapshot, work)
        except ValueError:
            projection = {"mode": "incompatible_checkpoint", "request_hash": None}
            work["checkpoint_reason"] = "outline_policy_incompatible"
        except store.HarnessStoreError:
            projection = {"mode": "invalid_checkpoint", "request_hash": None}
            work["checkpoint_reason"] = "outline_checkpoint_invalid"
        budget = snapshot["task"]["active_budget_run"]
        if (not cost_control_enabled(snapshot["revision"]["manifest"])
                and projection.get("mode") == "model") and (
            budget["active_time_limit_seconds"] - budget["used"].get("active_time_seconds", 0) < 300
        ):
            projection["blocking_reason"] = "outline_next_request_time_insufficient"
        if projection.get("blocking_reason"):
            work["checkpoint_reason"] = projection["blocking_reason"]
        work["local_resources"] = projection
        work["outline_request_hash"] = projection["request_hash"]
        if work.get("checkpoint"):
            try:
                checkpoint = store.read_latest_checkpoint(work["work_item_id"])
                if checkpoint and checkpoint["envelope"]["binding"]["policy_hash"] != policy_hash():
                    try:
                        feedback_handoff(snapshot, work, checkpoint)
                    except ValueError:
                        work["checkpoint_reason"] = "outline_policy_incompatible"
                if checkpoint and work["work_key"] == "outline_compose":
                    from app.services.outline_provenance import no_progress
                    state = stage_state(snapshot, work, checkpoint)
                    if (not cost_control_enabled(snapshot["revision"]["manifest"])
                            and state["turns"] >= state["turn_limit"]):
                        work["checkpoint_reason"] = "outline_author_turns_exhausted"
                    if no_progress(state) >= 2:
                        work["checkpoint_reason"] = "outline_no_progress"
                if (
                    checkpoint
                    and (progress_since_boundary(
                        stage_state(snapshot, work, checkpoint)) or [{}])[-1].get(
                        "no_progress", 0
                    )
                    >= 2
                ):
                    work["checkpoint_reason"] = "outline_no_progress"
            except (ValueError, KeyError, store.HarnessStoreError):
                work["checkpoint_reason"] = "outline_checkpoint_invalid"
        if work["work_key"] == "outline_review":
            producer = next(w for w in snapshot["work_items"] if w["work_key"] == "outline_compose")
            work["outline_dependency_hash"] = producer["candidate_hash"]
            if producer["status"] == "awaiting_review":
                try:
                    with store._read_connection() as connection:
                        from app.core.harness_outline_store import delivery

                        row = connection.execute(
                            "SELECT * FROM harness_work_items WHERE work_item_id=?",
                            (producer["work_item_id"],),
                        ).fetchone()
                        assert row is not None
                        receipt = delivery(connection, row)
                    work["outline_delivered_dependency"] = producer["work_item_id"]
                    work["outline_delivery_hash"] = digest(receipt)
                except store.HarnessStoreError:
                    work["checkpoint_reason"] = "outline_delivery_invalid"
    review_work = next(w for w in snapshot["work_items"] if w["work_key"] == "outline_review")
    try:
        checkpoint = store.read_latest_checkpoint(review_work["work_item_id"])
    except store.HarnessStoreError:
        review_work["checkpoint_reason"] = "outline_checkpoint_invalid"
        return snapshot
    if checkpoint:
        try:
            latest_progress = (progress_since_boundary(
                stage_state(snapshot, review_work, checkpoint)) or [{}])[-1]
        except (ValueError, KeyError, store.HarnessStoreError):
            review_work["checkpoint_reason"] = "outline_checkpoint_invalid"
            return snapshot
        if (
            latest_progress.get("no_progress", 0) >= 2
            or latest_progress.get("recurred")
            or latest_progress.get("regressed")
        ):
            for work in snapshot["work_items"]:
                if work["status"] == "needs_revision":
                    work["checkpoint_reason"] = "outline_no_progress"
    return snapshot


def view(task_id: str) -> dict[str, Any] | None:
    snapshot = store.get_runtime_snapshot(task_id)
    research = next(w for w in snapshot["work_items"] if w["work_key"] == "curriculum_research")
    if research["candidate_hash"] is None:
        return None
    compose = next(w for w in snapshot["work_items"] if w["work_key"] == "outline_compose")
    review = next(w for w in snapshot["work_items"] if w["work_key"] == "outline_review")
    a = store.read_latest_checkpoint(compose["work_item_id"])
    r = store.read_latest_checkpoint(review["work_item_id"])
    state = a["envelope"]["state"] if a else {}
    rs = r["envelope"]["state"] if r else {}
    status, text = "no_saved_outline", "尚无已保存目录，等待编排"
    if state.get("outline"):
        status, text = "submitted", "已提交待审 · 正文尚未生成"
    if compose["status"] == "running":
        status, text = "composing", "正在编排或修订 · 已保存版本可读"
    if review["status"] == "running":
        status, text = "reviewing", "独立审查中 · 正文尚未生成"
    if compose["status"] == "needs_revision" or research["status"] == "needs_revision":
        status, text = "needs_revision", "需修订 · 查看具名问题与负责节点"
    if review["status"] == "accepted" and compose["status"] == "accepted":
        status, text = "system_review_passed", "目录独立审查通过 · 正文尚未生成"
    inputs = a["envelope"]["context"]["inputs"] if a else {}
    current_items = []
    if r and rs.get("outline") and rs.get("outline_hash") == state.get("outline_hash"):
        review_inputs = r["envelope"]["context"]["inputs"]
        # Accepted reports retain their original policy; in-flight repairs must re-review.
        review_policy = (r["envelope"]["binding"]["policy_hash"]
                         if compose["status"] == review["status"] == "accepted"
                         else policy_hash())
        current_items = [
            rs["review_cache"][c["id"]]["result"]
            for c in review_claims(rs["outline"], review_inputs)
            if rs.get("review_cache", {}).get(c["id"], {}).get("claim_hash") == digest(c)
            and rs["review_cache"][c["id"]].get("response_valid") is True
            and rs["review_cache"][c["id"]].get("policy_hash") == review_policy
        ]
    learning_history = []
    for attempt in snapshot["attempts"]:
        if attempt["work_item_id"] not in {compose["work_item_id"], review["work_item_id"]}:
            continue
        index = (
            Path(store._ARTIFACT_ROOT)
            / task_id
            / attempt["revision_id"]
            / attempt["work_item_id"]
            / "episodes"
            / attempt["attempt_id"]
            / "learning.json"
        )
        if index.exists():
            archived = json.loads(index.read_bytes())
            store._verify_artifact(archived["episode_ref"], archived["episode_hash"])
            learning_history.append({**archived, "attempt_id": attempt["attempt_id"]})
    return {
        "status": status,
        "status_text": text,
        "outline": state.get("outline"),
        "outline_hash": state.get("outline_hash"),
        "candidate_hash": compose["candidate_hash"],
        "research_candidate_hash": research["candidate_hash"],
        "review_items": current_items,
        "findings": rs.get("findings", []),
        "issue_progress": rs.get("issue_progress", []),
        "review_batches": rs.get("review_batches", []),
        "author_turns": state.get("turns", 0),
        "author_turn_limit": state.get("turn_limit", 20),
        "observations": state.get("react_observations", []),
        "issues": [*state.get("issues", []), *rs.get("issues", [])],
        "learning_history": learning_history,
        "sources": [
            {
                "entry_id": e["id"],
                "statement": e["statement"],
                "applicability": e["applicability"],
                "experience": e["experience"],
                "evidence": [inputs["evidence"][eid] for eid in e["excerpt_ids"]],
            }
            for e in inputs.get("report", {}).get("entries", [])
        ],
    }


def progress(
    state: dict[str, Any],
    items: list[dict[str, Any]],
    outline: dict[str, Any],
    inputs: dict[str, Any],
    candidate_hash: str,
) -> list[dict[str, Any]]:
    findings = [f for item in items for f in findings_for(item, outline, inputs)]
    history = state.setdefault("issue_progress", [])
    issues = {f["issue_id"]: f["severity"] for f in findings}
    active = progress_since_boundary(state)
    prior = active[-1] if active else None
    delta = review_progress(prior["issues"] if prior else {}, issues, history=active)
    record = {
        "candidate_hash": candidate_hash,
        "issues": issues,
        "findings": findings,
        "resolved": delta["resolved"],
        "persisted": delta["persisted"],
        "newly_detected": sorted(set(delta["introduced"]) - set(delta["recurring"])),
        "recurred": delta["recurring"],
        "regressed": delta["regressed"],
        "net_improvement": delta["net_improvement"],
        "progress": delta["progress"],
        "no_progress": (0 if prior is None or delta["progress"] else prior["no_progress"] + 1),
    }
    history.append(record)
    state["findings"] = findings
    return findings


def progress_since_boundary(state: dict[str, Any]) -> list[dict[str, Any]]:
    history: list[dict[str, Any]] = state.get("issue_progress", [])
    boundary_record = state.get("provenance_input_boundary")
    return history[boundary_record["issue_progress_length"]:] if boundary_record else history
