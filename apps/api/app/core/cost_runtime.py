"""Trusted execution context and per-provider admission for the shared cost authority.

CostControlStop is control flow, like cancellation: ordinary model/tool exception
handlers must not turn it into a fallback request. Worker and HTTP boundaries render
its structured decision. Provider evidence may still settle after content ownership
or the caller's deadline has ended.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from app.core import cost_activity, cost_store, harness_store
from app.core.trace import digest
from app.schemas.cost import CostDecision, CostPriceBound

LOGGER = logging.getLogger(__name__)
ACTIVITY_RENEWAL_POLICY = "durable-activity-partial-v7"


class CostControlStop(BaseException):
    def __init__(self, decision: CostDecision) -> None:
        self.decision = decision
        super().__init__(
            "cost_"
            + decision.decision
            + ":"
            + ",".join(item.reason_code for item in decision.blockers)
        )


def stop(
    reason: str, resolution: str, *, scope_key: str | None = None, decision: str = "deny"
) -> CostControlStop:
    return CostControlStop(
        CostDecision.model_validate(
            {
                "decision": decision,
                "evaluated_at": harness_store._now(),
                "policy_version": cost_store.POLICY_VERSION,
                "scope_key": scope_key,
                "blockers": [{"reason_code": reason, "resolution": resolution}],
            }
        )
    )


@dataclass(frozen=True)
class CostContext:
    scope_key: str
    binding: dict[str, Any]


_CONTEXT: ContextVar[CostContext | None] = ContextVar("cost_context", default=None)
_STEP: ContextVar[str | None] = ContextVar("cost_step", default=None)
_EVIDENCE: ContextVar[dict[str, Any] | None] = ContextVar("cost_step_evidence", default=None)
_ACTIVITY: ContextVar[ActivityChannel | None] = ContextVar("cost_activity", default=None)


@dataclass
class CallFailure:
    """A stop shared by a deadline call or one explicit parallel review group."""

    lock: threading.Lock = field(default_factory=threading.Lock)
    error: BaseException | None = None

    def record(self, error: BaseException) -> None:
        with self.lock:
            if self.error is None:
                self.error = error

    def check(self) -> None:
        with self.lock:
            error = self.error
        if error is not None:
            raise error


_CALL_FAILURE: ContextVar[CallFailure | None] = ContextVar("cost_call_failure", default=None)


@contextmanager
def call_failure(failure: CallFailure | None = None) -> Iterator[CallFailure]:
    failure = failure or _CALL_FAILURE.get() or CallFailure()
    token = _CALL_FAILURE.set(failure)
    try:
        failure.check()
        yield failure
    except CostControlStop as error:
        failure.record(error)
        raise
    finally:
        _CALL_FAILURE.reset(token)


def controlled() -> bool:
    from app.core.harness_resources import cost_control_enabled

    return cost_control_enabled() or cost_store.control_active()


def current_context() -> CostContext | None:
    value = _CONTEXT.get()
    if value is not None:
        return value
    from app.core.call_budget import current_harness_context

    harness = current_harness_context()
    if harness and harness.identity:
        return CostContext("task:" + harness.identity.task_id, harness.identity.safe_record())
    return None


def require_context() -> CostContext:
    context = current_context()
    if context is None:
        raise stop("cost_identity_missing", "为当前消费绑定可信Task、会话或持久job身份")
    return context


def work_key(context: CostContext | None = None) -> str:
    context = context or require_context()
    identity = context.binding.get("work_item_id")
    if identity:
        return str(harness_store.get_work_item(str(identity))["work_key"])
    return "operation:" + str(context.binding["operation_id"])


def review_step(scope: str, ids: list[str]) -> str:
    return f"{work_key()}:review:{scope}:{digest(sorted(ids))[:24]}"


@contextmanager
def cost_context(kind: str, identity: str, *, binding: dict[str, Any]) -> Iterator[CostContext]:
    if kind not in {"task", "conversation", "job"} or not identity or not binding:
        raise ValueError("trusted persisted cost identity and binding required")
    context = CostContext(f"{kind}:{identity}", dict(binding))
    token = _CONTEXT.set(context)
    try:
        yield context
    finally:
        _CONTEXT.reset(token)


@contextmanager
def cost_step(key: str | None, *, evidence: dict[str, Any] | None = None) -> Iterator[None]:
    token = _STEP.set(key)
    proof = _EVIDENCE.set(dict(evidence or {}))
    try:
        yield
    finally:
        _EVIDENCE.reset(proof)
        _STEP.reset(token)


def _admit(
    context: CostContext,
    *,
    kind: str,
    logical_id: str,
    key: str,
    request_hash: str,
    amounts: dict[str, int],
    route: dict[str, Any],
    step_key: str | None,
    evidence: dict[str, Any] | None = None,
    cash_bound: dict[str, Any] | None = None,
) -> tuple[str, dict[str, int]]:
    from app.services.cost_estimation import refresh_completion_plans

    try:
        force_current = False
        for retry in range(3):
            try:
                check_activity()
                refresh_completion_plans(context.scope_key, force_current=force_current)
                check_activity()
                snapshot = cost_store.plan_snapshot(context.scope_key)
                check_activity()
                with cost_store.transaction("admit_and_claim") as db:
                    check_activity()
                    decision = cost_store.reserve_request(
                        context.scope_key,
                        idempotency_key=key,
                        logical_id=logical_id,
                        kind=kind,
                        route=route,
                        request_hash=request_hash,
                        amounts=amounts,
                        binding=context.binding,
                        step_key=step_key,
                        expected_work_version=snapshot["work_version"],
                        expected_plan_version=snapshot["plan_version"],
                        expected_accounts=snapshot["accounts"],
                        evidence=evidence,
                        cash_bound=cash_bound,
                        connection=db,
                    )
                    if (
                        kind == "activity"
                        and decision.decision in {"wait", "deny"}
                        and decision.blockers
                        and all(
                            item.reason_code == "limit_exceeded"
                            and item.dimension == "active_microseconds"
                            for item in decision.blockers
                        )
                    ):
                        short = min(int(item.available or 0) for item in decision.blockers)
                        if 0 < short < amounts["active_microseconds"]:
                            decision = cost_store.reserve_request(
                                context.scope_key,
                                idempotency_key=key,
                                logical_id=logical_id,
                                kind=kind,
                                route=route,
                                request_hash=request_hash,
                                amounts={"active_microseconds": short},
                                binding=context.binding,
                                step_key=step_key,
                                expected_work_version=snapshot["work_version"],
                                expected_plan_version=snapshot["plan_version"],
                                expected_accounts=snapshot["accounts"],
                                evidence=evidence,
                                connection=db,
                            )
                    if decision.decision == "allow":
                        request_id = str(decision.reservation)
                        check_activity()
                        if not cost_store.claim_dispatch(request_id, connection=db):
                            raise stop(
                                "dispatch_already_claimed",
                                "读取原请求状态；禁止重复发送",
                                scope_key=context.scope_key,
                            )
                        actual = {
                            row["dimension"]: row["reserved"]
                            for row in db.execute(
                                "SELECT dimension,reserved FROM cost_request_dimensions WHERE "
                                "request_id=?",
                                (request_id,),
                            )
                        }
                        return request_id, actual
                if decision.decision != "replan" or retry == 2:
                    raise CostControlStop(decision)
                force_current = True
            except harness_store.HarnessOwnerLost:
                raise
            except harness_store.HarnessConflict:
                if retry == 2:
                    raise
                # Recompute from the new graph and account versions. Another
                # installer may already have supplied a valid plan.
                force_current = False
        raise CostControlStop(decision)
    except CostControlStop as error:
        with _failure_guard():
            raise error
    except harness_store.HarnessOwnerLost as error:
        with _failure_guard():
            raise stop("owner_invalid", str(error), scope_key=context.scope_key) from error
    except (harness_store.HarnessConflict, harness_store.HarnessNotFound) as error:
        with _failure_guard():
            raise stop(
                "cost_plan_changed", str(error), scope_key=context.scope_key, decision="replan"
            ) from error
    except sqlite3.OperationalError as error:
        with _failure_guard():
            raise stop(
                "ledger_busy",
                "账本暂不可用，稍后重新取得许可",
                scope_key=context.scope_key,
                decision="wait",
            ) from error


def _usage(value: Any) -> dict[str, int]:
    source = getattr(value, "usage", None)
    if source is None and isinstance(value, dict):
        source = value
    names = {
        "input_tokens": "input_tokens",
        "output_tokens": "output_tokens",
        "cache_read_input_tokens": "cache_read_tokens",
        "cache_creation_input_tokens": "cache_write_tokens",
    }
    return {
        dimension: amount
        for name, dimension in names.items()
        if type(
            amount := (
                source.get(name) if isinstance(source, dict) else getattr(source, name, None)
            )
        )
        is int
        and amount >= 0
    }


def settle_provider(
    request_id: str,
    *,
    kind: str,
    response: Any = None,
    error: BaseException | None = None,
    complete: bool | None = None,
) -> None:
    from app.core import cost_pricing

    values = {"model_requests" if kind == "model" else "tool_requests": 1}
    observed = _usage(response if response is not None else error)
    values.update(observed)
    # Nonfinal stream usage is partial evidence. Keep unknown dimensions reserved;
    # counts and independently complete usage dimensions can still be confirmed.
    complete = (
        (error is None or bool(getattr(error, "usage_complete", False)))
        if complete is None
        else complete
    )
    unknown = {"cash_micros"}
    if kind == "model":
        unknown |= {
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
        } - values.keys()
        if not complete:
            # Anthropic message_start fixes input/cache totals; output keeps growing
            # until message_stop. A snapshot or our stream error retains those totals.
            unknown.add("output_tokens")
            values.pop("output_tokens", None)
    cash, cash_evidence = cost_pricing.settlement(request_id, values)
    if cash is not None:
        values["cash_micros"] = cash
        unknown.discard("cash_micros")
    evidence = {
        "cash_pricing": cash_evidence,
        "provider_boundary": True,
        "error_type": type(error).__name__ if error else None,
        "usage_complete": complete,
        "usage_observed": observed,
        "dimension_totals": sorted(values),
        "provider_attempt_id": (
            getattr(response, "_request_id", None) or getattr(response, "id", None)
            or (response.get("request_id") if isinstance(response, dict) else None)
        ),
    }
    cost_store.settle_request(
        request_id,
        values=values,
        unknown=unknown,
        evidence=evidence,
        event_key="provider:" + request_id + ":" + digest(evidence | {"values": values}),
    )


@dataclass
class ProviderAttempt:
    request_id: str | None
    kind: str
    response: Any = None
    complete: bool | None = None
    started: bool = False

    def before_send(self) -> None:
        """Linearize transport entry against a heartbeat stop, without holding a network lock."""
        with _dispatch_guard():
            self.started = True


@contextmanager
def provider_attempt(
    *,
    kind: str,
    request: dict[str, Any],
    route: dict[str, Any],
    logical_id: str | None = None,
    cash_bound: dict[str, Any] | None = None,
    on_stop: Callable[[], None] | None = None,
) -> Iterator[ProviderAttempt]:
    """One actual transport attempt, including a stream's enter/consume/exit lifetime."""
    if not controlled():
        yield ProviderAttempt(None, kind)
        return
    context = require_context()
    # This boundary sends one actual provider attempt. Only its request count
    # is proven here; input bytes and max_tokens are not payable-token bounds.
    if cash_bound is None:
        source = {"boundary": "provider_attempt", "version": "request-count-v1"}
        cash_bound = CostPriceBound(
            request_hash=digest(request),
            route_hash=digest(route),
            source_ref="app.core.cost_runtime.provider_attempt",
            source_sha256=digest(source),
            estimator_version=source["version"],
            dimensions={"model_requests" if kind == "model" else "tool_requests": 1},
        ).model_dump(mode="json")
    if cash_bound is not None:
        from pydantic import ValidationError

        try:
            bound = CostPriceBound.model_validate(cash_bound)
        except ValidationError as bound_error:
            raise stop(
                "cash_bound_invalid", "可信适配器须提供有效现金上界", scope_key=context.scope_key
            ) from bound_error
        if bound.request_hash != digest(request) or bound.route_hash != digest(route):
            raise stop(
                "cash_bound_stale",
                "按实际最终请求和实际路由重新取得可信上界",
                scope_key=context.scope_key,
                decision="replan",
            )
        cash_bound = bound.model_dump(mode="json")
    if kind == "model":
        from app.core.call_budget import model_request_units
        from app.core.harness_resources import COST_CONTROL

        if model_request_units(request) > int(COST_CONTROL["single_request_units"]) or int(
            request.get("max_tokens", 0)
        ) > int(COST_CONTROL["single_output_tokens"]):
            raise stop(
                "single_request_too_large", "缩小本次输入或输出上界", scope_key=context.scope_key
            )
    key = uuid4().hex
    amounts = {"model_requests" if kind == "model" else "tool_requests": 1}
    if kind == "model":
        size = len(json.dumps(request, ensure_ascii=False, default=str).encode())
        amounts.update(
            input_tokens=size,
            output_tokens=max(0, int(request.get("max_tokens", 0))),
            cache_read_tokens=size,
            cache_write_tokens=size,
        )
    with suspend_activity():
        activity_token = _ACTIVITY.set(None)
        try:
            request_id, _amounts = _admit(
                context,
                kind=kind,
                key=key,
                logical_id=logical_id or key,
                request_hash=digest(request),
                route=route,
                amounts=amounts,
                step_key=_STEP.get() or work_key(context) + ":author",
                evidence=_EVIDENCE.get(),
                cash_bound=cash_bound,
            )
            attempt = ProviderAttempt(request_id, kind)
            error = None
            try:
                with active_work(operation=kind, on_stop=on_stop):
                    check_activity()
                    yield attempt
            except BaseException as caught:
                error = caught
                raise
            finally:
                try:
                    if attempt.started:
                        settle_provider(
                            request_id,
                            kind=kind,
                            response=attempt.response,
                            error=error,
                            complete=attempt.complete,
                        )
                    else:
                        cost_store.settle_request(
                            request_id,
                            values={},
                            evidence={"not_sent_proof": {
                                "boundary": "transport_not_entered",
                                "owner_boot": cost_store.PROCESS_BOOT,
                            }},
                            event_key="not-entered:" + request_id,
                            not_sent=True,
                        )
                except BaseException as settlement_error:
                    LOGGER.exception("provider evidence pending request=%s", request_id)
                    if error is None or isinstance(error, Exception):
                        raise stop(
                            "settlement_pending",
                            "先核账该请求，禁止继续派发",
                            scope_key=context.scope_key,
                            decision="wait",
                        ) from settlement_error

        finally:
            _ACTIVITY.reset(activity_token)


