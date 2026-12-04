"""Narrow D1 boundary: outline delivery, independent review and attributed handback."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, cast

from app.core import harness_store as store
from app.core.artifacts import atomic_json, file_hash
from app.core.trace import digest

PROTOCOL = "outline-independent-review-v1"


def verify_research_handoff(
    envelope: dict[str, Any], prior: dict[str, Any], predecessor: dict[str, Any]
) -> bool:
    """A real review may add feedback, never rewrite the original research/counters."""
    from app.services.system_outline import verify_review_report

    receipt = envelope["binding"].get("outline_review_handoff", {})
    report = json.loads(
        store._verify_artifact(receipt.get("report_ref", ""), receipt.get("report_hash", ""))
    )
    artifact = json.loads(
        store._verify_artifact(
            receipt.get("outline_candidate_ref", ""), receipt.get("outline_candidate_hash", "")
        )
    )
    research = json.loads(
        store._verify_artifact(
            receipt.get("research_candidate_ref", ""), receipt.get("research_candidate_hash", "")
        )
    )
    findings = verify_review_report(report, artifact, receipt["outline_candidate_hash"])
    state = envelope["state"]
    mutable = {"issues", "phase", "outline_feedback"}
    return bool(
        receipt.get("protocol") == PROTOCOL
        and envelope["binding"]["handoff"]["artifact_hash"] == predecessor["artifact_hash"]
        and receipt.get("root_checkpoint_hash") == predecessor["artifact_hash"]
        and receipt.get("root_checkpoint_ref") == predecessor["artifact_ref"]
        and research["report_hash"] == prior["state"]["report_hash"]
        and artifact["inputs"]["research_candidate_hash"] == receipt["research_candidate_hash"]
        and {k: v for k, v in state.items() if k not in mutable}
        == {k: v for k, v in prior["state"].items() if k not in mutable}
        and state.get("outline_feedback")
        == [f for f in findings if f["responsible_work_key"] == "curriculum_research"]
        and state.get("phase") == "needs_revision"
    )


def _domain(connection: sqlite3.Connection, work: sqlite3.Row) -> dict[str, Any]:
    revision = store._revision_record(connection, work["revision_id"])
    if revision["manifest"].get("artifact_type") != "system_outline":
        raise store.HarnessConflict("outline operation requires system_outline")
    return revision


def _research(connection: sqlite3.Connection, revision_id: str) -> sqlite3.Row:
    work = connection.execute(
        "SELECT * FROM harness_work_items WHERE revision_id=? AND work_key='curriculum_research'",
        (revision_id,),
    ).fetchone()
    if work is None or work["status"] != "accepted":
        raise store.HarnessConflict("outline input research is not accepted")
    store._verify_work_item_artifact(work)
    return cast(sqlite3.Row, work)


def _verify_delivery_receipt(
    connection: sqlite3.Connection,
    *,
    revision: dict[str, Any],
    producer: sqlite3.Row,
    research: sqlite3.Row,
    raw_candidate: bytes,
    receipt: dict[str, Any],
    settling_attempt_id: str | None = None,
) -> sqlite3.Row:
    producer_attempt_id = receipt.get("producer_attempt_id")
    attempt = (
        connection.execute(
            "SELECT * FROM harness_attempts WHERE attempt_id=?", (producer_attempt_id,)
        ).fetchone()
        if isinstance(producer_attempt_id, str) and producer_attempt_id
        else None
    )
    expected_ref = (
        f"{revision['task_id']}/{producer['revision_id']}/"
        f"{producer['work_item_id']}/{producer_attempt_id}.json"
    )
    candidate = json.loads(raw_candidate)
    from app.services.system_outline import accepted_inputs
    if candidate.get("inputs") != accepted_inputs(revision["task_id"]):
        raise store.HarnessValidationError("outline delivery effective inputs changed")
    if (
        receipt.get("protocol") != PROTOCOL
        or receipt.get("structural_gate") != "passed"
        or receipt.get("quality_accepted") is not False
        or attempt is None
        or attempt["task_id"] != receipt.get("task_id")
        or attempt["revision_id"] != receipt.get("revision_id")
        or attempt["work_item_id"] != receipt.get("work_item_id")
        or attempt["task_id"] != revision["task_id"]
        or attempt["revision_id"] != producer["revision_id"]
        or attempt["work_item_id"] != producer["work_item_id"]
        or producer["candidate_ref"] != expected_ref
        or not (
            attempt["status"] in {"succeeded", "interrupted"}
            or attempt["status"] == "running"
            and attempt["attempt_id"] == settling_attempt_id
        )
        or receipt.get("input_fingerprint") != producer["input_fingerprint"]
        or receipt.get("candidate_hash") != producer["candidate_hash"]
        or receipt.get("research_candidate_hash") != research["accepted_hash"]
        or receipt.get("intent_hash") != digest(revision["manifest"]["outline_intent"])
        or candidate.get("inputs") != receipt.get("inputs")
        or not isinstance(receipt.get("inputs"), dict)
        or receipt["inputs"].get("research_candidate_hash") != research["accepted_hash"]
    ):
        raise store.HarnessValidationError("outline immutable delivery binding changed")
    return cast(sqlite3.Row, attempt)


def delivery(
    connection: sqlite3.Connection, producer: sqlite3.Row, *, settling_attempt_id: str | None = None
) -> dict[str, Any]:
    revision = _domain(connection, producer)
    if (
        producer["work_key"] != "outline_compose"
        or producer["kind"] != "plan"
        or producer["status"] not in {"awaiting_review", "accepted"}
        or not producer["candidate_ref"]
        or not producer["gate_report_hash"]
    ):
        raise store.HarnessConflict("outline has no explicit delivery")
    research = _research(connection, producer["revision_id"])
    raw = store._verify_artifact(producer["candidate_ref"], producer["candidate_hash"])
    receipt = json.loads(
        store._verify_artifact(
            producer["candidate_ref"] + ".delivery.json", producer["gate_report_hash"]
        )
    )
    _verify_delivery_receipt(
        connection,
        revision=revision,
        producer=producer,
        research=research,
        raw_candidate=raw,
        receipt=receipt,
        settling_attempt_id=settling_attempt_id,
    )
    return cast(dict[str, Any], receipt)


def delivered_dependency(
    connection: sqlite3.Connection, work: sqlite3.Row, dependency: sqlite3.Row
) -> bool:
    if work["work_key"] != "outline_review" or work["kind"] != "final_review":
        return False
    if (
        dependency["work_key"] != "outline_compose"
        or dependency["revision_id"] != work["revision_id"]
    ):
        return False
    delivery(connection, dependency)
    return True


def deliver(*, attempt_id: str, owner_token: str) -> dict[str, Any]:
    with store._Transaction() as connection:
        attempt, task = store._current_attempt(connection, attempt_id, owner_token)
        work = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?", (attempt["work_item_id"],)
        ).fetchone()
        assert work is not None
        revision = _domain(connection, work)
        if (
            work["work_key"] != "outline_compose"
            or work["status"] != "candidate_saved"
            or work["revision_id"] != task["current_revision_id"]
        ):
            raise store.HarnessConflict("only the saved outline producer may deliver")
        research = _research(connection, work["revision_id"])
        artifact = json.loads(store._verify_artifact(work["candidate_ref"], work["candidate_hash"]))
        from app.services.system_outline import validate_outline

        validate_outline(artifact["outline"], artifact["inputs"])
        from app.services.system_outline import accepted_inputs
        if artifact["inputs"] != accepted_inputs(revision["task_id"]):
            raise store.HarnessConflict("outline producer effective provenance changed")
        if artifact["inputs"]["research_candidate_hash"] != research["accepted_hash"] or artifact[
            "inputs"
        ]["intent_hash"] != digest(revision["manifest"]["outline_intent"]):
            raise store.HarnessConflict("outline producer inputs changed")
        path = store._ARTIFACT_ROOT / (work["candidate_ref"] + ".delivery.json")
        if path.exists():
            # A prior worker may have durably written the receipt before its
            # SQL transition committed.  Reuse those exact bytes; never
            # replace the producer identity or overwrite the CAS artifact.
            receipt = json.loads(path.read_bytes())
            receipt_hash = file_hash(path)
            if receipt.get("task_id") != task["task_id"]:
                raise store.HarnessConflict("outline delivery receipt task identity changed")
            _verify_delivery_receipt(
                connection,
                revision=revision,
                producer=work,
                research=research,
                raw_candidate=store._verify_artifact(work["candidate_ref"], work["candidate_hash"]),
                receipt=receipt,
                settling_attempt_id=attempt_id,
            )
        else:
            expected_candidate_ref = (
                f"{task['task_id']}/{work['revision_id']}/"
                f"{work['work_item_id']}/{attempt_id}.json"
            )
            if work["candidate_ref"] != expected_candidate_ref:
                raise store.HarnessConflict(
                    "outline candidate is not owned by the delivery attempt"
                )
            receipt = {
                "protocol": PROTOCOL,
                "task_id": task["task_id"],
                "revision_id": work["revision_id"],
                "producer_attempt_id": attempt_id,
                "work_item_id": work["work_item_id"],
                "input_fingerprint": work["input_fingerprint"],
                "candidate_hash": work["candidate_hash"],
                "inputs": artifact["inputs"],
                "research_candidate_hash": research["accepted_hash"],
                "intent_hash": digest(revision["manifest"]["outline_intent"]),
                "structural_gate": "passed",
                "quality_accepted": False,
            }
            _verify_delivery_receipt(
                connection,
                revision=revision,
                producer=work,
                research=research,
                raw_candidate=store._verify_artifact(work["candidate_ref"], work["candidate_hash"]),
                receipt=receipt,
                settling_attempt_id=attempt_id,
            )
            atomic_json(path, receipt, expected_hash="missing")
            receipt_hash = file_hash(path)
        connection.execute(
            "UPDATE harness_work_items SET status='awaiting_review',"
            "gate_passed=1,gate_report_hash=?,updated_at=? WHERE work_item_id=? "
            "AND status='candidate_saved'",
            (receipt_hash, store._now(), work["work_item_id"]),
        )
        return cast(dict[str, Any], receipt)


def read_inputs(*, attempt_id: str, owner_token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    with store._read_connection() as connection:
        connection.execute("BEGIN")
        attempt, task = store._current_attempt(connection, attempt_id, owner_token)
        review = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?", (attempt["work_item_id"],)
        ).fetchone()
        if (
            review is None
            or review["work_key"] != "outline_review"
            or review["revision_id"] != task["current_revision_id"]
            or review["status"] not in {"running", "candidate_saved", "awaiting_review"}
        ):
            raise store.HarnessOwnerLost("independent outline review owner changed")
        producer = connection.execute(
            "SELECT * FROM harness_work_items WHERE revision_id=? AND work_key='outline_compose'",
            (review["revision_id"],),
        ).fetchone()
        if producer is None or json.loads(review["dependencies_json"]) != [
            producer["work_item_id"]
        ]:
            raise store.HarnessConflict("outline review dependency changed")
        receipt = delivery(connection, producer)
        artifact = json.loads(
            store._verify_artifact(producer["candidate_ref"], producer["candidate_hash"])
        )
        return {**store._work_item_record(producer), "delivery": receipt}, artifact


def complete_review(
    *,
    attempt_id: str,
    owner_token: str,
    expected_candidate_hash: str,
    report_ref: str,
    report_hash: str,
) -> dict[str, Any]:
    """One transaction accepts real review or returns specific work; never edits author bytes."""
    with store._Transaction() as connection:
        attempt, task = store._current_attempt(connection, attempt_id, owner_token)
        review = connection.execute(
            "SELECT * FROM harness_work_items WHERE work_item_id=?", (attempt["work_item_id"],)
        ).fetchone()
        assert review is not None
        revision = _domain(connection, review)
        if review["work_key"] != "outline_review" or review["status"] != "running":
            raise store.HarnessOwnerLost("not the running independent outline reviewer")
        producer = connection.execute(
            "SELECT * FROM harness_work_items WHERE revision_id=? AND work_key='outline_compose'",
            (review["revision_id"],),
        ).fetchone()
        assert producer is not None
        delivery(connection, producer)
        if producer["candidate_hash"] != expected_candidate_hash:
            raise store.HarnessConflict("outline review candidate CAS failed")
        artifact = json.loads(
            store._verify_artifact(producer["candidate_ref"], producer["candidate_hash"])
        )
        report = json.loads(store._verify_artifact(report_ref, report_hash))
        from app.services.system_outline import verify_review_report

        findings = verify_review_report(report, artifact, expected_candidate_hash)
        passed = not findings
        now = store._now()
        connection.execute(
            "UPDATE harness_work_items SET candidate_ref=?,candidate_hash=?,"
            "status=?,accepted_ref=?,accepted_hash=?,gate_passed=1,gate_report_hash=?,"
            "review_report_hash=?,semantic_verdict=?,block_reason=?,updated_at=? "
            "WHERE work_item_id=? AND status='running'",
            (
                report_ref,
                report_hash,
                "accepted" if passed else "retry_wait",
                report_ref if passed else None,
                report_hash if passed else None,
                report_hash,
                report_hash,
                "supported" if passed else "partial",
                None if passed else "outline_named_revision_required",
                now,
                review["work_item_id"],
            ),
        )
        if passed:
            connection.execute(
                "UPDATE harness_work_items SET status='accepted',"
                "accepted_ref=candidate_ref,accepted_hash=candidate_hash,"
                "review_report_hash=?,semantic_verdict='supported',block_reason=NULL,updated_at=? "
                "WHERE work_item_id=? AND candidate_hash=? AND status='awaiting_review'",
                (report_hash, now, producer["work_item_id"], expected_candidate_hash),
            )
        else:
            targets = {f["responsible_work_key"] for f in findings}
            if "curriculum_research" in targets:
                research = _research(connection, review["revision_id"])
                latest = connection.execute(
                    "SELECT * FROM harness_checkpoints WHERE work_item_id=? "
                    "ORDER BY checkpoint_id DESC LIMIT 1",
                    (research["work_item_id"],),
                ).fetchone()
                if latest is None:
                    raise store.HarnessValidationError(
                        "Research handback requires its exact checkpoint"
                    )
                envelope = store._verified_checkpoint(connection, latest, research)
                from app.services.harness_outline_research import policy_hash as research_policy

                envelope["binding"]["policy_hash"] = research_policy()
                envelope["binding"]["outline_review_handoff"] = {
                    "protocol": PROTOCOL,
                    "report_ref": report_ref,
                    "report_hash": report_hash,
                    "outline_candidate_hash": expected_candidate_hash,
                    "outline_candidate_ref": producer["candidate_ref"],
                    "research_candidate_hash": research["accepted_hash"],
                    "research_candidate_ref": research["accepted_ref"],
                    "root_checkpoint_ref": latest["artifact_ref"],
                    "root_checkpoint_hash": latest["artifact_hash"],
                }
                envelope["state"]["outline_feedback"] = [
                    f for f in findings if f["responsible_work_key"] == "curriculum_research"
                ]
                envelope["state"]["issues"] = [
                    "大纲独立审查回交："
                    + f["assertion"]
                    + "；"
                    + f["evidence_target"]
                    + "；修复="
                    + f["repair_action"]
                    for f in envelope["state"]["outline_feedback"]
                ]
                envelope["state"]["phase"] = "needs_revision"
                store._save_handoff_checkpoint(
                    connection,
                    actor=attempt,
                    work=research,
                    envelope=envelope,
                    expected_checkpoint_id=latest["checkpoint_id"],
                )
            affected = {"outline_compose", "outline_review", "outline_preview"} | targets
            for key in affected - {"outline_review"}:
                connection.execute(
                    "UPDATE harness_work_items SET status=?,accepted_ref=NULL,"
                    "accepted_hash=NULL,gate_passed=NULL,semantic_verdict=NULL,"
                    "review_report_hash=?,block_reason=?,updated_at=? "
                    "WHERE revision_id=? AND work_key=?",
                    (
                        "pending" if key == "outline_preview" else "needs_revision",
                        report_hash,
                        "outline_named_revision_required",
                        now,
                        revision["revision_id"],
                        key,
                    ),
                )
        return {
            "passed": passed,
            "findings": findings,
            "report_hash": report_hash,
            "candidate_hash": expected_candidate_hash,
            "task_id": task["task_id"],
        }
