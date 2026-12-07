"""Evidence-bound metadata corrections; frozen chat and accepted research stay immutable."""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from app.core import harness_store as store
from app.core.trace import digest

VERSION = "outline-effective-provenance-v1"


def explicit_correction(field: str, text: str, source: dict[str, Any], message_id: str) -> bool:
    """Narrow downgrade only: a model alone cannot relabel an explicit user requirement."""
    labels = {
        "included": "包含范围",
        "mainline_preference": "主线",
        "depth": "深度",
        "learning_goal": "learning_goal",
    }
    return bool(
        field in labels
        and (field in text or labels[field] in text)
        and any(word in text for word in ("修正", "纠正", "保持为建议", "标为"))
        and ("建议" in text or "assistant_suggestion" in text)
        and source.get("kind") == "assistant_suggestion"
        and message_id in source.get("message_ids", [])
    )


def _chat(connection: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM outline_intent_confirmations WHERE task_id=?", (task_id,)
    ).fetchone()
    if row is None:
        return None
    confirmation = dict(row)
    frozen = json.loads(row["snapshot"])
    messages = []
    for message in connection.execute(
        "SELECT * FROM outline_intent_messages WHERE session_id=? ORDER BY sequence",
        (row["session_id"],),
    ).fetchall():
        item = dict(message)
        item["attempts"] = [
            json.loads(a[0])
            for a in connection.execute(
                "SELECT payload FROM outline_intent_attempts WHERE request_id=? ORDER BY number",
                (message["request_id"],),
            ).fetchall()
        ]
        messages.append(item)
    return {"confirmation": confirmation, "frozen": frozen, "messages": messages}


def _proof(connection: sqlite3.Connection, task_id: str) -> dict[str, Any]:
    chat = _chat(connection, task_id)
    if chat is None:
        raise store.HarnessConflict("no frozen chat confirmation for provenance correction")
    frozen, confirmation = chat["frozen"], chat["confirmation"]
    proposals = []
    for message in chat["messages"]:
        if message["status"] != "succeeded":
            continue
        for attempt in message["attempts"]:
            if (
                attempt.get("status") != "finished"
                or not attempt.get("usage_complete")
                or attempt.get("diagnostic")
            ):
                continue
            raw = attempt.get("response_text", "")
            if digest(raw) != attempt.get("response_hash"):
                raise store.HarnessValidationError("chat response proof changed")
            response = json.loads(raw)
            for field, source in response.get("sources", {}).items():
                value = response["patch"][field]
                if value != frozen["draft"].get(field) or not explicit_correction(
                    field, message["text"], source, message["request_id"]
                ):
                    continue
                items = value if isinstance(value, list) else [value]
                before = frozen["sources"].get(field, [])
                if len(before) != len(items) or any(
                    old["value_hash"] != digest(item) or old["kind"] != "user_statement"
                    for old, item in zip(before, items, strict=True)
                ):
                    continue
                proposals.append(
                    {
                        "field": field,
                        "value": value,
                        "value_hash": digest(value),
                        "old_sources": before,
                        "new_sources": [{**source, "value_hash": digest(item)} for item in items],
                        "message_id": message["request_id"],
                        "message_text": message["text"],
                        "message_hash": digest(message["text"]),
                        "response_hash": attempt["response_hash"],
                        "response_request_hash": attempt["request_hash"],
                        "response_attempt_hash": digest(attempt),
                        "response_source": source,
                    }
                )
    if not proposals:
        raise store.HarnessConflict("no explicit same-value attribution correction proof")
    if len({p["field"] for p in proposals}) != len(proposals):
        raise store.HarnessConflict("ambiguous correction proof; explicit selection required")
    revision = store._revision_record(connection, confirmation["revision_id"])
    intent = revision["manifest"]["outline_intent"]
    if frozen["intent"] != intent or digest(frozen["draft"]) != confirmation["draft_hash"]:
        raise store.HarnessValidationError("frozen draft/intent binding changed")
    effective = copy.deepcopy(frozen["sources"])
    for proposal in proposals:
        effective[proposal["field"]] = proposal["new_sources"]
    provenance = {
        "version": 1,
        "protocol": VERSION,
        "session_id": confirmation["session_id"],
        "draft_version": confirmation["version"],
        "draft_hash": confirmation["draft_hash"],
        "confirmation_hash": digest(confirmation),
        "intent_hash": digest(intent),
        "original_sources_hash": digest(frozen["sources"]),
        "sources": effective,
        "corrections": proposals,
        "interpretation": "用户授权采用助手建议不等于用户最初陈述；"
        "仅纠正corrections列出的字段归属，"
        "其他字段及全部语义值保持原记录，不概括或推断个人事实。",
    }
    return {
        "provenance": provenance,
        "effective_hash": digest(provenance),
        "unchanged_fields": {key: digest(value) for key, value in intent.items()},
    }


