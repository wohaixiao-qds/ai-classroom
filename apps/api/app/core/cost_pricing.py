"""Verifiable, versioned cash interfaces. No rates or allowances are seeded here.

Only exact observed routes match. A source-backed contract is an explicit local
operator assertion, not a claim that a model name or a provider balance proves a
price. Current adapters supply no payable-token upper bound: positive rates stay
unpriceable until a trusted adapter supplies one for the exact final request.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import UTC, datetime
from fractions import Fraction
from typing import Any

from pydantic import ValidationError

from app.core import cost_cash_evidence, cost_store, harness_store
from app.core.trace import digest
from app.schemas.cost import CostPriceBound, CostPriceContract, CostPriceRegistration

MAX_AMOUNT = 9_223_372_036_854_775_807
PRICE_VERSION = "cash-contract-v1"


def _time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError) as error:
        raise harness_store.HarnessValidationError("price effective time is invalid") from error
    if parsed.tzinfo is None:
        raise harness_store.HarnessValidationError("price effective times require a timezone")
    return parsed.astimezone(UTC)


def _contract(value: dict[str, Any]) -> CostPriceContract:
    try:
        contract = CostPriceContract.model_validate(value)
    except ValidationError as error:
        raise harness_store.HarnessValidationError("price contract is invalid") from error
    if _time(contract.effective_start) >= _time(contract.effective_end):
        raise harness_store.HarnessValidationError("price effective interval is empty")
    route = contract.route
    if (
        not route.get("provider")
        or not re.fullmatch(r"sha256:[0-9a-f]{64}", route.get("credential_ref", ""))
        or not all(type(item) is str and item.strip() for item in route.values())
    ):
        raise harness_store.HarnessValidationError(
            "price requires a complete credential route assertion"
        )
    if any(
        any(secret in key.lower() for secret in ("api_key", "secret", "authorization"))
        for key in route
    ):
        raise harness_store.HarnessValidationError("price evidence must not contain credentials")
    if contract.kind == "model" and (not route.get("base_url") or not route.get("model")):
        raise harness_store.HarnessValidationError("model price requires actual endpoint and model")
    ids = [item.item_id for item in contract.items]
    if len(ids) != len(set(ids)):
        raise harness_store.HarnessValidationError("billed item ids must be unique")
    allowed = (
        {
            "model_requests",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
        }
        if contract.kind == "model"
        else {"tool_requests"}
    )
    if any(item.dimension not in allowed for item in contract.items):
        raise harness_store.HarnessValidationError(
            "billed items must belong to the actual route kind"
        )
    if contract.charge_basis in {"free", "fixed_unlimited"} and any(
        item.micros_numerator for item in contract.items
    ):
        raise harness_store.HarnessValidationError(
            "zero-marginal contracts cannot contain positive rates"
        )
    if contract.fixed_fee is not None:
        terms = contract.fixed_fee
        if (
            contract.charge_basis not in {"fixed_unlimited", "quota_no_overage", "quota_overage"}
            or _time(terms.period_start) >= _time(terms.period_end)
            or not (
                _time(contract.effective_start) <= _time(terms.period_start)
                < _time(terms.period_end) <= _time(contract.effective_end)
            )
        ):
            raise harness_store.HarnessValidationError("fixed subscription period is invalid")
    return contract


def register(registration: CostPriceRegistration) -> dict[str, Any]:
    """Append explicit evidence only. Does not enable scopes, grant money or call a provider."""
    raw = registration.model_dump(mode="json")
    contract = _contract(raw["contract"])
    value = contract.model_dump(mode="json", exclude_none=True)
    value["effective_start"] = _time(contract.effective_start).isoformat()
    value["effective_end"] = _time(contract.effective_end).isoformat()
    evidence = raw["evidence"]
    price_id = digest({"contract": value, "evidence": evidence, "version": PRICE_VERSION})
    payload = {"price_id": price_id, "contract": value, "evidence": evidence}
    with cost_store.transaction("register_price_contract") as db:
        if not cost_store._event(
            db, "price:" + registration.idempotency_key, price_id, "price_contract", payload
        ):
            return {"price_id": price_id, "created": False}
        prior = db.execute(
            "SELECT price_id FROM cost_prices WHERE price_id=?", (price_id,)
        ).fetchone()
        if prior:
            return {"price_id": price_id, "created": False}
        collision = db.execute(
            "SELECT price_id FROM cost_prices WHERE route_hash=? AND currency=? "
            "AND effective_start<? AND effective_end>? LIMIT 1",
            (
                digest(contract.route),
                contract.currency,
                value["effective_end"],
                value["effective_start"],
            ),
        ).fetchone()
        if collision:
            raise harness_store.HarnessConflict(
                "price intervals overlap for the same route/currency"
            )
        db.execute(
            "INSERT INTO cost_prices VALUES(?,?,?,?,?,?,?,?)",
            (
                price_id,
                digest(contract.route),
                contract.currency,
                harness_store._json(value),
                harness_store._json(evidence),
                value["effective_start"],
                value["effective_end"],
                harness_store._now(),
            ),
        )
        # Only configured cash protection depends on a registered price.
        keys = [
            row[0]
            for row in db.execute(
                "SELECT DISTINCT s.scope_key FROM cost_scopes s JOIN cost_accounts a ON "
                "((a.level='scope' AND a.subject=s.scope_key) OR "
                "(a.level='user' AND a.subject=s.actor) OR "
                "(a.level='deployment' AND a.subject=s.deployment)) "
                "JOIN cost_balances b ON b.account_id=a.account_id "
                "WHERE s.enabled=1 AND a.currency=? AND b.dimension='cash_micros' "
                "AND b.allowance IS NOT NULL AND a.period_end>?",
                (contract.currency, harness_store._now()),
            )
        ]
        for key in keys:
            cost_store.invalidate(key, db)
    return {"price_id": price_id, "created": True}


def contracts(*, limit: int = 100) -> list[dict[str, Any]]:
    with harness_store._read_connection() as db:
        return [
            {
                "price_id": row["price_id"],
                "created_at": row["created_at"],
                "contract": json.loads(row["contract_json"]),
                "evidence": json.loads(row["evidence_json"]),
                "verification": provider_verification(row),
            }
            for row in db.execute(
                "SELECT * FROM cost_prices ORDER BY created_at DESC,price_id LIMIT ?",
                (max(1, min(200, limit)),),
            )
        ]


def provider_verification(row: sqlite3.Row) -> dict[str, Any]:
    return cost_cash_evidence.verify(cost_cash_evidence.CashFactTarget(
        purpose="contract", price_id=row["price_id"],
        contract=json.loads(row["contract_json"]),
        operator_evidence=json.loads(row["evidence_json"]),
    ))


def _reliable(contract: CostPriceContract) -> bool:
    return contract.all_billable_items_covered and contract.no_additional_charges


def _zero(contract: CostPriceContract) -> bool:
    return (
        _reliable(contract)
        and contract.charge_basis in {"free", "fixed_unlimited"}
        and contract.no_automatic_overage
        and all(item.micros_numerator == 0 for item in contract.items)
    )



ZERO_PROJECTION_VERSION = "zero-marginal-route-v1"


def zero_route_projection(
    db: sqlite3.Connection,
    *,
    kind: str,
    route: dict[str, Any],
    currency: str,
    valid_through: str,
) -> dict[str, Any] | None:
    """Trusted estimator only. No final request hash is claimed before a request exists."""
    now = _time(harness_store._now())
    horizon = _time(valid_through)
    rows = db.execute(
        "SELECT * FROM cost_prices WHERE route_hash=? AND currency=? "
        "AND effective_start<=? AND effective_end>?",
        (digest(route), currency, now.isoformat(), now.isoformat()),
    ).fetchall()
    if len(rows) != 1:
        return None
    row = rows[0]
    raw = json.loads(row["contract_json"])
    contract = _contract(raw)
    verification = provider_verification(row)
    if (
        verification["status"] != "verified"
        or contract.kind != kind
        or not _zero(contract)
        or not now < horizon <= _time(contract.effective_end)
    ):
        return None
    return {
        "proof_type": ZERO_PROJECTION_VERSION,
        "kind": kind,
        "route": route,
        "route_hash": digest(route),
        "price_id": row["price_id"],
        "contract_hash": digest(raw),
        "evidence_hash": digest(json.loads(row["evidence_json"])),
        "currency": contract.currency,
        "provider_account": contract.provider_account,
        "effective_start": row["effective_start"],
        "effective_end": row["effective_end"],
        "projected_at": now.isoformat(),
        "valid_through": horizon.isoformat(),
        "cash_micros": 0,
        "request_independent": True,
        "provider_verification": verification,
    }


def _zero_projection_valid(db: sqlite3.Connection, proof: dict[str, Any]) -> bool:
    try:
        if (
            proof.get("proof_type") != ZERO_PROJECTION_VERSION
            or proof.get("request_independent") is not True
            or proof.get("cash_micros") != 0
            or not isinstance(proof.get("route"), dict)
        ):
            return False
        observed = zero_route_projection(
            db,
            kind=proof["kind"],
            route=proof["route"],
            currency=proof["currency"],
            valid_through=proof["valid_through"],
        )
        keys = (
            "kind", "route_hash", "price_id", "contract_hash", "evidence_hash", "currency",
            "provider_account", "effective_start", "effective_end", "valid_through",
            "provider_verification",
        )
        return (
            observed is not None
            and all(observed[key] == proof.get(key) for key in keys)
            and _time(proof["effective_start"]) <= _time(proof["projected_at"])
            < _time(proof["valid_through"])
        )
    except (harness_store.HarnessValidationError, KeyError, TypeError):
        return False


def bind_zero_projection(
    db: sqlite3.Connection,
    proof: dict[str, Any],
    *,
    quote_proof: dict[str, Any],
    kind: str,
    route: dict[str, Any],
    request_hash: str,
) -> bool:
    """The real request must quote against the exact future-route assertion at send time."""
    if not _zero_projection_valid(db, proof):
        return False
    contract = _bound_contract(db, quote_proof, route, request_hash, kind)
    return (
        contract is not None
        and _zero(contract)
        and proof["kind"] == kind
        and proof["route_hash"] == digest(route)
        and quote_proof.get("status") == "known"
        and quote_proof.get("cash_micros") == 0
        and all(
            proof.get(key) == quote_proof.get(key)
            for key in (
                "price_id", "contract_hash", "evidence_hash", "currency", "provider_verification",
            )
        )
    )


def project_zero_routes(scope_key: str, steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Consume explicit trusted estimator facts; never infer another work item's route.

    cash_route contains kind/route/valid_through and is populated by a trusted
    route-specific estimator. Unknown or alternate future routes remain unknown.
    """
    with harness_store._read_connection() as db:
        scope = cost_store._scope(db, scope_key)
        currencies = {row["currency"] for row in cost_store._accounts(db, scope)}
        currencies.discard(None)
        if len(currencies) != 1:
            return steps
        currency = next(iter(currencies))
        projected = []
        for step in steps:
            fact = step.get("cash_route")
            proof = None
            if isinstance(fact, dict):
                proof = zero_route_projection(
                    db,
                    kind=fact["kind"],
                    route=fact["route"],
                    currency=currency,
                    valid_through=fact["valid_through"],
                )
            result = dict(step)
            if proof is not None:
                result["amounts"] = dict(step["amounts"]) | {"cash_micros": 0}
                result["cash_pricing"] = proof
            projected.append(result)
        return projected