def provider_call[Result](
    function: Callable[[], Result],
    *,
    kind: str,
    request: dict[str, Any],
    route: dict[str, Any],
    logical_id: str | None = None,
    cash_bound: dict[str, Any] | None = None,
    on_stop: Callable[[], None] | None = None,
) -> Result:
    """Called INSIDE the actual worker, so late results settle without content writes."""
    with provider_attempt(
        kind=kind, request=request, route=route, logical_id=logical_id, cash_bound=cash_bound,
        on_stop=on_stop,
    ) as attempt:
        attempt.before_send()
        result = function()
        attempt.response = result
        attempt.complete = True
        return result


@dataclass
class ActivityChannel:
    context: CostContext
    operation: str
    step_key: str | None
    channel_id: str = field(default_factory=lambda: uuid4().hex)
    owner_thread: int = field(default_factory=threading.get_ident)
    lock: threading.RLock = field(default_factory=threading.RLock)
    # This lock protects only local state. A writer wait must never prevent the
    # watchdog, business exit, or before_send from observing the committed lease.
    state_lock: threading.RLock = field(default_factory=threading.RLock)
    stop_event: threading.Event = field(default_factory=threading.Event)
    state_changed: threading.Event = field(default_factory=threading.Event)
    error: BaseException | None = None
    failure_published: bool = False
    interrupts: dict[str, Callable[[], None]] = field(default_factory=dict)
    request_id: str | None = None
    started: float = 0.0
    sequence: int = 0
    paused: int = 0
    thread: threading.Thread | None = None
    slice_seconds: float = 15.0
    ended_at: float | None = None
    call_failure: CallFailure | None = field(default_factory=_CALL_FAILURE.get)

    def _retain_stop(self, error: BaseException) -> BaseException:
        """Latch a stop under state_lock before a later send can observe a renewal."""
        if self.error is None:
            self.error = error
        self.stop_event.set()
        self.state_changed.set()
        return self.error

    def _deadline_error(self) -> BaseException | None:
        """Called under state_lock, including at the last transport boundary."""
        if self.error is not None:
            return self.error
        endpoint = self.ended_at if self.ended_at is not None else time.perf_counter()
        if self.request_id is not None and endpoint - self.started >= self.slice_seconds:
            return self._retain_stop(stop(
                "activity_upper_bound",
                "活动片到期；停止派发及提交，保留实际尾段后核账",
                scope_key=self.context.scope_key,
            ))
        return None

    def fail(self, error: BaseException) -> BaseException:
        if isinstance(error, Exception):
            pending = stop(
                "activity_accounting_pending",
                "先核账当前活动片，再重新取得派发许可",
                scope_key=self.context.scope_key,
                decision="wait",
            )
            pending.__cause__ = error
            error = pending
        with self.state_lock:
            retained = self._retain_stop(error)
            interrupts = list(self.interrupts.values()) if not self.failure_published else []
            self.failure_published = True
        if self.call_failure is not None:
            self.call_failure.record(retained)
        # close() can block too. Publish the first stop before cancellation and
        # never hold either in-memory lock through a transport call.
        if interrupts:
            def cancel() -> None:
                for interrupt in interrupts:
                    try:
                        interrupt()
                    except Exception:
                        LOGGER.exception("cost stop transport cancellation failed")

            threading.Thread(target=cancel, name="cost-cancel", daemon=True).start()
        return retained

    def freeze_end(self) -> None:
        # Select and publish E together: a heartbeat sampled after this point
        # must not confirm more than the actual business interval.
        with self.state_lock:
            if self.ended_at is None:
                self.ended_at = time.perf_counter()
            self.state_changed.set()

    def _open(self) -> None:
        next_sequence = self.sequence + 1
        key = f"{self.channel_id}:{next_sequence}"
        request_id, amounts = _admit(
            self.context,
            kind="activity",
            logical_id=self.channel_id,
            key=key,
            request_hash=digest([self.channel_id, next_sequence]),
            amounts={"active_microseconds": int(self.slice_seconds * 1_000_000)},
            route={
                "channel_id": self.channel_id,
                "sequence": next_sequence,
                "operation": self.operation,
                "owner_boot": cost_store.PROCESS_BOOT,
            },
            step_key=self.step_key,
        )
        with self.state_lock:
            self.sequence = next_sequence
            self.request_id = request_id
            self.slice_seconds = amounts["active_microseconds"] / 1_000_000
            self.started = time.perf_counter()
            self.ended_at = None
            self.state_changed.set()
        self._persist_start()

    def _persist_start(self, *, renewal_from: str | None = None) -> None:
        assert self.request_id is not None
        cost_activity.start(
            self.request_id, scope_key=self.context.scope_key, binding=self.context.binding,
            channel_id=self.channel_id, sequence=self.sequence,
            owner_boot=cost_store.PROCESS_BOOT, started=self.started,
            renewal_from=renewal_from,
        )

    def _close(self) -> None:
        self.freeze_end()
        with self.state_lock:
            request_id = self.request_id
            endpoint = self.ended_at
            assert endpoint is not None
            cumulative = max(0, int((endpoint - self.started) * 1_000_000))
        if request_id is not None:
            self._final_heartbeat(request_id, endpoint=endpoint, cumulative=cumulative)
            with self.state_lock:
                self.request_id = None
                self.state_changed.set()

    def _final_heartbeat(
        self, request_id: str, *, endpoint: float, cumulative: int,
        connection: sqlite3.Connection | None = None,
    ) -> None:
        try:
            cost_activity.finish(request_id, started=self.started, ended=endpoint)
        except OSError:
            # A missing/unwritable recovery file must not discard a measured
            # final when SQLite is healthy. Integrity conflicts still stop.
            LOGGER.exception("cost durable activity final unavailable request=%s", request_id)
        cost_store.activity_heartbeat(
            request_id, cumulative=cumulative, final=True, connection=connection,
        )

    def _renew(self) -> None:
        from app.core.cost_pricing import completion_prices_stale
        from app.services.cost_estimation import refresh_completion_plans

        with self.state_lock:
            if self.ended_at is not None or self.paused:
                return
            if self.request_id is None:
                raise stop("activity_closed", "活动通道已关闭", scope_key=self.context.scope_key)
            old_id = self.request_id
            next_sequence = self.sequence + 1
        intent = {
            "old_request_id": old_id,
            "channel_id": self.channel_id,
            "next_sequence": next_sequence,
            "step_key": self.step_key,
            "binding_hash": digest(self.context.binding),
            "owner_boot": cost_store.PROCESS_BOOT,
        }
        event_key = f"activity-renew:{old_id}:{next_sequence}"
        scope_key = self.context.scope_key

        # Reuse unchanged necessary-work facts; refresh stale work/prices outside
        # the writer. Every retry still checks all current account/period versions.
        force_current = False
        for retry in range(2):
            try:
                with self.state_lock:
                    if self.ended_at is not None or self.paused:
                        return
                # The heartbeat runs on a different thread from the business
                # owner, so check this channel directly before expensive work.
                self.check()
                refresh_completion_plans(scope_key, force_current=force_current)
                self.check()
                snapshot = cost_store.plan_snapshot(scope_key)
                self.check()
                with cost_store.transaction("renew_activity") as db:
                    scope = cost_store._scope(db, scope_key)
                    cost_store.binding_valid(db, scope, self.context.binding)
                    prior = db.execute(
                        "SELECT * FROM cost_events WHERE event_key=?", (event_key,)
                    ).fetchone()
                    if prior:
                        payload = json.loads(prior["payload_json"])
                        if (
                            prior["operation"] != "activity_renewal"
                            or prior["target"] != old_id
                            or payload.get("intent") != intent
                        ):
                            raise harness_store.HarnessConflict("activity renewal key reused")
                        receipt = payload["receipt"]
                        new_row = db.execute(
                            "SELECT * FROM cost_requests WHERE request_id=?",
                            (receipt["request_id"],),
                        ).fetchone()
                        if (
                            not new_row
                            or new_row["state"] != "dispatching"
                            or new_row["scope_key"] != scope_key
                            or new_row["logical_id"] != self.channel_id
                            or json.loads(new_row["binding_json"]) != self.context.binding
                        ):
                            raise harness_store.HarnessConflict(
                                "original renewed slice is no longer active; inspect its result"
                            )
                        # The receipt restores the same local channel. It does not
                        # call claim_dispatch again or acquire another send right.
                    else:
                        if cost_store.plan_snapshot(scope_key, connection=db) != snapshot:
                            raise harness_store.HarnessConflict(
                                "activity estimate snapshot changed"
                            )
                        stored_plan = db.execute(
                            "SELECT * FROM cost_completion_plans WHERE scope_key=?", (scope_key,)
                        ).fetchone()
                        plan = json.loads(stored_plan["plan_json"]) if stored_plan else {}
                        if (
                            not scope["plan_valid"]
                            or not stored_plan
                            or stored_plan["payload_hash"] != digest(plan)
                            or plan.get("scope_key") != scope_key
                            or plan.get("work_version") != scope["work_version"]
                            or stored_plan["work_version"] != scope["work_version"]
                            or plan.get("version") != stored_plan["version"]
                            or stored_plan["version"] > scope["plan_version"]
                            or plan.get("policy_version") != cost_store.POLICY_VERSION
                            or completion_prices_stale(db, scope_key)
                        ):
                            raise harness_store.HarnessConflict(
                                "activity necessary-work plan is no longer valid"
                            )
                        # plan_version also advances for live conversions. The
                        # installed estimate remains valid while work is unchanged.
                        steps, basis = plan["steps"], plan["basis"]
                        old = db.execute(
                            "SELECT * FROM cost_requests WHERE request_id=?", (old_id,)
                        ).fetchone()
                        dimension = db.execute(
                            "SELECT * FROM cost_request_dimensions WHERE request_id=? "
                            "AND dimension='active_microseconds'",
                            (old_id,),
                        ).fetchone()
                        if (
                            not old
                            or not dimension
                            or old["kind"] != "activity"
                            or old["scope_key"] != scope_key
                            or old["logical_id"] != self.channel_id
                            or old["state"] != "dispatching"
                            or not old["dispatched_at"]
                            or dimension["status"] != "reserved"
                            or json.loads(old["binding_json"]) != self.context.binding
                        ):
                            raise harness_store.HarnessConflict(
                                "activity slice changed before renewal"
                            )
                        original_accounts = {
                            row[0]
                            for row in db.execute(
                                "SELECT account_id FROM cost_request_accounts WHERE request_id=?",
                                (old_id,),
                            )
                        }
                        with self.state_lock:
                            # Pause/exit may happen while estimation or writer
                            # acquisition is waiting. No new interval is needed.
                            if self.ended_at is not None:
                                return
                            if (error := self._deadline_error()) is not None:
                                raise error
                            boundary = time.perf_counter()
                            started = self.started
                            cumulative = max(
                                dimension["confirmed"],
                                int((boundary - started) * 1_000_000),
                            )
                        # Keep the observed boundary even if COMMIT later blocks
                        # or the next admission rolls back. This is not a final:
                        # the old slice still covers its actual exit on failure.
                        cost_activity.partial(old_id, started=started, ended=boundary)
                        if cumulative > dimension["reserved"]:
                            raise stop(
                                "activity_upper_bound",
                                "活动片已超界；保存实测下界并停止，核账后再恢复",
                                scope_key=scope_key,
                            )
                        final = cost_store.settle_request(
                            old_id,
                            values={"active_microseconds": cumulative},
                            evidence={
                                "monotonic_measurement": True,
                                "dimension_totals": ["active_microseconds"],
                            },
                            event_key=f"activity:{old_id}:final:{cumulative}",
                            expected_version=old["version"],
                            connection=db,
                        )
                        if not final["created"]:
                            raise harness_store.HarnessConflict("old slice was already finalized")

                        # settle_request deliberately invalidates the plan. The
                        # ONLY deltas permitted here are those from our final.
                        after_final = {
                            "work_version": snapshot["work_version"],
                            "plan_version": snapshot["plan_version"] + 1,
                            "plan_valid": False,
                            "accounts": {
                                aid: version + int(aid in original_accounts)
                                for aid, version in snapshot["accounts"].items()
                            },
                        }
                        if cost_store.plan_snapshot(scope_key, connection=db) != after_final:
                            raise harness_store.HarnessConflict(
                                "activity final changed estimate dependencies or current periods"
                            )
                        cost_store.install_completion_plan(
                            scope_key,
                            steps=steps,
                            basis={**basis, "activity_renewal": old_id},
                            expected_work_version=after_final["work_version"],
                            expected_plan_version=after_final["plan_version"],
                            expected_accounts=after_final["accounts"],
                            binding=self.context.binding,
                            connection=db,
                        )
                        installed = {
                            "work_version": after_final["work_version"],
                            "plan_version": after_final["plan_version"] + 1,
                            "plan_valid": True,
                            "accounts": {
                                aid: version + 1 for aid, version in after_final["accounts"].items()
                            },
                        }
                        if cost_store.plan_snapshot(scope_key, connection=db) != installed:
                            raise harness_store.HarnessConflict(
                                "activity plan installation changed periods"
                            )
                        requested = int(self.slice_seconds * 1_000_000)
                        arguments: dict[str, Any] = {
                            "idempotency_key": f"{self.channel_id}:{next_sequence}",
                            "logical_id": self.channel_id,
                            "kind": "activity",
                            "route": {
                                "channel_id": self.channel_id,
                                "sequence": next_sequence,
                                "operation": self.operation,
                                "owner_boot": cost_store.PROCESS_BOOT,
                                "renewal_from": old_id,
                            },
                            "request_hash": digest([self.channel_id, next_sequence]),
                            "binding": self.context.binding,
                            "step_key": self.step_key,
                            "expected_work_version": installed["work_version"],
                            "expected_plan_version": installed["plan_version"],
                            "expected_accounts": installed["accounts"],
                            "connection": db,
                        }
                        decision = cost_store.reserve_request(
                            scope_key, amounts={"active_microseconds": requested}, **arguments
                        )
                        if (
                            decision.decision in {"wait", "deny"}
                            and decision.blockers
                            and all(
                                item.reason_code == "limit_exceeded"
                                and item.dimension == "active_microseconds"
                                for item in decision.blockers
                            )
                        ):
                            short = min(int(item.available or 0) for item in decision.blockers)
                            if 0 < short < requested:
                                decision = cost_store.reserve_request(
                                    scope_key, amounts={"active_microseconds": short}, **arguments
                                )
                        if decision.decision != "allow":
                            # Raising HERE rolls back the old final and the new
                            # plan as well. Returning a decision would commit half.
                            raise CostControlStop(decision)
                        request_id = str(decision.reservation)
                        if not cost_store.claim_dispatch(request_id, connection=db):
                            raise stop(
                                "dispatch_already_claimed",
                                "读取原请求状态；禁止重复领取",
                                scope_key=scope_key,
                            )
                        reserved = db.execute(
                            "SELECT reserved FROM cost_request_dimensions WHERE request_id=? "
                            "AND dimension='active_microseconds'",
                            (request_id,),
                        ).fetchone()[0]
                        receipt = {
                            "request_id": request_id,
                            "sequence": next_sequence,
                            "started": boundary,
                            "reserved_microseconds": reserved,
                            "old_cumulative_microseconds": cumulative,
                        }
                        cost_store._event(
                            db,
                            event_key,
                            old_id,
                            "activity_renewal",
                            {"intent": intent, "receipt": receipt,
                             "policy": ACTIVITY_RENEWAL_POLICY,
                             "estimate_plan_hash": stored_plan["payload_hash"]},
                        )
                # Adoption happens only after COMMIT. Failure retains old_id and
                # old start, so _close records actual elapsed time with no refund.
                with self.state_lock:
                    # lock serializes all durable lease transitions. Even when
                    # E or the first stop was published during COMMIT, adopt this
                    # receipt before finalization; E and the stop stay intact.
                    self.request_id = str(receipt["request_id"])
                    self.sequence = int(receipt["sequence"])
                    self.started = float(receipt["started"])
                    self.slice_seconds = int(receipt["reserved_microseconds"]) / 1_000_000
                    self.state_changed.set()
                self._persist_start(renewal_from=old_id)
                self.check()
                return
            except CostControlStop as error:
                if error.decision.decision != "replan" or retry:
                    raise
                force_current = True
            except harness_store.HarnessOwnerLost as error:
                raise stop("owner_invalid", str(error), scope_key=scope_key) from error
            except (harness_store.HarnessConflict, harness_store.HarnessNotFound) as error:
                if retry:
                    raise stop(
                        "cost_plan_changed", str(error), scope_key=scope_key, decision="replan"
                    ) from error
                # A concurrent channel may already have installed the current
                # necessary-work facts. Reuse that winner after a CAS conflict.
                force_current = False
            except sqlite3.OperationalError as error:
                raise stop(
                    "ledger_busy",
                    "账本暂不可用，先核对活动片后重新取得许可",
                    scope_key=scope_key,
                    decision="wait",
                ) from error

    def _watchdog(self) -> None:
        """Watch the last COMMITTED lease without touching the accounting lock/DB."""
        while not self.stop_event.is_set():
            with self.state_lock:
                error = self._deadline_error()
                active = self.request_id is not None and self.ended_at is None and not self.paused
                remaining = self.started + self.slice_seconds - time.perf_counter()
                wait_seconds = min(0.2, max(0.001, remaining)) if active else 0.2
            if error is not None:
                self.fail(error)
                return
            self.state_changed.wait(wait_seconds)
            self.state_changed.clear()

    def _heartbeat(self) -> None:
        while not self.stop_event.is_set():
            with self.state_lock:
                renew_at = max(0.001, self.slice_seconds / 2)
                remaining = renew_at - (time.perf_counter() - self.started)
                inactive = self.paused or self.request_id is None or self.ended_at is not None
                wait_seconds = 1.0 if inactive else min(1.0, max(0.001, remaining))
            if self.stop_event.wait(wait_seconds):
                return
            with self.lock:
                with self.state_lock:
                    if (self.stop_event.is_set() or self.paused or self.error
                            or self.request_id is None or self.ended_at is not None):
                        continue
                    request_id = self.request_id
                    endpoint = time.perf_counter()
                    elapsed = endpoint - self.started
                try:
                    # Preserve each observed lower bound without waiting for a
                    # SQLite COMMIT every second. The full reservation remains
                    # occupied until atomic renewal or final settlement.
                    sample_started = time.perf_counter()
                    sample_phase = "persist"
                    cost_activity.partial(request_id, started=self.started, ended=endpoint)
                    sampled_at = time.perf_counter()
                    sample_phase = "check"
                    self.check()
                    checked_at = time.perf_counter()
                    sample_phase = "failure_check"
                    if self.call_failure is not None:
                        self.call_failure.check()
                    ready_at = time.perf_counter()
                    if ready_at - sample_started >= 0.5:
                        LOGGER.warning(
                            "cost_activity_sample request=%s elapsed=%.6f "
                            "persist_ms=%.3f check_ms=%.3f failure_ms=%.3f",
                            request_id, elapsed, (sampled_at - sample_started) * 1000,
                            (checked_at - sampled_at) * 1000,
                            (ready_at - checked_at) * 1000,
                        )
                    if elapsed >= renew_at:
                        sample_phase = "renew"
                        self._renew()
                except BaseException as error:
                    self.fail(error)
                    LOGGER.warning(
                        "cost activity stopped request=%s channel=%s phase=%s phase_total_ms=%.3f",
                        self.request_id, self.channel_id, sample_phase,
                        (time.perf_counter() - sample_started) * 1000, exc_info=True,
                    )
                    # Keep the measured lower bound, even when the business
                    # worker is still cancelling. This lock orders it before
                    # the owner's final; E may be frozen without waiting here.
                    with self.state_lock:
                        pending_id = self.request_id
                        endpoint = (self.ended_at if self.ended_at is not None
                                    else time.perf_counter())
                    if pending_id is not None:
                        try:
                            cost_activity.partial(
                                pending_id, started=self.started, ended=endpoint)
                        except Exception:
                            LOGGER.exception("cost stop activity evidence pending")
                    return

    def check(self) -> None:
        with self.state_lock:
            error = self._deadline_error()
        if error is not None:
            raise self.fail(error)


