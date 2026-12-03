"""Owner/CAS snapshots and deterministic research-report checks for system outlines."""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Any

from app.core import harness_store as store
from app.core.artifacts import atomic_json, file_hash
from app.core.call_budget import HarnessExecutionIdentity
from app.core.trace import digest
from app.schemas.outline_harness import CurriculumResearchReport, OutlineIntent
from app.services.evidence import text_hash


def policy_hash() -> str:
    root = Path(__file__).resolve().parents[1]
    files = ("agent/curriculum_research.py", "services/harness_outline_research.py",
             "schemas/outline_harness.py", "agent/tools.py", "services/evidence.py", "core/llm.py")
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


def validate_state(envelope: dict[str, Any], *, current_policy: bool = True) -> dict[str, Any]:
    if current_policy and envelope["binding"]["policy_hash"] != policy_hash():
        raise ValueError("curriculum checkpoint policy changed")
    state = envelope["state"]
    if (state.get("artifact_type") != "curriculum_research"
            or state["research_context_hash"] != digest(envelope["context"])
            or type(state["turns"]) is not int or not 0 <= state["turns"] <= state["turn_limit"]):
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


def enrich(snapshot: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(snapshot)
    policy = policy_hash()
    for work in result["work_items"]:
        if work["work_key"] != "curriculum_research":
            work["domain_unavailable"] = True
            continue
        work["research_policy"] = policy
        if work.get("checkpoint"):
            try:
                latest = store.read_latest_checkpoint(work["work_item_id"])
                if latest is None:
                    raise ValueError("missing checkpoint")
                state = validate_state(latest["envelope"])
                if (state["turns"] >= state["turn_limit"]
                        and state["phase"] not in {"reviewing", "completed"}):
                    work["checkpoint_reason"] = "curriculum_author_turns_exhausted"
                if state.get("no_progress", 0) >= 2 or state.get("unchanged", 0) >= 2:
                    work["checkpoint_reason"] = "curriculum_no_progress"
            except (KeyError, ValueError, OSError, store.HarnessStoreError):
                work["checkpoint_reason"] = "curriculum_checkpoint_policy_or_state_changed"
    return result


class CurriculumCheckpoint:
    def __init__(self, identity: HarnessExecutionIdentity, owner_token: str,
                 work_plan: dict[str, Any], context: dict[str, Any]) -> None:
        self.identity, self.owner_token = identity, owner_token
        self.policy = policy_hash()
        if work_plan["source_hashes"].get("research_policy") != self.policy:
            raise ValueError("curriculum policy changed after planning")
        revision = store.get_current_revision(identity.task_id)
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
        self.state = (validate_state(latest["envelope"]) if latest else {
            "artifact_type": "curriculum_research", "research_context_hash": digest(context),
            "pages": {}, "excerpts": {}, "turns": 0, "turn_limit":
                revision["manifest"]["resource_policy"]["research_author_turns"],
            "phase": "researching", "report": None, "report_hash": None,
            "review_cache": {}, "issues": [], "history": [], "last_read": None,
            "unchanged": 0})
        if latest and latest["envelope"]["context"] != context:
            raise ValueError("curriculum context changed")
        if (context.get("outline_intent") != revision["manifest"]["outline_intent"]
                or self.state["turn_limit"]
                != revision["manifest"]["resource_policy"]["research_author_turns"]):
            raise ValueError("curriculum input or author authorization changed")

    def guard(self) -> None:
        store.require_attempt_owner(attempt_id=self.identity.attempt_id,
                                    owner_token=self.owner_token)
        if policy_hash() != self.policy:
            raise ValueError("curriculum source changed during execution")

    def persist(self) -> None:
        self.guard()
        envelope = {"schema_version": 1, "kind": "research", "binding": self.binding,
                    "context": self.context, "state": self.state}
        validate_state(envelope)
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


def current_state(task_id: str) -> dict[str, Any] | None:
    snapshot = store.get_runtime_snapshot(task_id)
    if snapshot["revision"]["manifest"].get("artifact_type") != "system_outline":
        raise ValueError("not a system outline")
    work = next(w for w in snapshot["work_items"] if w["work_key"] == "curriculum_research")
    latest = store.read_latest_checkpoint(work["work_item_id"])
    if latest is None:
        return None
    state = validate_state(latest["envelope"], current_policy=False)
    state["policy_compatible"] = latest["envelope"]["binding"]["policy_hash"] == policy_hash()
    return state


def view(task_id: str) -> dict[str, Any] | None:
    from app.agent.curriculum_research import claims

    state = current_state(task_id)
    if not state:
        return None
    snapshot = store.get_runtime_snapshot(task_id)
    intent = snapshot["revision"]["manifest"]["outline_intent"]
    work = next(w for w in snapshot["work_items"] if w["work_key"] == "curriculum_research")
    checks = claims(state, intent) if state["report"] else []
    current_reviews = [state["review_cache"][c["id"]]["result"] for c in checks
        if state["review_cache"].get(c["id"], {}).get("claim_hash") == digest(c)
        and state["review_cache"].get(c["id"], {}).get("response_valid") is True]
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
        "requirement_ids": list(requirements(intent))}
