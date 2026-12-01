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
    deadline = effective_deadline(deadline)
    if deadline is None:
        return call()
    if remaining_seconds(deadline) <= 0:
        raise DeadlineExceeded("模型工作期限已到")
    workers = _WORKERS
    if not workers.acquire(timeout=remaining_seconds(deadline)):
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
        succeeded, value = completed.get(timeout=remaining_seconds(deadline))
    except queue.Empty:
        if on_timeout is not None:
            on_timeout()
        raise DeadlineExceeded("模型工作期限已到;迟到响应不再使用") from None
    if remaining_seconds(deadline) <= 0:
        raise DeadlineExceeded("模型工作期限已到;迟到响应不再使用")
    if not succeeded and isinstance(value, BaseException):
        raise value
    return cast(Result, value)