def _research(
    connection: sqlite3.Connection, revision_id: str, proof: dict[str, Any]
) -> dict[str, Any]:
    """Bind old evidence as old evidence, never synthesize an accepted input hash."""
    from app.agent.curriculum_research import claims
    from app.services.harness_outline_research import requirements
    from app.services.harness_reports import (
        build_stage_admission_report,
        required_gate_codes,
    )

    work = connection.execute(
        "SELECT * FROM harness_work_items WHERE revision_id=? AND work_key='curriculum_research'",
        (revision_id,),
    ).fetchone()
    if (
        work is None
        or work["status"] != "accepted"
        or work["gate_passed"] != 1
        or work["semantic_verdict"] != "supported"
        or work["candidate_hash"] != work["accepted_hash"]
    ):
        raise store.HarnessConflict("research is not an accepted supported input")
    raw = store._verify_artifact(work["accepted_ref"], work["accepted_hash"])
    artifact = json.loads(raw)
    revision = store._revision_record(connection, revision_id)
    intent = revision["manifest"]["outline_intent"]
    checkpoint_row = connection.execute(
        "SELECT * FROM harness_checkpoints WHERE work_item_id=? "
        "ORDER BY checkpoint_id DESC LIMIT 1",
        (work["work_item_id"],),
    ).fetchone()
    if checkpoint_row is None:
        raise store.HarnessValidationError("research checkpoint missing")
    checkpoint = {
        **dict(checkpoint_row),
        "envelope": store._verified_checkpoint(connection, checkpoint_row, work),
    }
    attempt = connection.execute(
        "SELECT * FROM harness_attempts WHERE attempt_id=?", (checkpoint["attempt_id"],)
    ).fetchone()
    if attempt is None or attempt["status"] != "succeeded":
        raise store.HarnessValidationError("research producer is not settled succeeded")
    if (
        artifact["intent_hash"] != digest(intent)
        or digest(artifact["report"]) != artifact["report_hash"]
        or proof["unchanged_fields"] != {k: digest(v) for k, v in intent.items()}
    ):
        raise store.HarnessValidationError("research semantic inputs changed")
    state = checkpoint["envelope"]["state"]
    admission = build_stage_admission_report(
        stage="curriculum_research",
        candidate_hash=work["accepted_hash"],
        context_hash=digest(artifact["research_context"]),
        material_hash=digest(artifact["source_snapshots"]),
        gates=[
            {"id": code, "code": code, "input_hash": digest(artifact), "result": "passed"}
            for code in sorted(required_gate_codes("curriculum_research"))
        ],
        review_status="passed",
        claims=claims(state, intent),
        review=state["review"],
    )
    admission_path = Path(store._ARTIFACT_ROOT) / "harness-reports" / (
        "curriculum_research-" + work["gate_report_hash"] + ".json"
    )
    admission_bytes = admission_path.read_bytes()
    if (
        json.loads(admission_bytes) != admission
        or admission["report_hash"] != work["gate_report_hash"]
        or admission["semantic_review"]["record_hash"] != work["review_report_hash"]
        or admission["admission_status"] != "passed"
        or state["report"] != artifact["report"]
    ):
        raise store.HarnessValidationError("original research admission/review binding changed")
    # A metadata-only admission is intentionally denied for attribution assertions.
    # Inspect all report fields; an ambiguous occurrence requires a real Research repair.
    report_text = json.dumps(artifact["report"], ensure_ascii=False)
    forbidden = ("用户偏好", "用户建议主线", "用户要求以", "用户明确说明", "用户亲自陈述")
    if any(term in report_text for term in forbidden):
        raise store.HarnessConflict(
            "research report may rely on corrected attribution; repair research"
        )
    for excerpt in artifact["excerpts"].values():
        body = artifact["source_snapshots"][excerpt["url"]]["body"]
        if hashlib.sha256(body.encode()).hexdigest() != excerpt["sha256"]:
            raise store.HarnessValidationError("research evidence bytes changed")
    return {
        "mode": "attribution_only_compatible",
        "original_work_item": dict(work),
        "producer_attempt_hash": digest(dict(attempt)),
        "checkpoint": {
            k: checkpoint[k]
            for k in ("checkpoint_id", "attempt_id", "artifact_ref", "artifact_hash")
        },
        "original_intent_hash": artifact["intent_hash"],
        "unchanged_fields": proof["unchanged_fields"],
        "requirements_hash": digest(requirements(intent)),
        "report_hash": artifact["report_hash"],
        "admission_bytes_hash": hashlib.sha256(admission_bytes).hexdigest(),
        "admission_report": admission,
        "attribution_observations": {
            "report_hash": artifact["report_hash"],
            "entries": [entry for entry in artifact["report"]["entries"]
                        if "用户" in json.dumps(entry, ensure_ascii=False)
                        or entry.get("basis") == "design_judgment"],
            "known_gaps": artifact["report"].get("known_gaps"),
        },
        "evidence_hash": digest(
            {"snapshots": artifact["source_snapshots"], "excerpts": artifact["excerpts"]}
        ),
        "effective_provenance_hash": proof["effective_hash"],
        "assessment": "指定字段仅改来源元数据，语义值及requirements逐字段hash不变；"
        "原报告通过归属断言筛查，原准入与证据绑定已核验。仅建立有效来源关联，"
        "原accepted/input/intent/Gate/review/producer全部保留。",
    }


