import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import ROOT, Settings
from app.db import Database
from app.fake import FakeBackend
from app.llm import RealBackend
from app.routes import courses, health, nodes, sources, tutor
from app.services.deck import split_slides
from app.services.generation import GenerationService
from app.services.intent import IntentService
from app.services.route import RouteService
from app.services.tutor import TutorService


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = Settings()
    settings.app_mode = settings.app_mode.lower()
    db = Database(Path(os.getenv("CLASSROOM_DB", ROOT / "apps/api/data/classroom.db")))
    db.initialize()
    db.recover()
    backend = FakeBackend() if settings.app_mode.lower() == "fake" else RealBackend(settings)
    app.state.settings = settings
    app.state.db = db
    app.state.backend = backend
    app.state.intent = IntentService(db, backend)
    app.state.route = RouteService(db, backend)
    app.state.tutor = TutorService(db, backend)
    app.state.generation = GenerationService(db, backend)
    app.state.generation.is_tutoring = app.state.tutor.active
    app.state.deck_split = split_slides
    await app.state.generation.start()
    yield
    await app.state.generation.close()
    await app.state.tutor.close()
    await backend.close()


app = FastAPI(title="线上课堂", version="1.3", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5273", "http://127.0.0.1:5273"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(health.router)
app.include_router(courses.router)
app.include_router(nodes.router)
app.include_router(tutor.router)
app.include_router(sources.router)
