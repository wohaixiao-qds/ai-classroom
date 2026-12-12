import asyncio
import json
from collections.abc import AsyncGenerator
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.backend import NotConfigured
from app.schemas import TextInput
from app.services.tutor import TutorStream

router = APIRouter(prefix="/api/nodes")


def sse(event: dict[str, Any]) -> str:
    return cast(
        str,
        "event: "
        + event["type"]
        + "\ndata: "
        + json.dumps(
            {key: value for key, value in event.items() if key != "type"}, ensure_ascii=False
        )
        + "\n\n"
    )


class TutorResponse(StreamingResponse):
    def __init__(self, stream: TutorStream) -> None:
        self.stream = stream
        self._body = self.generate()
        super().__init__(
            self._body,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def generate(self) -> AsyncGenerator[str]:
        try:
            async for event in self.stream:
                yield sse(event)
                await asyncio.sleep(0)
        finally:
            await self.stream.aclose()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # This also runs when sending the headers fails before generate starts.
            self.stream.disconnect()
            await self._body.aclose()


@router.post("/{node_id}/ask")
async def ask(node_id: int, body: TextInput, request: Request) -> StreamingResponse:
    tutor = request.app.state.tutor
    try:
        stream = tutor.ask(node_id, body.text)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except NotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(404, str(exc)) from exc

    return TutorResponse(stream)