@contextmanager
def _active_work(*, operation: str) -> Iterator[None]:
    if not controlled():
        yield
        return
    check_activity()
    existing = _ACTIVITY.get()
    if existing and existing.context != require_context():
        with suspend_activity():
            token = _ACTIVITY.set(None)
            try:
                with active_work(operation=operation):
                    yield
            finally:
                _ACTIVITY.reset(token)
        return
    if existing and existing.owner_thread == threading.get_ident():
        existing.check()
        yield
        existing.check()
        return
    context = require_context()
    channel = ActivityChannel(context, operation, work_key(context) + ":activity")
    token = _ACTIVITY.set(channel)
    original_error: BaseException | None = None
    try:
        try:
            channel._open()
            channel.thread = threading.Thread(
                target=copy_context().run, args=(channel._heartbeat,),
                name="cost-activity", daemon=True,
            )
            threading.Thread(target=channel._watchdog, name="cost-lease", daemon=True).start()
            channel.thread.start()
        except Exception as error:
            # Admission may already have committed. Persist/threads failing
            # must latch a cost stop, never become an ordinary provider retry.
            channel.freeze_end()
            raise channel.fail(error) from error
        yield
        channel.freeze_end()
        channel.check()
    except BaseException as error:
        original_error = error
        raise
    finally:
        channel.freeze_end()
        channel.stop_event.set()
        channel.state_changed.set()
        try:
            with channel.lock:
                channel._close()
        except BaseException as settlement_error:
            if not isinstance(settlement_error, (Exception, CostControlStop)):
                raise  # Preserve process-exit/interruption control flow.
            cost_store.LOGGER.exception(
                "cost activity final evidence pending request=%s", channel.request_id
            )
            if original_error is None or isinstance(original_error, Exception):
                if isinstance(settlement_error, CostControlStop):
                    raise
                raise stop(
                    "activity_settlement_pending",
                    "先核账该活动片，禁止继续派发",
                    scope_key=context.scope_key,
                    decision="wait",
                ) from settlement_error
        finally:
            _ACTIVITY.reset(token)


