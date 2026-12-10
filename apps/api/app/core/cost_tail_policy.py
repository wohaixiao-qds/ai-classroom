"""One stopped-run risk decision for exact tails; no amount or grant mutation.

The receipt accepts missing measurement risk, not a measured upper bound. Future
requests and late evidence keep normal admission and original-period accounting.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

from app.core import cost_epoch, cost_store
from app.core import harness_store as store
from app.core.trace import digest
from app.schemas import cost as schema

POLICY = "exact-stopped-activity-tail-risk-v1"
LEGACY_APPROVED_IDENTITY = (
    "34fb7e230e244d24bdd0fbf9420e9380", "8ae01a4715794c8da0238796bf682ec7",
    "f79e197d54ca453197ed5c76a09f2cec")
LEGACY_APPROVED_REQUESTS = (
    "f0d60e1e3a094c3d909f6a015921b319", "67c8d39cf85b4b2e9486ca380a7df3b2",
    "34ec904f49f246eab2ff82ce96e271ba", "56e6df2807a9489e94194996ab79a2ce",
    "0d2b4860b436494391b728c37ab79132", "736a997ba9db48a283918638201a0ba8")
LEGACY_ORIGINAL_REQUESTS = (
    *LEGACY_APPROVED_REQUESTS[:3], "56e6df2807a9489e94194996ab79a2ce8",
    *LEGACY_APPROVED_REQUESTS[4:])
SEMANTICS = ("仅接受本收据精确列出的、已停止任务的活动尾片风险；保留全部确认、估算、未知、在途、"
             "预占和额度，数值不代表实测上界。仅适用于此Task/Revision/Run的后续准入；"
             "新请求、新尾片及超额仍按正常规则停止。迟到可信证据回原账户、原周期按差额结算。")


def _event(db: sqlite3.Connection, key: str, target: str,
           operation: str) -> dict[str, Any]:
    row = db.execute("SELECT * FROM cost_events WHERE event_key=?", (key,)).fetchone()
    payload = json.loads(row["payload_json"]) if row else None
    if (not row or row["target"] != target or row["operation"] != operation
            or row["payload_hash"] != digest(payload)):
        raise store.HarnessConflict("activity tail immutable evidence mismatch: " + key)
    return {"event_key": key, "payload_hash": row["payload_hash"], "payload": payload}


def _identity(db: sqlite3.Connection, task_id: str, revision_id: str,
              run_id: str) -> dict[str, Any]:
    scope = cost_store._trusted_scope(db, "task:" + task_id)
    task = db.execute("SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)).fetchone()
    revision = db.execute("SELECT * FROM harness_revisions WHERE revision_id=?",
                          (revision_id,)).fetchone()
    runs = db.execute("SELECT * FROM harness_budget_runs WHERE task_id=? AND status='active'",
                      (task_id,)).fetchall()
    run = db.execute("SELECT * FROM cost_runs WHERE run_key=?", (run_id,)).fetchone()
    if (not task or not revision or task["current_revision_id"] != revision_id
            or revision["task_id"] != task_id or len(runs) != 1
            or runs[0]["budget_run_id"] != run_id or not run
            or run["scope_key"] != scope["scope_key"] or not scope["enabled"]):
        raise store.HarnessConflict(
            "activity risk needs the exact current Revision/unique active Run")
    if task["status"] == "cancelled":
        raise store.HarnessConflict("cancelled source Task cannot authorize activity tail risk")
    manifest = json.loads(revision["manifest_json"])
    if digest(manifest) != revision["manifest_hash"]:
        raise store.HarnessConflict("activity risk manifest changed")
    return {"task": dict(task), "revision": dict(revision), "run": dict(runs[0]),
            "scope": dict(scope), "manifest": manifest}


def _tail(db: sqlite3.Connection, request_id: str,
          allowed_scopes: set[str]) -> dict[str, Any]:
    row = db.execute("SELECT * FROM cost_requests WHERE request_id=?", (request_id,)).fetchone()
    dim = db.execute("SELECT * FROM cost_request_dimensions WHERE request_id=? "
                     "AND dimension='active_microseconds'", (request_id,)).fetchone()
    if (not row or row["scope_key"] not in allowed_scopes or row["kind"] != "activity"
            or row["state"] != "unknown" or not dim or dim["status"] != "unknown"):
        raise store.HarnessConflict(
            "risk allowlist requires exact stopped unknown activity requests")
    binding = json.loads(row["binding_json"])
    required_binding = (
        "task_id", "revision_id", "work_item_id", "budget_run_id",
        "worker_attempt_id", "owner_epoch",
    )
    if any(key not in binding or binding[key] in (None, "") for key in required_binding):
        raise store.HarnessConflict("activity tail request binding is incomplete")
    if binding.get("scope_key", row["scope_key"]) != row["scope_key"]:
        raise store.HarnessConflict("activity tail request scope binding changed")
    tail = _event(db, "activity-tail:" + request_id, request_id, "activity_tail_unproven")
    value = tail["payload"]
    if (value.get("binding_hash") != digest(binding)
            or value.get("policy") != "retained-reservation-not-execution-bound-v1"):
        raise store.HarnessConflict("activity tail identity/policy changed")
    correction = None
    if value["source_key"].startswith("activity-envelope-correction:"):
        correction = _event(db, value["source_key"], request_id, "activity_envelope_correction")
        original = _event(db, correction["payload"]["original_event_key"], request_id, "settle")
        if (value["source_key"] != "activity-envelope-correction:" + original["payload_hash"]
                or value["source_hash"] != original["payload_hash"]
                or correction["payload"].get("original_event_hash") != original["payload_hash"]
                or correction["payload"].get("original_payload") != original["payload"]
                or correction["payload"].get("dimension_after") != dict(dim)
                or correction["payload"].get("request_version_after") != row["version"]
                or correction["payload"].get("policy") !=
                "exclude-discovery-wait-retain-unproved-tail-v1"):
            raise store.HarnessConflict("activity tail correction/settlement chain changed")
    else:
        original = _event(db, value["source_key"], request_id, "settle")
        proof = original["payload"].get("evidence", {})
        version = value["source_key"].rsplit(":", 1)[-1]
        if (not version.isdigit() or int(version) + 1 != row["version"]
                or value["source_key"] !=
                f"task-recovery:{binding['worker_attempt_id']}:{request_id}:{version}"
                or value["source_hash"] != digest(proof)
                or original["payload"] != {"values": {}, "unknown": ["active_microseconds"],
                                            "estimated": [], "not_sent": False,
                                            "evidence": proof}
                or dim["estimated"] or dim["unknown"] !=
                max(0, dim["reserved"] - dim["confirmed"])):
            raise store.HarnessConflict("activity tail direct recovery settlement changed")
    worker = binding.get("worker_attempt_id")
    stopped = _event(db, "worker-stopped:" + str(worker), str(worker), "worker_stopped")
    canonical = {key: binding.get(key) for key in (
        "task_id", "revision_id", "work_item_id", "budget_run_id", "owner_epoch",
        "resource_policy_hash", "cost_policy_handoff_hash", "worker_attempt_id")}
    observation = stopped["payload"]
    if (observation.get("worker_attempt_id") != worker
            or observation.get("binding_hash") != digest(canonical)
            or type(observation.get("pid")) is not int
            or original["payload"].get("evidence", {}).get("stopped_observation_event") !=
            stopped["event_key"]):
        raise store.HarnessConflict("activity tail stopped-worker proof changed")
    if correction is None and original["payload"]["evidence"] != {
        "worker_stopped": True, "worker_attempt_id": worker, "pid": observation["pid"],
        "stopped_observation_event": stopped["event_key"],
    }:
        raise store.HarnessConflict("activity tail recovery/stopped evidence mismatch")
    attempt = cost_store._recovery_binding_valid(
        db, cost_store._scope(db, row["scope_key"]), canonical, observation["pid"])
    if attempt["status"] == "running":
        raise store.HarnessConflict("activity risk cannot accept a live worker tail")
    accounts = [dict(a) for a in db.execute(
        "SELECT a.* FROM cost_request_accounts r JOIN cost_accounts a USING(account_id) "
        "WHERE r.request_id=? ORDER BY a.account_id", (request_id,))]
    if {a["level"] for a in accounts} != {"deployment", "user", "scope"}:
        raise store.HarnessConflict("activity risk original account chain incomplete")
    return {"request": dict(row), "binding_hash": digest(binding), "dimension": dict(dim),
            "tail": tail, "correction": correction, "settlement": original,
            "stopped": stopped, "attempt": dict(attempt), "accounts": accounts}


def _snapshot(db: sqlite3.Connection, task_id: str, revision_id: str, run_id: str,
              request_ids: list[str]) -> dict[str, Any]:
    if not request_ids or len(request_ids) > 64 or len(set(request_ids)) != len(request_ids):
        raise store.HarnessValidationError(
            "activity risk requires a unique, explicit list of 1 to 64 request IDs")
    child = _identity(db, task_id, revision_id, run_id)
    handoff = child["manifest"].get("outline_course_handoff")
    parent: dict[str, Any] | None = None
    if handoff is None:
        if child["manifest"].get("artifact_type", "course") not in {"system_outline", "course"}:
            raise store.HarnessConflict(
                "activity risk requires a root course/system-outline or a confirmed child handoff")
    else:
        parent_binding = handoff.get("binding", {})
        parent_id, parent_revision = (parent_binding.get("task_id"),
                                      parent_binding.get("revision_id"))
        runs = db.execute("SELECT budget_run_id FROM harness_budget_runs WHERE task_id=? "
                          "AND status='active'", (parent_id,)).fetchall()
        if (not parent_id or not parent_revision or len(runs) != 1
                or not handoff.get("authorization", {}).get("confirmed")):
            raise store.HarnessConflict(
                "course child activity risk needs its confirmed parent handoff")
        parent = _identity(db, parent_id, parent_revision, runs[0][0])
    identities = [child] + ([parent] if parent is not None else [])
    scope_keys = {identity["scope"]["scope_key"] for identity in identities}
    for identity in identities:
        if (identity["task"]["owner_attempt_id"] or identity["task"]["status"] == "running"
                or not identity["scope"]["plan_valid"]):
            raise store.HarnessConflict("stop workers and refresh plans before accepting tail risk")
        plan = db.execute("SELECT * FROM cost_completion_plans WHERE scope_key=?",
                          (identity["scope"]["scope_key"],)).fetchone()
        if (not plan or plan["work_version"] != identity["scope"]["work_version"]
                or plan["version"] != identity["scope"]["plan_version"]
                or plan["payload_hash"] != digest(json.loads(plan["plan_json"]))):
            raise store.HarnessConflict("activity risk completion plan snapshot changed")
        identity["completion_plan"] = dict(plan)
    if db.execute("SELECT 1 FROM harness_attempts a JOIN cost_scopes s "
                  "ON s.scope_key='task:'||a.task_id WHERE s.deployment='local' "
                  "AND s.actor='self' AND a.status='running' LIMIT 1").fetchone():
        raise store.HarnessConflict("activity risk requires quiescent shared-account workers")
    tails = [_tail(db, request_id, scope_keys) for request_id in request_ids]
    for tail in tails:
        request_row = tail["request"]
        value = json.loads(request_row["binding_json"])
        identity = child
        if parent is not None and value.get("scope_key", value["task_id"]) in {
            parent["scope"]["scope_key"], parent["task"]["task_id"]
        }:
            identity = parent
        if (
            value.get("task_id") != identity["task"]["task_id"]
            or value.get("revision_id") != identity["revision"]["revision_id"]
            or value.get("budget_run_id") != identity["run"]["budget_run_id"]
        ):
            raise store.HarnessConflict("activity tail request identity binding changed")
    account_ids = {a["account_id"] for tail in tails for a in tail["accounts"]}
    account_ids.update(a["account_id"] for identity in identities
                       for a in cost_store._accounts(
                           db, cost_store._scope(db, identity["scope"]["scope_key"])))
    accounts = []
    for account_id in sorted(account_ids):
        account = dict(db.execute("SELECT * FROM cost_accounts WHERE account_id=?",
                                  (account_id,)).fetchone())
        account["balances"] = [dict(b) for b in db.execute(
            "SELECT * FROM cost_balances WHERE account_id=? ORDER BY dimension", (account_id,))]
        if (account["protection_version"] != account["obligation_version"]
                or any(b["inflight"] for b in account["balances"])):
            raise store.HarnessConflict("activity risk needs fresh protection and zero inflight")
        accounts.append(account)
    metering = cost_epoch.public(db)
    if not metering:
        raise store.HarnessConflict("activity risk requires an immutable metering generation")
    evidence = {"policy": POLICY, "metering": metering, "child": child, "parent": parent,
                "accounts": accounts, "tails": tails, "amount_mutations": {}}
    return {"task_id": task_id, "revision_id": revision_id, "budget_run_id": run_id,
            "request_ids": request_ids, "snapshot_hash": digest(evidence), "evidence": evidence}


def diagnostic(
    db: sqlite3.Connection, row: sqlite3.Row, *, scope: sqlite3.Row,
    binding: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Locate the original request and exact existing remedy without accepting risk."""
    request_id = str(row["request_id"])
    source = json.loads(row["binding_json"])
    task_id = source.get("task_id")
    task = db.execute("SELECT * FROM harness_tasks WHERE task_id=?", (task_id,)).fetchone()
    run = db.execute("SELECT status FROM harness_budget_runs WHERE budget_run_id=?",
                     (source.get("budget_run_id"),)).fetchone()
    dimension = db.execute("SELECT confirmed FROM cost_request_dimensions WHERE request_id=? "
                           "AND dimension='active_microseconds'", (request_id,)).fetchone()
    proof_key = None
    for event in db.execute(
        "SELECT event_key,payload_json,payload_hash FROM cost_events WHERE target=? "
        "AND operation='settle' ORDER BY created_at DESC,event_key LIMIT 50", (request_id,),
    ):
        payload = json.loads(event["payload_json"])
        observed = payload.get("evidence", {})
        total = payload.get("values", {}).get("active_microseconds")
        if (event["payload_hash"] == digest(payload)
                and observed.get("monotonic_measurement") is True
                and "active_microseconds" in observed.get("dimension_totals", [])
                and "active_microseconds" not in payload.get("unknown", [])
                and "active_microseconds" not in payload.get("estimated", [])
                and type(total) is int and dimension is not None
                and total >= dimension["confirmed"]):
            proof_key = str(event["event_key"])
            break
    request_path = "/api/v1/cost/requests/" + request_id
    risk_path = None
    risk_ids: list[str] = []
    unavailable = None
    try:
        if scope["kind"] != "task":
            raise store.HarnessConflict("当前范围不是Task；只能核对原请求的完整可信final")
        if row["scope_key"] != scope["scope_key"]:
            revision = db.execute(
                "SELECT r.manifest_json FROM harness_revisions r JOIN harness_tasks t "
                "ON r.revision_id=t.current_revision_id WHERE t.task_id=?",
                (scope["scope_id"],),
            ).fetchone()
            handoff = json.loads(revision[0]).get("outline_course_handoff", {}) if revision else {}
            if handoff.get("binding", {}).get("task_id") != task_id:
                raise store.HarnessConflict(
                    "共享账户尾片来自另一原Task；当前Task授权不覆盖它，请核对原请求；"
                    "新Task不能接受不相关旧尾片风险")
        current = db.execute("SELECT current_revision_id FROM harness_tasks WHERE task_id=?",
                              (scope["scope_id"],)).fetchone()
        runs = db.execute("SELECT budget_run_id FROM harness_budget_runs WHERE task_id=? "
                          "AND status='active'", (scope["scope_id"],)).fetchall()
        if current is None or len(runs) != 1:
            raise store.HarnessConflict(
                "原任务没有唯一active Run；现有精确风险入口不可用，不能从新Task代为授权")
        revision_id, run_id = current[0], runs[0][0]
        if binding is not None and (binding.get("revision_id") != revision_id
                                   or binding.get("budget_run_id") != run_id):
            raise store.HarnessConflict("当前Task/Revision/Run已变化；刷新后重新核对")
        if db.execute("SELECT 1 FROM cost_events WHERE target=? "
                      "AND operation='activity_tail_risk_decision' LIMIT 1",
                      (scope["scope_key"],)).fetchone():
            raise store.HarnessConflict(
                "此Task已有精确风险决定，未覆盖本尾片；现有入口不允许扩大旧决定")
        original = _snapshot(db, str(scope["scope_id"]), revision_id, run_id, [request_id])
        identities = [original["evidence"]["child"]]
        if original["evidence"]["parent"] is not None:
            identities.append(original["evidence"]["parent"])
        scope_keys = [identity["scope"]["scope_key"] for identity in identities]
        # A Task gets one decision: include every pending tail in its existing
        # identity boundary, or withhold the link if that bundle cannot pass.
        pending = [str(item[0]) for item in db.execute(
            "SELECT DISTINCT r.request_id FROM cost_requests r "
            "JOIN cost_events e ON e.target=r.request_id "
            "JOIN cost_request_dimensions d ON d.request_id=r.request_id "
            "AND d.dimension='active_microseconds' "
            "WHERE e.operation='activity_tail_unproven' AND d.status!='confirmed' "
            "AND r.scope_key IN (" + ",".join("?" for _ in scope_keys) + ") "
            "ORDER BY r.request_id LIMIT 65", scope_keys)]
        if request_id not in pending:
            raise store.HarnessConflict("原请求不在当前身份边界的完整pending尾片集合中")
        _snapshot(db, str(scope["scope_id"]), revision_id, run_id, pending)
        risk_ids = pending
        risk_path = ("/api/v1/cost/scopes/task/" + str(scope["scope_id"])
                     + "/activity-tail-risk?" + urlencode({
                         "revision_id": revision_id, "budget_run_id": run_id,
                         "request_ids": risk_ids}, doseq=True))
    except (store.HarnessConflict, store.HarnessNotFound, store.HarnessValidationError) as error:
        unavailable = str(error)
    if proof_key:
        resolution = ("已找到同请求的完整可信final；在原请求核账入口引用证据 " + proof_key
                      + "，按当前request version确认原周期总额，随后刷新必要收尾保护。")
    elif risk_path:
        resolution = ("账本未找到可用于核账的完整可信final；可读取精确风险快照供获授权者审核。"
                      "快照包含该原身份边界的全部pending尾片，须按完整request集合显式决定；"
                      "未知占用和原额度继续保留。")
    else:
        resolution = ("账本未找到原请求可用于核账的完整可信final，当前精确风险路径不可用："
                      + str(unavailable)
                      + "。需补齐原请求的完整可信结束计量，或先取得覆盖该原身份的高权限"
                      "政策决定；普通估算、加额或新建Task不能解除。")
    return {
        "request_id": request_id, "scope_key": row["scope_key"],
        "request_version": row["version"], "source_task_id": task_id,
        "source_revision_id": source.get("revision_id"),
        "source_budget_run_id": source.get("budget_run_id"),
        "source_attempt_id": source.get("worker_attempt_id"),
        "source_task_status": task["status"] if task else None,
        "source_run_status": run["status"] if run else None,
        "missing_complete_final": proof_key is None, "request_path": request_path,
        "source_task_path": "/studio?task=" + task_id + "#harness-tasks" if task_id else None,
        "reconciliation_path": request_path + "/reconciliations" if proof_key else None,
        "confirmed_evidence_event_key": proof_key,
        "risk_snapshot_path": risk_path, "risk_request_ids": risk_ids,
        "risk_unavailable_reason": unavailable, "resolution": resolution,
    }