def _record(connection: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM harness_outline_provenance WHERE task_id=?", (task_id,)
    ).fetchone()
    if row is None:
        return None
    receipt = json.loads(row["receipt_json"])
    if digest(receipt) != row["receipt_hash"] or _proof(connection, task_id) != receipt["proof"]:
        raise store.HarnessValidationError("provenance receipt/proof changed")
    if _research(connection, row["revision_id"], receipt["proof"]) != receipt["research"]:
        raise store.HarnessValidationError("compatible research identity changed")
    decision = connection.execute(
        "SELECT * FROM harness_outline_preview_decisions WHERE decision_id=?",
        (receipt["decision_id"],),
    ).fetchone()
    supplements = connection.execute(
        "SELECT * FROM harness_outline_feedback_supplements WHERE decision_id=? ORDER BY rowid",
        (receipt["decision_id"],),
    ).fetchall()
    if (
        decision is None
        or digest(dict(decision)) != receipt["decision_hash"]
        or digest([dict(row) for row in supplements]) != receipt["supplements_hash"]
    ):
        raise store.HarnessValidationError("provenance feedback binding changed")
    return {
        "correction_id": row["correction_id"],
        "receipt_hash": row["receipt_hash"],
        "created_at": row["created_at"],
        **receipt,
    }


def _own_effective(connection: sqlite3.Connection, task_id: str) -> dict[str, Any] | None:
    record = _record(connection, task_id)
    if record:
        return {
            **record["proof"]["provenance"],
            "effective_hash": record["proof"]["effective_hash"],
            "receipt_hash": record["receipt_hash"],
            "research_compatibility_hash": digest(record["research"]),
        }
    chat = _chat(connection, task_id)
    if chat is None:
        return None
    frozen, c = chat["frozen"], chat["confirmation"]
    original = {
        "protocol": VERSION,
        "version": 0,
        "session_id": c["session_id"],
        "draft_version": c["version"],
        "draft_hash": c["draft_hash"],
        "sources": frozen["sources"],
        "corrections": [],
    }
    return {**original, "effective_hash": digest(original)}


def confirmed_snapshot(connection: sqlite3.Connection, task_id: str,
                       revision_id: str) -> tuple[dict[str, Any], str]:
    """Resolve one original confirmation. Never borrow another rerun's changing source."""
    revision = store._revision_record(connection, revision_id)
    manifest = revision["manifest"]
    chat = _chat(connection, task_id)
    if (revision["task_id"] != task_id or manifest.get("outline_rerun") or chat is None
            or chat["confirmation"]["revision_id"] != revision_id
            or chat["frozen"]["intent"] != manifest.get("outline_intent")
            or digest(chat["frozen"]["draft"]) != chat["confirmation"]["draft_hash"]):
        raise store.HarnessConflict("缺少绑定原始大纲版本的已确认学习需求")
    provenance = _own_effective(connection, task_id)
    if provenance is None or (provenance["version"] != 0 and provenance["intent_hash"] != digest(
            manifest["outline_intent"])):
        raise store.HarnessValidationError("原始学习需求与来源归属不一致")
    # Old Research compatibility proves old Research only; it grants nothing to this new DAG.
    snapshot = {key: value for key, value in provenance.items()
                if key != "research_compatibility_hash"}
    return snapshot, digest(chat["confirmation"])


