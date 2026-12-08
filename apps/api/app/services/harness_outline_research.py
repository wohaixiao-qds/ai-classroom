"""Owner/CAS snapshots and deterministic research-report checks for system outlines."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

from app.core import harness_store as store
from app.core.artifacts import atomic_json, file_hash
from app.core.call_budget import HarnessExecutionIdentity
from app.core.harness_resources import cost_control_enabled
from app.core.trace import digest
from app.schemas.outline_harness import CurriculumResearchReport, OutlineIntent
from app.services import curriculum_review as review_policy
from app.services import research_cost
from app.services.evidence import text_hash


def policy_hash() -> str:
    root = Path(__file__).resolve().parents[1]
    files = ("agent/curriculum_research.py", "services/harness_outline_research.py",
             "schemas/outline_harness.py", "agent/tools.py", "services/evidence.py", "core/llm.py",
             "core/react.py", "core/lessons.py", "services/curriculum_learning.py",
             "services/curriculum_review.py", "services/research_cost.py",
             "core/cost_business.py")
    return digest({"version": "curriculum-research-v1", "files": {
        p: hashlib.sha256((root / p).read_bytes()).hexdigest() for p in files},
        "model": "workbuddy/hy4flash-free", "backup": False, "sdk_retries": 0,
        "request": {"timeout": 300, "author_tokens": 32768, "review_tokens": 16384}})


def requirements(intent: dict[str, Any]) -> dict[str, str]:
    clean = OutlineIntent.model_validate(intent)
    return {"goal:overall": clean.learning_goal,
            **{"outcome:" + o.id: o.action + "；检查：" + o.evidence_of_mastery
               for o in clean.outcomes},
            **{"scope:" + digest(text)[:12]: text for text in clean.included}}


def validate_report(report: dict[str, Any], state: dict[str, Any],
                    intent: dict[str, Any]) -> list[str]:
    clean = CurriculumResearchReport.model_validate(report)
    errors: list[str] = []
    ids = [e.id for e in clean.entries]
    wanted = requirements(intent)
    if len(ids) != len(set(ids)):
        errors.append("entries.id重复")
    covered = set()
    graph = {e.id: e.prerequisite_ids for e in clean.entries}
    for e in clean.entries:
        covered.update(e.requirement_ids)
        if not set(e.requirement_ids) <= wanted.keys():
            errors.append(f"{e.id}.requirement_ids含未知ID，合法值：{list(wanted)}")
        if not set(e.prerequisite_ids) <= set(ids) or e.id in e.prerequisite_ids:
            errors.append(f"{e.id}.prerequisite_ids含未知/自身ID")
        if e.kind == "experience" and (e.experience is None or e.basis != "source_fact"):
            errors.append(f"{e.id}.experience须有公开实践对象且basis=source_fact，未知部分明确写未知")
        for identifier in e.excerpt_ids:
            excerpt = state["excerpts"].get(identifier)
            if not excerpt:
                errors.append(f"{e.id}.excerpt_ids未知摘录：{identifier}；先回读真实快照")
                continue
            page = state["pages"].get(excerpt["url"], {})
            body = page.get("body", "")
            if (text_hash(body) != excerpt["sha256"]
                    or not 0 <= excerpt["start"] < excerpt["end"] <= len(body)):
                errors.append(f"{e.id}.excerpt_ids快照身份/范围失效：{identifier}")
    if wanted.keys() - covered:
        errors.append("必需目标/范围缺条目承接：" + ",".join(wanted.keys() - covered))
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(key: str) -> None:
        if key in visiting:
            errors.append("先修关系存在环：" + key)
            return
        if key in visited:
            return
        visiting.add(key)
        for previous in graph.get(key, []):
            visit(previous)
        visiting.remove(key)
        visited.add(key)
    for identifier in ids:
        visit(identifier)
    return errors


def validate_state(envelope: dict[str, Any], *, current_policy: bool = True,
                   manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    if current_policy and envelope["binding"]["policy_hash"] != policy_hash():
        raise ValueError("curriculum checkpoint policy changed")
    state = envelope["state"]
    manifest = manifest if manifest is not None else research_cost.manifest_for(envelope)
    active = cost_control_enabled(manifest)
    research_cost.bind(state, manifest, restored=True)
    if (state.get("artifact_type") != "curriculum_research"
            or state["research_context_hash"] != digest(envelope["context"])
            or type(state["turns"]) is not int or state["turns"] < 0
            or type(state["turn_limit"]) is not int or state["turn_limit"] <= 0
            or (not active and state["turns"] > state["turn_limit"])):
        raise ValueError("curriculum checkpoint state invalid")
    for page in state["pages"].values():
        if not isinstance(page["body"], str) or text_hash(page["body"]) != page["sha256"]:
            raise ValueError("curriculum source snapshot changed")
    if state.get("report") and validate_report(state["report"], state,
                                               envelope["context"]["outline_intent"]):
        raise ValueError("curriculum report references invalid")
    if state.get("report_hash") != (digest(state["report"]) if state.get("report") else None):
        raise ValueError("curriculum report hash changed")
    return copy.deepcopy(state)


def _continuation_path(binding: dict[str, Any]) -> Path:
    return (Path(store._ARTIFACT_ROOT) / str(binding["task_id"]) / str(binding["revision_id"])
            / str(binding["work_item_id"]) / "curriculum-author-continuation.json")


def record_author_continuation(*, work_item_id: str, expected_checkpoint_hash: str,
                              expected_old_policy_hash: str, authorized_by: str,
                              authorization_reason: str) -> dict[str, Any]:
    """Record the explicitly approved, one-time 20→26 continuation; retain old bytes."""
    latest = store.read_latest_checkpoint(work_item_id)
    if latest is None or latest["artifact_hash"] != expected_checkpoint_hash:
        raise ValueError("exact curriculum continuation checkpoint changed")
    envelope = latest["envelope"]
    binding = envelope["binding"]
    task = store.get_task(binding["task_id"])
    revision = store.get_current_revision(binding["task_id"])
    state = validate_state(envelope, current_policy=False)
    if (task["status"] != "blocked" or task["owner_attempt_id"] is not None
            or task["active_budget_run"]["budget_run_id"] != binding["budget_run_id"]
            or revision["revision_id"] != binding["revision_id"]
            or binding["policy_hash"] != expected_old_policy_hash
            or state["turns"] != 20 or state["turn_limit"] != 20
            or state["report"] is not None or state["phase"] != "stopped"
            or revision["manifest"]["resource_policy"]["research_author_turns"] != 20
            or not authorized_by.strip() or not authorization_reason.strip()):
        raise ValueError("curriculum continuation does not match the authorized exhausted state")
    receipt = {"schema_version": 1, "kind": "curriculum_author_continuation",
        **{key: binding[key] for key in (
            "task_id", "revision_id", "work_item_id", "budget_run_id")},
        "manifest_hash": revision["manifest_hash"],
        "from_checkpoint": {key: latest[key] for key in (
            "checkpoint_id", "artifact_ref", "artifact_hash")},
        "from_policy_hash": expected_old_policy_hash, "to_policy_hash": policy_hash(),
        "state_hash": digest(state), "source_pages_hash": digest(state["pages"]),
        "author_turn_limit": 26, "additional_author_turns": 6,
        "authorized_by": authorized_by, "authorization_reason": authorization_reason}
    path = _continuation_path(binding)
    atomic_json(path, receipt, expected_hash="missing",
                binding={"kind": "harness_checkpoint", "target": work_item_id})
    return {"receipt": receipt, "receipt_hash": digest(receipt), "path": str(path)}


def _restore_author_state(latest: dict[str, Any], revision: dict[str, Any], *,
                          expected_policy: str | None = None) -> tuple[
        dict[str, Any], dict[str, Any] | None]:
    envelope = latest["envelope"]
    binding = envelope["binding"]
    path = _continuation_path(binding)
    target_policy = expected_policy or policy_hash()
    if not path.exists():
        state = validate_state(envelope, current_policy=False)
        if binding["policy_hash"] != target_policy:
            raise ValueError("curriculum policy changed")
        if state["turn_limit"] != revision["manifest"]["resource_policy"]["research_author_turns"]:
            raise ValueError("curriculum author authorization changed")
        return state, None
    receipt: dict[str, Any] = json.loads(path.read_bytes())
    root = receipt["from_checkpoint"]
    root_envelope = json.loads(store._verify_artifact(root["artifact_ref"], root["artifact_hash"]))
    original = validate_state(root_envelope, current_policy=False)
    is_root = all(latest[key] == root[key] for key in root)
    if (receipt.get("schema_version") != 1
            or receipt.get("kind") != "curriculum_author_continuation"
            or receipt.get("additional_author_turns") != 6
            or receipt.get("author_turn_limit") != 26
            or receipt.get("to_policy_hash") != target_policy
            or receipt.get("from_policy_hash") != root_envelope["binding"]["policy_hash"]
            or receipt.get("manifest_hash") != revision["manifest_hash"]
            or any(receipt.get(key) != binding[key] for key in (
                "task_id", "revision_id", "work_item_id", "budget_run_id"))
            or receipt.get("state_hash") != digest(original)
            or receipt.get("source_pages_hash") != digest(original["pages"])
            or original["turns"] != 20 or original["turn_limit"] != 20
            or original["report"] is not None
            or not is_root and (binding.get("author_continuation_hash") != digest(receipt)
                                or binding["policy_hash"] != target_policy)):
        raise ValueError("exact curriculum author continuation no longer matches")
    state = validate_state(envelope, current_policy=False)
    if is_root:
        state["turn_limit"] = 26
        state["phase"] = "researching"
        state.setdefault("historical_issues", []).extend(state["issues"])
        state["issues"] = []
    if (state["turn_limit"] != 26 or not 20 <= state["turns"] <= 26
            or any(state["pages"].get(url) != page for url, page in original["pages"].items())):
        raise ValueError("curriculum continuation changed counters or original sources")
    return state, receipt


def _correction_path(binding: dict[str, Any]) -> Path:
    return _continuation_path(binding).with_name("curriculum-react-correction-v2.json")


def _review_correction_path(binding: dict[str, Any]) -> Path:
    return _continuation_path(binding).with_name("curriculum-review-policy-correction.json")


def record_review_policy_correction(*, work_item_id: str, expected_checkpoint_hash: str,
        expected_old_policy_hash: str, annotations: list[dict[str, Any]], authorized_by: str,
        authorization_reason: str) -> dict[str, Any]:
    """Authorize an exact stopped review-policy correction; no quota or report mutation."""
    latest = store.read_latest_checkpoint(work_item_id)
    if latest is None or latest["artifact_hash"] != expected_checkpoint_hash:
        raise ValueError("exact review-policy checkpoint changed")
    binding = latest["envelope"]["binding"]
    task = store.get_task(binding["task_id"])
    revision = store.get_current_revision(binding["task_id"])
    state = validate_state(latest["envelope"], current_policy=False)
    if (task["status"] != "blocked" or task["owner_attempt_id"] is not None
            or binding["policy_hash"] != expected_old_policy_hash
            or revision["revision_id"] != binding["revision_id"]
            or task["active_budget_run"]["budget_run_id"] != binding["budget_run_id"]
            or not state.get("report") or state.get("no_progress", 0) < 2
            or state.get("stagnant_turns", 0) >= 2 or state.get("unchanged", 0) >= 2
            or not state["turns"] < state["turn_limit"]
            or state["turn_limit"] != revision["manifest"]["resource_policy"][
                "research_author_turns"]
            or not authorized_by.strip() or not authorization_reason.strip()):
        raise ValueError("review-policy correction does not match a stopped finite author run")
    # Every legacy annotation remains bound to actual old reviewer output, not a fresh verdict.
    for annotation in annotations:
        source = annotation["source_checkpoint"]
        envelope = json.loads(store._verify_artifact(
            source["artifact_ref"], source["artifact_hash"]))
        observed = validate_state(envelope, current_policy=False)
        if (any(envelope["binding"][k] != binding[k] for k in (
                "task_id", "revision_id", "work_item_id", "budget_run_id"))
                or observed["report_hash"] != annotation["candidate_hash"]
                or not observed.get("review_history")
                or observed["review_history"][-1]["candidate_hash"] != annotation[
                    "candidate_hash"]):
            raise ValueError("legacy review source identity changed")
        original = {i["id"]: i for i in observed["review"]["items"]}
        for item in annotation["items"]:
            if (item["id"] not in original or item["verdict"] != original[item["id"]]["verdict"]
                    or item["reason"] != original[item["id"]]["reason"]):
                raise ValueError("legacy annotation changed an observed verdict or reason")
            review_policy.findings_for(item)
    replay = review_policy.replay_legacy(state["review_history"], annotations)
    if not replay[-1]["progress"] or replay[-1]["no_progress"] >= 2:
        raise ValueError("concrete issue history does not justify continuing the original stop")
    reused = {c["id"]: digest(c) for c in review_policy.entry_claims(state)
        if state["review_cache"].get(c["id"], {}).get("claim_hash") == digest(c)
        and state["review_cache"][c["id"]].get("response_valid") is True
        and state["review_cache"][c["id"]]["result"]["verdict"] == "supported"}
    receipt = {"schema_version": 1, "kind": "curriculum_review_policy_correction",
        **{k: binding[k] for k in ("task_id", "revision_id", "work_item_id", "budget_run_id")},
        "manifest_hash": revision["manifest_hash"], "from_policy_hash": expected_old_policy_hash,
        "to_policy_hash": policy_hash(), "from_checkpoint": {k: latest[k] for k in (
            "checkpoint_id", "artifact_ref", "artifact_hash")}, "state_hash": digest(state),
        "source_pages_hash": digest(state["pages"]), "report_hash": state["report_hash"],
        "legacy_review_history_hash": digest(state["review_history"]),
        "annotations": annotations, "derived_progress": replay,
        "legacy_no_progress": state["no_progress"], "author_start_turn": state["turns"],
        "author_turn_limit": state["turn_limit"], "additional_author_turns": 0,
        "reused_entry_claims": reused,
        "invalidated_checks": sorted(set(state["review_cache"]) - set(reused)),
        "compatibility_decision": "仅复用同claim/真实证据/原语义规则的supported条目；"
            "整体输入补全与非supported项须按新输入真实审查；旧问题计数保留，具体问题历史回算",
        "authorized_by": authorized_by, "authorization_reason": authorization_reason}
    path = _review_correction_path(binding)
    atomic_json(path, receipt, expected_hash="missing",
                binding={"kind": "harness_checkpoint", "target": work_item_id})
    return {"receipt": receipt, "receipt_hash": digest(receipt), "path": str(path)}


def _restore_review_state(latest: dict[str, Any], revision: dict[str, Any]) -> dict[str, Any]:
    binding = latest["envelope"]["binding"]
    receipt = json.loads(_review_correction_path(binding).read_bytes())
    root = receipt["from_checkpoint"]
    envelope = json.loads(store._verify_artifact(root["artifact_ref"], root["artifact_hash"]))
    original = validate_state(envelope, current_policy=False)
    if (receipt.get("kind") != "curriculum_review_policy_correction"
            or receipt.get("to_policy_hash") != policy_hash()
            or receipt.get("from_policy_hash") != envelope["binding"]["policy_hash"]
            or receipt.get("manifest_hash") != revision["manifest_hash"]
            or receipt.get("state_hash") != digest(original)
            or receipt.get("source_pages_hash") != digest(original["pages"])
            or receipt.get("report_hash") != original["report_hash"]
            or receipt.get("legacy_review_history_hash") != digest(original["review_history"])
            or receipt.get("additional_author_turns") != 0
            or receipt.get("author_start_turn") != original["turns"]
            or receipt.get("author_turn_limit") != original["turn_limit"]
            or any(receipt.get(k) != binding[k] for k in (
                "task_id", "revision_id", "work_item_id", "budget_run_id"))
            or receipt["derived_progress"] != review_policy.replay_legacy(
                original["review_history"], receipt["annotations"])):
        raise ValueError("exact review-policy compatibility receipt changed")
    is_root = all(latest[k] == root[k] for k in root)
    if is_root:
        state = original
        state["issue_progress"] = copy.deepcopy(receipt["derived_progress"])
        state["historical_stop_issues"] = list(state["issues"])
        state["phase"] = "needs_revision"
        state["review_policy_repair_pending"] = True
        state["issues"] = [f"{i['id']} / {i['field']}: {i['verdict']}；{i['reason']}"
                           for i in state["review"]["items"] if i["verdict"] != "supported"]
        for key, claim_hash in receipt["reused_entry_claims"].items():
            cached = state["review_cache"][key]
            if cached["claim_hash"] != claim_hash or cached["result"]["verdict"] != "supported":
                raise ValueError("legacy entry compatibility changed")
            cached["rules_version"] = review_policy.VERSION
        state["policy_correction"] = {k: receipt[k] for k in (
            "from_checkpoint", "from_policy_hash", "to_policy_hash", "legacy_no_progress",
            "author_start_turn", "author_turn_limit", "additional_author_turns",
            "reused_entry_claims", "invalidated_checks", "compatibility_decision")}
        state["policy_correction"]["receipt_hash"] = digest(receipt)
    else:
        if (binding.get("review_policy_correction_hash") != digest(receipt)
                or binding["policy_hash"] != policy_hash()):
            raise ValueError("review-policy correction descendant changed")
        state = validate_state(latest["envelope"])
    if (state["turn_limit"] != original["turn_limit"]
            or not original["turns"] <= state["turns"] <= state["turn_limit"]
            or state.get("no_progress") != original["no_progress"]
            or any(state["pages"].get(url) != page for url, page in original["pages"].items())):
        raise ValueError("review-policy correction changed historical counters or sources")
    return state


def record_react_correction(*, work_item_id: str, expected_checkpoint_hash: str,
                            authorized_by: str, authorization_reason: str) -> dict[str, Any]:
    """Explicit one-shot strategy correction, not a new author allowance or a gate reset."""
    latest = store.read_latest_checkpoint(work_item_id)
    if latest is None or latest["artifact_hash"] != expected_checkpoint_hash:
        raise ValueError("exact ReAct correction checkpoint changed")
    binding = latest["envelope"]["binding"]
    revision = store.get_current_revision(binding["task_id"])
    task = store.get_task(binding["task_id"])
    state, parent = _restore_author_state(latest, revision,
                                         expected_policy=binding["policy_hash"])
    if (parent is None or state["turns"] != 22 or state["turn_limit"] != 26
            or state.get("stagnant_turns") != 2 or state["report"] is not None
            or task["status"] != "blocked" or task["owner_attempt_id"] is not None
            or task["active_budget_run"]["budget_run_id"] != binding["budget_run_id"]
            or not authorized_by.strip() or not authorization_reason.strip()):
        raise ValueError("ReAct correction does not match the authorized stopped state")
    receipt = {"schema_version": 1, "kind": "curriculum_react_correction",
        **{key: binding[key] for key in (
            "task_id", "revision_id", "work_item_id", "budget_run_id")},
        "manifest_hash": revision["manifest_hash"], "parent_receipt_hash": digest(parent),
        "from_checkpoint": {key: latest[key] for key in (
            "checkpoint_id", "artifact_ref", "artifact_hash")},
        "from_policy_hash": binding["policy_hash"], "to_policy_hash": policy_hash(),
        "state_hash": digest(state), "source_pages_hash": digest(state["pages"]),
        "author_turn_limit": 26, "additional_author_turns": 0, "start_turn": 22,
        "supersedes_unexecuted_receipt": file_hash(
            _continuation_path(binding).with_name("curriculum-react-correction.json")),
        "mode": "submit_report_once", "authorized_by": authorized_by,
        "authorization_reason": authorization_reason}
    path = _correction_path(binding)
    atomic_json(path, receipt, expected_hash="missing",
                binding={"kind": "harness_checkpoint", "target": work_item_id})
    return {"receipt": receipt, "receipt_hash": digest(receipt), "path": str(path)}


def _restore_state(latest: dict[str, Any], revision: dict[str, Any]) -> tuple[
        dict[str, Any], dict[str, Any] | None]:
    binding = latest["envelope"]["binding"]
    from app.core import cost_checkpoint

    work = store.get_work_item(binding["work_item_id"])
    projected, resource = cost_checkpoint.projected(latest, revision, work, policy_hash())
    if resource is not None:
        return validate_state(projected["envelope"]), None
    if binding.get("outline_review_handoff"):
        # The store verified the actual cross-node review and immutable predecessor.
        # This is a new attributable repair identity, not a rewrite of an old policy receipt.
        receipt = binding["outline_review_handoff"]
        report = json.loads(store._verify_artifact(receipt["report_ref"], receipt["report_hash"]))
        if (report["research_candidate_hash"] != receipt["research_candidate_hash"]
                or binding["policy_hash"] != policy_hash()):
            raise ValueError("outline research handoff policy/input changed")
        return validate_state(latest["envelope"]), None
    if _review_correction_path(binding).exists():
        return _restore_review_state(latest, revision), None
    path = _correction_path(binding)
    if not path.exists():
        return _restore_author_state(latest, revision)
    correction = json.loads(path.read_bytes())
    root = correction["from_checkpoint"]
    root_envelope = json.loads(store._verify_artifact(root["artifact_ref"], root["artifact_hash"]))
    original, parent = _restore_author_state({**root, "envelope": root_envelope}, revision,
        expected_policy=correction["from_policy_hash"])
    is_root = all(latest[key] == root[key] for key in root)
    if (correction.get("schema_version") != 1
            or correction.get("kind") != "curriculum_react_correction"
            or correction.get("mode") != "submit_report_once"
            or correction.get("additional_author_turns") != 0
            or correction.get("start_turn") != 22 or correction.get("author_turn_limit") != 26
            or correction.get("to_policy_hash") != policy_hash()
            or correction.get("parent_receipt_hash") != digest(parent)
            or correction.get("supersedes_unexecuted_receipt") != file_hash(
                _continuation_path(binding).with_name("curriculum-react-correction.json"))
            or correction.get("state_hash") != digest(original)
            or correction.get("source_pages_hash") != digest(original["pages"])
            or correction.get("manifest_hash") != revision["manifest_hash"]
            or any(correction.get(key) != binding[key] for key in (
                "task_id", "revision_id", "work_item_id", "budget_run_id"))
            or original["turns"] != 22 or original["stagnant_turns"] != 2
            or original["report"] is not None):
        raise ValueError("exact ReAct correction receipt changed")
    if is_root:
        state = original
        state["react_correction_pending"] = True
        state["phase"] = "correcting"
    else:
        if (binding.get("react_correction_hash") != digest(correction)
                or binding["policy_hash"] != policy_hash()):
            raise ValueError("ReAct correction descendant identity changed")
        state = validate_state(latest["envelope"])
    if (not 22 <= state["turns"] <= 26 or state["turn_limit"] != 26
            or any(state["pages"].get(url) != page for url, page in original["pages"].items())):
        raise ValueError("ReAct correction changed old counters or sources")
    return state, parent


def _execution_policy(binding: dict[str, Any], parent: dict[str, Any] | None,
                      memory: list[dict[str, Any]]) -> str:
    path = _correction_path(binding)
    from app.core.harness_policy import resource_binding

    return digest({"resource": resource_binding(),
        "policy": policy_hash(), "continuation": digest(parent),
        "correction": file_hash(path), "memory": digest(memory),
        "review_correction": file_hash(_review_correction_path(binding))})


def enrich(snapshot: dict[str, Any]) -> dict[str, Any]:
    from app.services.curriculum_learning import recall

    result = copy.deepcopy(snapshot)
    for work in result["work_items"]:
        if work["work_key"] != "curriculum_research":
            work["domain_unavailable"] = True
            continue
        scope = {**work, "task_id": result["task"]["task_id"],
                 "revision_id": result["revision"]["revision_id"]}
        work["research_policy"] = _execution_policy(scope, None, recall())
        if work.get("checkpoint"):
            try:
                latest = store.read_latest_checkpoint(work["work_item_id"])
                if latest is None:
                    raise ValueError("missing checkpoint")
                state, receipt = _restore_state(latest, result["revision"])
                work["research_policy"] = _execution_policy(scope, receipt, recall())
                if (not cost_control_enabled(result["revision"]["manifest"])
                        and state["turns"] >= state["turn_limit"]
                        and state["phase"] not in {"reviewing", "completed"}):
                    work["checkpoint_reason"] = "curriculum_author_turns_exhausted"
                if cost_control_enabled(result["revision"]["manifest"]):
                    # _restore_state sets these pending flags only after validating
                    # the exact persisted correction receipt and its checkpoint.
                    one_time_correction = bool(
                        state.get("react_correction_pending")
                        or state.get("review_policy_repair_pending"))
                    admission = research_cost.curriculum_decision(
                        state, one_time_correction=one_time_correction)
                    work["business_continuation"] = admission
                    if not admission["allowed"]:
                        work["checkpoint_reason"] = admission["reason_code"]
            except (KeyError, ValueError, OSError, store.HarnessStoreError):
                work["checkpoint_reason"] = "curriculum_checkpoint_policy_or_state_changed"
    return result


class CurriculumCheckpoint:
    def __init__(self, identity: HarnessExecutionIdentity, owner_token: str,
                 work_plan: dict[str, Any], context: dict[str, Any]) -> None:
        self.identity, self.owner_token = identity, owner_token
        self.policy = policy_hash()
        revision = store.get_current_revision(identity.task_id)
        self.manifest = revision["manifest"]
        self.cost_enabled = cost_control_enabled(self.manifest)
        work = store.get_work_item(identity.work_item_id)
        self.context = copy.deepcopy(context)
        self.binding = {"task_id": identity.task_id, "revision_id": identity.revision_id,
            "work_item_id": identity.work_item_id, "attempt_id": identity.attempt_id,
            "budget_run_id": identity.budget_run_id, "owner_epoch": identity.owner_epoch,
            "input_fingerprint": work["input_fingerprint"],
            "contract_hash": revision["contract_hash"], "context_hash": digest(context),
            "topic": context["outline_intent"]["topic"], "subtopic": "系统课程领域结构",
            "policy_hash": self.policy}
        latest = store.read_latest_checkpoint(identity.work_item_id)
        from app.services.harness_research_checkpoint import checkpoint_source
        if checkpoint_source(latest) != work_plan["source_hashes"]["checkpoint"]:
            raise ValueError("curriculum checkpoint changed after planning")
        self.latest_id = latest["checkpoint_id"] if latest else None
        self.continuation: dict[str, Any] | None = None
        from app.core import cost_checkpoint

        resource = cost_checkpoint.compatibility(work, revision, latest, self.policy)
        cost_checkpoint.bind(self.binding, resource)
        if latest:
            self.state, self.continuation = _restore_state(latest, revision)
            if latest["envelope"]["binding"].get("outline_review_handoff"):
                self.binding["outline_review_handoff"] = latest["envelope"]["binding"][
                    "outline_review_handoff"]
        else:
            self.state = {
            "artifact_type": "curriculum_research", "research_context_hash": digest(context),
            "pages": {}, "excerpts": {}, "turns": 0, "turn_limit":
                revision["manifest"]["resource_policy"]["research_author_turns"],
            "phase": "researching", "report": None, "report_hash": None,
            "review_cache": {}, "issues": [], "history": [], "last_read": None,
            "unchanged": 0}
        research_cost.bind(self.state, self.manifest, restored=bool(latest))
        if self.cost_enabled:
            research_cost.curriculum_external(self.state, self.binding, self.context)
        self._cost_previous = copy.deepcopy(self.state)
        from app.services.curriculum_learning import recall

        memory = recall()
        self.state["recalled_lessons"] = memory
        correction_path = _correction_path(self.binding)
        self.correction = (json.loads(correction_path.read_bytes())
                           if correction_path.exists() and resource is None else None)
        if self.correction and not self.binding.get("outline_review_handoff"):
            self.binding["react_correction_hash"] = digest(self.correction)
        review_path = _review_correction_path(self.binding)
        self.review_correction = (json.loads(review_path.read_bytes())
                                  if review_path.exists() and resource is None else None)
        if self.review_correction and not self.binding.get("outline_review_handoff"):
            self.binding["review_policy_correction_hash"] = digest(self.review_correction)
        if self.continuation:
            self.binding["author_continuation_hash"] = digest(self.continuation)
        expected_policy = _execution_policy(self.binding, self.continuation, memory)
        if work_plan["source_hashes"].get("research_policy") != expected_policy:
            raise ValueError("curriculum policy or author continuation changed after planning")
        if latest and latest["envelope"]["context"] != context:
            raise ValueError("curriculum context changed")
        if (context.get("outline_intent") != revision["manifest"]["outline_intent"]
                or self.state["turn_limit"]
                != (self.state["turn_limit"] if (self.binding.get("outline_review_handoff")
                    or self.binding.get(cost_checkpoint.MARKER)) else
                    26 if self.continuation else
                    revision["manifest"]["resource_policy"]["research_author_turns"])):
            raise ValueError("curriculum input or author authorization changed")

    def guard(self) -> None:
        store.require_attempt_owner(attempt_id=self.identity.attempt_id,
                                    owner_token=self.owner_token)
        if policy_hash() != self.policy:
            raise ValueError("curriculum source changed during execution")
        from app.core import cost_checkpoint

        cost_checkpoint.guard(store.get_current_revision(self.identity.task_id),
                              store.get_work_item(self.identity.work_item_id), self.binding)
        if self.continuation and digest(json.loads(
                _continuation_path(self.binding).read_bytes())) != digest(self.continuation):
            raise ValueError("curriculum continuation changed during execution")
        if self.correction and digest(json.loads(
                _correction_path(self.binding).read_bytes())) != digest(self.correction):
            raise ValueError("curriculum ReAct correction changed during execution")
        if self.review_correction and digest(json.loads(_review_correction_path(
                self.binding).read_bytes())) != digest(self.review_correction):
            raise ValueError("curriculum review-policy correction changed during execution")

    def persist(self) -> None:
        self.guard()
        envelope = {"schema_version": 1, "kind": "research", "binding": self.binding,
                    "context": self.context, "state": self.state}
        research_cost.validate(self.state, self._cost_previous)
        validate_state(envelope, manifest=self.manifest)
        reference = (f"{self.identity.task_id}/{self.identity.revision_id}/"
                     f"{self.identity.work_item_id}/checkpoints/{self.identity.attempt_id}/"
                     f"{digest(envelope)}.json")
        path = store._ARTIFACT_ROOT / reference
        if not path.exists():
            atomic_json(path, envelope, expected_hash="missing", before_commit=self.guard)
        saved = store.save_checkpoint(attempt_id=self.identity.attempt_id,
            owner_token=self.owner_token, artifact_ref=reference, artifact_hash=file_hash(path),
            expected_latest_checkpoint_id=self.latest_id)
        self.latest_id = saved["checkpoint_id"]
        self._cost_previous = copy.deepcopy(self.state)


def current_state(task_id: str) -> dict[str, Any] | None:
    snapshot = store.get_runtime_snapshot(task_id)
    if snapshot["revision"]["manifest"].get("artifact_type") != "system_outline":
        raise ValueError("not a system outline")
    work = next(w for w in snapshot["work_items"] if w["work_key"] == "curriculum_research")
    latest = store.read_latest_checkpoint(work["work_item_id"])
    if latest is None:
        return None
    from app.core import cost_checkpoint

    projected, resource = cost_checkpoint.projected(
        latest, snapshot["revision"], work, policy_hash())
    if resource is not None:
        state = validate_state(projected["envelope"])
        state["policy_compatible"] = True
        return state
    state = validate_state(latest["envelope"], current_policy=False)
    state["policy_compatible"] = latest["envelope"]["binding"]["policy_hash"] == policy_hash()
    if (_continuation_path(latest["envelope"]["binding"]).exists()
            or _review_correction_path(latest["envelope"]["binding"]).exists()):
        try:
            restored, _receipt = _restore_state(latest, snapshot["revision"])
        except ValueError:
            # Historical, verified bytes remain readable; execution still fails closed in enrich.
            state["policy_compatible"] = False
        else:
            state = restored
            state["policy_compatible"] = True
    return state


def view(task_id: str) -> dict[str, Any] | None:
    from app.agent.curriculum_research import claims

    state = current_state(task_id)
    if not state:
        return None
    snapshot = store.get_runtime_snapshot(task_id)
    intent = snapshot["revision"]["manifest"]["outline_intent"]
    work = next(w for w in snapshot["work_items"] if w["work_key"] == "curriculum_research")
    learning = state.get("learning")
    learning_history = []
    for attempt in snapshot["attempts"]:
        if attempt["work_item_id"] != work["work_item_id"]:
            continue
        index = (Path(store._ARTIFACT_ROOT) / task_id / snapshot["revision"]["revision_id"]
            / work["work_item_id"] / "episodes" / attempt["attempt_id"]
            / "learning.json")
        if index.exists():
            archived = json.loads(index.read_bytes())
            for key in ("episode", "reflection"):
                if file_hash(Path(store._ARTIFACT_ROOT) / archived[key + "_ref"]) != archived[
                        key + "_hash"]:
                    raise ValueError("curriculum learning archive identity changed")
            learning_history.append({**archived, "attempt_id": attempt["attempt_id"]})
    if learning_history:
        learning = learning_history[-1]
    checks = claims(state, intent) if state["report"] else []
    concrete_policy = bool(state.get("issue_progress") or state.get("policy_correction")
                           or state["policy_compatible"])
    if checks and not concrete_policy:
        # Historical v1 receipts keep their exact original check inputs in the read-only view.
        checks = [*review_policy.entry_claims(state), *[
            {"id": key, "requirement": description, "entries": [e for e in state["report"][
                "entries"] if key in e["requirement_ids"]]}
            for key, description in requirements(intent).items()],
            {"id": "report:completeness", "intent": intent, "report": state["report"]}]
    current_reviews = [state["review_cache"][c["id"]]["result"] for c in checks
        if (review_policy.compatible(state["review_cache"].get(c["id"], {}), c)
            if concrete_policy else
            state["review_cache"].get(c["id"], {}).get("claim_hash") == digest(c)
            and state["review_cache"].get(c["id"], {}).get("response_valid") is True)]
    return {"phase": state["phase"], "report": state["report"],
        "report_hash": state["report_hash"], "sources": [{"url": url,
            "sha256": p["sha256"], "characters": len(p["body"]),
            "capture_status": p["capture"].get("status", "unknown")}
            for url, p in state["pages"].items()],
        "last_read": state["last_read"], "issues": state["issues"],
        "review_items": current_reviews, "pending_review_count": len(checks) - len(current_reviews),
        "policy_compatible": state["policy_compatible"],
        "excerpts": [{"id": eid, **e} for eid, e in state["excerpts"].items()],
        "admission": {key: work.get(key) for key in ("status", "candidate_hash", "accepted_hash",
            "gate_passed", "semantic_verdict", "gate_report_hash", "review_report_hash")},
        "author_turns": state["turns"], "author_turn_limit": state["turn_limit"],
        "progress_history": state.get("progress_history", []),
        "recalled_lessons": state.get("recalled_lessons", []),
        "learning": learning,
        "learning_history": learning_history,
        "issue_progress": state.get("issue_progress", []),
        "review_batches": [{k: v for k, v in row.items() if k != "response_text"}
                           for row in state.get("review_batches", [])],
        "policy_correction": state.get("policy_correction"),
        "requirement_ids": list(requirements(intent))}