def snapshot(task_id: str, revision_id: str, run_id: str,
             request_ids: list[str]) -> schema.CostActivityTailRiskSnapshot:
    with store._read_connection() as db:
        db.execute("BEGIN")
        return schema.CostActivityTailRiskSnapshot.model_validate(
            _snapshot(db, task_id, revision_id, run_id, request_ids))


def _cas_projection(evidence: dict[str, Any]) -> dict[str, Any]:
    """Expose acceptance-time bindings from the immutable snapshot, never live state."""
    child, parent = evidence["child"], evidence.get("parent")
    return {
        "child_work_version": child["scope"]["work_version"],
        "child_plan_version": child["scope"]["plan_version"],
        "parent_task_id": parent["task"]["task_id"] if parent else None,
        "parent_revision_id": parent["revision"]["revision_id"] if parent else None,
        "parent_budget_run_id": parent["run"]["budget_run_id"] if parent else None,
        "parent_work_version": parent["scope"]["work_version"] if parent else None,
        "parent_plan_version": parent["scope"]["plan_version"] if parent else None,
        "account_versions": {
            item["account_id"]: {name: item[name] for name in (
                "version", "obligation_version", "protection_version")}
            for item in evidence["accounts"]
        },
        "original_period_snapshots": {
            tail["request"]["request_id"]: [
                {name: account[name] for name in ("account_id", "period_start", "period_end")}
                for account in tail["accounts"]
            ] for tail in evidence["tails"]
        },
        "request_versions": {tail["request"]["request_id"]: tail["request"]["version"]
                             for tail in evidence["tails"]},
        "request_bindings": {tail["request"]["request_id"]:
                             json.loads(tail["request"]["binding_json"])
                             for tail in evidence["tails"]},
        "metering_generation": evidence["metering"]["generation_id"],
    }