def effective(task_id: str) -> dict[str, Any] | None:
    with store._read_connection() as connection:
        row = connection.execute(
            "SELECT r.manifest_json,r.manifest_hash FROM harness_tasks t "
            "JOIN harness_revisions r ON r.revision_id=t.current_revision_id WHERE t.task_id=?",
            (task_id,)).fetchone()
        manifest = json.loads(row["manifest_json"]) if row else {}
        receipt = manifest.get("outline_rerun")
        if receipt:
            # The selected source snapshot is immutable input, not a live recursive pointer.
            binding, snapshot = receipt["binding"], receipt["provenance"]
            core = {k: v for k, v in snapshot.items()
                    if k not in {"effective_hash", "receipt_hash"}}
            if (digest(manifest) != row["manifest_hash"]
                    or digest(binding) != receipt["binding_hash"]
                    or digest(snapshot) != binding["provenance_snapshot_hash"]
                    or digest(core) != snapshot["effective_hash"]
                    or snapshot["effective_hash"] != binding["effective_provenance_hash"]
                    or binding["intent_hash"] != digest(manifest["outline_intent"])):
                raise store.HarnessValidationError("重跑的固定来源快照校验失败")
            return dict(snapshot)
        return _own_effective(connection, task_id)


def view(task_id: str) -> dict[str, Any] | None:
    from app.services.system_outline import policy_hash

    with store._read_connection() as connection:
        if _chat(connection, task_id) is None:
            return None
        task = store._record_task(connection, task_id)
        record = _record(connection, task_id)
        try:
            proof = _proof(connection, task_id)
            issue = None
        except store.HarnessConflict as error:
            proof, issue = None, str(error)
        return {
            "can_apply": record is None and proof is not None and task["owner_attempt_id"] is None,
            "expected_revision_id": task["current_revision_id"],
            "expected_owner_epoch": task["owner_epoch"],
            "expected_policy_hash": policy_hash(),
            "proposal_hash": digest(proof) if proof else None,
            "proposal": proof,
            "changes": proof["provenance"]["corrections"] if proof else [],
            "record": record,
            "issue": issue,
        }


