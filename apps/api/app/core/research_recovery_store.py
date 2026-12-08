"""CAS authority for the single approved Oracle save, consumed with its Attempt."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core import cost_store, harness_archive
from app.core import harness_store as store
from app.core.trace import digest
from app.schemas.research_recovery import ORACLE_EXCERPT, ORACLE_FACT

_OP = "research_evidence_recovery"
_URL = "https://docs.oracle.com/en/java/javase/21/docs/api/java.base/java/util/Collections.html"
_TASK = "b6d98014d00c4dc8b6d4b51dbac50d48"
_REVISION = "e2be58c4ff8b4b2186918a91a6762e69"
_RUN = "1e142e3c2d864bf2ad9132c85e7e4824"


def _key(work_id: str) -> str:
    # One permit for the Work, even if a caller changes its key/checkpoint later.
    return f"research-evidence-recovery:{work_id}"


def _read_event(db: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    row = db.execute("SELECT * FROM cost_events WHERE event_key=?", (key,)).fetchone()
    if row is None:
        return None
    payload: dict[str, Any] = json.loads(row["payload_json"])
    if digest(payload) != row["payload_hash"] or row["operation"] != _OP:
        raise store.HarnessConflict("restricted recovery receipt integrity failed")
    return payload


def execution_hash() -> str:
    root = Path(__file__).resolve().parents[1]
    return digest({name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in (
        "core/research_recovery_store.py", "services/research_evidence_recovery.py",
        "services/research_candidate_review.py", "schemas/research_recovery.py",
        "core/research_repair_store.py", "services/research_review_repair.py",
    )})


def _snapshot(db: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    from app.services import harness_research_checkpoint as checkpoints
    from app.services.evidence import normalized_body
    from app.services.research_progress import MaterialProgress

    if task_id != _TASK:
        raise store.HarnessConflict("this one-off approval only covers the specified course Task")
    harness_archive.require_live(db, task_id)
    task = db.execute("SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)).fetchone()
    if task is None:
        raise store.HarnessNotFound("Task not found")
    revision = store._revision_record(db, task["current_revision_id"])
    if revision["revision_id"] != _REVISION:
        raise store.HarnessConflict("the approved course Revision changed")
    work = db.execute("SELECT * FROM harness_work_items WHERE revision_id=? "
                      "AND work_key='research:material'", (revision["revision_id"],)).fetchone()
    if work is None or revision["manifest"].get("artifact_type") == "system_outline":
        raise store.HarnessConflict("restricted save requires the course material Work")
    key = _key(work["work_item_id"])
    receipt = _read_event(db, key)
    if receipt is not None:
        review_receipt = _read_event(db, key + ":review")
        active_receipt = review_receipt or receipt
        attempt = db.execute("SELECT * FROM harness_attempts WHERE attempt_id=?",
                             (active_receipt["attempt_id"],)).fetchone()
        return {"binding": receipt["binding"], "binding_hash": receipt["binding_hash"],
                "receipt": receipt,
                "result": _read_event(db, active_receipt["event_key"] + ":result"),
                "attempt": store._attempt_record(attempt) if attempt else None,
                "review_receipt": review_receipt,
                "pending_review": (None if review_receipt else _pending_review(db, receipt, task))}
    if (task["status"] != "blocked" or task["owner_attempt_id"] is not None
            or work["status"] != "retry_wait"
            or db.execute("SELECT 1 FROM harness_attempts WHERE task_id=? AND status='running'",
                          (task_id,)).fetchone()):
        raise store.HarnessConflict("restricted recovery requires a stopped blocked Work")
    budgets = db.execute("SELECT * FROM harness_budget_runs WHERE task_id=? AND status='active'",
                          (task_id,)).fetchall()
    if len(budgets) != 1 or budgets[0]["budget_run_id"] != _RUN:
        raise store.HarnessConflict("restricted recovery requires the original active Run")
    budget = budgets[0]
    row = db.execute("SELECT * FROM harness_checkpoints WHERE work_item_id=? "
                     "ORDER BY checkpoint_id DESC LIMIT 1", (work["work_item_id"],)).fetchone()
    if row is None:
        raise store.HarnessConflict("restricted recovery requires a registered checkpoint")
    envelope = store._verified_checkpoint(db, row, work)
    latest = dict(row) | {"envelope": envelope}
    current_policy = checkpoints.research_policy_hash(revision["manifest"])
    work_record = dict(work) | {"task_id": task_id}
    compatibility = checkpoints._format_compatibility(
        work_record, revision, latest, current_policy)
    state = checkpoints._research_checkpoint_state(latest, current_policy, compatibility)
    progress = MaterialProgress(None, envelope["binding"]["topic"],
        envelope["binding"]["subtopic"], envelope["context"], restored_state=state,
        manifest=revision["manifest"])
    stagnant = state.get("cost_action_progress", {}).get("research_material", {}).get("stagnant")
    if (stagnant != 4 or state["phase"] == "review"
            or any(point["url"] == _URL for point in state["points"])):
        raise store.HarnessConflict("this exact no-progress/source-gap recovery no longer applies")
    excerpt = state["excerpts"].get(ORACLE_EXCERPT)
    if not excerpt or excerpt["url"] != _URL:
        raise store.HarnessConflict("approved Oracle excerpt is missing")
    body = normalized_body(progress.pages[_URL])
    quote = body[excerpt["start"]:excerpt["end"]]
    if "Searches the specified list for the specified object using the binary search algorithm." \
            not in quote:
        raise store.HarnessConflict("approved excerpt does not contain the narrow fact")
    scope = cost_store._scope(db, "task:" + task_id)
    accounts = cost_store._accounts(db, scope)
    if not scope["enabled"] or not scope["plan_valid"] or len(accounts) != 3:
        raise store.HarnessConflict("refresh all three cost protections before restricted recovery")
    account_state = {a["account_id"]: {k: a[k] for k in (
        "version", "obligation_version", "protection_version")} for a in accounts}
    if any(a["obligation_version"] != a["protection_version"] for a in accounts):
        raise store.HarnessConflict("restricted recovery requires fresh account protection")
    if db.execute("SELECT 1 FROM cost_requests WHERE scope_key=? "
                  "AND state IN ('reserved','dispatching')", (scope["scope_key"],)).fetchone():
        raise store.HarnessConflict("restricted recovery cannot overlap an in-flight request")
    balances = {a["account_id"]: [dict(b) for b in db.execute(
        "SELECT * FROM cost_balances WHERE account_id=? ORDER BY dimension", (a["account_id"],))]
        for a in accounts}
    if any(b["inflight"] for items in balances.values() for b in items):
        raise store.HarnessConflict("restricted recovery requires no in-flight shared consumption")
    binding = {"task_id": task_id, "revision_id": revision["revision_id"],
        "budget_run_id": budget["budget_run_id"], "work_item_id": work["work_item_id"],
        "owner_epoch": task["owner_epoch"], "manifest_hash": revision["manifest_hash"],
        "input_fingerprint": work["input_fingerprint"],
        "checkpoint_id": row["checkpoint_id"], "artifact_hash": row["artifact_hash"],
        "artifact_ref": row["artifact_ref"], "context_hash": digest(envelope["context"]),
        "state_hash": digest(state), "research_policy_hash": current_policy,
        "compatibility_hash": digest(compatibility), "execution_hash": execution_hash(),
        "resource_policy_hash": revision["resource_execution_policy"]["resource_policy_hash"],
        "cost_policy_handoff_hash": revision["resource_execution_policy"].get("handoff_hash"),
        "scope_key": scope["scope_key"], "work_version": scope["work_version"],
        "plan_version": scope["plan_version"], "accounts": account_state,
        "periods": {a["account_id"]: {k: a[k] for k in ("period_start", "period_end")}
                    for a in accounts},
        "retained_balances": balances, "stagnant": stagnant, "excerpt_id": ORACLE_EXCERPT,
        "excerpt": excerpt, "quote": quote, "fact": ORACLE_FACT,
        "allowed_actions": ["save_one_exact_point", "review_only_saved_point"],
        "review_provider_attempt_limit": 1, "grants": {}}
    return {"binding": binding, "binding_hash": digest(binding), "receipt": None,
            "result": None, "attempt": None}


def snapshot(task_id: str) -> dict[str, Any]:
    with store._read_connection() as db:
        db.execute("BEGIN")
        return _snapshot(db, task_id)


def _pending_review(db: sqlite3.Connection, receipt: dict[str, Any],
                    task: sqlite3.Row) -> dict[str, Any] | None:
    """A saved point may finish its single unsent review; never save or retry a provider."""
    original = receipt["binding"]
    attempt = db.execute("SELECT * FROM harness_attempts WHERE attempt_id=?",
                         (receipt["attempt_id"],)).fetchone()
    if (attempt is None or attempt["status"] != "blocked" or not attempt["usage_complete"]
            or task["status"] != "blocked" or task["owner_attempt_id"] is not None
            or task["current_revision_id"] != original["revision_id"]
            or db.execute("SELECT 1 FROM cost_requests WHERE scope_key=? AND kind='model' "
                          "AND json_extract(binding_json,'$.worker_attempt_id')=?",
                          (original["scope_key"], receipt["attempt_id"])).fetchone()):
        return None
    work = db.execute("SELECT * FROM harness_work_items WHERE work_item_id=?",
                      (original["work_item_id"],)).fetchone()
    row = db.execute("SELECT * FROM harness_checkpoints WHERE work_item_id=? "
                     "ORDER BY checkpoint_id DESC LIMIT 1", (original["work_item_id"],)).fetchone()
    if work is None or row is None or row["attempt_id"] != receipt["attempt_id"]:
        return None
    envelope = store._verified_checkpoint(db, row, work)
    before = json.loads(store._verify_artifact(
        original["artifact_ref"], original["artifact_hash"]))["state"]
    after = envelope["state"]
    if (any(after.get(k) != before.get(k) for k in (
            "budget", "cost_action_progress", "cost_continuation", "pages", "excerpts", "phase"))
            or after["points"][:-1] != before["points"] or len(after["points"]) != len(
                before["points"]) + 1):
        return None
    point = after["points"][-1]
    if (point["text"] != ORACLE_FACT or point["url"] != _URL
            or point["quote"] != original["quote"]):
        return None
    scope = cost_store._scope(db, original["scope_key"])
    accounts = cost_store._accounts(db, scope)
    binding = {**original, "checkpoint_id": row["checkpoint_id"],
        "artifact_hash": row["artifact_hash"], "artifact_ref": row["artifact_ref"],
        "owner_epoch": task["owner_epoch"], "state_hash": digest(after),
        "execution_hash": execution_hash(), "work_version": scope["work_version"],
        "plan_version": scope["plan_version"], "plan_valid": bool(scope["plan_valid"]),
        "accounts": {a["account_id"]: {k: a[k] for k in (
            "version", "obligation_version", "protection_version")} for a in accounts},
        "periods": {a["account_id"]: {k: a[k] for k in ("period_start", "period_end")}
                    for a in accounts},
        "retained_balances": {a["account_id"]: [dict(b) for b in db.execute(
            "SELECT * FROM cost_balances WHERE account_id=? ORDER BY dimension",
            (a["account_id"],))]
            for a in accounts}, "original_receipt_hash": digest(receipt),
        "original_receipt_key": receipt["event_key"], "saved_point_id": point["id"],
        "allowed_actions": ["review_only_saved_point"], "save_already_completed": True}
    return {"binding": binding, "binding_hash": digest(binding)}


def prepare_claim(db: sqlite3.Connection, task_id: str,
                  approval: dict[str, Any]) -> dict[str, Any]:
    if not approval["actor"].strip() or not approval["reason"].strip():
        raise store.HarnessValidationError("restricted recovery needs an identified reason")
    if approval.get("review_repair") is True:
        from app.core.research_repair_store import prepare_claim as repair_claim

        return repair_claim(db, task_id, approval)
    if approval.get("candidate_review_only") is True:
        current = _candidate_review_snapshot(db, task_id)
        if current["receipt"] is not None:
            raise store.HarnessConflict("this candidate review permit was already consumed")
        binding = current["binding"]
        if (current["binding_hash"] != approval["expected_binding_hash"] or any(
                approval[key] != binding[key] for key in ("revision_id", "budget_run_id",
                "work_item_id", "checkpoint_id", "artifact_hash", "review_policy_hash"))):
            raise store.HarnessConflict("candidate review approval snapshot changed")
        return {"event_key": _key(binding["work_item_id"]) + ":candidate-review", **current,
            "approval": approval, "approval_hash": digest(approval), "actor": approval["actor"],
            "reason": approval["reason"], "recorded_at": datetime.now(UTC).isoformat()}
    current = _snapshot(db, task_id)
    review_only = approval.get("review_only") is True
    if review_only:
        pending = current.get("pending_review")
        if pending is None:
            raise store.HarnessConflict("the saved point has no permitted unsent review")
        current = pending
    elif current["receipt"] is not None:
        raise store.HarnessConflict("the one restricted recovery permit was already consumed")
    binding = current["binding"]
    if (current["binding_hash"] != approval["expected_binding_hash"] or any(
            approval[key] != binding[key] for key in ("revision_id", "budget_run_id",
            "work_item_id", "checkpoint_id", "artifact_hash", "excerpt_id", "fact"))):
        raise store.HarnessConflict("restricted recovery snapshot changed; refresh exact approval")
    if review_only and (not binding["plan_valid"] or any(
            a["obligation_version"] != a["protection_version"] for a in binding["accounts"].values()
    ) or any(b["inflight"] for bs in binding["retained_balances"].values() for b in bs)):
        raise store.HarnessConflict("the exact unsent review needs fresh idle protection")
    return {"event_key": _key(binding["work_item_id"]) + (":review" if review_only else ""),
        **current,
        "approval": approval, "approval_hash": digest(approval), "actor": approval["actor"],
        "reason": approval["reason"], "recorded_at": datetime.now(UTC).isoformat()}


def consume(db: sqlite3.Connection, receipt: dict[str, Any], attempt: dict[str, Any]) -> None:
    payload = {k: v for k, v in receipt.items() if k not in {"receipt", "result", "attempt"}}
    payload.update(attempt_id=attempt["attempt_id"], owner_epoch=attempt["owner_epoch"])
    if not cost_store._event(db, payload["event_key"], payload["binding"]["scope_key"], _OP,
                             payload):
        raise store.HarnessConflict("restricted recovery already claimed")


def finish(task_id: str, receipt: dict[str, Any], result: dict[str, Any]) -> None:
    with cost_store.transaction("research_recovery_result") as db:
        original = _read_event(db, receipt["event_key"])
        if original != receipt or original["binding"]["task_id"] != task_id:
            raise store.HarnessConflict("restricted recovery result lost its approval binding")
        attempt = db.execute("SELECT * FROM harness_attempts WHERE attempt_id=?",
                             (receipt["attempt_id"],)).fetchone()
        if attempt is None or attempt["status"] == "running":
            raise store.HarnessConflict("restricted recovery result needs a stopped Attempt")
        payload = {"approval_event_key": receipt["event_key"], "approval_hash": digest(receipt),
                   "attempt_id": receipt["attempt_id"], "recorded_at": store._now(), **result}
        cost_store._event(db, receipt["event_key"] + ":result", receipt["binding"]["scope_key"],
                          _OP, payload)


def review_claim_id(work_id: str, claims: list[dict[str, Any]]) -> str | None:
    """Project the one permit separately, never reserve its point again in a full batch."""
    with store._read_connection() as db:
        receipt = _read_event(db, _key(work_id))
    if receipt is None:
        return None
    matches = [c["id"] for c in claims if c["text"] == receipt["binding"]["fact"]
               and c["quote"] == receipt["binding"]["quote"] and c["source"]["url"] == _URL]
    if len(matches) > 1:
        raise store.HarnessConflict("the restricted claim is no longer unique")
    return matches[0] if matches else None


def candidate_review_snapshot(task_id: str) -> dict[str, Any]:
    with store._read_connection() as db:
        db.execute("BEGIN")
        return _candidate_review_snapshot(db, task_id)


def _candidate_review_snapshot(db: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    """A separate, one-shot permission for cp3462; never an author grant."""
    from app.agent import research
    from app.services import evidence_review, research_material_cost
    from app.services import harness_research_checkpoint as checkpoints
    from app.services.evidence import locate_material
    from app.services.research_progress import MaterialProgress

    if task_id != _TASK:
        raise store.HarnessConflict("candidate review only covers the approved course Task")
    harness_archive.require_live(db, task_id)
    task = db.execute("SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)).fetchone()
    if task is None or task["current_revision_id"] != _REVISION:
        raise store.HarnessConflict("approved candidate Revision changed")
    revision = store._revision_record(db, _REVISION)
    work = db.execute("SELECT * FROM harness_work_items WHERE revision_id=? "
                      "AND work_key='research:material'", (_REVISION,)).fetchone()
    if work is None:
        raise store.HarnessConflict("approved Research Work is missing")
    key = _key(work["work_item_id"]) + ":candidate-review"
    receipt = _read_event(db, key)
    if receipt is not None:
        attempt = db.execute("SELECT * FROM harness_attempts WHERE attempt_id=?",
                             (receipt["attempt_id"],)).fetchone()
        return {"binding": receipt["binding"], "binding_hash": receipt["binding_hash"],
            "receipt": receipt, "result": _read_event(db, key + ":result"),
            "attempt": store._attempt_record(attempt) if attempt else None}
    budgets = db.execute("SELECT * FROM harness_budget_runs WHERE task_id=? AND status='active'",
                          (task_id,)).fetchall()
    if (task["status"] != "blocked" or task["owner_attempt_id"] is not None
            or work["status"] != "retry_wait" or len(budgets) != 1
            or budgets[0]["budget_run_id"] != _RUN
            or db.execute("SELECT 1 FROM harness_attempts WHERE task_id=? AND status='running'",
                          (task_id,)).fetchone()):
        raise store.HarnessConflict("candidate review requires the stopped original Work/Run")
    row = db.execute("SELECT * FROM harness_checkpoints WHERE work_item_id=? "
                     "ORDER BY checkpoint_id DESC LIMIT 1", (work["work_item_id"],)).fetchone()
    if row is None or row["checkpoint_id"] != 3462 or row["artifact_hash"] != (
            "0e9e28116d6455f2f4f19795ebdb7a7b11d9a02ceaf64c94bb8d25beb252d888"):
        raise store.HarnessConflict("the specifically approved cp3462 candidate changed")
    envelope = store._verified_checkpoint(db, row, work)
    latest = dict(row) | {"envelope": envelope}
    policy = checkpoints.research_policy_hash(revision["manifest"])
    compatibility = checkpoints._format_compatibility(
        dict(work) | {"task_id": task_id}, revision, latest, policy)
    state = checkpoints._research_checkpoint_state(latest, policy, compatibility)
    binding = envelope["binding"]
    progress = MaterialProgress(None, binding["topic"], binding["subtopic"], envelope["context"],
        restored_state=state, manifest=revision["manifest"])
    candidate = progress.material()
    errors = research.validate_material(candidate, set(progress.pages))
    material, location_errors = locate_material(candidate, progress.pages)
    if (errors or location_errors or state["phase"] != "repair"
            or state.get("cost_action_progress", {}).get("research_material", {}).get("stagnant")
            != 4 or len(state["points"]) != 32 or len(candidate["sources"]) != 6):
        raise store.HarnessConflict("candidate no longer matches the approved review-only scope")
    claims = evidence_review.material_review_claims(material)
    review_policy = evidence_review.material_review_policy_binding(cost_control=True)
    previous = state.get("material_review_receipt", {})
    cached = evidence_review._cached_review_items(claims, previous, {
        **review_policy, "input_hash": digest(claims)},
        course_mode=False, review_scope="material_cost")
    pending = [claim for claim in claims if claim["id"] not in cached]
    attempts = research_material_cost.review_attempts(
        previous, review_policy["prompt_hash"], review_policy["reviewer"])
    if research_material_cost.attempts_exhausted(attempts, pending):
        raise store.HarnessConflict("normal review protocol attempts are exhausted")
    scope = cost_store._scope(db, "task:" + task_id)
    accounts = cost_store._accounts(db, scope)
    balances = {a["account_id"]: [dict(b) for b in db.execute(
        "SELECT * FROM cost_balances WHERE account_id=? ORDER BY dimension", (a["account_id"],))]
        for a in accounts}
    if (not scope["enabled"] or not scope["plan_valid"] or len(accounts) != 3
            or any(a["obligation_version"] != a["protection_version"] for a in accounts)
            or any(b["inflight"] for bs in balances.values() for b in bs)
            or db.execute("SELECT 1 FROM cost_requests WHERE scope_key=? "
                          "AND state IN ('reserved','dispatching')",
                          (scope["scope_key"],)).fetchone()):
        raise store.HarnessConflict("candidate review requires fresh idle cost protection")
    policy_binding = {"evidence": review_policy,
        "coverage": research._coverage_review_binding(candidate, envelope["context"])}
    authority = {"task_id": task_id, "revision_id": _REVISION, "budget_run_id": _RUN,
        "work_item_id": work["work_item_id"], "owner_epoch": task["owner_epoch"],
        "checkpoint_id": row["checkpoint_id"], "artifact_ref": row["artifact_ref"],
        "artifact_hash": row["artifact_hash"], "state_hash": digest(state),
        "context_hash": digest(envelope["context"]), "manifest_hash": revision["manifest_hash"],
        "input_fingerprint": work["input_fingerprint"], "research_policy_hash": policy,
        "compatibility_hash": digest(compatibility), "execution_hash": execution_hash(),
        "review_policy": policy_binding, "review_policy_hash": digest(policy_binding),
        "claim_hashes": {claim["id"]: digest(claim) for claim in claims},
        "reusable_claim_ids": list(cached), "pending_claim_ids": [c["id"] for c in pending],
        "retained_review_hash": digest(previous), "stagnant": 4,
        "resource_policy_hash": revision["resource_execution_policy"]["resource_policy_hash"],
        "cost_policy_handoff_hash": revision["resource_execution_policy"].get("handoff_hash"),
        "scope_key": scope["scope_key"], "work_version": scope["work_version"],
        "plan_version": scope["plan_version"], "accounts": {a["account_id"]: {k: a[k] for k in (
            "version", "obligation_version", "protection_version")} for a in accounts},
        "periods": {a["account_id"]: {k: a[k] for k in ("period_start", "period_end")}
                    for a in accounts}, "retained_balances": balances,
        "allowed_actions": ["review_candidate_coverage", "review_candidate_evidence",
                            "accept_only_if_all_normal_gates_pass"], "grants": {}}
    return {"binding": authority, "binding_hash": digest(authority),
            "receipt": None, "result": None, "attempt": None}


def candidate_review_status(work_id: str) -> dict[str, str] | None:
    """A consumed review permit cannot reopen an unaccepted Work's author loop."""
    with store._read_connection() as db:
        key = _key(work_id) + ":candidate-review"
        receipt = _read_event(db, key)
        result = _read_event(db, key + ":result") if receipt is not None else None
    if receipt is None:
        return None
    latest = store.read_latest_checkpoint(work_id)
    state = latest["envelope"]["state"] if latest else {}
    repair = state.get("review_repair")
    if isinstance(repair, dict):
        action_key = "research_review_repair:" + repair["repair_work_id"]
        actions = state.get("cost_action_progress", {}).get(action_key, {})
        return {"authority_hash": digest(repair), "reason_code": (
            "research_review_repair_no_progress" if actions.get("stagnant", 0) >= 2
            else "research_review_repair_required")}
    coverage = (result or {}).get("coverage_review") or {}
    reason = ("research_candidate_coverage_blocked" if coverage.get("status") == "blocked"
              else "restricted_candidate_review_consumed")
    return {"authority_hash": digest(receipt), "reason_code": reason}