@contextmanager
def active_work(
    *, operation: str, on_stop: Callable[[], None] | None = None
) -> Iterator[None]:
    try:
        with _active_work(operation=operation):
            channel = _ACTIVITY.get()
            if channel is None:
                yield
                return
            key = uuid4().hex
            with channel.state_lock:
                if on_stop is not None:
                    channel.interrupts[key] = on_stop
            try:
                channel.check()
                yield
            except CostControlStop as error:
                failure = _CALL_FAILURE.get()
                if failure is not None:
                    failure.record(error)
                raise
            except Exception:
                # A failed renewal/owner guard cannot turn into a recoverable
                # transport exception and trigger another provider attempt.
                channel.check()
                raise
            finally:
                with channel.state_lock:
                    channel.interrupts.pop(key, None)
    except CostControlStop as error:
        failure = _CALL_FAILURE.get()
        if failure is not None:
            failure.record(error)
        raise


@contextmanager
def terminal_activity() -> Iterator[Callable[[sqlite3.Connection], None]]:
    """Freeze final business activity in its content transaction, before its receipt.

    Acquire the channel before SQLite, as heartbeat does. Keep the frozen evidence
    until _close replays it after COMMIT: rollback must not erase real local work,
    and a crash must leave either the committed final or the original unknown tail.
    """
    channel = _ACTIVITY.get()
    if channel is None or channel.owner_thread != threading.get_ident():
        raise RuntimeError("terminal activity requires this thread's active channel")
    with channel.lock:
        channel.check()

        def finalize(db: sqlite3.Connection) -> None:
            channel.freeze_end()
            channel.check()
            with channel.state_lock:
                if channel.request_id is None:
                    raise RuntimeError("terminal activity slice is already closed")
                assert channel.ended_at is not None
                request_id = channel.request_id
                endpoint = channel.ended_at
                cumulative = max(0, int((channel.ended_at - channel.started) * 1_000_000))
            channel._final_heartbeat(
                request_id, endpoint=endpoint, cumulative=cumulative, connection=db,
            )

        yield finalize