def append(task_id: str, request: dict[str, Any]) -> dict[str, Any]:
    from app.services.system_outline import policy_hash

    request_hash = digest(request)
    with store._Transaction() as connection:
        prior = connection.execute(
            "SELECT * FROM harness_outline_provenance WHERE task_id=?", (task_id,)
        ).fetchone()
        if prior:
            if (
                prior["idempotency_key"] != request["idempotency_key"]
                or prior["request_hash"] != request_hash
            ):
                raise store.HarnessConflict("provenance correction identity/payload conflict")
            return {"created": False, "receipt_hash": prior["receipt_hash"]}
        from app.core.harness_archive import require_live

        require_live(connection, task_id)
        task = store._record_task(connection, task_id)
        if (
            task["current_revision_id"] != request["expected_revision_id"]
            or task["owner_epoch"] != request["expected_owner_epoch"]
            or task["owner_attempt_id"] is not None
            or policy_hash() != request["expected_policy_hash"]
        ):
            raise store.HarnessConflict("provenance Revision/epoch/owner/policy changed")
        proof = _proof(connection, task_id)
        if digest(proof) != request["proposal_hash"]:
            raise store.HarnessConflict("provenance proof changed")
        feedback = store.read_system_outline_feedback(task_id, include_resolved=True)
        if feedback is None or not feedback["supplements"]:
            raise store.HarnessConflict("exact rejected outline and supplement required")
        roots = {}
        works = connection.execute(
            "SELECT * FROM harness_work_items WHERE revision_id=?", (task["current_revision_id"],)
        ).fetchall()
        for work in works:
            if work["work_key"] not in {"outline_compose", "outline_review"}:
                continue
            cp_row = connection.execute(
                "SELECT * FROM harness_checkpoints WHERE work_item_id=? "
                "ORDER BY checkpoint_id DESC LIMIT 1",
                (work["work_item_id"],),
            ).fetchone()
            if cp_row is None:
                raise store.HarnessConflict("exact outline checkpoint required")
            cp = {**dict(cp_row), "envelope": store._verified_checkpoint(connection, cp_row, work)}
            state, binding = cp["envelope"]["state"], cp["envelope"]["binding"]
            attempt = connection.execute(
                "SELECT * FROM harness_attempts WHERE attempt_id=?", (cp["attempt_id"],)
            ).fetchone()
            if (
                attempt is None
                or attempt["status"] == "running"
                or work["candidate_hash"] != feedback["candidate_hash"]
                and work["work_key"] == "outline_compose"
            ):
                raise store.HarnessConflict("outline must be settled at the rejected candidate")
            old = store.read_system_outline_repair_handoff(
                task_id, work["work_item_id"], decision_id=feedback["decision_id"]
            )
            if old is None:
                raise store.HarnessConflict("original rejection handoff missing")
            # Require the old root or its exact authorized failed repair descendant.
            if (
                binding["policy_hash"] != old["to_policy_hash"]
                and cp["artifact_hash"] != old["from_checkpoint"]["artifact_hash"]
            ):
                raise store.HarnessConflict("outline root is not the authorized rejection lineage")
            if binding["policy_hash"] == old["to_policy_hash"] and binding.get(
                "user_feedback_handoff"
            ) != {"decision_id": old["decision_id"], "receipt_hash": old["receipt_hash"]}:
                raise store.HarnessConflict("old repair lineage marker changed")
            roots[work["work_item_id"]] = {
                "checkpoint": {
                    k: cp[k]
                    for k in (
                        "checkpoint_id",
                        "attempt_id",
                        "artifact_ref",
                        "artifact_hash",
                        "input_fingerprint",
                    )
                },
                "state_hash": digest(state),
                "context_hash": digest(cp["envelope"]["context"]),
                "from_policy_hash": binding["policy_hash"],
                "to_policy_hash": policy_hash(),
                "candidate_hash": work["candidate_hash"],
                "outline_hash": state["outline_hash"],
                "turns": state["turns"],
                "turn_limit": state["turn_limit"],
                "stagnant_turns": state.get("stagnant_turns", 0),
                "issue_progress_length": len(state.get("issue_progress", [])),
                "prior_handoff_hash": digest(old),
                "attempt_hash": digest(dict(attempt)),
                "reason": "新的真实消息来源输入边界；旧失败及计数不变，仅观察新输入下连续无进展",
            }
        if len(roots) != 2:
            raise store.HarnessConflict("both outline checkpoint roots required")
        revision = store._revision_record(connection, task["current_revision_id"])
        decision = connection.execute(
            "SELECT * FROM harness_outline_preview_decisions WHERE decision_id=?",
            (feedback["decision_id"],),
        ).fetchone()
        assert decision is not None
        supplements = connection.execute(
            "SELECT * FROM harness_outline_feedback_supplements WHERE decision_id=? ORDER BY rowid",
            (feedback["decision_id"],),
        ).fetchall()
        budget = store._active_budget(connection, task_id)
        if budget is None:
            raise store.HarnessConflict("original active BudgetRun required")
        receipt = {
            "decision_id": feedback["decision_id"],
            "decision_hash": digest(dict(decision)),
            "supplements_hash": digest([dict(row) for row in supplements]),
            "protocol": VERSION,
            "task_id": task_id,
            "revision_id": task["current_revision_id"],
            "budget_run_id": budget["budget_run_id"],
            "manifest_hash": revision["manifest_hash"],
            "request": request,
            "proof": proof,
            "feedback_hash": digest(feedback),
            "roots": roots,
            "research": _research(connection, task["current_revision_id"], proof),
        }
        correction_id, now = uuid.uuid4().hex, store._now()
        connection.execute(
            "INSERT INTO harness_outline_provenance VALUES(?,?,?,?,?,?,?,?)",
            (
                correction_id,
                task_id,
                task["current_revision_id"],
                request["idempotency_key"],
                request_hash,
                store._json(receipt),
                digest(receipt),
                now,
            ),
        )
        for key, status in (
            ("outline_compose", "needs_revision"),
            ("outline_review", "retry_wait"),
            ("outline_preview", "pending"),
        ):
            connection.execute(
                "UPDATE harness_work_items SET status=?,accepted_ref=NULL,"
                "accepted_hash=NULL,gate_report_hash=NULL,gate_passed=NULL,review_report_hash=NULL,"
                "semantic_verdict=NULL,block_reason=?,updated_at=? "
                "WHERE revision_id=? AND work_key=?",
                (
                    status,
                    "user_outline_feedback:" + feedback["decision_id"],
                    now,
                    task["current_revision_id"],
                    key,
                ),
            )
        connection.execute(
            "UPDATE harness_tasks SET status='running',owner_epoch=owner_epoch+1,"
            "updated_at=? WHERE task_id=?",
            (now, task_id),
        )
        return {"created": True, "receipt_hash": digest(receipt)}


