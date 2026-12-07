"""Code-only verification of provider cash facts; operator declarations are not proof.

No verifier is installed by default. A real integration must independently authenticate
and preload immutable provider contract/payment facts outside ledger transactions.
verify_cached must be bounded, nonblocking, nonbillable and perform no network/file I/O.
Public registration payloads, source paths/digests and model names never verify facts.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol

from app.core import harness_store
from app.core.trace import digest


@dataclass(frozen=True)
class CashFactTarget:
    purpose: Literal["contract", "fixed_payment"]
    price_id: str
    contract: dict[str, Any]
    operator_evidence: dict[str, Any]
    # Payment includes exact supplier account/subscription/currency/period/paid amount
    # and the trusted local payer. A contract alone never proves a payment occurred.
    payment: dict[str, Any] | None = None

    @property
    def identity_hash(self) -> str:
        return digest({
            "purpose": self.purpose, "price_id": self.price_id,
            "contract": self.contract, "operator_evidence": self.operator_evidence,
            "payment": self.payment,
        })


@dataclass(frozen=True)
class VerifiedCashFact:
    identity_hash: str
    provider_account: str
    external_fact_key: str
    source_ref: str
    source_sha256: str
    verifier_version: str


class CashFactVerifier(Protocol):
    name: str
    uses_billable_query: bool

    def verify_cached(self, target: CashFactTarget) -> VerifiedCashFact | None: ...


_VERIFIERS: dict[str, CashFactVerifier] = {}


def register_verifier(verifier: CashFactVerifier) -> None:
    """Application integration code only; no HTTP/JSON proof can install a verifier."""
    if not verifier.name or verifier.name in _VERIFIERS or verifier.uses_billable_query:
        raise ValueError("cash verifier needs a unique name and nonbillable cached facts")
    _VERIFIERS[verifier.name] = verifier


def verify(target: CashFactTarget) -> dict[str, Any]:
    """Only an independently authenticated exact provider fact can return verified."""
    for name, verifier in _VERIFIERS.items():
        proof = verifier.verify_cached(target)
        if proof is None:
            continue
        if (
            proof.identity_hash != target.identity_hash
            or proof.provider_account != target.contract.get("provider_account")
            or not proof.provider_account or not proof.external_fact_key
            or not proof.source_ref or not proof.verifier_version
            or not harness_store._is_sha256(proof.source_sha256)
        ):
            raise harness_store.HarnessValidationError(
                "provider cash evidence does not bind the exact contract/payment"
            )
        return {
            "status": "verified", "reason_code": "provider_fact_verified",
            "purpose": target.purpose, "identity_hash": proof.identity_hash,
            "provider_account": proof.provider_account,
            "external_fact_key": proof.external_fact_key,
            "source_ref": proof.source_ref, "source_sha256": proof.source_sha256,
            "verifier": name, "verifier_version": proof.verifier_version,
        }
    return {
        "status": "unverified", "reason_code": "provider_verifier_unavailable",
        "purpose": target.purpose, "identity_hash": target.identity_hash,
    }