@contextmanager
def suspend_activity() -> Iterator[None]:
    """Parent waits are free; copied contexts on other threads always fork channels."""
    channel = _ACTIVITY.get()
    if channel is None or channel.owner_thread != threading.get_ident():
        yield
        return
    channel.check()
    with channel.state_lock:
        channel.paused += 1
        first = channel.paused == 1
        if first:
            channel.freeze_end()
    with channel.lock:
        try:
            if first:
                channel._close()
        except BaseException as error:
            with channel.state_lock:
                channel.paused -= 1
            _accounting_stop(channel, error)
    resume = False
    try:
        yield
        resume = True
    except Exception:
        resume = True  # recoverable transport errors may be caught by the caller
        raise
    finally:
        with channel.lock:
            with channel.state_lock:
                channel.paused -= 1
                reopen = channel.paused == 0 and resume
            if reopen:
                channel.check()
                try:
                    channel._open()
                except BaseException as error:
                    _accounting_stop(channel, error)


def _accounting_stop(channel: ActivityChannel, error: BaseException) -> None:
    """Retain a failed pause/resume so ordinary tool error handling cannot continue."""
    channel.fail(error)
    channel.check()


@contextmanager
def _dispatch_guard() -> Iterator[None]:
    channel = _ACTIVITY.get()
    if channel is None or channel.owner_thread != threading.get_ident():
        with _failure_guard():
            yield
        return
    channel.check()
    with channel.state_lock:
        error = channel._deadline_error()
        if error is None:
            with _failure_guard():
                yield
            return
    raise channel.fail(error)


