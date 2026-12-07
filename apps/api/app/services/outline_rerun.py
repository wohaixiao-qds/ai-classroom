"""One traceable rerun, with a fresh DAG and no copied results or spending rights."""
from __future__ import annotations

import sqlite3
from typing import Any

from app.core import harness_store as store
from app.core.harness_archive import require_live
from app.core.harness_resources import COST_CONTROL, OUTLINE_MODEL_POLICY
from app.core.trace import digest
from app.schemas.harness import LearningContract, contract_digest, require_approved_contract
from app.schemas.outline_rerun import OutlineRerunAuthorization
from app.services import harness_runtime, outline_provenance

VERSION = "outline-cost-rerun-v1"


def project_key(source_task_id: str, source_revision_id: str) -> str:
    return "outline-rerun-" + digest({"source_task_id": source_task_id,
        "source_revision_id": source_revision_id, "protocol": VERSION,
        "resource_policy_hash": digest(COST_CONTROL)})[:24]


def _source(connection: sqlite3.Connection, task_id: str,
            revision_id: str) -> dict[str, Any]:
    require_live(connection, task_id)
    task = store._record_task(connection, task_id)
    revision = store._revision_record(connection, revision_id)
    manifest = revision["manifest"]
    if (revision["task_id"] != task_id or manifest.get("artifact_type") != "system_outline"
            or digest(manifest) != revision["manifest_hash"]):
        raise store.HarnessValidationError("重跑来源不是可验证的系统大纲版本")
    if manifest.get("outline_rerun"):
        raise store.HarnessConflict("请从原始已确认学习需求建立重跑，不递归继承重跑任务")
    if task["current_revision_id"] != revision_id or task["owner_attempt_id"] is not None:
        raise store.HarnessConflict("来源版本或执行权已变化，请刷新")
    contract = LearningContract.model_validate(manifest["contract"])
    require_approved_contract(contract)
    if contract_digest(contract) != revision["contract_hash"]:
        raise store.HarnessValidationError("来源学习契约校验失败")
    provenance, confirmation_hash = outline_provenance.confirmed_snapshot(
        connection, task_id, revision_id)
    binding = {"protocol": VERSION, "source_task_id": task_id,
        "source_revision_id": revision_id, "source_owner_epoch": task["owner_epoch"],
        "source_manifest_hash": revision["manifest_hash"],
        "contract_hash": revision["contract_hash"],
        "intent_hash": digest(manifest["outline_intent"]),
        "confirmation_hash": confirmation_hash,
        "effective_provenance_hash": provenance["effective_hash"],
        "provenance_snapshot_hash": digest(provenance),
        "model_policy_hash": digest(OUTLINE_MODEL_POLICY),
        "resource_policy_hash": digest(COST_CONTROL)}
    return {"binding": binding, "binding_hash": digest(binding),
            "provenance": provenance, "contract": contract.model_dump(mode="json"),
            "intent": manifest["outline_intent"]}


def _describe(connection: sqlite3.Connection, task_id: str,
              revision_id: str | None = None) -> dict[str, Any]:
    task = store._record_task(connection, task_id)
    revision_id = revision_id or task["current_revision_id"]
    key = project_key(task_id, revision_id)
    existing = connection.execute("SELECT * FROM harness_tasks WHERE project_key=?", (key,)
                                  ).fetchone()
    if existing:
        # Replays show the original frozen receipt, even if the source has since advanced.
        revision = store._revision_record(connection, existing["current_revision_id"])
        manifest = revision["manifest"]
        if digest(manifest) != revision["manifest_hash"]:
            raise store.HarnessValidationError("重跑版本校验失败")
        receipt = manifest["outline_rerun"]
        source = {**receipt, "contract": manifest["contract"],
                  "intent": manifest["outline_intent"]}
    else:
        source = _source(connection, task_id, revision_id)
    return {"source_task_id": task_id, "source_revision_id": revision_id,
        "topic": source["intent"]["topic"], "binding": source["binding"],
        "binding_hash": source["binding_hash"], "contract": source["contract"],
        "provenance": source["provenance"], "model_policy": OUTLINE_MODEL_POLICY,
        "resource_policy": COST_CONTROL, "project_key": key,
        "rerun_task_id": existing["task_id"] if existing else None,
        "rerun_status": existing["status"] if existing else None, "created": False}


def describe(task_id: str) -> dict[str, Any]:
    with store._read_connection() as connection:
        return _describe(connection, task_id)


def validate_creation(connection: sqlite3.Connection, receipt: dict[str, Any],
                      key: str, contract: dict[str, Any], intent: dict[str, Any]) -> None:
    """Fence the source and its provenance in the same transaction as the new Task."""
    binding = receipt["binding"]
    current = _source(connection, binding["source_task_id"], binding["source_revision_id"])
    if (any(current[field] != receipt[field] for field in ("binding", "binding_hash", "provenance"))
            or current["contract"] != contract or current["intent"] != intent
            or key != project_key(binding["source_task_id"], binding["source_revision_id"])):
        raise store.HarnessConflict("重跑输入与已核对的原始需求不一致，请刷新")
    authorization = OutlineRerunAuthorization.model_validate(receipt["authorization"])
    if (authorization.source_revision_id != binding["source_revision_id"]
            or authorization.expected_binding_hash != current["binding_hash"]):
        raise store.HarnessConflict("重跑授权未绑定本次来源版本")


def authorize(task_id: str, request: OutlineRerunAuthorization) -> dict[str, Any]:
    with store._read_connection() as connection:
        view = _describe(connection, task_id, request.source_revision_id)
        if request.expected_binding_hash != view["binding_hash"]:
            raise store.HarnessConflict("重跑来源已变化，请刷新核对")
        if view["rerun_task_id"]:
            row = store._record_task(connection, view["rerun_task_id"])
            revision = store._revision_record(connection, row["current_revision_id"])
            original = revision["manifest"]["outline_rerun"]["authorization"]
            if original != request.model_dump(mode="json"):
                raise store.HarnessConflict("该来源已建立重跑；重复请求必须与原授权一致")
            return view
        intent = store._revision_record(connection, request.source_revision_id)["manifest"][
            "outline_intent"]
    receipt = {"binding": view["binding"], "binding_hash": view["binding_hash"],
               "provenance": view["provenance"], "authorization": request.model_dump(mode="json")}
    task = harness_runtime.start_approved_harness_task(
        project_key=view["project_key"], contract=LearningContract.model_validate(view["contract"]),
        authorized_by=request.authorized_by, authorization_reason=request.reason,
        idempotency_key=VERSION, artifact_type="system_outline", outline_intent=intent,
        model_policy=OUTLINE_MODEL_POLICY, resource_policy_override=COST_CONTROL,
        outline_rerun=receipt)
    return {**view, "rerun_task_id": task["task_id"], "rerun_status": task["status"],
            "created": task["created"]}
