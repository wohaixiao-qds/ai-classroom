"""FastAPI 入口。"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core import harness_store, outline_intent_store
from app.routes.catalog import router as catalog_router
from app.routes.chat import router as chat_router
from app.routes.cost import router as cost_router
from app.routes.eval import router as eval_router
from app.routes.evidence_review import router as evidence_review_router
from app.routes.harness import router as harness_router
from app.routes.job_trust import router as job_trust_router
from app.routes.jobs import router as jobs_router
from app.routes.learning import router as learning_router
from app.routes.outline import router as outline_router
from app.routes.wishlist import router as wishlist_router

app = FastAPI(title="AI 课堂 API", version="0.1.0")
_cost_review_task: asyncio.Task[None] | None = None


@app.on_event("startup")
def initialize_harness_index() -> None:
    """Apply only the additive Harness index migration for the normal app DB."""
    harness_store.initialize()
    outline_intent_store.initialize()
    from app.services.cost_recovery import recover_stopped_batch

    recover_stopped_batch()


async def _review_cost_attention() -> None:
    from app.core.cost_store import reconcile_due

    while True:
        try:
            await asyncio.to_thread(reconcile_due, limit=50)
        except Exception:
            logging.getLogger(__name__).exception(
                "cost attention scan deferred; occupancy retained"
            )
        await asyncio.sleep(30)


@app.on_event("startup")
async def start_cost_attention() -> None:
    global _cost_review_task
    _cost_review_task = asyncio.create_task(_review_cost_attention())


@app.on_event("shutdown")
async def stop_cost_attention() -> None:
    if _cost_review_task is not None:
        _cost_review_task.cancel()
        with suppress(asyncio.CancelledError):
            await _cost_review_task

# 本地前端 dev 端口
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5273", "http://127.0.0.1:5273"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat_router)
app.include_router(cost_router)
app.include_router(eval_router)
app.include_router(evidence_review_router)
app.include_router(catalog_router)
app.include_router(learning_router)
app.include_router(outline_router)
app.include_router(jobs_router)
app.include_router(harness_router)

app.include_router(job_trust_router)
app.include_router(wishlist_router)
