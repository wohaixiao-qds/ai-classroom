"""Append evidenced supplier fixed payments once to their original upper accounts.

No provider call, allowance, automatic recurring fee or Task allocation is created.
The interface records an actual payment; future renewal cash protection is separate.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from app.core import cost_cash_evidence, cost_pricing, cost_store, harness_store
from app.core.trace import digest
from app.schemas.cost import CostFixedFeeRequest


def record(request: CostFixedFeeRequest) -> dict[str, Any]:
    # Trusted identity comes from the local service, never caller account IDs.
    paid = cost_pricing._time(request.paid_at)
    if paid > datetime.now(UTC):
        raise harness_store.HarnessValidationError("a future fee is not an actual payment")
    with cost_store.transaction("record_fixed_subscription_fee") as db:
        row = db.execute(
            "SELECT * FROM cost_prices WHERE price_id=?", (request.price_id,)
        ).fetchone()
        if not row:
            raise harness_store.HarnessNotFound("fixed fee contract not found")
        contract = cost_pricing._contract(json.loads(row["contract_json"]))
        terms = contract.fixed_fee
        if terms is None:
            raise harness_store.HarnessValidationError("explicit fixed-period terms required")
        # Same subscription across models/routes/price versions is one economic bill.
        natural: dict[str, Any] = {
            "provider_account": contract.provider_account,
            "subscription_id": terms.subscription_id,
            "currency": contract.currency,
            "period_start": cost_pricing._time(terms.period_start).isoformat(),
        }
        receipt_id = "fixed-fee:" + digest(natural)
        economic: dict[str, Any] = natural | {
            "period_end": cost_pricing._time(terms.period_end).isoformat(),
            "paid_at": paid.isoformat(),
            "cash_micros": terms.cash_micros,
            "payer_level": request.payer_level,
            "payer_subject": "local" if request.payer_level == "deployment" else "self",
            "evidence_hash": digest(request.evidence.model_dump(mode="json")),
        }
        # Self-declared contract flags and payment hashes cannot confirm money.
        # Cached verifiers do no I/O while the SQLite writer is held.
        contract_verification = cost_pricing.provider_verification(row)
        payment_verification = cost_cash_evidence.verify(cost_cash_evidence.CashFactTarget(
            purpose="fixed_payment", price_id=request.price_id,
            contract=json.loads(row["contract_json"]),
            operator_evidence=request.evidence.model_dump(mode="json"), payment=economic,
        ))
        if (contract_verification["status"] != "verified"
                or payment_verification["status"] != "verified"):
            raise harness_store.HarnessValidationError(
                "fixed payment evidence is unverified; no reliable provider verifier is available"
            )
        identity_payload = {"receipt_id": receipt_id, "economic": economic}
        key = "fixed-fee-key:" + request.idempotency_key
        old_key = db.execute(
            "SELECT payload_json FROM cost_events WHERE event_key=?", (key,)
        ).fetchone()
        if old_key and json.loads(old_key[0]) != identity_payload:
            raise harness_store.HarnessConflict("fixed fee key reused for another payment")
        prior = db.execute(
            "SELECT payload_json FROM cost_events WHERE event_key=?", (receipt_id,)
        ).fetchone()
        if prior:
            saved = json.loads(prior[0])
            if not saved.get("receipt", {}).get("provider_verification"):
                raise harness_store.HarnessConflict(
                    "legacy fixed fee lacks independently verified payment evidence"
                )
            if saved["economic"] != economic:
                raise harness_store.HarnessConflict("subscription period already has another bill")
            cost_store._event(db, key, receipt_id, "fixed_fee_identity", identity_payload)
            return dict(saved["receipt"]) | {"created": False}
        # A changed end with a second start must not evade the once-per-period identity.
        for other in db.execute(
            "SELECT payload_json FROM cost_events WHERE operation='fixed_subscription_fee' "
            "AND json_extract(payload_json,'$.economic.provider_account')=? "
            "AND json_extract(payload_json,'$.economic.subscription_id')=? "
            "AND json_extract(payload_json,'$.economic.currency')=?",
            (contract.provider_account, terms.subscription_id, contract.currency),
        ):
            prior_bill = json.loads(other[0])["economic"]
            if (
                cost_pricing._time(prior_bill["period_start"])
                < cost_pricing._time(economic["period_end"])
                and cost_pricing._time(prior_bill["period_end"])
                > cost_pricing._time(economic["period_start"])
            ):
                raise harness_store.HarnessConflict("subscription payment periods overlap")
        # Paid time selects original day/month accounts, including late evidence.
        accounts = db.execute(
            "SELECT * FROM cost_accounts WHERE period_start<=? AND period_end>? AND "
            "((level='deployment' AND subject='local') OR "
            "(level='user' AND subject='self' AND ?='user')) ORDER BY account_id",
            (paid.isoformat(), paid.isoformat(), request.payer_level),
        ).fetchall()
        expected = {("deployment", "local")}
        if request.payer_level == "user":
            expected.add(("user", "self"))
        if {(a["level"], a["subject"]) for a in accounts} != expected:
            raise harness_store.HarnessValidationError("original fixed-fee accounts are missing")
        if any(account["currency"] != contract.currency for account in accounts):
            raise harness_store.HarnessValidationError(
                "fixed-fee original account currency differs"
            )
        # A configured extra cycle cannot be silently omitted from a historical payment.
        for level, subject in expected:
            configured = {
                item[0] for item in db.execute(
                    "SELECT DISTINCT cycle FROM cost_accounts WHERE level=? AND subject=?",
                    (level, subject),
                )
            }
            selected = {
                a["cycle"] for a in accounts if a["level"] == level and a["subject"] == subject
            }
            if configured != selected:
                raise harness_store.HarnessValidationError("an original account cycle is missing")
        for account in accounts:
            aid = account["account_id"]
            balance = db.execute(
                "SELECT confirmed FROM cost_balances WHERE account_id=? "
                "AND dimension='cash_micros'",
                (aid,),
            ).fetchone()
            if (balance[0] if balance else 0) + terms.cash_micros > cost_pricing.MAX_AMOUNT:
                raise harness_store.HarnessValidationError(
                    "fixed-fee total exceeds ledger integer range"
                )
            db.execute(
                "INSERT INTO cost_balances(account_id,dimension,confirmed) "
                "VALUES(?, 'cash_micros', ?) ON CONFLICT(account_id,dimension) DO UPDATE SET "
                "confirmed=confirmed+excluded.confirmed",
                (aid, terms.cash_micros),
            )
            db.execute(
                "UPDATE cost_accounts SET version=version+1,"
                "obligation_version=obligation_version+1 WHERE account_id=?",
                (aid,),
            )
            cost_store._protection(db, account)
        receipt = {
            "receipt_id": receipt_id,
            "created": True,
            "recorded_at": harness_store._now(),
            **{name: economic[name] for name in (
                "provider_account", "subscription_id", "currency", "period_start", "period_end",
                "paid_at", "cash_micros", "payer_level", "evidence_hash",
            )},
            "account_ids": [account["account_id"] for account in accounts],
            "provider_verification": payment_verification,
        }
        cost_store._event(
            db, receipt_id, contract.provider_account, "fixed_subscription_fee",
            {"economic": economic, "price_id": request.price_id, "receipt": receipt,
             "evidence": request.evidence.model_dump(mode="json"),
             "contract_verification": contract_verification},
        )
        cost_store._event(db, key, receipt_id, "fixed_fee_identity", identity_payload)
        return receipt
