"""Server-only adapters for independently verified external settlement evidence.

An adapter must verify its provider's authenticated receipt and bind it to the exact
original attempt, route and account periods. There is deliberately no JSON-proof,
screenshot, arbitrary-path or operator-assertion adapter. Registration is code-only;
without a real provider contract the public import action fails explicitly.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from app.core import cost_store, harness_store
from app.core.trace import digest
from app.schemas.cost import CostEvidenceImportReceipt, CostEvidenceImportRequest, Dimension


@dataclass(frozen=True)
class EvidenceTarget:
    request_id: str
    request_hash: str
    route: dict[str, Any]
    binding: dict[str, Any]
    original_periods: list[dict[str, Any]]
    provider_attempt_id: str | None

    @property
    def identity_hash(self) -> str:
        return digest({
            "request_id": self.request_id, "request_hash": self.request_hash,
            "route": self.route, "binding": self.binding,
            "original_periods": self.original_periods,
        })


@dataclass(frozen=True)
class VerifiedEvidence:
    identity_hash: str
    provider_attempt_id: str
    provider_account: str
    external_receipt_key: str
    source_ref: str
    source_sha256: str
    verifier_version: str
    # Each value is a complete dimension total. Partial usage never appears here.
    values: dict[Dimension, int]
    not_sent_proven: bool = False


class EvidenceAdapter(Protocol):
    name: str
    uses_billable_query: bool

    def fetch_and_verify(self, target: EvidenceTarget, reference: str) -> VerifiedEvidence: ...


_ADAPTERS: dict[str, EvidenceAdapter] = {}


def register_adapter(adapter: EvidenceAdapter) -> None:
    """Only trusted application integration code may register an actual verifier."""
    if not adapter.name or adapter.name in _ADAPTERS:
        raise ValueError("external evidence adapter must have a unique stable name")
    _ADAPTERS[adapter.name] = adapter


def available_adapters() -> list[str]:
    return sorted(name for name, adapter in _ADAPTERS.items() if not adapter.uses_billable_query)


def import_evidence(
    request_id: str, request: CostEvidenceImportRequest
) -> CostEvidenceImportReceipt:
    event_key = "evidence-import:" + digest([request_id, request.idempotency_key])
    submitted = request.model_dump(mode="json")
    with harness_store._read_connection() as db:
        row = db.execute("SELECT * FROM cost_requests WHERE request_id=?", (request_id,)).fetchone()
        if row is None:
            raise harness_store.HarnessNotFound("cost request not found")
        cost_store._trusted_scope(db, row["scope_key"])
        prior = db.execute("SELECT * FROM cost_events WHERE event_key=?", (event_key,)).fetchone()
        if prior:
            payload = json.loads(prior["payload_json"])
            if payload.get("submitted_hash") != digest(submitted):
                raise harness_store.HarnessConflict("evidence import key reused")
            return CostEvidenceImportReceipt.model_validate(payload["receipt"]).model_copy(
                update={"created": False}
            )
        if row["version"] != request.expected_version or not row["dispatched_at"]:
            raise harness_store.HarnessConflict(
                "external evidence requires exact dispatched version"
            )
        if row["kind"] == "activity":
            raise harness_store.HarnessValidationError("activity needs original monotonic evidence")
        provider_id = None
        for event in db.execute(
            "SELECT payload_json FROM cost_events WHERE target=? AND operation='settle'",
            (request_id,),
        ):
            value = json.loads(event[0]).get("evidence", {}).get("provider_attempt_id")
            if value:
                provider_id = str(value)
        admitted = json.loads(row["evidence_json"])
        target = EvidenceTarget(
            request_id=request_id, request_hash=admitted["request_hash"],
            route=json.loads(row["route_json"]), binding=json.loads(row["binding_json"]),
            original_periods=[dict(period) for period in db.execute(
                "SELECT a.account_id,a.period_start,a.period_end,a.currency "
                "FROM cost_request_accounts r JOIN cost_accounts a "
                "ON r.account_id=a.account_id WHERE r.request_id=? ORDER BY a.account_id",
                (request_id,),
            )],
            provider_attempt_id=provider_id,
        )
    adapter = _ADAPTERS.get(request.adapter)
    if adapter is None or adapter.uses_billable_query:
        raise harness_store.HarnessValidationError(
            "no reliable nonbillable provider evidence adapter is available; "
            "retain occupancy and request review"
        )
    # Network/source verification must not hold the SQLite writer. A paid query
    # needs its own cost context/admission adapter before it can be installed.
    proof = adapter.fetch_and_verify(target, request.external_reference)
    if (
        proof.identity_hash != target.identity_hash
        or not proof.provider_attempt_id or not proof.provider_account
        or not proof.external_receipt_key or not proof.source_ref or not proof.verifier_version
        or not harness_store._is_sha256(proof.source_sha256)
        or (provider_id is not None and proof.provider_attempt_id != provider_id)
    ):
        raise harness_store.HarnessValidationError(
            "external receipt does not bind original attempt"
        )
    if proof.values:
        cost_store._amounts({str(key): value for key, value in proof.values.items()})
    if proof.not_sent_proven:
        if any(proof.values.values()):
            raise harness_store.HarnessValidationError("not-sent proof conflicts with consumption")
    elif not proof.values:
        raise harness_store.HarnessValidationError("receipt has no complete dimension evidence")
    with cost_store.transaction("import_verified_evidence") as db:
        row = db.execute("SELECT * FROM cost_requests WHERE request_id=?", (request_id,)).fetchone()
        # A concurrent identical import replays before checking the moving version.
        prior = db.execute("SELECT * FROM cost_events WHERE event_key=?", (event_key,)).fetchone()
        if prior:
            payload = json.loads(prior["payload_json"])
            if payload.get("submitted_hash") != digest(submitted):
                raise harness_store.HarnessConflict("evidence import key reused")
            return CostEvidenceImportReceipt.model_validate(payload["receipt"]).model_copy(
                update={"created": False}
            )
        if not row or row["version"] != request.expected_version:
            raise harness_store.HarnessConflict("request changed during receipt verification")
        receipt_key = "provider-proof:" + digest([
            adapter.name, proof.provider_account, proof.external_receipt_key,
        ])
        receipt = CostEvidenceImportReceipt(
            evidence_event_key=receipt_key, created=True, request_id=request_id,
            request_version=row["version"], values=proof.values,
            not_sent_proven=proof.not_sent_proven, source_ref=proof.source_ref,
            source_sha256=proof.source_sha256,
        )
        cost_store._event(db, receipt_key, request_id, "verified_external_evidence", {
            **receipt.model_dump(mode="json"), "identity_hash": target.identity_hash,
            "provider_attempt_id": proof.provider_attempt_id,
            "provider_account": proof.provider_account, "verifier_version": proof.verifier_version,
            "adapter": adapter.name,
        })
        cost_store._event(db, event_key, request_id, "external_evidence_import", {
            "submitted_hash": digest(submitted), "receipt": receipt.model_dump(mode="json"),
        })
        return receipt
