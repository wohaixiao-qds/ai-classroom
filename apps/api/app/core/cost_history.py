"""Discover known pre-cost evidence before a shared account can admit new work.

Admission reads only SQLite. Exact source files remain the responsibility of the
explicit locked legacy preview/import path; archiving a Task never erases debt.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from app.core import cost_epoch, cost_store
from app.core import cost_legacy as legacy
from app.core import cost_native_legacy as native
from app.core import harness_store as store
from app.core.harness_resources import COST_CONTROL
from app.core.trace import digest


def _authorization_matches(run: dict[str, Any], authorization: dict[str, Any]) -> bool:
    if digest(authorization) == run["authorization_hash"]:
        return True
    # authorize_budget_run hashed the explicit request before appending its
    # server timestamp. Accept that exact historical format, not arbitrary
    # documents with a field removed to make their hash fit.
    fields = {"authorized_by", "authorized_at", "reason", "basis",
              "active_time_limit_seconds", "limits"}
    if "recovery_basis" in authorization:
        fields.add("recovery_basis")
        recovery = authorization["recovery_basis"]
        if (not isinstance(recovery, dict)
                or set(recovery) != {"plan_hash", "budget_run_id", "owner_epoch"}
                or not isinstance(recovery["plan_hash"], str)
                or not isinstance(recovery["budget_run_id"], str)
                or type(recovery["owner_epoch"]) is not int):
            return False
    if (set(authorization) != fields
            or authorization.get("basis") != "explicit_new_budget"
            or authorization.get("limits") != {
                "logical_calls": None, "request_attempts": None, "usage": None}
            or type(authorization.get("active_time_limit_seconds")) is not int
            or authorization["active_time_limit_seconds"] <= 0
            or authorization["active_time_limit_seconds"] != run["active_time_limit_seconds"]
            or authorization.get("authorized_at") != run["created_at"]
            or any(not isinstance(authorization.get(key), str)
                   or not authorization[key].strip() for key in ("authorized_by", "reason"))):
        return False
    request = {key: value for key, value in authorization.items() if key != "authorized_at"}
    return bool(digest(request) == run["authorization_hash"])


def legacy_runs(db: sqlite3.Connection, task_id: str | None = None
                ) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Select original workers, including old Runs later handed to the new policy."""
    workers: dict[str, list[dict[str, Any]]] = {}
    for row in db.execute(
        "SELECT a.*,e.payload_json AS cost_binding,e.payload_hash AS cost_binding_hash "
        "FROM harness_attempts a LEFT JOIN cost_events e "
        "ON e.event_key='attempt-cost-binding:'||a.attempt_id"
    ):
        worker = dict(row)
        binding_json = worker.pop("cost_binding")
        binding_hash = worker.pop("cost_binding_hash")
        if binding_json is not None:
            binding = json.loads(binding_json)
            if digest(binding) != binding_hash:
                raise store.HarnessValidationError("Attempt cost binding hash mismatch")
            if binding.get("resource_policy_hash") == digest(COST_CONTROL):
                continue
        workers.setdefault(worker["budget_run_id"], []).append(worker)
    result = []
    for row in db.execute(
        "SELECT r.*,c.scope_key AS cost_scope_key FROM harness_budget_runs r "
        "LEFT JOIN cost_runs c ON c.run_key=r.budget_run_id "
        "WHERE (? IS NULL OR r.task_id=?) ORDER BY r.budget_run_id", (task_id, task_id)
    ):
        run = dict(row)
        authorization = json.loads(run["authorization_json"])
        if not isinstance(authorization, dict) or not _authorization_matches(run, authorization):
            raise store.HarnessValidationError("Run authorization hash mismatch")
        original_workers = sorted(workers.get(run["budget_run_id"], []),
                                  key=lambda w: (w["started_at"], w["attempt_id"]))
        sqlite_run = (authorization.get("authority") == "sqlite"
            and authorization.get("metadata_only") is True
            and authorization.get("amount_granted") == {}
            and authorization.get("resource_policy") == COST_CONTROL
            and run["cost_scope_key"] == "task:" + run["task_id"])
        used = json.loads(run["used_json"])
        has_used = any(value not in (None, 0, 0.0, {}, []) for value in used.values())
        if not original_workers and (sqlite_run or not has_used):
            continue
        result.append((run, original_workers))
    return result


