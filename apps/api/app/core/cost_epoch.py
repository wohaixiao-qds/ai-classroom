"""One immutable first-adoption boundary; never a reset or a grant path.

Create only from the offline administration command after draining the API.
The receipt activates admission globally, before any individual scope is enabled.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from typing import Any

from app.core import harness_store as store
from app.core.trace import digest

KEY = "metering-start:local:self"
NOTE = "本周期自切换时刻计量；旧费用、未知与未来义务不结转，不代表完整自然月实测"


def receipt(db: sqlite3.Connection) -> dict[str, Any] | None:
    row = db.execute("SELECT * FROM cost_events WHERE event_key=?", (KEY,)).fetchone()
    if row is None:
        return None
    value: dict[str, Any] = json.loads(row["payload_json"])
    if (digest(value) != row["payload_hash"] or row["operation"] != "metering_start"
            or row["target"] != "local:self"):
        raise store.HarnessValidationError("metering boundary receipt mismatch")
    return value


def public(db: sqlite3.Connection) -> dict[str, Any] | None:
    value = receipt(db)
    if value is None:
        return None
    return {key: value[key] for key in (
        "generation_id", "cutover_at", "timezone", "cycle", "policy", "note")}


def exclusions(db: sqlite3.Connection) -> set[tuple[str, str, str]]:
    value = receipt(db)
    return {(item["source_kind"], str(item["identity"]), item["evidence_hash"])
            for item in value["excluded_sources"]} if value else set()


def start(*, decision: str, decision_ref: str, backup: dict[str, str],
          stopped_api_pids: list[int]) -> dict[str, Any]:
    """Offline caller owns the API listener and proves old processes have exited."""
    from app.core import cost_history, cost_store

    intent = {"decision": decision, "decision_ref": decision_ref, "backup": backup,
              "stopped_api_pids": stopped_api_pids}
    with cost_store.transaction("first_metering_start") as db:
        prior = receipt(db)
        if prior:
            if prior["intent"] != intent:
                raise store.HarnessConflict("first metering boundary already fixed; cannot reset")
            return prior
        # A fresh generation cannot erase previously authorized or measured COST data.
        for table in ("cost_accounts", "cost_scopes", "cost_requests", "cost_operations",
                      "cost_events", "cost_authorizations", "cost_obligations"):
            if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                raise store.HarnessConflict("first adoption requires an unused COST ledger")
        checks = {
            "harness_attempts": "status='running' OR ended_at IS NULL",
            "harness_tasks": "owner_attempt_id IS NOT NULL",
            "catalog_actions": "status IN ('queued','running')",
            "outline_intent_messages": "status IN ('running','correcting')",
            "outline_intent_sessions": "pending IS NOT NULL",
            "outline_intent_confirmations": "status IN ('creating','created','dispatching')",
        }
        evidence = {}
        for table, where in checks.items():
            count = db.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]
            evidence[table] = count
            if count:
                raise store.HarnessConflict(f"cannot cut over while {table} is active")
        sources = cost_history.source_snapshot(db)
        value = {"generation_id": uuid.uuid4().hex,
            "cutover_at": datetime.now(UTC).isoformat(timespec="microseconds"),
            "timezone": "Asia/Shanghai", "cycle": "month",
            "policy": "exclude_pre_cutover", "note": NOTE, "intent": intent,
            "quiescence": evidence, "excluded_sources": sources,
            "excluded_sources_hash": digest(sources), "amount_granted": {}}
        cost_store._event(db, KEY, "local:self", "metering_start", value)
        return value