@contextmanager
def _failure_guard() -> Iterator[None]:
    failure = _CALL_FAILURE.get()
    if failure is None:
        yield
        return
    with failure.lock:
        if failure.error is not None:
            raise failure.error
        try:
            yield
        except CostControlStop as error:
            # The terminal admission decision and transport entry share this
            # lock. Publish before activity cleanup can wait on the writer.
            failure.error = error
            raise


def check_activity() -> None:
    channel = _ACTIVITY.get()
    if channel and channel.owner_thread == threading.get_ident():
        channel.check()
    failure = _CALL_FAILURE.get()
    # The final failure read needs no dispatch linearization. An expired channel
    # can publish under failure.lock; dispatch guards must never perform DB work.
    if failure is not None and failure.error is not None:
        raise failure.error


def require_content_owner(*, connection: sqlite3.Connection | None = None) -> None:
    """Guard the actual content transaction; provider settlement stays owner independent."""
    if not controlled():
        return
    check_activity()
    context = require_context()
    try:
        if connection is None:
            with cost_store.transaction("content_owner") as db:
                require_content_owner(connection=db)
            return
        if not connection.in_transaction:
            raise harness_store.HarnessValidationError("content write requires a transaction")
        scope = cost_store._scope(connection, context.scope_key)
        cost_store.binding_valid(connection, scope, context.binding)
    except harness_store.HarnessOwnerLost as error:
        raise stop(
            "owner_invalid", "当前操作已停止，结果不能再提交", scope_key=context.scope_key
        ) from error