def _observations(db: sqlite3.Connection, cycle: str) -> list[dict[str, Any]]:
    result = []
    for run, original_workers in legacy_runs(db):
        used = json.loads(run["used_json"])
        bounds = [(legacy._stamp(w["started_at"]), *legacy._worker_end(w["ended_at"]))
                  for w in original_workers]
        closed = bool(bounds) and all(a is not None and b is not None and b >= a
                                      for a, b, _ in bounds)
        low = min((a for a, _, _ in bounds if a is not None), default=None) if closed else None
        high = max((b for _, b, _ in bounds if b is not None), default=None) if closed else None
        inclusive = any(b == high and inc for _, b, inc in bounds)
        result.append({"source_kind": "harness", "identity": run["budget_run_id"],
            "scope_key": "task:" + run["task_id"], "task_id": run["task_id"],
            "evidence_hash": digest([run["authorization_hash"], original_workers]
                + ([digest(used)] if not original_workers else [])),
            "workers_hash": digest(original_workers),
            "authorization_hash": run["authorization_hash"],
            "used_hash": digest(used) if not original_workers else None,
            "periods": legacy._periods(low, high, cycle, end_inclusive=inclusive)})
    for request in native.requests(db, cycle):
        result.append({"source_kind": "outline_positioning", "identity": request["request_id"],
            "scope_key": request["scope_key"], "task_id": None,
            "evidence_hash": request["evidence_hash"], "periods": request["periods"]})
    return result


def _coverage(db: sqlite3.Connection, cycle: str) -> list[dict[str, Any]]:
    receipts: dict[str, tuple[str, dict[str, Any]]] = {}
    for row in db.execute("SELECT event_key,target,payload_json,payload_hash FROM cost_events "
                          "WHERE operation=? ORDER BY rowid DESC", (legacy._IMPORT_RECEIPT,)):
        value = json.loads(row["payload_json"])
        if digest(value) != row["payload_hash"]:
            raise store.HarnessValidationError("legacy coverage receipt hash mismatch")
        receipts.setdefault(row["target"], (row["event_key"], value))
    result = []
    excluded = cost_epoch.exclusions(db)
    for item in _observations(db, cycle):
        if (item["source_kind"], item["identity"], item["evidence_hash"]) in excluded:
            continue
        imported = receipts.get(item["scope_key"])
        covered = False
        if imported is not None:
            observations = imported[1]["snapshot"]["observations"]
            if item["source_kind"] == "harness":
                covered = any(value.get("budget_run_id") == item["identity"]
                    and value.get("workers_hash") == item["workers_hash"]
                    and value.get("authorization_hash") == item["authorization_hash"]
                    and (item["used_hash"] is None or value.get("used_hash") == item["used_hash"])
                    for value in observations)
            else:
                covered = any(value.get("request_id") == item["identity"]
                    and value.get("evidence_hash") == item["evidence_hash"]
                    for value in observations)
        result.append({**item, "coverage_recorded": covered,
            "import_receipt_key": imported[0] if imported else None,
            "reason_code": None if covered else "legacy_coverage_pending"})
    return result


def _unmetered_records(db: sqlite3.Connection) -> list[dict[str, Any]]:
    """Business evidence is not a count or duration of provider consumption."""
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('turns','learning_grades')"
    )}
    if "turns" in tables:
        for row in db.execute(
            "SELECT t.*,e.payload_json,e.payload_hash,o.scope_key FROM turns t "
            "JOIN cost_events e ON e.event_key='tutor-turn-cost-binding:'||t.id "
            "AND e.operation='tutor_turn_binding' "
            "JOIN cost_operations o ON o.operation_id=e.target AND o.operation='tutor' "
            "AND o.scope_key='conversation:tutor:'||t.session_id"
        ):
            payload = json.loads(row["payload_json"])
            expected = {"turn_id": row["id"], "session_id": row["session_id"],
                "scope_key": row["scope_key"],
                "turn_hash": digest([row["session_id"], row["course_id"], row["page_id"],
                                     row["role"], row["content"], row["kind"]])}
            if payload != expected or digest(payload) != row["payload_hash"]:
                raise store.HarnessValidationError("tutor turn cost binding hash mismatch")
    queries = {
        "turns": (
            "SELECT t.* FROM turns t LEFT JOIN cost_events e "
            "ON e.event_key='tutor-turn-cost-binding:'||t.id "
            "AND e.operation='tutor_turn_binding' "
            "LEFT JOIN cost_operations o ON o.operation_id=e.target "
            "AND o.operation='tutor' AND o.scope_key='conversation:tutor:'||t.session_id "
            "WHERE o.operation_id IS NULL ORDER BY t.id"
        ),
        "learning_grades": (
            "SELECT g.* FROM learning_grades g LEFT JOIN cost_operations o "
            "ON o.operation_id=g.id AND o.operation='grade' AND o.status='succeeded' "
            "AND o.scope_key='job:grade:'||g.course_id||':'||g.page_id "
            "WHERE o.operation_id IS NULL ORDER BY g.id"
        ),
    }
    return [{"source_kind": table, "identity": str(row["id"]),
             "evidence_hash": digest(dict(row))}
            for table, query in queries.items() if table in tables for row in db.execute(query)]


