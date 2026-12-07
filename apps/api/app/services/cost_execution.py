"""Persisted non-Harness invocation lifecycle, using the shared SQLite authority."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from app.core import cost_store, harness_store
from app.core.cost_runtime import (
    CostControlStop,
    active_work,
    controlled,
    cost_context,
    cost_step,
    stop,
    terminal_activity,
)
from app.core.trace import digest
from app.schemas.cost import CostDecision


def model_steps(input_hash: str, *, name: str = "author") -> list[dict[str, Any]]:
    """One necessary next call, calibrated at admission; never grants an allowance."""
    return [
        {
            "name": name,
            "status": "queued",
            "input_hash": input_hash,
            "amounts": {"model_requests": 1},
            "active_microseconds": 120_000_000,
            "single_request": False,
        }
    ]


@dataclass
class Operation:
    binding: dict[str, Any] | None
    kind: str
    identity: str
    name: str

    @property
    def replay(self) -> bool:
        return self.binding is not None and not self.binding.get("may_dispatch")

    @property
    def result(self) -> dict[str, Any] | None:
        return self.binding.get("result") if self.binding else None

    def cached(self) -> dict[str, Any]:
        if self.binding and self.binding["status"] == "succeeded" and self.result is not None:
            return self.result
        status = self.binding["status"] if self.binding else "running"
        original = (self.result or {}).get("cost_decision")
        if status == "blocked" and isinstance(original, dict):
            decision = CostDecision.model_validate(original)
            decision.retry = {**decision.retry, "operation_status": status}
            raise CostControlStop(decision)
        terminal = status in {"blocked", "failed", "cancelled"}
        error = stop(
            "operation_" + status if terminal else "operation_already_started",
            "原请求已结束；保留原回执，明确准备新操作后使用新请求编号"
            if terminal
            else "读取原操作状态；同一请求不能再次派发",
            scope_key=f"{self.kind}:{self.identity}",
            decision="deny" if terminal else "wait",
        )
        error.decision.retry = {"operation_status": status}
        raise error

    @contextmanager
    def execution(self) -> Iterator[None]:
        if self.replay:
            self.cached()
            raise RuntimeError("replayed operation must read its receipt")
        if self.binding is None:
            yield
            return
        with (
            cost_context(self.kind, self.identity, binding=self.binding),
            cost_step("operation:" + self.binding["operation_id"] + ":author"),
            active_work(operation=self.name),
        ):
            yield
            cost_store.complete_operation_steps(self.binding)

    def finish(
        self,
        result: dict[str, Any],
        *,
        commit_content: Callable[[sqlite3.Connection], None] | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        # Provider work has exited. The final business commit also needs its own
        # admitted activity, with evidence committed before the success receipt.
        if self.binding is None:
            if commit_content:
                with cost_store.transaction("legacy_content_commit") as db:
                    commit_content(db)
            return result
        if commit_content is not None and connection is not None:
            raise ValueError("content completion must acquire activity before its transaction")
        with harness_store._read_connection() as db:
            prior = db.execute(
                "SELECT 1 FROM cost_events WHERE event_key=?",
                ("operation-finish:" + self.binding["operation_id"],),
            ).fetchone()
        with cost_context(self.kind, self.identity, binding=self.binding):
            if commit_content is not None and prior is None:
                with (
                    active_work(operation=self.name + ":content_commit"),
                    terminal_activity() as final,
                ):
                    def commit(db: sqlite3.Connection) -> None:
                        commit_content(db)
                        final(db)

                    cost_store.finish_operation(
                        self.binding, status="succeeded", result=result, commit_content=commit,
                    )
                return result
            # Exact duplicate intent validation stays in the authoritative writer;
            # a successful replay must not try to admit a terminal owner again.
            cost_store.finish_operation(
                self.binding,
                status="succeeded",
                result=result,
                commit_content=commit_content,
                connection=connection,
            )
        return result

    def failed(
        self,
        error: BaseException,
        *,
        commit_failure: Callable[[sqlite3.Connection], None] | None = None,
    ) -> None:
        if self.binding is None or self.replay:
            if self.binding is None and commit_failure:
                with cost_store.transaction("legacy_operation_failure") as db:
                    commit_failure(db)
            return
        if isinstance(error, CostControlStop):
            error.decision.retry = {**error.decision.retry, "operation_status": "blocked"}
        result = (
            {"cost_decision": error.decision.model_dump(mode="json")}
            if isinstance(error, CostControlStop)
            else {"error_type": type(error).__name__}
        )
        try:
            with cost_store.transaction("operation_failure") as db:
                cost_store.require_content_owner(self.binding, connection=db)
                if commit_failure:
                    commit_failure(db)
                cost_store.finish_operation(
                    self.binding,
                    status="blocked" if isinstance(error, CostControlStop) else "failed",
                    result=result,
                    connection=db,
                )
        except harness_store.HarnessOwnerLost:
            pass  # cancellation already revoked the owner; settlement is independent

    def cancel(self, reason: str = "客户端断开连接") -> None:
        if self.binding is None or self.replay:
            return
        try:
            cost_store.cancel_operation(
                self.binding["scope_key"],
                operation_id=self.binding["operation_id"],
                expected_version=self.binding["operation_version"],
                reason=reason,
                idempotency_key="disconnect:" + self.binding["operation_id"],
            )
        except harness_store.HarnessOwnerLost:
            pass  # finished or already cancelled; never refund a provider request


def _known_binding(kind: str, identity: str, request_id: str) -> dict[str, Any] | None:
    # Read-only: no scope creation, owner refresh, work invalidation or dispatch.
    with harness_store._read_connection() as db:
        row = db.execute(
            "SELECT o.* FROM cost_operations o JOIN cost_scopes s ON "
            "s.scope_key=o.scope_key AND s.actor=o.actor WHERE o.scope_key=? "
            "AND o.invocation_key=? AND s.actor='self' AND s.deployment='local'",
            (f"{kind}:{identity}", request_id),
        ).fetchone()
    return cost_store._operation_view(row) if row is not None else None


def known_operation(
    *,
    kind: str,
    identity: str,
    name: str,
    request_id: str | None,
    client_inputs: dict[str, Any],
) -> Operation | None:
    """Replay the same client request before rereading mutable source material.

    Old rows without a client fingerprint retain begin's original full-input
    validation; this helper never guesses that changed source or input is equal.
    """
    if not controlled() or not request_id:
        return None
    binding = _known_binding(kind, identity, request_id)
    if binding is None or "client_input_hash" not in binding["input_ref"]:
        return None
    if (
        binding["operation"] != name
        or binding["parent_operation_id"] is not None
        or binding["input_ref"]["client_input_hash"] != digest(client_inputs)
    ):
        raise stop(
            "invocation_input_changed",
            "同一请求编号仅可核对原请求；请求内容已改变，请保留原回执",
            scope_key=f"{kind}:{identity}",
            decision="deny",
        )
    return Operation(binding, kind, identity, name)


def begin(
    *,
    kind: str,
    identity: str,
    name: str,
    request_id: str | None,
    inputs: dict[str, Any],
    input_ref: dict[str, Any] | None = None,
    client_inputs: dict[str, Any] | None = None,
) -> Operation:
    if not controlled():
        return Operation(None, kind, identity, name)
    if not request_id:
        raise stop(
            "invocation_identity_missing",
            "使用同一请求编号重试当前操作",
            scope_key=f"{kind}:{identity}",
        )
    fingerprint = digest(inputs)
    reference = dict(input_ref or {})
    if client_inputs is not None:
        previous = _known_binding(kind, identity, request_id)
        if previous is None or "client_input_hash" in previous["input_ref"]:
            reference["client_input_hash"] = digest(client_inputs)
        # Existing legacy rows still pass all original hash/reference checks.
    binding = cost_store.start_operation(
        kind=kind,
        scope_id=identity,
        operation=name,
        invocation_key=request_id,
        input_hash=fingerprint,
        completion_steps=model_steps(fingerprint),
        input_ref=reference,
    )
    return Operation(binding, kind, identity, name)