def completion_prices_stale(db: sqlite3.Connection, scope_key: str) -> bool:
    """Expired route projections can be refreshed without changing business progress."""
    row = db.execute(
        "SELECT plan_json FROM cost_completion_plans WHERE scope_key=?", (scope_key,)
    ).fetchone()
    if not row:
        return False
    return any(
        isinstance(step.get("cash_pricing"), dict)
        and step["cash_pricing"].get("proof_type") == ZERO_PROJECTION_VERSION
        and not _zero_projection_valid(db, step["cash_pricing"])
        for step in json.loads(row[0])["steps"]
    )


def _amount(contract: CostPriceContract, units: dict[str, int]) -> int | None:
    parts: list[Fraction] = []
    for item in contract.items:
        if item.micros_numerator == 0:
            continue
        count = units.get(item.dimension)
        if type(count) is not int or not 0 <= count <= MAX_AMOUNT:
            return None
        parts.append(Fraction(count * item.micros_numerator, item.units_denominator))

    def ceil(value: Fraction) -> int:
        return -(-value.numerator // value.denominator)

    amount = (
        sum(ceil(part) for part in parts)
        if contract.rounding == "ceil_each_item_micros"
        else ceil(sum(parts, Fraction()))
    )
    return amount if amount <= MAX_AMOUNT else None


def quote(
    db: sqlite3.Connection,
    *,
    kind: str,
    route: dict[str, Any],
    request_hash: str,
    currency: str | None = None,
    bounds: dict[str, Any] | None = None,
    at: str | None = None,
) -> dict[str, Any]:
    """Look up an exact immutable contract. Byte estimates never enter this formula."""
    timestamp = _time(at or harness_store._now()).isoformat()
    result: dict[str, Any] = {
        "version": PRICE_VERSION,
        "status": "unknown",
        "reason_code": "price_unknown",
        "route_hash": digest(route),
        "request_hash": request_hash,
        "quoted_at": timestamp,
        "currency": currency,
        "cash_micros": None,
    }
    if kind == "activity":
        return result | {"status": "known", "cash_micros": 0, "reason_code": "local_activity"}
    rows = db.execute(
        "SELECT * FROM cost_prices WHERE route_hash=? AND effective_start<=? AND effective_end>?"
        + (" AND currency=?" if currency else ""),
        (digest(route), timestamp, timestamp, *((currency,) if currency else ())),
    ).fetchall()
    if len(rows) != 1:
        if (
            not rows
            and currency
            and db.execute(
                "SELECT 1 FROM cost_prices WHERE route_hash=? AND currency<>? "
                "AND effective_start<=? AND effective_end>? LIMIT 1",
                (digest(route), currency, timestamp, timestamp),
            ).fetchone()
        ):
            return result | {"reason_code": "cash_currency_conflict"}
        return result | {"reason_code": "price_ambiguous" if rows else "price_unknown"}
    row = rows[0]
    contract = _contract(json.loads(row["contract_json"]))
    result |= {
        "price_id": row["price_id"],
        "contract_hash": digest(json.loads(row["contract_json"])),
        "evidence_hash": digest(json.loads(row["evidence_json"])),
        "currency": contract.currency,
        "charge_basis": contract.charge_basis,
        "provider_account": contract.provider_account,
        "effective_start": row["effective_start"],
        "effective_end": row["effective_end"],
    }
    verification = provider_verification(row)
    result["provider_verification"] = verification
    if verification["status"] != "verified":
        return result | {"reason_code": "price_evidence_unverified"}
    if contract.kind != kind or not _reliable(contract):
        return result | {"reason_code": "price_contract_incomplete"}
    if _zero(contract):
        return result | {
            "status": "known",
            "cash_micros": 0,
            "reason_code": "verified_zero_marginal",
        }
    if contract.charge_basis != "payg":
        # A shared quota is not proven by local counters, even with nominally zero rates.
        return result | {
            "reason_code": "quota_authority_required"
            if contract.charge_basis.startswith("quota")
            else "price_contract_incomplete"
        }
    if bounds is None:
        return result | {"reason_code": "cash_bound_unknown"}
    try:
        bound = CostPriceBound.model_validate(bounds)
    except ValidationError as error:
        raise harness_store.HarnessValidationError("cash bound is invalid") from error
    if bound.request_hash != request_hash or bound.route_hash != digest(route):
        raise harness_store.HarnessValidationError("cash bound must cover exact request and route")
    units = {str(name): amount for name, amount in bound.dimensions.items()}
    allowed = (
        {
            "model_requests",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
        }
        if kind == "model"
        else {"tool_requests"}
    )
    if set(units) - allowed:
        raise harness_store.HarnessValidationError("cash bound dimensions differ from route kind")
    count_dimension = "model_requests" if kind == "model" else "tool_requests"
    if units.get(count_dimension, 1) != 1:
        raise harness_store.HarnessValidationError("one provider attempt has one billed request")
    units[count_dimension] = 1
    amount = _amount(contract, units)
    if amount is None:
        return result | {"reason_code": "cash_bound_unknown"}
    return result | {
        "status": "known",
        "cash_micros": amount,
        "reason_code": "contract_bound",
        "bounds": bound.model_dump(mode="json"),
    }


def _bound_contract(
    db: sqlite3.Connection,
    proof: dict[str, Any],
    route: dict[str, Any],
    request_hash: str,
    kind: str,
) -> CostPriceContract | None:
    if proof.get("version") != PRICE_VERSION or proof.get("route_hash") != digest(route):
        return None
    row = db.execute(
        "SELECT * FROM cost_prices WHERE price_id=?", (proof.get("price_id"),)
    ).fetchone()
    if not row or proof.get("request_hash") != request_hash:
        return None
    raw = json.loads(row["contract_json"])
    if (
        digest(raw) != proof.get("contract_hash")
        or digest(route) != row["route_hash"]
        or digest(json.loads(row["evidence_json"])) != proof.get("evidence_hash")
        or proof.get("currency") != row["currency"]
        or proof.get("effective_start") != row["effective_start"]
        or proof.get("effective_end") != row["effective_end"]
    ):
        return None
    contract = _contract(raw)
    verification = provider_verification(row)
    if (
        verification["status"] != "verified"
        or proof.get("provider_verification") != verification
        or contract.kind != kind
        or not isinstance(proof.get("quoted_at"), str)
        or not (
            _time(contract.effective_start)
            <= _time(proof["quoted_at"])
            < _time(contract.effective_end)
        )
    ):
        return None
    return contract


def settlement(request_id: str, units: dict[str, int]) -> tuple[int | None, dict[str, Any]]:
    """Partial usage cannot refund an indivisible cash reservation or estimated closure."""
    with harness_store._read_connection() as db:
        row = db.execute("SELECT * FROM cost_requests WHERE request_id=?", (request_id,)).fetchone()
        if not row:
            raise harness_store.HarnessNotFound("cost reservation not found")
        payload = json.loads(row["evidence_json"])
        proof = payload.get("cash_quote", {})
        contract = _bound_contract(
            db, proof, json.loads(row["route_json"]), payload["request_hash"], row["kind"]
        )
    evidence = {"quote": proof, "observed_units": units, "complete_cash_total": False}
    if contract is None or not _reliable(contract):
        return None, evidence
    if _zero(contract):
        return 0, evidence | {"complete_cash_total": True, "basis": "verified_zero_marginal"}
    if contract.charge_basis != "payg":
        return None, evidence
    amount = _amount(contract, units)
    if amount is None:
        return None, evidence
    return amount, evidence | {"complete_cash_total": True, "basis": "complete_billed_items"}


def require_dispatch_price(db: sqlite3.Connection, request: sqlite3.Row) -> None:
    """A reservation does not freeze an expired provider contract for a later send."""
    payload = json.loads(request["evidence_json"])
    proof = payload.get("cash_quote", {})
    if proof.get("status") != "known" or request["kind"] == "activity":
        return
    route = json.loads(request["route_json"])
    contract = _bound_contract(
        db, proof, route, payload["request_hash"], request["kind"]
    )
    future = payload.get("cash_future_projection")
    if isinstance(future, dict) and not bind_zero_projection(
        db,
        future,
        quote_proof=proof,
        kind=request["kind"],
        route=route,
        request_hash=payload["request_hash"],
    ):
        raise harness_store.HarnessConflict("cash future route changed before dispatch")
    if contract is None or not (
        _time(contract.effective_start) <= datetime.now(UTC) < _time(contract.effective_end)
    ):
        raise harness_store.HarnessConflict(
            "cash contract expired before dispatch; reprice required"
        )


def _future_steps(
    db: sqlite3.Connection,
    account: sqlite3.Row,
) -> list[tuple[dict[str, Any], dict[str, Any], dict[str, int]]]:
    column = {"scope": "scope_key", "user": "actor", "deployment": "deployment"}[account["level"]]
    rows = db.execute(
        f"SELECT s.scope_key,p.plan_json,s.plan_valid FROM cost_scopes s "
        f"LEFT JOIN cost_completion_plans p "
        f"ON p.scope_key=s.scope_key WHERE s.enabled=1 AND s.{column}=?",
        (account["subject"],),
    ).fetchall()
    result: list[tuple[dict[str, Any], dict[str, Any], dict[str, int]]] = []
    for row in rows:
        scope = dict(row)
        if not row["plan_valid"] or not row["plan_json"]:
            result.append((scope, {}, {}))
            continue
        for step in json.loads(row["plan_json"])["steps"]:
            amounts = {
                value["dimension"]: max(0, value["amount"] - value["converted"])
                for value in db.execute(
                    "SELECT * FROM cost_obligations WHERE scope_key=? AND step_key=?",
                    (row["scope_key"], step["step_key"]),
                )
            }
            result.append((scope, step, amounts))
    return result


def future_cash_protected(db: sqlite3.Connection, account: sqlite3.Row) -> int:
    """Projection keeps original currencies. Missing facts never become cash zero proof.

    Missing/foreign future prices are separately refused by future_cash_unknown
    for capped accounts; resource-only accounts may continue with unknown money.
    """
    if not account["currency"]:
        return 0
    return sum(
        amounts.get("cash_micros", 0)
        for _scope, step, amounts in _future_steps(db, account)
        if isinstance(step.get("cash_pricing"), dict)
        and step["cash_pricing"].get("currency") == account["currency"]
    )


def future_cash_unknown(
    db: sqlite3.Connection,
    account: sqlite3.Row,
    *,
    scope_key: str | None = None,
    step_key: str | None = None,
    conversions: dict[str, int] | None = None,
) -> bool:
    """Cash caps cannot omit future billed work just because today's quote is known.

    Request-independent zero-marginal proofs bind future routes and validity.
    Positive prices still need exact future requests and trusted billed-unit bounds.
    """
    for scope, step, saved_amounts in _future_steps(db, account):
        if not scope["plan_valid"] or not scope["plan_json"]:
            return True
        amounts = dict(saved_amounts)
        # Current request converts its own necessary step. Already-live
        # conversions were removed above; neither remains future work.
        if scope["scope_key"] == scope_key and step["step_key"] == step_key:
            for dimension, amount in (conversions or {}).items():
                amounts[dimension] = max(0, amounts.get(dimension, 0) - amount)
        count = amounts.get("model_requests", 0) + amounts.get("tool_requests", 0)
        if not count and not amounts.get("cash_micros", 0):
            continue
        pricing = step.get("cash_pricing")
        if isinstance(pricing, dict) and pricing.get("proof_type") == ZERO_PROJECTION_VERSION:
            dimension = "model_requests" if pricing.get("kind") == "model" else "tool_requests"
            if (
                account["currency"] != pricing.get("currency")
                or not _zero_projection_valid(db, pricing)
                or amounts.get("cash_micros") != 0
                or count != amounts.get(dimension, 0)
            ):
                return True
            continue
        if (
            not isinstance(pricing, dict)
            or amounts.get("cash_micros") is None
            or not account["currency"]
            or pricing.get("currency") != account["currency"]
            or pricing.get("kind") not in {"model", "tool"}
            or not isinstance(pricing.get("route"), dict)
            or not isinstance(pricing.get("request_hash"), str)
            or not isinstance(pricing.get("valid_through"), str)
        ):
            return True
        try:
            expected = quote(
                db,
                kind=pricing["kind"],
                route=pricing["route"],
                request_hash=pricing["request_hash"],
                currency=account["currency"],
                bounds=pricing.get("bounds"),
            )
            horizon = _time(pricing["valid_through"])
        except (harness_store.HarnessValidationError, KeyError, TypeError):
            return True
        if (
            expected["status"] != "known"
            or expected["currency"] != account["currency"]
            or horizon <= datetime.now(UTC)
            or horizon >= _time(expected["effective_end"])
        ):
            return True
        required = expected["cash_micros"] * count
        if required > MAX_AMOUNT or amounts["cash_micros"] < required:
            return True
    return False


def status(accounts: list[dict[str, Any]]) -> str:
    if any(
        balance.get("dimension") == "cash_micros" and balance.get("allowance") is not None
        for account in accounts
        for balance in account.get("balances", [])
    ):
        return "已设置现金限额；缺可靠计价或必要工作现金上界时拒绝派发"
    return "费用未知；现金硬控未启用"
