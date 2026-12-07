"""One explicit course handoff. Parent acceptance is input provenance, never child acceptance."""
from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from app.core import harness_store as store
from app.core.harness_policy import manifest_policy
from app.core.harness_resources import COST_CONTROL, HY4_AUTONOMY, OUTLINE_MODEL_POLICY
from app.core.trace import digest
from app.schemas.harness import LearningContract, approve_contract, contract_digest
from app.schemas.jobs import HarnessPlanRequest, HarnessRecoveryPlan
from app.schemas.outline_course import OutlineCourseAuthorization
from app.services import harness_api, harness_runtime, system_outline_contracts

_PHASE_EXCLUSION = "逐课正文/逐课 Task"
_PHASE_LIMITATION = ("本大纲不含逐课正文/逐课 Task；各章 operations/pass_criteria "
                     "仅为单课交接保留信息，"
                     "未获批准单课契约或取证。")


def project_key(parent_task_id: str, node_id: str) -> str:
    return "outline-course-" + digest({"parent_task_id": parent_task_id, "node_id": node_id})[:24]


def describe(task_id: str, policy_version: str = "cost-control-v1") -> dict[str, Any]:
    if policy_version not in {"hy4-autonomy-v1", "cost-control-v1"}:
        raise store.HarnessValidationError("unsupported course resource policy")
    resources = COST_CONTROL if policy_version == "cost-control-v1" else HY4_AUTONOMY
    preview = store.read_system_outline_preview(task_id)
    if preview["status"] != "confirmed":
        raise store.HarnessConflict("请先确认系统大纲，再核对第一课学习要求")
    mapping = system_outline_contracts.project(task_id)
    if mapping is None or mapping["status"] != "complete":
        raise store.HarnessConflict("当前大纲的单课映射尚未完整通过")
    snapshot = store.get_runtime_snapshot(task_id)
    compose = next(row for row in snapshot["work_items"] if row["work_key"] == "outline_compose")
    artifact = json.loads(store._verify_artifact(compose["accepted_ref"], compose["accepted_hash"]))
    outline = artifact["outline"]
    nodes = {node["id"]: node for node in outline["nodes"]}
    node = next(nodes[key] for key in outline["reading_order"] if nodes[key]["role"] == "course")
    mapped = next(row for row in mapping["contracts"] if row["node_id"] == node["id"])
    contract = LearningContract.model_validate(mapped["contract"])
    raw = contract.model_dump(mode="json")
    changes = []
    if _PHASE_EXCLUSION in raw["scope"]["excluded"]:
        raw["scope"]["excluded"].remove(_PHASE_EXCLUSION)
        changes.append("本轮单课生成授权取代 scope.excluded 中的旧阶段限制：" + _PHASE_EXCLUSION)
    if _PHASE_LIMITATION in raw["applicability"]["limitations"]:
        raw["applicability"]["limitations"].remove(_PHASE_LIMITATION)
        changes.append("本轮独立契约核对和生成授权取代旧大纲阶段的未授权单课说明")
    derived = LearningContract.model_validate(raw)
    with store._read_connection() as connection:
        decision = connection.execute(
            "SELECT decision_id FROM harness_outline_preview_decisions WHERE task_id=? "
            "AND revision_id=? AND preview_hash=? AND decision='confirmed'",
            (task_id, preview["revision_id"], preview["preview_hash"]),
        ).fetchone()
        if decision is None:
            raise store.HarnessConflict("缺少当前精确版本的真人大纲确认收据")
        child = connection.execute(
            "SELECT task_id,status FROM harness_tasks WHERE project_key=? ORDER BY created_at",
            (project_key(task_id, node["id"]),),
        ).fetchone()
        if child:
            # A policy selector cannot create another child or mutate its frozen handoff.
            revision = store.get_current_revision(child["task_id"])
            resources = revision["manifest"]["resource_policy"]
    binding = {key: preview[key] for key in (
        "task_id", "revision_id", "owner_epoch", "preview_hash", "candidate_hash", "outline_hash",
        "review_report_hash", "contract_mapping_hash")}
    binding.update(decision_id=decision["decision_id"], node_id=node["id"],
                   original_contract_hash=mapped["contract_hash"],
                   contract_hash=contract_digest(derived),
                   effective_provenance_hash=mapping.get("effective_provenance_hash"),
                   mapping_rules_hash=mapping["mapping_rules_hash"],
                   model_policy_hash=digest(OUTLINE_MODEL_POLICY),
                   resource_policy_hash=digest(resources),
                   authorized_changes=changes, version="outline-course-handoff-v1")
    return {"parent_task_id": task_id, "node_id": node["id"], "title": node["title"],
            "binding": binding, "handoff_hash": digest(binding),
            "original_contract_hash": mapped["contract_hash"],
            "contract_hash": contract_digest(derived), "contract": derived.model_dump(mode="json"),
            "authorized_changes": changes, "model_policy": OUTLINE_MODEL_POLICY,
            "model_policy_hash": digest(OUTLINE_MODEL_POLICY), "resource_policy": resources,
            "resource_policy_hash": digest(resources),
            "child_task_id": child["task_id"] if child else None,
            "child_status": child["status"] if child else None,
            "created": False, "dispatch": None, "dispatch_error": None}


