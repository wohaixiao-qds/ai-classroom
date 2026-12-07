"""Serialize a synchronous SSE iterator in one AnyIO worker and copied context.

The caller owns the durable operation and activity lifetime. Its iterator must
suspend activity around nonterminal yields and finish/settle before yielding done.
Only the short durable DB revoker uses the control limiter; provider work always
uses AnyIO's existing default thread limiter.
"""

from __future__ import annotations

import queue
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextvars import copy_context
from dataclasses import dataclass
from typing import Literal

import anyio
from starlette.background import BackgroundTask
from starlette.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send

from app.core.cost_runtime import CostControlStop

_CONTROL_LIMITER = anyio.CapacityLimiter(1)


class CostStreamingResponse(StreamingResponse):
    """Expose SSE in OpenAPI and revoke the owner as soon as a disconnect is read."""

    media_type = "text/event-stream"

    def __init__(
        self,
        worker: SSEWorker,
        status_code: int = 200,
        *,
        background: BackgroundTask | None = None,
    ) -> None:
        self.worker = worker
        super().__init__(
            worker.stream(),
            status_code=status_code,
            media_type=self.media_type,
            background=background,
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def watched_receive() -> Message:
            message = await receive()
            if message["type"] == "http.disconnect":
                await self.worker.disconnect()
            return message

        try:
            await super().__call__(scope, watched_receive, send)
        finally:
            if not self.worker.finished:
                await self.worker.disconnect()


@dataclass(frozen=True)
class _Reply:
    kind: Literal["frame", "end", "error"]
    frame: str | None = None
    error: BaseException | None = None


def _is_done(frame: str) -> bool:
    return any(line.removesuffix("\r").strip() == "event: done" for line in frame.split("\n"))


class SSEWorker:
    """One demand, one next; disconnect revokes authority before worker cleanup.

    ``on_disconnect`` must perform only the short transactional owner revocation.
    It must never invoke a provider or clear unsettled cost reservations.
    ``on_stop`` renders the public structured cost event after iterator cleanup.
    Both iterator creation and all iterator methods stay on the same worker.
    """

    def __init__(
        self,
        worker_factory: Callable[[], Iterator[str]],
        *,
        on_disconnect: Callable[[], None],
        on_stop: Callable[[CostControlStop], str],
    ) -> None:
        self._factory = worker_factory
        self._on_disconnect = on_disconnect
        self._on_stop = on_stop
        self._commands: queue.Queue[Literal["next", "close"]] = queue.Queue(maxsize=1)
        self._stop = threading.Event()
        self._finished = threading.Event()
        self._disconnect_lock = anyio.Lock()
        self._revoked = False
        self._started = False

    @property
    def finished(self) -> bool:
        """True only after iterator cleanup (including settlement) has completed."""
        return self._finished.is_set()

    async def disconnect(self) -> None:
        """Idempotently revoke the durable owner, then request serialized close.

        Shielding is limited to the short revocation and signal; a running provider
        may finish later and settle, but cannot publish under its revoked owner.
        """
        with anyio.CancelScope(shield=True):
            async with self._disconnect_lock:
                if self._revoked or self.finished:
                    return
                self._stop.set()
                try:
                    await anyio.to_thread.run_sync(self._on_disconnect, limiter=_CONTROL_LIMITER)
                    self._revoked = True
                finally:
                    try:
                        self._commands.put_nowait("close")
                    except queue.Full:
                        pass  # The already queued next observes _stop before running.

    def _serve(self, deliver: Callable[[_Reply], None]) -> None:
        iterator: Iterator[str] | None = None
        closed = False
        terminal: _Reply | None = None

        def close() -> None:
            nonlocal closed
            if iterator is not None and not closed:
                closed = True
                closer = getattr(iterator, "close", None)
                if closer is not None:
                    closer()

        try:
            while True:
                command = self._commands.get()
                if command == "close" or self._stop.is_set():
                    break
                if iterator is None:
                    iterator = self._factory()
                try:
                    frame = next(iterator)
                except StopIteration:
                    terminal = _Reply("end")
                    break
                if self._stop.is_set():
                    break
                if _is_done(frame):
                    terminal = _Reply("frame", frame=frame)
                    break
                deliver(_Reply("frame", frame=frame))
        except BaseException as exc:  # noqa: BLE001 CostStop is BaseException; transport preserves it.
            terminal = _Reply("error", error=exc)
        finally:
            try:
                close()
            except BaseException as exc:  # noqa: BLE001 Cleanup failure must suppress done.
                terminal = _Reply("error", error=exc)
            self._finished.set()
            if not self._stop.is_set():
                deliver(terminal or _Reply("end"))

    async def stream(self) -> AsyncIterator[str]:
        """Bridge to StreamingResponse without prefetch or cross-thread close."""
        if self._started:
            raise RuntimeError("an SSEWorker stream can be consumed only once")
        self._started = True
        context = copy_context()
        send, receive = anyio.create_memory_object_stream[_Reply](max_buffer_size=1)
        completed = anyio.Event()

        def deliver(reply: _Reply) -> None:
            # There can be at most one outstanding next, so this never waits for a
            # disconnected receiver. Closing the receiver also cannot strand close.
            def send_reply() -> None:
                try:
                    send.send_nowait(reply)
                except (anyio.BrokenResourceError, anyio.ClosedResourceError):
                    self._stop.set()

            anyio.from_thread.run_sync(send_reply)

        async def run() -> None:
            try:
                # A single call holds one default-pool token for the whole iterator.
                await anyio.to_thread.run_sync(context.run, self._serve, deliver)
            finally:
                with anyio.CancelScope(shield=True):
                    self._finished.set()
                    completed.set()
                    await send.aclose()

        failure: BaseException | None = None
        async with anyio.create_task_group() as workers:
            workers.start_soon(run)
            try:
                async with receive:
                    while not self._stop.is_set():
                        self._commands.put_nowait("next")
                        try:
                            reply = await receive.receive()
                        except anyio.EndOfStream:
                            break
                        if self._stop.is_set():
                            break
                        if reply.kind == "error":
                            if isinstance(reply.error, CostControlStop):
                                yield self._on_stop(reply.error)
                                break
                            if reply.error is not None:
                                raise reply.error
                            raise RuntimeError("SSE worker returned an empty error")
                        if reply.kind == "end":
                            break
                        if reply.frame is None:
                            raise RuntimeError("SSE worker returned an empty frame")
                        yield reply.frame
                        if self.finished:
                            break
            except BaseException as exc:  # noqa: BLE001 Re-raise outside TaskGroup without wrapping.
                failure = exc
            finally:
                with anyio.CancelScope(shield=True):
                    try:
                        if not self.finished:
                            await self.disconnect()
                    finally:
                        await completed.wait()
        if failure is not None:
            raise failure
