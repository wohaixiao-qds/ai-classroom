"""A review-derived repair Work within the original Research identity and budget."""
from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from app.core import cost_store
from app.core import harness_store as store
from app.core import research_recovery_store as recovery
from app.core.trace import digest


def event_key(work_id: str, key: str) -> str:
    return f"research-review-repair:{work_id}:{digest(key)}"


def replay(work_id: str, key: str) -> dict[str, Any] | None:
    with store._read_connection() as db:
        receipt = recovery._read_event(db, event_key(work_id, key))
        if receipt is None:
            return None
        row = db.execute("SELECT * FROM harness_attempts WHERE attempt_id=?",
                         (receipt["attempt_id"],)).fetchone()
        return {"binding": receipt["binding"], "binding_hash": receipt["binding_hash"],
            "receipt": receipt, "result": recovery._read_event(db, receipt["event_key"] +
                ":result"), "attempt": store._attempt_record(row) if row else None}


def snapshot(task_id: str) -> dict[str, Any]:
    with store._read_connection() as db:
        db.execute("BEGIN")
        return _snapshot(db, task_id)


def _snapshot(db: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    from app.agent import research
    from app.services import evidence_review, research_material_cost
    from app.services import harness_research_checkpoint as checkpoints
    from app.services.research_progress import MaterialProgress

    if task_id != recovery._TASK:
        raise store.HarnessConflict("repair approval only covers this original course Task")
    task = db.execute("SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)).fetchone()
    if task is None or task["current_revision_id"] != recovery._REVISION:
        raise store.HarnessConflict("review repair Revision changed")
    revision = store._revision_record(db, task["current_revision_id"])
    work = db.execute("SELECT * FROM harness_work_items WHERE revision_id=? AND "
        "work_key='research:material'", (revision["revision_id"],)).fetchone()
    if work is None:
        raise store.HarnessConflict("review repair needs the original Research Work")
    origin_key = recovery._key(work["work_item_id"]) + ":candidate-review"
    origin = recovery._read_event(db, origin_key)
    result = recovery._read_event(db, origin_key + ":result")
    if origin is None or result is None or result.get("review_passed") is not False:
        raise store.HarnessConflict("repair requires the completed independent rejection")
    coverage = result.get("coverage_review") or {}
    if coverage.get("status") != "blocked" or not coverage.get("cost_review", {}).get("complete"):
        raise store.HarnessConflict("repair origin is not a complete independent coverage review")
    budgets = db.execute("SELECT * FROM harness_budget_runs WHERE task_id=? AND status='active'",
                         (task_id,)).fetchall()
    if (task["status"] != "blocked" or task["owner_attempt_id"] is not None
            or work["status"] != "retry_wait" or len(budgets) != 1
            or budgets[0]["budget_run_id"] != recovery._RUN
            or db.execute("SELECT 1 FROM harness_attempts WHERE task_id=? AND status='running'",
                          (task_id,)).fetchone()):
        raise store.HarnessConflict("repair needs the stopped original Work and Run")
    row = db.execute("SELECT * FROM harness_checkpoints WHERE work_item_id=? "
                     "ORDER BY checkpoint_id DESC LIMIT 1", (work["work_item_id"],)).fetchone()
    if row is None:
        raise store.HarnessConflict("review repair checkpoint missing")
    envelope = store._verified_checkpoint(db, row, work)
    state = checkpoints._validated_state(envelope, policy_hash=envelope["binding"]["policy_hash"])
    repair_id = digest([work["work_item_id"], digest(origin), digest(coverage)])
    prior = state.get("review_repair")
    if prior is None:
        if (any(row[key] != result["checkpoint"][key] for key in (
                "checkpoint_id", "artifact_hash"))
                or state.get("coverage_review_receipt") != coverage):
            raise store.HarnessConflict("the original rejected candidate changed without repair")
    elif (prior.get("repair_work_id") != repair_id
            or prior.get("origin_review_hash") != digest(coverage)):
        raise store.HarnessConflict("repair Work no longer has its original review identity")
    if state.get("cost_action_progress", {}).get("research_material", {}).get("stagnant") != 4:
        raise store.HarnessConflict("original no-progress history must be retained")
    progress = MaterialProgress(None, envelope["binding"]["topic"],
        envelope["binding"]["subtopic"], envelope["context"], restored_state=state,
        manifest=revision["manifest"])
    original_envelope = json.loads(store._verify_artifact(
        result["checkpoint"]["artifact_ref"], result["checkpoint"]["artifact_hash"]))
    original = MaterialProgress(None, envelope["binding"]["topic"],
        envelope["binding"]["subtopic"], envelope["context"],
        restored_state=original_envelope["state"], manifest=revision["manifest"])
    material = original.material()
    findings = coverage["cost_review"]["findings"]
    editable = sorted({research_material_cost.stable_id(material, pid)
                       for finding in findings for pid in finding["point_ids"]})
    repair_scope = {"repair_work_id": repair_id, "origin_review_hash": digest(coverage),
        "origin_receipt_hash": digest(origin), "origin_checkpoint": result["checkpoint"],
        "findings": findings, "original_point_ids": [p["id"] for p in original.state["points"]],
        "editable_point_ids": editable, "editable_headings": sorted({p["heading"]
            for p in original.state["points"] if p["id"] in editable}),
        "allowed_tools": ["read_snapshot", "save_material_points"],
        "stage_semantics": research._coverage_constraints(envelope["context"])["stage_semantics"],
        "no_progress_limit": 2, "retained_original_stagnant": 4, "grants": {}}
    progress.repair_authority = repair_scope
    author = research_material_cost.author_decision(progress)
    scope = cost_store._scope(db, "task:" + task_id)
    accounts = cost_store._accounts(db, scope)
    balances = {a["account_id"]: [dict(b) for b in db.execute(
        "SELECT * FROM cost_balances WHERE account_id=? ORDER BY dimension", (a["account_id"],))]
        for a in accounts}
    if (not scope["enabled"] or not scope["plan_valid"] or len(accounts) != 3
            or any(a["obligation_version"] != a["protection_version"] for a in accounts)
            or any(b["inflight"] for bs in balances.values() for b in bs)
            or db.execute("SELECT 1 FROM cost_requests WHERE scope_key=? AND "
                          "state IN ('reserved','dispatching')", (scope["scope_key"],)).fetchone()):
        raise store.HarnessConflict("repair requires fresh idle three-level cost protection")
    policy = {"research": checkpoints.research_policy_binding(revision["manifest"]),
        "scope": repair_scope, "execution_hash": recovery.execution_hash()}
    review_policy = {"evidence": evidence_review.material_review_policy_binding(cost_control=True),
        "coverage": research._coverage_review_binding(progress.material(), envelope["context"])}
    binding = {"task_id": task_id, "revision_id": revision["revision_id"],
        "budget_run_id": budgets[0]["budget_run_id"], "work_item_id": work["work_item_id"],
        "owner_epoch": task["owner_epoch"], "checkpoint_id": row["checkpoint_id"],
        "artifact_hash": row["artifact_hash"], "artifact_ref": row["artifact_ref"],
        "manifest_hash": revision["manifest_hash"], "input_fingerprint": work["input_fingerprint"],
        "context_hash": digest(envelope["context"]), "state_hash": digest(state),
        "previous_policy_hash": envelope["binding"]["policy_hash"],
        "research_policy_hash": digest(policy["research"]), "repair_policy": policy,
        "repair_policy_hash": digest(policy), "repair_work_id": repair_id,
        "review_policy_hash": digest(review_policy), "review_policy": review_policy,
        "repair_scope": repair_scope, "author_decision": author, "repair_phase": state["phase"],
        "execution_hash": recovery.execution_hash(),
        "resource_policy_hash": revision["resource_execution_policy"]["resource_policy_hash"],
        "cost_policy_handoff_hash": revision["resource_execution_policy"].get("handoff_hash"),
        "scope_key": scope["scope_key"], "work_version": scope["work_version"],
        "plan_version": scope["plan_version"], "accounts": {a["account_id"]: {k: a[k] for k in (
            "version", "obligation_version", "protection_version")} for a in accounts},
        "periods": {a["account_id"]: {k: a[k] for k in ("period_start", "period_end")}
                    for a in accounts}, "retained_balances": balances, "grants": {}}
    return {"binding": binding, "binding_hash": digest(binding), "receipt": None,
            "result": None, "attempt": None}


def prepare_claim(db: sqlite3.Connection, task_id: str,
                  approval: dict[str, Any]) -> dict[str, Any]:
    current = _snapshot(db, task_id)
    binding = current["binding"]
    if binding["repair_phase"] != "review" and not binding["author_decision"]["allowed"]:
        raise store.HarnessConflict("repair stopped: " + binding["author_decision"]["reason_code"])
    if current["binding_hash"] != approval["expected_binding_hash"] or any(
            approval[key] != binding[key] for key in ("revision_id", "budget_run_id",
            "work_item_id", "checkpoint_id", "artifact_hash", "review_policy_hash",
            "repair_work_id", "repair_policy_hash")):
        raise store.HarnessConflict("review repair approval snapshot changed")
    key = event_key(binding["work_item_id"], approval["idempotency_key"])
    if recovery._read_event(db, key) is not None:
        raise store.HarnessConflict("review repair execution already claimed")
    return {"event_key": key, **current, "approval": approval,
        "approval_hash": digest(approval), "actor": approval["actor"], "reason": approval["reason"],
        "recorded_at": datetime.now(UTC).isoformat()}


def verify_checkpoint_authority(work: dict[str, Any], revision: dict[str, Any],
                                latest: dict[str, Any], policy: str) -> None:
    from app.services import harness_research_checkpoint as checkpoints

    envelope = latest["envelope"]
    binding = envelope["binding"]
    history = envelope["state"]["review_repair"]
    admission = history["admissions"][-1]
    with store._read_connection() as db:
        receipt = recovery._read_event(db, admission["receipt_key"])
    if receipt is None:
        raise ValueError("Research repair authorization receipt missing")
    approved = receipt["binding"]
    if (digest(receipt) != admission["receipt_hash"]
            or digest(receipt) != binding["review_repair_authority_hash"]
            or receipt["approval"].get("review_repair") is not True
            or approved["repair_work_id"] != history["repair_work_id"]
            or approved["manifest_hash"] != revision["manifest_hash"]
            or approved["research_policy_hash"] != policy or binding["policy_hash"] != policy
            or any(approved[key] != binding[key] for key in (
                "task_id", "revision_id", "budget_run_id", "work_item_id", "context_hash"))
            or approved["work_item_id"] != work["work_item_id"]
            or receipt["attempt_id"] != binding["attempt_id"]
            or receipt["owner_epoch"] != binding["owner_epoch"]):
        raise ValueError("Research repair checkpoint authorization changed")
    prior = json.loads(store._verify_artifact(approved["artifact_ref"], approved["artifact_hash"]))
    state = checkpoints._validated_state(prior, policy_hash=approved["previous_policy_hash"])
    checkpoints._monotonic(state, checkpoints._validated_state(envelope, policy_hash=policy))