def validate_creation(connection: sqlite3.Connection, handoff: dict[str, Any],
                      key: str, contract_hash: str) -> None:
    """Called under create_task's write transaction, fencing parent version/owner/decision."""
    from app.core.harness_archive import require_live

    binding = handoff["binding"]
    require_live(connection, binding["task_id"])
    task = connection.execute("SELECT * FROM harness_tasks WHERE task_id=?",
                              (binding["task_id"],)).fetchone()
    if (task is None or task["owner_attempt_id"] is not None
            or task["current_revision_id"] != binding["revision_id"]
            or task["owner_epoch"] != binding["owner_epoch"]):
        raise store.HarnessConflict("父级大纲版本或执行权已变化，请刷新")
    policy_version = ("cost-control-v1" if binding["resource_policy_hash"] == digest(COST_CONTROL)
                      else "hy4-autonomy-v1")
    current = describe(binding["task_id"], policy_version)
    if (current["binding"] != binding or current["handoff_hash"] != handoff["handoff_hash"]
            or contract_hash != current["contract_hash"]
            or key != project_key(binding["task_id"], binding["node_id"])):
        raise store.HarnessConflict("单课交接与当前已确认目录不一致")
    if current["child_task_id"] is not None:
        raise store.HarnessConflict("该目录节点已有关联单课，不得重复创建")


def authorize(task_id: str, request: OutlineCourseAuthorization) -> dict[str, Any]:
    view = describe(task_id, request.resource_policy_version)
    if request.expected_handoff_hash != view["handoff_hash"]:
        raise store.HarnessConflict("单课学习要求或父版本已变化，请刷新核对")
    if view["child_task_id"] is not None:
        return view
    handoff = {"binding": view["binding"], "handoff_hash": view["handoff_hash"],
               "authorization": request.model_dump(mode="json")}
    contract = approve_contract(LearningContract.model_validate(view["contract"]),
        confirmed_by=request.confirmed_by, confirmed_at=datetime.now(UTC))
    task = harness_runtime.start_approved_harness_task(
        project_key=project_key(task_id, view["node_id"]), contract=contract,
        authorized_by=request.confirmed_by, authorization_reason=request.reason,
        idempotency_key="outline-course-first-v1", model_policy=OUTLINE_MODEL_POLICY,
        resource_policy_override=view["resource_policy"], outline_course_handoff=handoff)
    child_id = str(task["task_id"])
    view.update(child_task_id=child_id, child_status=task["status"], created=task["created"])
    if task["created"] and view["resource_policy"] != COST_CONTROL:
        # Explicit creation authorization permits this first dispatch only. Replays only read.
        try:
            manifest = store.get_current_revision(child_id)["manifest"]
            with manifest_policy(manifest):
                plan = harness_runtime.preview_recovery_plan(child_id)
                view["dispatch"] = harness_api.continue_task(child_id, HarnessPlanRequest(
                    plan=HarnessRecoveryPlan.model_validate(plan),
                    idempotency_key="outline-course-initial-run-v1"))
        except (store.HarnessStoreError, harness_runtime.RecoveryPlanError,
                harness_api.HarnessAPIError, OSError, RuntimeError, ValueError) as error:
            view["dispatch_error"] = str(error)
    return view