def handoff(
    snapshot: dict[str, Any], work: dict[str, Any], latest: dict[str, Any] | None
) -> dict[str, str] | None:
    from app.services.system_outline import policy_hash

    with store._read_connection() as connection:
        record = _record(connection, snapshot["task"]["task_id"])
    if record is None:
        return None
    context_receipt = _context_handoff(record, policy_hash())
    roots = context_receipt["roots"] if context_receipt else record["roots"]
    root = roots.get(work["work_item_id"])
    if (
        latest is None
        or root is None
        or root["to_policy_hash"] != policy_hash()
        or record["revision_id"] != snapshot["revision"]["revision_id"]
        or record["manifest_hash"] != snapshot["revision"]["manifest_hash"]
        or record["budget_run_id"] != snapshot["task"]["active_budget_run"]["budget_run_id"]
    ):
        raise ValueError("provenance checkpoint handoff identity/policy changed")
    marker = {"correction_id": record["correction_id"], "receipt_hash": record["receipt_hash"]}
    if context_receipt:
        marker["context_handoff_hash"] = digest(context_receipt)
    binding, state = latest["envelope"]["binding"], latest["envelope"]["state"]
    original = json.loads(
        store._verify_artifact(
            root["checkpoint"]["artifact_ref"], root["checkpoint"]["artifact_hash"]
        )
    )
    if (
        digest(original["state"]) != root["state_hash"]
        or digest(original["context"]) != root["context_hash"]
        or latest["input_fingerprint"] != root["checkpoint"]["input_fingerprint"]
    ):
        raise ValueError("provenance root bytes/input changed")
    if latest["artifact_hash"] == root["checkpoint"]["artifact_hash"]:
        if binding["policy_hash"] != root["from_policy_hash"]:
            raise ValueError("provenance original policy changed")
    elif (
        binding.get("provenance_handoff") != marker
        or binding["policy_hash"] != policy_hash()
        or state["turn_limit"] != root["turn_limit"]
        or state["turns"] < root["turns"]
        or latest["envelope"]["context"]["inputs"]
        .get("effective_provenance", {})
        .get("effective_hash")
        != record["proof"]["effective_hash"]
    ):
        raise ValueError("provenance descendant binding/counters changed")
    return marker


def _context_handoff(record: dict[str, Any], policy: str) -> dict[str, Any] | None:
    """An immutable local bridge admits only its exact settled checkpoint lineage."""
    path = store._ARTIFACT_ROOT / record["task_id"] / record["revision_id"] / (
        "provenance-context-handoffs/" + policy + ".json"
    )
    if not path.exists():
        return None
    receipt = json.loads(path.read_bytes())
    if (
        receipt["protocol"] != "outline-review-context-handoff-v1"
        or receipt["correction_receipt_hash"] != record["receipt_hash"]
        or receipt["effective_provenance_hash"] != record["proof"]["effective_hash"]
        or any(receipt[k] != record[k] for k in (
            "task_id", "revision_id", "budget_run_id", "manifest_hash"
        ))
        or receipt["to_policy_hash"] != policy
    ):
        raise store.HarnessConflict("review context handoff binding changed")
    return dict(receipt)


