"""同步模型调用的绝对截止时间;迟到响应只留在工作线程,不执行调用方写入。"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from contextvars import copy_context
from typing import cast


class DeadlineExceeded(TimeoutError):
    pass


_WORKERS = threading.BoundedSemaphore(4)


def effective_deadline(deadline: float | None) -> float | None:
    """Combine a caller's phase deadline with the shared Harness deadline."""
    from app.core.call_budget import current_harness_context
    from app.core.harness_resources import cost_control_enabled

    if cost_control_enabled():
        return deadline  # SQLite slices govern cumulative time; callers retain action deadlines.

    context = current_harness_context()
    if context is None:
        return deadline
    shared = context.deadline
    return shared if deadline is None else min(deadline, shared)


def remaining_seconds(deadline: float | None) -> float:
    effective = effective_deadline(deadline)
    return float("inf") if effective is None else max(0.0, effective - time.perf_counter())


def call_before_deadline[Result](call: Callable[[], Result], deadline: float | None, *,
                                 on_timeout: Callable[[], None] | None = None) -> Result:
    from app.core.cost_runtime import controlled, suspend_activity
    from app.core.harness_resources import COST_CONTROL

    if controlled():
        action = time.perf_counter() + int(COST_CONTROL["single_action_seconds"])
        deadline = action if deadline is None else min(deadline, action)
    with suspend_activity():
        return _call(call, deadline, on_timeout=on_timeout)


def _call[Result](call: Callable[[], Result], deadline: float | None, *,
                   on_timeout: Callable[[], None] | None) -> Result:
    deadline = effective_deadline(deadline)
    if deadline is None:
        return call()
    if remaining_seconds(deadline) <= 0:
        raise DeadlineExceeded("模型工作期限已到")
    workers = _WORKERS
    from app.core.cost_runtime import check_activity
    from app.core.job_progress import ensure_job_active

    while not workers.acquire(timeout=min(0.2, remaining_seconds(deadline))):
        check_activity()
        ensure_job_active()
        if remaining_seconds(deadline) <= 0:
            raise DeadlineExceeded("先前请求尚未退出,不再扩张后台模型线程")
    completed: queue.Queue[tuple[bool, Result | BaseException]] = queue.Queue(maxsize=1)

    def invoke() -> None:
        try:
            if remaining_seconds(deadline) <= 0:
                raise DeadlineExceeded("工作期限已到,未开始模型调用")
            completed.put((True, call()))
        except BaseException as error:
            completed.put((False, error))
        finally:
            workers.release()

    threading.Thread(target=copy_context().run, args=(invoke,),
                     name="model-deadline", daemon=True).start()
    try:
        while True:
            check_activity()
            ensure_job_active()
            try:
                succeeded, value = completed.get(timeout=min(0.2, remaining_seconds(deadline)))
                break
            except queue.Empty:
                if remaining_seconds(deadline) <= 0:
                    raise DeadlineExceeded("模型工作期限已到;迟到响应不再使用") from None
    except BaseException:
        if on_timeout is not None:
            on_timeout()
        raise
    if remaining_seconds(deadline) <= 0:
        raise DeadlineExceeded("模型工作期限已到;迟到响应不再使用")
    if not succeeded and isinstance(value, BaseException):
        raise value
    return cast(Result, value)