def _receipt(saved: dict[str, Any], key: str) -> schema.CostActivityTailRiskReceipt:
    """Read old receipts through a projection without rewriting their hashed event."""
    snapshot = saved["snapshot"]
    evidence = snapshot["evidence"]
    receipt = saved["receipt"]
    submitted = saved["submitted"]
    canonical_key = "activity-tail-risk:" + receipt["budget_run_id"]
    snapshot_request_ids = tuple(snapshot.get("request_ids", []))
    receipt_request_ids = tuple(receipt.get("request_ids", []))
    receipt_original_ids = tuple(receipt.get("original_request_ids", []))
    submitted_request_ids = tuple(submitted.get("request_ids", []))
    submitted_original_ids = tuple(submitted.get("original_request_ids", []))
    identity = (receipt.get("task_id"), receipt.get("revision_id"),
                receipt.get("budget_run_id"))
    if (saved.get("policy") != POLICY or evidence.get("policy") != POLICY
            or digest(evidence) != snapshot["snapshot_hash"]
            or snapshot["snapshot_hash"] != receipt["snapshot_hash"]
            or key not in (canonical_key, canonical_key + ":" + submitted["idempotency_key"])
            or receipt["event_key"] != key
            or not snapshot_request_ids or len(snapshot_request_ids) > 64
            or len(set(snapshot_request_ids)) != len(snapshot_request_ids)
            or receipt_request_ids != snapshot_request_ids
            or submitted_request_ids != snapshot_request_ids
            or len(receipt_original_ids) != len(snapshot_request_ids)
            or receipt_original_ids != submitted_original_ids
            or tuple(tail["request"]["request_id"] for tail in evidence["tails"])
            != snapshot_request_ids
            or any(receipt[name] != snapshot[name] for name in (
                "task_id", "revision_id", "budget_run_id", "request_ids"))
            or any(receipt[name] != submitted[name] for name in (
                "actor", "principal", "task_id", "revision_id", "budget_run_id",
                "original_request_ids", "request_ids", "snapshot_hash", "reason"))
            or identity != (snapshot["task_id"], snapshot["revision_id"],
                            snapshot["budget_run_id"])
            or evidence["child"]["task"]["task_id"] != receipt["task_id"]
            or evidence["child"]["revision"]["revision_id"] != receipt["revision_id"]
            or evidence["child"]["run"]["budget_run_id"] != receipt["budget_run_id"]):
        raise store.HarnessConflict("activity risk immutable receipt/snapshot mismatch")
    corrections = {(item["original_id"], item["request_id"])
                   for item in receipt.get("corrections", [])}
    expected_corrections = {(original, request_id) for original, request_id in
                            zip(receipt_original_ids, receipt_request_ids, strict=True)
                            if original != request_id}
    if corrections != expected_corrections:
        raise store.HarnessConflict("activity risk correction mapping mismatch")
    if identity == LEGACY_APPROVED_IDENTITY and receipt_request_ids == LEGACY_APPROVED_REQUESTS:
        if receipt_original_ids != LEGACY_ORIGINAL_REQUESTS:
            raise store.HarnessConflict("legacy activity risk correction mapping mismatch")
    projection = _cas_projection(evidence)
    if any(name in receipt and receipt[name] != value for name, value in projection.items()):
        raise store.HarnessConflict("activity risk explicit CAS projection mismatch")
    return schema.CostActivityTailRiskReceipt.model_validate(receipt | projection)


