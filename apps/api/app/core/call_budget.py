"""备课父预算:作者与审查共享持久账本,逻辑调用与传输尝试分别预占。"""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.core.artifacts import atomic_json, course_path, file_hash
from app.core.config import settings
from app.core.harness_resources import COST_CONTROL, cost_control_enabled
from app.core.trace import digest, update_run


class BudgetExceeded(RuntimeError):
    pass


RESEARCH_FORMAT_POLICY = "research-format-repair-v1"


_CURRENT: ContextVar[CallBudget | None] = ContextVar("prep_call_budget", default=None)
_STAGE: ContextVar[str] = ContextVar("prep_call_stage", default="author")
_FINAL: ContextVar[bool] = ContextVar("prep_final_budget", default=False)
_RESERVE: ContextVar[dict[str, int] | None] = ContextVar("prep_protected_budget", default=None)

# H3 统一父账本。CallBudget 上面的旧字段和 100/112 等限制属于 Prep 局部
# 策略，不能拿来冒充全链上限；统一账本故意不设置 logical/attempt/token ceiling，
# 只记录可供后续 Eval 校准的事实。
_HARNESS: ContextVar[HarnessContext | None] = ContextVar("harness_budget_context", default=None)
_TOOL_LOGICAL: ContextVar[str | None] = ContextVar("harness_tool_logical", default=None)
_TOOL_ATTEMPTS: ContextVar[int] = ContextVar("harness_tool_attempts", default=0)
_ACTIVE_ATTEMPT: ContextVar[tuple[HarnessLedger, float] | None] = ContextVar(
    "harness_active_attempt_deadline", default=None
)
_ACTIVE_PHASE: ContextVar[tuple[HarnessLedger, str] | None] = ContextVar(
    "harness_active_phase", default=None
)
_USAGE_KEYS = (
    "input_tokens", "output_tokens", "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


def _usage_from(value: Any) -> dict[str, int | None]:
    source = value if isinstance(value, dict) else getattr(value, "usage", value)
    return {
        key: (int(item) if type(item) is int and item >= 0 else None)
        for key in _USAGE_KEYS
        for item in [source.get(key) if isinstance(source, dict) else getattr(source, key, None)]
    }


def model_usage_complete(value: Any) -> bool:
    """Use the ledger's exact non-negative integer usage completeness rule."""
    return all(type(count) is int for count in _usage_from(value).values())


def _request_summary(request: dict[str, Any]) -> dict[str, Any]:
    """Persist request metadata without prompts, tool arguments, or credentials."""
    summary: dict[str, Any] = {}
    for key in ("model", "max_tokens", "stream", "collect_stream"):
        value = request.get(key)
        if isinstance(value, (str, int, bool)):
            summary[key] = value
    summary["request_bytes"] = len(
        json.dumps(request, ensure_ascii=False, default=str).encode("utf-8")
    )
    if type(request.get("max_tokens")) is int and request["max_tokens"] >= 0:
        summary["reserved_usage"] = {
            "input_bytes_estimate": summary["request_bytes"],
            "output_tokens": request["max_tokens"],
        }
    summary["request_hash"] = digest(request)
    return summary


def _execution_metadata(ledger: HarnessLedger) -> dict[str, Any] | None:
    context = _HARNESS.get()
    if context is None or context.ledger is not ledger or context.identity is None:
        return None
    return context.identity.safe_record()


class HarnessLedger:
    """Process-safe-enough append ledger for one unified Task/BudgetRun.

    The H3 ledger is deliberately file-backed and opt-in.  H5 will bind the
    context to the Harness SQLite entities; until then tests and offline
    callers can use a temporary path without touching the formal database.
    """

    def __init__(
        self,
        path: Path,
        *,
        task_id: str,
        budget_run_id: str,
        revision_id: str | None = None,
        work_item_id: str | None = None,
        active_time_limit_seconds: int = 2700,
    ) -> None:
        if active_time_limit_seconds <= 0:
            raise ValueError("active_time_limit_seconds must be positive")
        self.path = path
        self.lock = threading.RLock()
        self._settled = threading.Condition(self.lock)
        # Only calls actually admitted by this live ledger may be waited for.
        # A started entry loaded from disk is unresolved, not a live promise.
        self._inflight: dict[str, float] = {}
        self.fingerprint = file_hash(path)
        if path.exists():
            value = json.loads(path.read_bytes())
            if not isinstance(value, dict) or value.get("schema_version") != 1:
                raise ValueError("统一 Harness 账本损坏,拒绝重置")
            self.data = value
            self._validate()
            identities = self.data.get("identity")
            if not isinstance(identities, dict) or identities.get("task_id") != task_id \
                    or identities.get("budget_run_id") != budget_run_id:
                raise ValueError("统一账本身份与 Task/BudgetRun 不匹配")
        else:
            self.data = {
                "schema_version": 1,
                "identity": {
                    "task_id": task_id,
                    "budget_run_id": budget_run_id,
                    "revision_id": revision_id,
                    "work_item_id": work_item_id,
                },
                "active_time_limit_seconds": active_time_limit_seconds,
                "active_time_seconds": 0.0,
                "logical_calls": [],
                "attempts": [],
                "tool_actions": [],
                "phase_spans": [],
                "usage_complete": True,
                "status": "active",
            }
            from app.core.harness_resources import resource_policy

            resources = resource_policy()
            if resources is not None:
                self.data["resource_policy"] = resources

    def _validate(self) -> None:
        data = self.data
        if (
            type(data.get("active_time_limit_seconds")) is not int
            or data["active_time_limit_seconds"] <= 0
            or type(data.get("active_time_seconds")) not in (int, float)
            or data["active_time_seconds"] < 0
            or not isinstance(data.get("logical_calls"), list)
            or not isinstance(data.get("attempts"), list)
            or not isinstance(data.get("tool_actions"), list)
            or not isinstance(data.get("phase_spans"), list)
            or type(data.get("usage_complete")) is not bool
            or data.get("status") not in {"active", "exhausted", "closed"}
        ):
            raise ValueError("统一 Harness 账本字段损坏")
        logical_ids = [item.get("id") for item in data["logical_calls"]]
        attempt_ids = [item.get("id") for item in data["attempts"]]
        if (any(not isinstance(value, str) for value in logical_ids + attempt_ids)
                or len(set(logical_ids)) != len(logical_ids)
                or len(set(attempt_ids)) != len(attempt_ids)
                or any(item.get("logical_call_id") not in set(logical_ids)
                       for item in data["attempts"])):
            raise ValueError("统一 Harness 账本身份或归属损坏")

    def save(self) -> None:
        from app.core import cost_legacy

        atomic_json(self.path, self.data, expected_hash=self.fingerprint,
                    before_commit=lambda: cost_legacy.assert_legacy_ledger_writable(
                        self.path, self.data["identity"]["task_id"],
                        self.data["identity"]["budget_run_id"]))
        self.fingerprint = file_hash(self.path)
        update_run(
            harness_task_id=self.data["identity"]["task_id"],
            harness_budget_run_id=self.data["identity"]["budget_run_id"],
            harness_logical_calls=len(self.data["logical_calls"]),
            harness_attempts=len(self.data["attempts"]),
            harness_active_time_seconds=self.data["active_time_seconds"],
            harness_usage_complete=self.data["usage_complete"],
        )

    def remaining_seconds(self) -> float:
        if cost_control_enabled():
            return float(COST_CONTROL["single_action_seconds"])
        with self.lock:
            pending_reservations = sum(
                float(item.get("reserved_active_seconds") or 0)
                for item in self.data["attempts"] if item.get("status") == "started"
            )
            pending_reservations += sum(
                float(item.get("reserved_active_seconds") or 0)
                for item in self.data["tool_actions"] if item.get("status") == "started"
            )
            return max(
                0.0,
                float(self.data["active_time_limit_seconds"])
                - float(self.data["active_time_seconds"])
                - pending_reservations,
            )

    def _refresh_status(self) -> None:
        if self.data["status"] != "closed":
            self.data["status"] = (
                "exhausted" if not cost_control_enabled() and self.data["active_time_seconds"]
                >= self.data["active_time_limit_seconds"] else "active"
            )

    def wait_for_capacity(self, *, deadline: float | None = None) -> None:
        """Wait only for known live reservations; never retry a provider request."""
        from app.core.deadline import DeadlineExceeded
        from app.core.job_progress import ensure_job_active

        if cost_control_enabled():
            ensure_job_active()
            if self.data["status"] == "closed":
                raise BudgetExceeded("统一 Harness 账本已关闭")
            return
        with self._settled:
            active = _ACTIVE_ATTEMPT.get()
            if active is not None and active[0] is self:
                deadline = active[1] if deadline is None else min(deadline, active[1])
            while True:
                ensure_job_active()
                now = time.perf_counter()
                if deadline is not None and now >= deadline:
                    raise DeadlineExceeded("等待在途预占结算时工作期限已到")
                if self.data["status"] == "closed":
                    raise BudgetExceeded("统一 Harness 账本已关闭")
                if self.remaining_seconds() > 0:
                    return
                self._refresh_status()
                if self.data["status"] == "exhausted":
                    self.save()
                    raise BudgetExceeded("统一 Harness 活动时间已耗尽,停止新增请求")
                pending = [entry for name in ("attempts", "tool_actions")
                           for entry in self.data[name] if entry.get("status") == "started"
                           and entry.get("reserved_active_seconds", 0) > 0]
                if (not pending or any(self._inflight.get(entry.get("id", ""), 0) <= now
                                       for entry in pending)):
                    raise BudgetExceeded("统一 Harness 预占尚未结算,不能推断可用预算")
                self._settled.wait(timeout=min(0.25, max(0.0, deadline - now))
                                   if deadline is not None else 0.25)

    def settle_released_reservations(self, *, expected_hash: str, reason: str) -> None:
        """Audit an old exhausted flag only when all prior requests are accounted."""
        with self.lock:
            if (self.fingerprint != expected_hash or file_hash(self.path) != expected_hash
                    or not reason.strip() or self.data["status"] != "exhausted"
                    or self.remaining_seconds() <= 0
                    or not self.data["usage_complete"]
                    or any(item.get("status") == "started"
                           for name in ("attempts", "tool_actions") for item in self.data[name])
                    or any(not item.get("usage_complete") for item in self.data["attempts"])):
                raise ValueError("旧预占释放结算证据不足或账本已变化")
            self.data.setdefault("settlements", []).append({
                "kind": "released_reservations", "previous_hash": expected_hash,
                "previous_status": self.data["status"], "reason": reason,
                "active_time_seconds": self.data["active_time_seconds"],
                "remaining_seconds": self.remaining_seconds(), "at": time.time(),
            })
            self._refresh_status()
            self.save()

    def logical(
        self, *, stage: str, operation: str = "model",
        metadata: dict[str, Any] | None = None,
    ) -> str:
        with self.lock:
            self.wait_for_capacity()
            identity = uuid4().hex
            entry = {
                "id": identity, "stage": stage, "operation": operation,
                "metadata": metadata or {}, "started_at": time.time(), "pid": os.getpid(),
            }
            execution = _execution_metadata(self)
            if execution is not None:
                entry["execution"] = execution
            active_phase = _ACTIVE_PHASE.get()
            if active_phase is not None and active_phase[0] is self:
                entry["parent_logical_call_id"] = active_phase[1]
            self.data["logical_calls"].append(entry)
            self.save()
            return identity

    def attempt(
        self,
        logical_id: str,
        request: dict[str, Any],
        *,
        kind: str = "model",
        reserved_active_seconds: float | None = None,
        deadline: float | None = None,
    ) -> str:
        with self.lock:
            if not any(item.get("id") == logical_id for item in self.data["logical_calls"]):
                raise ValueError("unknown unified logical call")
            resources = self.data.get("resource_policy")
            if (not cost_control_enabled() and kind == "model" and resources is not None
                    and sum(row.get("kind") == "model" for row in self.data["attempts"])
                    >= resources["model_attempts"]):
                raise BudgetExceeded("统一 Harness 模型请求次数已到资源政策上限")
            self.wait_for_capacity(deadline=deadline)
            remaining = self.remaining_seconds()
            reservation = max(0.0, min(remaining, reserved_active_seconds
                                      if reserved_active_seconds is not None else remaining))
            identity = uuid4().hex
            entry = {
                "id": identity, "logical_call_id": logical_id, "kind": kind,
                "request": _request_summary(request), "status": "started",
                "started_at": time.time(), "pid": os.getpid(),
                "reserved_active_seconds": reservation,
                "active_time_seconds": None, "usage": None, "usage_complete": False,
            }
            execution = _execution_metadata(self)
            if execution is not None:
                entry["execution"] = execution
            phase = _ACTIVE_PHASE.get()
            if phase is not None and phase[0] is self:
                entry["parent_phase_id"] = phase[1]
            self.data["attempts"].append(entry)
            self.data["usage_complete"] = False
            self.save()
            self._inflight[identity] = time.perf_counter() + reservation
            return identity

    def finish(
        self,
        attempt_id: str,
        *,
        response: Any = None,
        error: BaseException | None = None,
        active_time_seconds: float | None = None,
        status: str | None = None,
    ) -> None:
        with self.lock:
            item = next(
                (entry for entry in self.data["attempts"] if entry["id"] == attempt_id),
                None,
            )
            if item is None:
                raise ValueError("unknown unified attempt")
            if item["status"] != "started":
                raise ValueError("unified attempt already settled")
            elapsed = (time.time() - float(item["started_at"])
                       if active_time_seconds is None else active_time_seconds)
            if elapsed < 0:
                raise ValueError("active_time_seconds cannot be negative")
            usage = _usage_from(error if error is not None else response)
            complete = bool(getattr(error, "usage_complete", False)) if error else (
                True if item.get("kind") in {"tool", "tool_http", "phase"}
                else model_usage_complete(response)
            )
            item.update(
                status=status or ("failed" if error else "finished"),
                ended_at=time.time(), active_time_seconds=elapsed,
                usage=usage, usage_complete=complete,
                error_type=type(error).__name__ if error else None,
            )
            self.data["active_time_seconds"] = round(
                float(self.data["active_time_seconds"]) + elapsed, 6
            )
            self.data["usage_complete"] = all(
                bool(entry.get("usage_complete")) for entry in self.data["attempts"]
            )
            self._inflight.pop(attempt_id, None)
            self._refresh_status()
            self.save()
            self._settled.notify_all()

    def tool_action(
        self, name: str, *, stage: str, request: dict[str, Any] | None = None,
        result: Any = None, error: BaseException | None = None,
        active_time_seconds: float | None = None,
    ) -> str:
        """Record a completed non-LLM tool action as logical+attempt."""
        logical_id = self.logical(stage=stage, operation="tool", metadata={"name": name})
        attempt_id = self.attempt(logical_id, request or {}, kind="tool")
        self.finish(attempt_id, response=result, error=error,
                    active_time_seconds=active_time_seconds)
        with self.lock:
            self.data["tool_actions"].append({
                "name": name, "logical_call_id": logical_id, "attempt_id": attempt_id,
            })
            self.save()
        return attempt_id

    def finish_tool_action(
        self,
        *,
        name: str,
        logical_id: str,
        started: float,
        status: str,
        error_type: str | None = None,
    ) -> None:
        elapsed = max(0.0, time.perf_counter() - started)
        with self.lock:
            attempts = [
                item for item in self.data["attempts"]
                if item.get("logical_call_id") == logical_id
            ]
            covered = sum(float(item.get("active_time_seconds") or 0) for item in attempts)
            unassigned = max(0.0, elapsed - covered)
            action = next(
                (item for item in self.data["tool_actions"]
                 if item.get("logical_call_id") == logical_id
                 and item.get("status") == "started"),
                None,
            )
            if action is None:
                raise ValueError("tool action was not reserved before execution")
            action.update(
                attempt_ids=[item["id"] for item in attempts],
                status=status,
                error_type=error_type,
                active_time_seconds=elapsed,
                unassigned_active_time_seconds=unassigned,
            )
            self.data["active_time_seconds"] = round(
                float(self.data["active_time_seconds"]) + unassigned, 6
            )
            self._refresh_status()
            self.save()
            self._settled.notify_all()

    def start_tool_action(
        self,
        *,
        name: str,
        logical_id: str,
        reserved_active_seconds: float,
    ) -> None:
        with self.lock:
            self.wait_for_capacity()
            remaining = self.remaining_seconds()
            self.data["tool_actions"].append({
                "name": name,
                "logical_call_id": logical_id,
                "attempt_ids": [],
                "status": "started",
                "reserved_active_seconds": max(
                    0.0, min(remaining, reserved_active_seconds)
                ),
            })
            self.save()

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return copy.deepcopy(self.data)

    def attempt_reservation(self, attempt_id: str) -> float:
        with self.lock:
            item = next(
                (entry for entry in self.data["attempts"] if entry["id"] == attempt_id),
                None,
            )
            if item is None:
                raise ValueError("unknown unified attempt")
            return float(item["reserved_active_seconds"])

    def finish_phase_span(
        self,
        *,
        logical_id: str,
        stage: str,
        operation: str,
        started: float,
        status: str,
        error_type: str | None = None,
    ) -> None:
        elapsed = max(0.0, time.perf_counter() - started)
        with self.lock:
            children: set[str] = {logical_id}
            changed = True
            while changed:
                changed = False
                for item in self.data["logical_calls"]:
                    if (item.get("parent_logical_call_id") in children
                            and item["id"] not in children):
                        children.add(item["id"])
                        changed = True
            covered = sum(
                float(item.get("active_time_seconds") or 0)
                for item in self.data["attempts"]
                if (item.get("parent_phase_id") in children
                    if item.get("parent_phase_id") else item.get("logical_call_id") in children)
            )
            covered += sum(
                float(item.get("unassigned_active_time_seconds") or 0)
                for item in self.data["tool_actions"]
                if item.get("logical_call_id") in children
            )
            covered += sum(
                float(item.get("unassigned_active_time_seconds") or 0)
                for item in self.data["phase_spans"]
                if item.get("logical_call_id") in children
            )
            unassigned = max(0.0, elapsed - covered)
            self.data["phase_spans"].append({
                "logical_call_id": logical_id,
                "stage": stage,
                "operation": operation,
                "status": status,
                "error_type": error_type,
                "active_time_seconds": elapsed,
                "unassigned_active_time_seconds": unassigned,
            })
            self.data["active_time_seconds"] = round(
                float(self.data["active_time_seconds"]) + unassigned, 6
            )
            self._refresh_status()
            self.save()
            self._settled.notify_all()


@dataclass(frozen=True)
class HarnessContext:
    ledger: HarnessLedger
    identity: HarnessExecutionIdentity | None = None
    prep_review_policy: str | None = None
    model_policy: dict[str, Any] | None = None

    @property
    def deadline(self) -> float:
        active = _ACTIVE_ATTEMPT.get()
        if active is not None and active[0] is self.ledger:
            return active[1]
        return time.perf_counter() + self.ledger.remaining_seconds()

    def remaining_seconds(self) -> float:
        active = _ACTIVE_ATTEMPT.get()
        if active is not None and active[0] is self.ledger:
            return max(0.0, active[1] - time.perf_counter())
        return self.ledger.remaining_seconds()


@contextmanager
def active_attempt_deadline(ledger: HarnessLedger, reserved_seconds: float) -> Iterator[float]:
    deadline = time.perf_counter() + max(0.0, reserved_seconds)
    token = _ACTIVE_ATTEMPT.set((ledger, deadline))
    try:
        yield deadline
    finally:
        _ACTIVE_ATTEMPT.reset(token)


def current_harness_context() -> HarnessContext | None:
    return _HARNESS.get()


@dataclass(frozen=True)
class HarnessExecutionIdentity:
    """Deterministic worker identity attached to shared calls and tool actions."""

    task_id: str
    revision_id: str
    work_item_id: str
    budget_run_id: str
    attempt_id: str
    owner_epoch: int
    action_id: int | None = None
    trace_run_id: str | None = None
    recovery_plan_hash: str | None = None
    resource_policy_hash: str | None = None
    cost_policy_handoff_hash: str | None = None

    def __post_init__(self) -> None:
        for value, label in (
            (self.task_id, "task_id"),
            (self.revision_id, "revision_id"),
            (self.work_item_id, "work_item_id"),
            (self.budget_run_id, "budget_run_id"),
            (self.attempt_id, "attempt_id"),
        ):
            if not value.strip():
                raise ValueError(f"Harness execution {label} must not be empty")
        if self.owner_epoch < 1:
            raise ValueError("Harness execution owner_epoch must be positive")
        if self.action_id is not None and self.action_id < 1:
            raise ValueError("Harness execution action_id must be positive")
        if self.recovery_plan_hash is not None and not re.fullmatch(
            r"[0-9a-f]{64}", self.recovery_plan_hash
        ):
            raise ValueError("Harness recovery_plan_hash must be a lowercase SHA-256 digest")

        for binding_hash in (self.resource_policy_hash, self.cost_policy_handoff_hash):
            if binding_hash is not None and not re.fullmatch(r"[0-9a-f]{64}", binding_hash):
                raise ValueError("resource policy binding requires SHA-256 digests")

    def safe_record(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "revision_id": self.revision_id,
            "work_item_id": self.work_item_id,
            "budget_run_id": self.budget_run_id,
            "worker_attempt_id": self.attempt_id,
            "owner_epoch": self.owner_epoch,
            "action_id": self.action_id,
            "trace_run_id": self.trace_run_id,
            "recovery_plan_hash": self.recovery_plan_hash,
            "resource_policy_hash": self.resource_policy_hash,
            "cost_policy_handoff_hash": self.cost_policy_handoff_hash,
        }


@contextmanager
def harness_budget_context(
    ledger: HarnessLedger,
    *,
    identity: HarnessExecutionIdentity | None = None,
    prep_review_policy: str | None = None,
    model_policy: dict[str, Any] | None = None,
) -> Iterator[HarnessContext]:
    if identity is not None and (
        identity.task_id != ledger.data["identity"]["task_id"]
        or identity.budget_run_id != ledger.data["identity"]["budget_run_id"]
    ):
        raise ValueError("运行身份与共享账本 Task/BudgetRun 不匹配")
    if prep_review_policy not in (None, PREP_REVIEW_RETRY_POLICY):
        raise ValueError("未知Revision Prep审查政策")
    context = HarnessContext(ledger, identity, prep_review_policy, model_policy)
    token = _HARNESS.set(context)
    try:
        yield context
    finally:
        _HARNESS.reset(token)


@contextmanager
def active_span(*, stage: str = "runtime", operation: str = "phase") -> Iterator[None]:
    """Charge phase time not already accounted by nested model/tool attempts."""
    if cost_control_enabled():
        from app.core.cost_runtime import active_work

        with active_work(operation=stage + ":" + operation):
            yield
        return
    context = current_harness_context()
    if context is None:
        yield
        return
    logical_id = context.ledger.logical(stage=stage, operation=operation)
    started = time.perf_counter()
    phase_token = _ACTIVE_PHASE.set((context.ledger, logical_id))
    deadline = time.perf_counter() + context.ledger.remaining_seconds()
    active_token = _ACTIVE_ATTEMPT.set((context.ledger, deadline))
    try:
        yield
    except BaseException as error:
        context.ledger.finish_phase_span(
            logical_id=logical_id,
            stage=stage,
            operation=operation,
            started=started,
            status="failed",
            error_type=type(error).__name__,
        )
        raise
    else:
        context.ledger.finish_phase_span(
            logical_id=logical_id,
            stage=stage,
            operation=operation,
            started=started,
            status="finished",
        )
        if context.remaining_seconds() <= 0:
            from app.core.deadline import DeadlineExceeded

            raise DeadlineExceeded("阶段执行超过统一 Harness Deadline") from None
    finally:
        _ACTIVE_ATTEMPT.reset(active_token)
        _ACTIVE_PHASE.reset(phase_token)


@contextmanager
def observed_tool(
    name: str,
    *,
    stage: str = "tool",
    request: dict[str, Any] | None = None,
) -> Iterator[None]:
    """Give a synchronous tool one logical call and one request attempt."""
    if cost_control_enabled():
        from app.core.cost_runtime import active_work

        with active_work(operation=stage + ":" + name):
            yield
        return
    context = current_harness_context()
    if context is None:
        yield
        return
    logical_id = context.ledger.logical(stage=stage, operation="tool",
                                        metadata={"name": name})
    started = time.perf_counter()
    context.ledger.start_tool_action(
        name=name,
        logical_id=logical_id,
        reserved_active_seconds=0.0,
    )
    logical_token = _TOOL_LOGICAL.set(logical_id)
    attempts_token = _TOOL_ATTEMPTS.set(0)
    try:
        yield
    except BaseException as error:
        if _TOOL_ATTEMPTS.get() == 0:
            attempt_id = context.ledger.attempt(
                logical_id, request or {}, kind="tool",
                reserved_active_seconds=context.remaining_seconds(),
            )
            context.ledger.finish(
                attempt_id, error=error,
                active_time_seconds=max(0.0, time.perf_counter() - started),
            )
        context.ledger.finish_tool_action(
            name=name,
            logical_id=logical_id,
            started=started,
            status="failed",
            error_type=type(error).__name__,
        )
        raise
    else:
        if _TOOL_ATTEMPTS.get() == 0:
            attempt_id = context.ledger.attempt(
                logical_id, request or {}, kind="tool",
                reserved_active_seconds=context.remaining_seconds(),
            )
            context.ledger.finish(
                attempt_id,
                active_time_seconds=max(0.0, time.perf_counter() - started),
            )
        context.ledger.finish_tool_action(
            name=name,
            logical_id=logical_id,
            started=started,
            status="finished",
        )
        if context.remaining_seconds() <= 0:
            from app.core.deadline import DeadlineExceeded

            raise DeadlineExceeded("工具执行超过统一 Harness Deadline") from None
    finally:
        _TOOL_ATTEMPTS.reset(attempts_token)
        _TOOL_LOGICAL.reset(logical_token)


def run_tool_attempt[Result](
    function: Callable[[], Result], *, request: dict[str, Any] | None = None,
    route: dict[str, Any] | None = None,
    reserved_active_seconds: float | None = None,
) -> Result:
    """Run one concrete tool request against the shared cumulative deadline."""
    from app.core.cost_runtime import controlled, provider_call
    from app.core.deadline import call_before_deadline

    def dispatch() -> Result:
        return provider_call(function, kind="tool", request=request or {},
            route=route or {"provider": "tool"})

    perform = dispatch if controlled() else function
    context = current_harness_context()
    logical_id = _TOOL_LOGICAL.get()
    if cost_control_enabled() or (controlled() and (context is None or logical_id is None)):
        return call_before_deadline(perform, None)
    if context is None or logical_id is None:
        return perform()
    attempt_id = context.ledger.attempt(
        logical_id,
        request or {},
        kind="tool_http",
        reserved_active_seconds=(
            context.remaining_seconds() if reserved_active_seconds is None
            else reserved_active_seconds
        ),
    )
    _TOOL_ATTEMPTS.set(_TOOL_ATTEMPTS.get() + 1)
    started = time.perf_counter()
    reservation = context.ledger.attempt_reservation(attempt_id)
    active_token = _ACTIVE_ATTEMPT.set(
        (context.ledger, time.perf_counter() + float(reservation))
    )
    try:
        result = call_before_deadline(perform, context.deadline)
    except BaseException as error:
        context.ledger.finish(
            attempt_id, error=error,
            active_time_seconds=max(0.0, time.perf_counter() - started),
        )
        raise
    else:
        context.ledger.finish(
            attempt_id, active_time_seconds=max(0.0, time.perf_counter() - started)
        )
        return result
    finally:
        _ACTIVE_ATTEMPT.reset(active_token)


def run_tool_action[Result](
    name: str,
    function: Callable[[], Result],
    *,
    stage: str,
) -> Result:
    """Execute a local tool action under the shared deadline without inventing HTTP usage."""
    if cost_control_enabled():
        from app.core.cost_runtime import active_work
        from app.core.deadline import call_before_deadline

        def execute() -> Result:
            with active_work(operation=stage + ":" + name):
                return function()

        return call_before_deadline(execute, None)
    context = current_harness_context()
    if context is None:
        return function()
    logical_id = context.ledger.logical(
        stage=stage, operation="tool", metadata={"name": name}
    )
    started = time.perf_counter()
    reserved = context.remaining_seconds()
    context.ledger.start_tool_action(
        name=name,
        logical_id=logical_id,
        reserved_active_seconds=reserved,
    )
    active_token = _ACTIVE_ATTEMPT.set(
        (context.ledger, time.perf_counter() + reserved)
    )
    from app.core.deadline import DeadlineExceeded, call_before_deadline

    try:
        result = call_before_deadline(function, context.deadline)
    except BaseException as error:
        context.ledger.finish_tool_action(
            name=name,
            logical_id=logical_id,
            started=started,
            status="failed",
            error_type=type(error).__name__,
        )
        raise
    else:
        context.ledger.finish_tool_action(
            name=name,
            logical_id=logical_id,
            started=started,
            status="finished",
        )
        if context.remaining_seconds() <= 0:
            raise DeadlineExceeded("工具执行超过统一 Harness Deadline") from None
        return result
    finally:
        _ACTIVE_ATTEMPT.reset(active_token)


_PREP_LOCAL_POLICY = "harness-prep-local-v1"
PREP_REVIEW_RETRY_POLICY = "prep-review-retries-v2"


def _prep_local_scope(scope: tuple[str, str] | None) -> dict[str, str] | None:
    if scope is None:
        return None
    if any(not value.strip() for value in scope):
        raise ValueError("Prep 局部预算 Task/Revision 不得为空")
    return {"policy": _PREP_LOCAL_POLICY, "task_id": scope[0], "revision_id": scope[1]}


def prep_local_budget_path(scope: tuple[str, str]) -> Path:
    return settings.data_dir / "research/budgets/harness" / (
        f"prep-{digest(_prep_local_scope(scope))}.json")


def model_request_units(request: dict[str, Any]) -> int:
    return len(json.dumps(request, ensure_ascii=False, default=str).encode()) + int(
        request.get("max_tokens", 0))


class CallBudget:
    def __init__(self, path: Path, binding: dict[str, Any] | None = None, *,
                 harness_scope: tuple[str, str] | None = None,
                 review_policy: str | None = None) -> None:
        self.path, self.binding = path, binding
        self._harness_scope = harness_scope
        scope = _prep_local_scope(harness_scope)
        self.lock = threading.RLock()
        self.fingerprint = "missing"
        self.data: dict[str, Any] = {
            "schema_version": 1, "root_run": uuid4().hex,
            "limits": {"logical_calls": 100, "attempts": 112, "token_units": 4_000_000,
                       "final_calls": 12, "final_attempts": 16, "final_token_units": 400_000,
                       "review_retries": 3},
            "logical_calls": [], "attempts": [], "review_retries": 0,
            "usage_complete": True,
        }
        if scope is not None:
            self.data["harness_scope"] = scope
            from app.core.harness_resources import resource_policy

            resources = resource_policy()
            if resources is not None:
                self.data["resource_policy"] = resources
                if not cost_control_enabled():
                    self.data["limits"].update(
                        logical_calls=resources["prep_logical_calls"],
                        attempts=resources["prep_attempts"],
                        token_units=resources["prep_token_units"],
                    )
        if review_policy is not None:
            if review_policy != PREP_REVIEW_RETRY_POLICY:
                raise ValueError("未知Prep审查补试政策")
            self.data.update(review_retry_policy=review_policy,
                             format_retries=0, format_retries_nonfinal=0)
        if path.exists():
            raw = path.read_bytes()
            self.fingerprint = hashlib.sha256(raw).hexdigest()
            value = json.loads(raw)
            if (not isinstance(value, dict) or value.get("schema_version") != 1
                    or not isinstance(value.get("limits"), dict)
                    or not isinstance(value.get("attempts"), list)
                    or not isinstance(value.get("logical_calls"), list)):
                raise ValueError("父预算账本损坏,拒绝重置预算")
            self.data = value
            self._validate()
            if review_policy is not None:
                self.require_review_policy(review_policy)

    @property
    def review_policy(self) -> str | None:
        return self.data.get("review_retry_policy")

    def require_review_policy(self, policy: str | None) -> None:
        if self.review_policy != policy:
            raise ValueError("Prep审查政策与Revision/局部账本不匹配,拒绝重置")

    def require_scope(self, harness_scope: tuple[str, str] | None) -> None:
        expected = _prep_local_scope(harness_scope)
        if (self._harness_scope != harness_scope
                or (expected is None and "harness_scope" in self.data)
                or (expected is not None and self.data.get("harness_scope") != expected)):
            raise ValueError("Prep 局部预算与当前 Task/Revision 不匹配,拒绝继承或重置")

    def _validate(self) -> None:
        self.require_scope(self._harness_scope)
        if self.review_policy is not None and (
                self.review_policy != PREP_REVIEW_RETRY_POLICY
                or any(type(self.data.get(key)) is not int for key in (
                    "format_retries", "format_retries_nonfinal"))
                or not 0 <= self.data["format_retries_nonfinal"] <= 2
                or not self.data["format_retries_nonfinal"] <= self.data["format_retries"] <= 3):
            raise ValueError("Prep格式补试政策或计数损坏,拒绝重置")
        limits = self.data["limits"]
        logical = self.data["logical_calls"]
        attempts = self.data["attempts"]
        if (set(limits) != {"logical_calls", "attempts", "token_units", "final_calls",
                           "final_attempts", "final_token_units", "review_retries"}
                or any(type(value) is not int or value < 0 for value in limits.values())
                or any(not isinstance(item, dict) or not isinstance(item.get("id"), str)
                       or not isinstance(item.get("logical_call_id"), str)
                       or type(item.get("input_bound_bytes")) is not int
                       or type(item.get("reserved_units")) is not int
                       or item["input_bound_bytes"] < 0
                       or item["reserved_units"] < item["input_bound_bytes"] for item in attempts)
                or any(not isinstance(item, dict) or not isinstance(item.get("id"), str)
                       or not isinstance(item.get("stage"), str) for item in logical)
                or type(self.data.get("review_retries")) is not int
                or not 0 <= self.data["review_retries"] <= limits["review_retries"]):
            raise ValueError("父预算账本计数损坏,拒绝重置预算")
        identities = {item["id"] for item in logical}
        if (len(identities) != len(logical)
                or len({item["id"] for item in attempts}) != len(attempts)
                or any(item["logical_call_id"] not in identities for item in attempts)
                or any(limits[reserve] > limits[total] for reserve, total in (
                    ("final_calls", "logical_calls"), ("final_attempts", "attempts"),
                    ("final_token_units", "token_units")))
                or type(self.data.get("usage_complete")) is not bool
                or any(item.get("status") not in {"started", "finished", "failed"}
                       or type(item.get("usage_complete")) is not bool
                       or (item.get("usage") is not None and (
                           not isinstance(item["usage"], dict)
                           or any(value is not None and (type(value) is not int or value < 0)
                                  for value in item["usage"].values()))) for item in attempts)):
            raise ValueError("父预算账本调用归属或用量损坏,拒绝重置预算")
        for item in attempts:
            if item.get("dispatched") is False and (
                    item["status"] != "failed" or item["usage"] is not None
                    or item["usage_complete"] is not False
                    or item.get("failure_category") != "not_dispatched"
                    or not isinstance(item.get("settlement"), dict)
                    or not item["settlement"].get("reason")
                    or not item["settlement"].get("previous_hash")):
                raise ValueError("未派发请求结算证据损坏")

    def save(self) -> None:
        self.require_scope(self._harness_scope)
        atomic_json(self.path, self.data, binding=self.binding, expected_hash=self.fingerprint)
        self.fingerprint = file_hash(self.path)
        update_run(budget_path=str(self.path), budget_logical_calls=len(self.data["logical_calls"]),
                   budget_attempts=len(self.data["attempts"]),
                   usage_complete=self.data["usage_complete"])

    def logical(self, *, request_hash: str | None = None,
                resource_continuation: dict[str, Any] | None = None) -> str:
        with self.lock:
            ceiling = self.data["limits"]["logical_calls"] - (
                0 if _FINAL.get() else self.data["limits"]["final_calls"]
                + (_RESERVE.get() or {}).get("logical_calls", 0))
            if not cost_control_enabled() and len(self.data["logical_calls"]) >= ceiling:
                raise BudgetExceeded("父级模型调用额度耗尽,保留草稿与未执行缺口")
            identity = uuid4().hex
            self.data["logical_calls"].append({"id": identity, "stage": _STAGE.get()})
            if request_hash is not None:
                self.data["logical_calls"][-1]["request_hash"] = request_hash
                context = current_harness_context()
                self.data["logical_calls"][-1]["review_work_item_id"] = (
                    context.identity.work_item_id if context and context.identity else None)
            if resource_continuation is not None:
                self.data["logical_calls"][-1]["resource_continuation"] = resource_continuation
            self.save()
            return identity

    def record_continuations(self, policy: dict[str, Any],
                             records: list[dict[str, Any]]) -> None:
        """Record owner-committed soft grants without changing limits or used counters."""
        if self.data.get("resource_policy") != policy:
            raise ValueError("Continuation policy differs from the original budget authorization")
        with self.lock:
            events = self.data.setdefault("continuations", [])
            known = {digest(row) for row in events}
            additions = [row for row in records if digest(row) not in known]
            if additions:
                events.extend(copy.deepcopy(additions))
                self.save()
        context = current_harness_context()
        if context is not None:
            with context.ledger.lock:
                events = context.ledger.data.setdefault("continuations", [])
                known = {digest(row) for row in events}
                additions = [row for row in records if digest(row) not in known]
                if additions:
                    events.extend(copy.deepcopy(additions))
                    context.ledger.save()

    def review_admission(self, request: dict[str, Any], *,
                         previous_id: str | None = None,
                         final: bool | None = None,
                         work_item_id: str | None = None) -> dict[str, Any]:
        """Pure next-call decision, shared by actual review and recovery preflight."""
        if self.review_policy != PREP_REVIEW_RETRY_POLICY:
            raise ValueError("Prep B请求缺少显式审查政策绑定")
        key = digest(request)
        context = current_harness_context()
        if work_item_id is None and context and context.identity:
            work_item_id = context.identity.work_item_id
        logicals = self.data["logical_calls"]
        previous = next((item for item in reversed(logicals)
                         if item["id"] == previous_id), None) if previous_id else next(
            (item for item in reversed(logicals) if item.get("request_hash") == key
             and item["stage"] == _STAGE.get()
             and item.get("review_work_item_id") == work_item_id), None)
        decision: dict[str, Any] = {"logical_calls": 1, "attempts": 1,
            "token_units": model_request_units(request), "review_retries": 0,
            "logical_id": None, "blocking_reason": None}
        if previous is None:
            if previous_id:
                decision["blocking_reason"] = "local_review_identity_unknown"
            return decision
        if previous.get("review_work_item_id") != work_item_id:
            decision["blocking_reason"] = "local_review_identity_unknown"
            return decision
        attempts = [item for item in self.data["attempts"]
                    if item["logical_call_id"] == previous["id"]]
        if any(item["status"] == "started" for item in attempts):
            decision["blocking_reason"] = "local_review_request_unresolved"
        elif previous.get("review_outcome") == "format":
            decision["review_retries"] = 1
            if not self.remaining(final=_FINAL.get() if final is None else final)["review_retries"]:
                decision["blocking_reason"] = "local_review_retry_exhausted"
        elif (previous.get("request_hash") == key and not attempts
              and previous.get("review_outcome") == "resource"):
            # Admission stopped before an attempt existed: resume the same first review.
            decision["logical_calls"] = 0
            decision["logical_id"] = previous["id"]
        elif (previous.get("request_hash") == key and attempts
              and previous.get("review_outcome") == "resource"
              and all(item["status"] == "failed"
                      and item.get("error_type") == "DeadlineExceeded" for item in attempts)):
            # An explicitly authorized new resource pass is a new logical review,
            # not a transport retry or a reset of the old unknown request.
            grant = next((item for change in self.data.get("resource_adjustments", [])
                          for item in change.get("review_continuations", [])
                          if item.get("previous_logical_id") == previous["id"]
                          and item.get("request_hash") == key
                          and item.get("work_item_id") == work_item_id
                          and item.get("previous_attempts_hash") == digest(attempts)
                          and item.get("authorization_hash")
                          and (context is None or item.get("budget_run_id")
                               == context.ledger.data["identity"]["budget_run_id"])), None)
            if grant is None:
                decision["blocking_reason"] = "local_review_previous_failure"
            else:
                binding = {"previous_logical_id": previous["id"], "grant_hash": digest(grant)}
                resumed = next((item for item in logicals
                                if item.get("resource_continuation") == binding), None)
                if resumed is not None:
                    return self.review_admission(request, previous_id=resumed["id"],
                                                 final=final, work_item_id=work_item_id)
                decision["resource_continuation"] = binding
        elif (previous.get("request_hash") == key and attempts
              and (attempts[-1].get("failure_category") == "transport"
                   or all(item.get("dispatched") is False for item in attempts))):
            decision["logical_calls"] = 0
            decision["logical_id"] = previous["id"]
            if sum(item.get("dispatched") is not False for item in attempts) >= 2:
                decision["blocking_reason"] = "local_transport_retry_exhausted"
        else:
            decision["blocking_reason"] = "local_review_previous_failure"
        return decision

    def review_logical(self, request: dict[str, Any], *, previous_id: str | None = None) -> str:
        with self.lock:
            decision = self.review_admission(request, previous_id=previous_id)
            if decision["blocking_reason"]:
                raise BudgetExceeded(decision["blocking_reason"])
            remaining = self.remaining(final=_FINAL.get())
            for key in (
                () if cost_control_enabled() else ("logical_calls", "attempts", "token_units")
            ):
                if decision[key] > remaining[key] - (_RESERVE.get() or {}).get(key, 0):
                    raise BudgetExceeded(f"local_{key}_exhausted")
            if decision["logical_id"]:
                return str(decision["logical_id"])
            if decision["review_retries"] and not self.retry_review():
                raise BudgetExceeded("local_review_retry_exhausted")
            return self.logical(request_hash=digest(request),
                                resource_continuation=decision.get("resource_continuation"))

    def review_outcome(self, logical_id: str, category: str) -> None:
        with self.lock:
            item = next(entry for entry in self.data["logical_calls"] if entry["id"] == logical_id)
            item["review_outcome"] = category
            self.save()

    def attempt(self, logical_id: str, request: dict[str, Any]) -> str:
        with self.lock:
            limits = self.data["limits"]
            attempts = self.data["attempts"]
            if self.review_policy == PREP_REVIEW_RETRY_POLICY:
                logical = next((item for item in self.data["logical_calls"]
                                if item["id"] == logical_id), None)
                previous = [item for item in attempts if item["logical_call_id"] == logical_id
                            and item.get("dispatched") is not False]
                if logical is None or (logical.get("request_hash") is not None
                                       and logical["request_hash"] != digest(request)):
                    raise BudgetExceeded("local_review_identity_unknown")
                if previous and (len(previous) >= 2 or previous[-1]["status"] == "started"
                                 or previous[-1].get("failure_category") != "transport"):
                    raise BudgetExceeded("local_transport_retry_exhausted")
            final = _FINAL.get()
            units = model_request_units(request)
            used = sum(item["reserved_units"] for item in attempts
                       if item.get("dispatched") is not False)
            if not cost_control_enabled() and (
                len(attempts)
                >= limits["attempts"]
                - (
                    0
                    if final
                    else limits["final_attempts"] + (_RESERVE.get() or {}).get("attempts", 0)
                )
                or used + units
                > limits["token_units"]
                - (
                    0
                    if final
                    else limits["final_token_units"] + (_RESERVE.get() or {}).get("token_units", 0)
                )
            ):
                raise BudgetExceeded("父级传输或token预占额度耗尽,停止新增模型请求")
            identity = uuid4().hex
            attempts.append({"id": identity, "logical_call_id": logical_id,
                "stage": _STAGE.get(), "fallback": any(item["logical_call_id"] == logical_id
                                                        for item in attempts),
                "action_id": self.binding.get("action_id") if self.binding else None,
                "binding_id": self.binding.get("id") if self.binding else None,
                "reserved_units": units, "input_bound_bytes": units
                - int(request.get("max_tokens", 0)), "status": "started", "usage": None,
                "usage_complete": False})
            self.data["usage_complete"] = False
            self.save()
            return identity

    def finish(self, identity: str, response: Any = None,
               error: BaseException | None = None) -> None:
        with self.lock:
            item = next(entry for entry in self.data["attempts"] if entry["id"] == identity)
            if item["status"] != "started":
                raise ValueError("local attempt already settled")
            usage = getattr(response, "usage", None)
            values: dict[str, Any] = {key: getattr(usage, key, None) for key in (
                "input_tokens", "output_tokens", "cache_read_input_tokens",
                "cache_creation_input_tokens")}
            complete = all(type(value) is int and value >= 0 for value in values.values())
            if error is not None:
                partial = getattr(error, "usage", {})
                if isinstance(partial, dict):
                    for key, value in partial.items():
                        if key in values and type(value) is int and value >= 0:
                            values[key] = value
                complete = bool(getattr(error, "usage_complete", False)) and all(
                    type(value) is int for value in values.values())
            item.update(status="failed" if error else "finished", usage=values,
                        usage_complete=complete, error_type=type(error).__name__ if error else None)
            if error is not None and self.review_policy == PREP_REVIEW_RETRY_POLICY:
                from app.core.llm import classify_review_failure

                item["failure_category"] = classify_review_failure(error)["category"]
            if complete:
                item["reserved_units"] = (max(item["input_bound_bytes"],
                    sum(value for key, value in values.items()
                        if key != "output_tokens" and type(value) is int))
                    + values["output_tokens"])
            self.data["usage_complete"] = all(entry["usage_complete"]
                                               or entry.get("dispatched") is False
                                               for entry in self.data["attempts"])
            self.save()

    def settle_not_dispatched(self, identity: str, *, expected_hash: str,
                              reason: str, evidence: dict[str, Any]) -> None:
        """Release only a proven pre-dispatch reservation; retain both counters."""
        with self.lock:
            item = next(entry for entry in self.data["attempts"] if entry["id"] == identity)
            if (self.fingerprint != expected_hash or file_hash(self.path) != expected_hash
                    or item["status"] != "started" or not reason.strip() or not evidence):
                raise ValueError("未派发结算身份/证据不足或账本已变化")
            item.update(status="failed", dispatched=False, ended_at=time.time(),
                        failure_category="not_dispatched", settlement={
                            "previous_hash": expected_hash, "reason": reason,
                            "evidence": evidence})
            self.data["usage_complete"] = all(entry["usage_complete"]
                or entry.get("dispatched") is False for entry in self.data["attempts"])
            self.save()

    def retry_review(self) -> bool:
        with self.lock:
            if self.review_policy == PREP_REVIEW_RETRY_POLICY:
                if not self.remaining(final=_FINAL.get())["review_retries"]:
                    return False
                self.data["format_retries"] += 1
                if not _FINAL.get():
                    self.data["format_retries_nonfinal"] += 1
                self.save()
                return True
            if self.data["review_retries"] >= self.data["limits"]["review_retries"]:
                return False
            self.data["review_retries"] += 1
            self.save()
            return True

    def remaining(self, *, final: bool = False) -> dict[str, int]:
        """Read the same local ceilings used by reservations, without charging a call."""
        with self.lock:
            limits = self.data["limits"]
            return {
                "logical_calls": max(0, limits["logical_calls"] - len(self.data["logical_calls"])
                                     - (0 if final else limits["final_calls"])),
                "attempts": max(0, limits["attempts"] - len(self.data["attempts"])
                                - (0 if final else limits["final_attempts"])),
                "token_units": max(0, limits["token_units"]
                                   - sum(item["reserved_units"] for item in self.data["attempts"]
                                         if item.get("dispatched") is not False)
                                   - (0 if final else limits["final_token_units"])),
                "review_retries": (max(0, min(3 - self.data["format_retries"],
                    3 if final else 2 - self.data["format_retries_nonfinal"]))
                    if self.review_policy == PREP_REVIEW_RETRY_POLICY else
                    max(0, limits["review_retries"] - self.data["review_retries"])),
            }

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return copy.deepcopy(self.data)


def current_budget() -> CallBudget | None:
    return _CURRENT.get()


@contextmanager
def call_stage(stage: str) -> Iterator[None]:
    token = _STAGE.set(stage)
    try:
        yield
    finally:
        _STAGE.reset(token)


@contextmanager
def protect_budget(reserve: dict[str, int]) -> Iterator[None]:
    if (set(reserve) - {"logical_calls", "attempts", "token_units"}
            or any(type(value) is not int or value < 0 for value in reserve.values())):
        raise ValueError("资源保留额无效")
    previous = _RESERVE.get() or {}
    token = _RESERVE.set({key: max(value, previous.get(key, 0))
                          for key, value in {**previous, **reserve}.items()})
    try:
        yield
    finally:
        _RESERVE.reset(token)


def budgeted(*, material_index: int = 0, final: bool = False
             ) -> Callable[[Callable[..., dict[str, Any]]], Callable[..., dict[str, Any]]]:
    def decorate(function: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
        @functools.wraps(function)
        def wrapped(*args: Any, **kwargs: Any) -> dict[str, Any]:
            material = kwargs.get("material", args[material_index] if args else {})
            binding = kwargs.get("job_binding")
            harness = current_harness_context()
            scope: tuple[str, str] | None = None
            budget_root = settings.data_dir / "research" / "budgets"
            if harness is not None:
                if harness.identity is None:
                    raise ValueError("Harness Prep 局部预算需要完整执行身份")
                # 同一 Revision 的规划、逐节与终审共享局部限额；新 BudgetRun/Attempt 不补额。
                scope = (harness.identity.task_id, harness.identity.revision_id)
                identity = digest(_prep_local_scope(scope))
                budget_root = prep_local_budget_path(scope).parent
            else:
                goal = kwargs.get("learning_goal", "")
                resume = kwargs.get("resume_course_id")
                if resume and not goal:
                    path = course_path(settings.data_dir / "research", resume, ".plan.json")
                    if path.exists():
                        try:
                            goal = json.loads(path.read_bytes()).get("learning_goal", "")
                        except (ValueError, AttributeError) as error:
                            raise ValueError("规划损坏,保留现场并停止恢复") from error
                identity = binding["id"] if binding else digest([material, goal])
            budget = _CURRENT.get()
            if budget is None:
                budget = CallBudget(course_path(budget_root, f"prep-{identity}", ".json"),
                                    binding, harness_scope=scope,
                                    review_policy=harness.prep_review_policy if harness else None)
            else:
                budget.require_scope(scope)
            budget.require_review_policy(harness.prep_review_policy if harness else None)
            from app.core.job_progress import reset_job_context, set_job_context

            job_token = (set_job_context(binding["kind"], binding["target"], binding["action_id"])
                         if binding and binding.get("action_id") is not None else None)
            token = _CURRENT.set(budget)
            final_token = _FINAL.set(final)
            stage_token = _STAGE.set("final_review" if final else "author")
            try:
                if budget.fingerprint == "missing":
                    budget.save()
                result = function(*args, **kwargs)
                if not final:
                    result["budget"] = budget.snapshot()
                return result
            finally:
                _STAGE.reset(stage_token)
                _FINAL.reset(final_token)
                _CURRENT.reset(token)
                if job_token is not None:
                    reset_job_context(job_token)

        return wrapped
    return decorate