def append_context_handoff(
    task_id: str, *, expected_epoch: int, from_policy: str, reason: str,
) -> dict[str, Any]:
    """Authorized implementation repair; no task state, counters or candidates are rewritten."""
    from app.core.artifacts import atomic_json
    from app.services.system_outline import policy_hash

    target = policy_hash()
    with store._Transaction() as connection:
        record = _record(connection, task_id)
        task = store._record_task(connection, task_id)
        budget = store._active_budget(connection, task_id)
        if record is None or task["owner_attempt_id"] is not None or (
            task["owner_epoch"] != expected_epoch
            or task["current_revision_id"] != record["revision_id"]
            or budget is None or budget["budget_run_id"] != record["budget_run_id"]
        ):
            raise store.HarnessConflict("settled original provenance identity required")
        prior = _context_handoff(record, target)
        if prior:
            if prior["from_policy_hash"] != from_policy or prior["reason"] != reason:
                raise store.HarnessConflict("review context handoff payload conflict")
            return prior
        from app.core.harness_archive import require_live

        require_live(connection, task_id)
        previous = _context_handoff(record, from_policy)
        previous_roots = previous["roots"] if previous else record["roots"]
        previous_marker = {
            "correction_id": record["correction_id"], "receipt_hash": record["receipt_hash"]
        }
        if previous:
            previous_marker["context_handoff_hash"] = digest(previous)
        roots = {}
        for wid, original in previous_roots.items():
            work = connection.execute(
                "SELECT * FROM harness_work_items WHERE work_item_id=?", (wid,)
            ).fetchone()
            cp = connection.execute(
                "SELECT * FROM harness_checkpoints WHERE work_item_id=? "
                "ORDER BY checkpoint_id DESC LIMIT 1", (wid,)
            ).fetchone()
            if work is None or cp is None:
                raise store.HarnessConflict("review context root missing")
            envelope = store._verified_checkpoint(connection, cp, work)
            binding, state = envelope["binding"], envelope["state"]
            attempt = connection.execute(
                "SELECT * FROM harness_attempts WHERE attempt_id=?", (cp["attempt_id"],)
            ).fetchone()
            exact_root = cp["artifact_hash"] == original["checkpoint"]["artifact_hash"]
            source_policy = original["from_policy_hash"] if exact_root else from_policy
            if (
                binding["policy_hash"] != source_policy
                or not exact_root and binding.get("provenance_handoff") != previous_marker
                or attempt is None or attempt["status"] not in {"succeeded", "blocked"}
                or state["turn_limit"] != original["turn_limit"]
                or state["turns"] < original["turns"]
                or envelope["context"]["inputs"]["effective_provenance"]["effective_hash"]
                != record["proof"]["effective_hash"]
            ):
                raise store.HarnessConflict("review context root policy/counters/input changed")
            if work["work_key"] == "outline_review" and (
                attempt["status"] != "blocked"
                or json.loads(attempt["terminal_json"])["reason_code"] != "review_incomplete"
            ):
                raise store.HarnessConflict(
                    "review context bridge requires settled incomplete review"
                )
            roots[wid] = {
                **original,
                "checkpoint": {k: cp[k] for k in (
                    "checkpoint_id", "attempt_id", "artifact_ref", "artifact_hash",
                    "input_fingerprint",
                )},
                "from_policy_hash": source_policy, "to_policy_hash": target,
                "candidate_hash": work["candidate_hash"], "outline_hash": state["outline_hash"],
                "state_hash": digest(state), "context_hash": digest(envelope["context"]),
                "turns": state["turns"], "attempt_hash": digest(dict(attempt)),
                "parent_root_hash": digest(original),
            }
        receipt = {
            "protocol": "outline-review-context-handoff-v1",
            **{k: record[k] for k in ("task_id", "revision_id", "budget_run_id", "manifest_hash")},
            "correction_receipt_hash": record["receipt_hash"],
            "effective_provenance_hash": record["proof"]["effective_hash"],
            "expected_owner_epoch": expected_epoch,
            "from_policy_hash": from_policy, "to_policy_hash": target,
            "parent_context_handoff_hash": digest(previous) if previous else None,
            "reason": reason, "roots": roots,
        }
        path = store._ARTIFACT_ROOT / task_id / record["revision_id"] / (
            "provenance-context-handoffs/" + target + ".json"
        )
        atomic_json(path, receipt, expected_hash="missing")
        return receipt


def boundary(task_id: str, work_item_id: str) -> dict[str, Any] | None:
    with store._read_connection() as connection:
        record = _record(connection, task_id)
    if record is None:
        return None
    return {
        "receipt_hash": record["receipt_hash"],
        "effective_provenance_hash": record["proof"]["effective_hash"],
        **record["roots"][work_item_id],
    }


def no_progress(state: dict[str, Any]) -> int:
    boundary_record = state.get("provenance_input_boundary")
    if not boundary_record:
        return int(state.get("stagnant_turns", 0))
    return int(state.get("input_stagnant_turns", 0))