def record(task_id: str, request: schema.CostActivityTailRiskRequest
           ) -> schema.CostActivityTailRiskReceipt:
    if (len(request.original_request_ids) != len(request.request_ids)
            or len(set(request.request_ids)) != len(request.request_ids)):
        raise store.HarnessValidationError(
            "original and corrected request lists must have the same length and unique IDs")
    submitted = {"task_id": task_id, "principal": "self", **request.model_dump(mode="json")}
    # The idempotency key is part of the immutable event identity. A single
    # stopped run still gets at most one risk decision; a second key conflicts
    # instead of silently creating a second receipt.
    key = "activity-tail-risk:" + request.budget_run_id + ":" + request.idempotency_key
    with cost_store.transaction("activity_tail_risk_decision") as db:
        # The first receipt used the canonical Run key. Its exact replay must
        # return that event, even after adding the idempotency-key suffix.
        prior = db.execute("SELECT event_key FROM cost_events WHERE event_key IN (?,?)",
                           (key, "activity-tail-risk:" + request.budget_run_id)).fetchall()
        if prior:
            if len(prior) != 1:
                raise store.HarnessConflict("multiple activity risk receipts for this Run")
            prior_key = str(prior[0][0])
            saved = _event(db, prior_key, "task:" + task_id,
                           "activity_tail_risk_decision")["payload"]
            receipt = _receipt(saved, prior_key)
            if saved.get("submitted") != submitted:
                raise store.HarnessConflict(
                    "activity risk idempotency key reused with different payload")
            return receipt.model_copy(update={"created": False})
        other = db.execute(
            "SELECT event_key,payload_json FROM cost_events WHERE operation=? "
            "AND target=? ORDER BY created_at DESC LIMIT 2",
            ("activity_tail_risk_decision", "task:" + task_id),
        ).fetchall()
        if other:
            raise store.HarnessConflict("this Run already has a different activity risk decision")
        current = _snapshot(db, task_id, request.revision_id, request.budget_run_id,
                            request.request_ids)
        if current["snapshot_hash"] != request.snapshot_hash:
            raise store.HarnessConflict(
                "activity risk CAS snapshot changed; read the exact scope again")
        if not request.reason.strip() or not request.authorization.strip():
            raise store.HarnessValidationError("explicit proxy authority and risk reason required")
        corrections = []
        for original, corrected in zip(
            request.original_request_ids, request.request_ids, strict=True
        ):
            if original != corrected:
                if db.execute("SELECT 1 FROM cost_requests WHERE request_id=?",
                              (original,)).fetchone():
                    raise store.HarnessConflict(
                        "original ID exists; correction cannot replace another request")
                corrections.append(schema.CostActivityTailCorrection(
                    original_id=original, request_id=corrected,
                    reason="数据库核验：原始输入不存在，修正值是本收据核验的真实活动请求"))
        receipt = schema.CostActivityTailRiskReceipt(
            event_key=key, created=True, principal="self", actor=request.actor,
            recorded_at=datetime.now(UTC).isoformat(timespec="microseconds"), task_id=task_id,
            revision_id=request.revision_id, budget_run_id=request.budget_run_id,
            original_request_ids=request.original_request_ids, request_ids=request.request_ids,
            corrections=corrections, snapshot_hash=request.snapshot_hash,
            **_cas_projection(current["evidence"]),
            reason=request.reason, semantics=SEMANTICS)
        cost_store._event(db, key, "task:" + task_id, "activity_tail_risk_decision", {
            "policy": POLICY, "submitted": submitted, "snapshot": current,
            "receipt": receipt.model_dump(mode="json")})
        # The only writes are immutable evidence. No accounting status or amount is changed.
        return receipt