def source_snapshot(db: sqlite3.Connection) -> list[dict[str, Any]]:
    """Exact identities and content fingerprints, never a moving date/count exemption."""
    return [{key: item[key] for key in ("source_kind", "identity", "evidence_hash")}
            for item in _observations(db, "month")] + _unmetered_records(db)


def _unmetered_evidence(db: sqlite3.Connection) -> list[dict[str, Any]]:
    excluded = cost_epoch.exclusions(db)
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in _unmetered_records(db):
        if (item["source_kind"], item["identity"], item["evidence_hash"]) not in excluded:
            groups.setdefault(item["source_kind"], []).append(item)
    return [{"source_kind": table, "first_id": values[0]["identity"],
             "last_id": values[-1]["identity"], "records": len(values),
             "evidence_hash": digest(values),
             "resolution": "存在未绑定COST操作且不属于固定旧账排除快照的业务记录；暂停核查归属"}
            for table, values in groups.items()]


def discovery_blockers(db: sqlite3.Connection, scope: sqlite3.Row,
                       accounts: list[sqlite3.Row], dimensions: set[str]) -> list[dict[str, Any]]:
    result = []
    boundary = cost_epoch.public(db)
    cache: dict[str, list[dict[str, Any]]] = {}
    unmetered = _unmetered_evidence(db)
    for account in accounts:
        # Lifetime scopes inspect the same historical month projection as their
        # upper accounts; share that result within this exact DB snapshot.
        cycle = "month" if account["cycle"] == "lifetime" else account["cycle"]
        if cycle not in cache:
            cache[cycle] = _coverage(db, cycle)
        # Fixed pre-cutover sources have been excluded above. Any new or changed
        # unbound source still blocks; the receipt is never a blanket bypass.
        if account["level"] in {"deployment", "user"} and (cache[cycle] or unmetered):
            for dimension in sorted(dimensions):
                result.append({"reason_code": "legacy_history_boundary_pending",
                    "source_key": None, "account_id": account["account_id"],
                    "dimension": dimension, "period_start": account["period_start"],
                    "period_end": account["period_end"],
                    "resolution": "本部署存在旧消费证据或未计量历史业务记录；"
                                  "已知来源导入不证明未记录历史为零。"
                                  "该来源不属于已固定排除边界，保持暂停新派发"})
        for item in cache[cycle]:
            if item["coverage_recorded"]:
                continue
            if account["level"] == "scope" and item["scope_key"] != scope["scope_key"]:
                continue
            # Worker bounds alone do not prove that the original ledger has no
            # unresolved activity tail. Only the explicit source import can
            # establish which original periods and unknowns apply; admission
            # never reads those files inside its writer transaction.
            for dimension in sorted(dimensions):
                result.append({"reason_code": "legacy_coverage_pending",
                    "source_key": digest([item["source_kind"], item["identity"]]),
                    "account_id": account["account_id"], "dimension": dimension,
                    "period_start": account["period_start"], "period_end": account["period_end"],
                    "resolution": (
                        "切换后出现未归属或变化的消费证据；核查血缘并按原请求/周期补齐计量，"
                        "不得重复排除、导入切换前旧账或再次清零"
                        if boundary else
                        "已知旧消费尚未完整归账或证据变化；先预览并显式导入原来源，"
                        "按原周期保留未知，不从新额度中抹去历史")})
    return result


def coverage(*, cycle: str) -> dict[str, Any]:
    if cycle not in {"day", "month"}:
        raise store.HarnessValidationError("upper account cycle must be day or month")
    with store._read_connection() as db:
        db.execute("BEGIN")
        items = _coverage(db, cycle)
        boundary = cost_epoch.public(db)
        result: dict[str, Any] = {"metering": boundary, "cycle": cycle,
            "period": list(cost_store.period(cycle)), "items": items,
            "unmetered_evidence": _unmetered_evidence(db),
            "coverage_complete": False,
            "limitations": ["只发现有持久证据的旧Harness与定位请求；未记录的旧调用无法证明为零",
                "未绑定COST操作的答疑/批改记录只证明存在历史，不直接换算模型次数或活动秒",
                "定位活动仅有SDK区间下界，操作前后未计量部分保持unknown；导入不自动结案",
                "已有旧消费的上层账户另有首次历史边界Gate；全部已知来源导入也不自动解除",
                "归档任务仍计历史；新COST操作按精确请求身份排除，避免重复归账"]}
        if boundary:
            result["limitations"] = [cost_epoch.NOTE,
                "已固定的切换前费用仅保留旧只读审计；不要求导入或历史证明",
                "本视图仅列出切换后新出现或变化的未归属证据，不能再次清零"]
        return result | {"coverage_hash": digest(result)}