def applicable(db: sqlite3.Connection, scope: sqlite3.Row,
               binding: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Keep the exact risk scope; fresh admission independently checks mutable state."""
    if scope["kind"] != "task":
        return None
    task = db.execute("SELECT * FROM harness_tasks WHERE task_id=?",
                      (scope["scope_id"],)).fetchone()
    runs = db.execute("SELECT budget_run_id FROM harness_budget_runs WHERE task_id=? "
                      "AND status='active'", (scope["scope_id"],)).fetchall()
    if not task or len(runs) != 1:
        return None
    run_id = runs[0][0]
    events = db.execute(
        "SELECT event_key FROM cost_events WHERE target=? AND operation=? ORDER BY created_at DESC",
        (scope["scope_key"], "activity_tail_risk_decision"),
    ).fetchall()
    if len(events) != 1:
        return None
    key = str(events[0][0])
    saved: dict[str, Any] = _event(
        db, key, scope["scope_key"], "activity_tail_risk_decision")["payload"]
    receipt = _receipt(saved, key).model_dump(mode="json")
    evidence = saved.get("snapshot", {}).get("evidence", {})
    metering = cost_epoch.public(db)
    if metering is None:
        return None
    if (saved.get("policy") != POLICY or receipt["task_id"] != scope["scope_id"]
            or tuple(receipt["request_ids"])
            != tuple(tail["request"]["request_id"] for tail in evidence["tails"])
            or receipt["revision_id"] != task["current_revision_id"]
            or receipt["budget_run_id"] != run_id
            or saved["snapshot"]["snapshot_hash"] != receipt["snapshot_hash"]
            or digest(evidence) != receipt["snapshot_hash"]
            or evidence.get("metering") != metering
            or receipt.get("metering_generation") != metering.get("generation_id")
            or (binding is not None and (binding.get("revision_id") != receipt["revision_id"]
                or binding.get("budget_run_id") != run_id))):
        return None
    try:
        child = _identity(db, receipt["task_id"], receipt["revision_id"], run_id)
        parent = None
        if receipt["parent_task_id"] is not None:
            if (receipt["parent_revision_id"] is None
                    or receipt["parent_budget_run_id"] is None):
                return None
            parent = _identity(db, receipt["parent_task_id"], receipt["parent_revision_id"],
                               receipt["parent_budget_run_id"])
    except (store.HarnessConflict, store.HarnessNotFound, KeyError):
        return None
    identities = [("child", child)] + ([("parent", parent)] if parent is not None else [])
    for name, identity in identities:
        original = evidence[name]
        if (identity["revision"]["manifest_hash"] != original["revision"]["manifest_hash"]
                or any(identity["scope"][field] != original["scope"][field] for field in (
                    "scope_key", "kind", "scope_id", "deployment", "actor"))):
            return None
    # Versions and balances are acceptance-time CAS evidence. Normal fresh
    # protection, reservation and late settlement must not revoke this decision.
    for tail in evidence["tails"]:
        request_id = tail["request"]["request_id"]
        row = db.execute("SELECT * FROM cost_requests WHERE request_id=?", (request_id,)).fetchone()
        if not row or any(row[field] != tail["request"][field] for field in (
            "scope_key", "kind", "binding_json")):
            return None
        for name, operation in (("tail", "activity_tail_unproven"),
                                ("correction", "activity_envelope_correction"),
                                ("settlement", "settle"), ("stopped", "worker_stopped")):
            original_event = tail[name]
            if name == "correction" and original_event is None:
                continue
            target = (json.loads(row["binding_json"])["worker_attempt_id"]
                      if name == "stopped" else request_id)
            live = _event(db, original_event["event_key"], target, operation)
            if live["payload_hash"] != original_event["payload_hash"]:
                return None
        accounts = {account["account_id"]: dict(account) for account in db.execute(
            "SELECT a.* FROM cost_request_accounts r JOIN cost_accounts a USING(account_id) "
            "WHERE r.request_id=?", (request_id,))}
        if set(accounts) != {account["account_id"] for account in tail["accounts"]}:
            return None
        for original_account in tail["accounts"]:
            if any(accounts[original_account["account_id"]][field] != original_account[field]
                   for field in ("level", "subject", "cycle", "period_start", "period_end",
                                 "timezone", "currency", "policy_version")):
                return None
    return saved | {"receipt": receipt}


def public(db: sqlite3.Connection, scope: sqlite3.Row,
           binding: dict[str, Any] | None = None) -> dict[str, Any] | None:
    saved = applicable(db, scope, binding)
    return saved["receipt"] if saved else None


def accepted_tails(db: sqlite3.Connection, scope: sqlite3.Row,
                   binding: dict[str, Any] | None) -> list[str]:
    saved = applicable(db, scope, binding)
    if not saved:
        return []
    accepted = []
    for tail in saved["snapshot"]["evidence"]["tails"]:
        original = tail["tail"]
        live = _event(db, original["event_key"], tail["request"]["request_id"],
                      "activity_tail_unproven")
        if live["payload_hash"] != original["payload_hash"]:
            raise store.HarnessConflict("accepted activity tail evidence changed")
        accepted.append(tail["request"]["request_id"])
    return accepted
