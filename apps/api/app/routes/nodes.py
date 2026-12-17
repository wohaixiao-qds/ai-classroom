import json
from typing import Annotated, Any, cast

from fastapi import APIRouter, Body, HTTPException, Request
from pydantic import ValidationError

from app.backend import NotConfigured
from app.db import node_fields
from app.depth import effective_depth
from app.schemas import (
    EvidenceRecord,
    GenerateRequest,
    Knowledge,
    Message,
    NodeDetail,
    ReviewRecord,
    StatusResult,
)
from app.services.evidence import revalidate_knowledge
from app.source_policy import source_capacity_full

router = APIRouter(prefix="/api/nodes")


def node_detail(request: Request, node_id: int) -> dict[str, Any]:
    db = request.app.state.db
    row = db.one("SELECT * FROM nodes WHERE id=?", (node_id,))
    sources = db.all(
        "SELECT * FROM sources WHERE node_id=? ORDER BY id",
        (node_id,),
    )
    try:
        saved = json.loads(row["knowledge_json"]) if row["knowledge_json"] else None
    except (ValueError, TypeError):
        saved = None
    if not isinstance(saved, dict):
        saved = None
    checked = revalidate_knowledge(saved, sources)
    course = db.one("SELECT draft_json FROM courses WHERE id=?", (row["course_id"],))
    knowledge = saved.get("knowledge") if saved else None
    if isinstance(knowledge, dict):
        knowledge = {**knowledge, **checked["items"]}
    try:
        if knowledge is not None:
            knowledge = Knowledge.model_validate(knowledge).model_dump()
    except (ValueError, TypeError):
        knowledge = None
        checked.update(legacy=True, legacy_reason="旧版或异常知识点，无法读取证据记录")
    visible_evidence = {}
    for eid, value in checked["evidence"].items():
        try:
            visible_evidence[eid] = EvidenceRecord.model_validate(value).model_dump()
        except ValidationError:
            continue
    review = None
    if saved and isinstance(saved.get("review"), dict):
        try:
            review = ReviewRecord.model_validate(saved["review"]).model_dump()
        except ValidationError:
            checked.update(legacy=True, legacy_reason="复核记录缺失")
    slides = request.app.state.deck_split(row["slides_md"]) if row["slides_md"] else None
    return {
        **node_fields(row),
        "generation_progress": (
            request.app.state.generation.progress(row["id"], row["key"])
            if row["status"] == "working" else None
        ),
        "source_capacity_full": source_capacity_full(sources),
        "knowledge": knowledge,
        "dropped": saved.get("dropped", {}) if saved else None,
        "evidence": visible_evidence or None,
        "review": review,
        "depth": saved.get("depth") if saved else None,
        "current_depth": effective_depth(json.loads(course["draft_json"])),
        "legacy": bool(row["knowledge_json"] or row["slides_md"]) and checked["legacy"],
        "legacy_reason": checked["legacy_reason"],
        "slides": slides,
        "sources": sources,
    }


@router.get("/{node_id}", response_model=NodeDetail)
async def get_node(node_id: int, request: Request) -> NodeDetail:
    return NodeDetail.model_validate(node_detail(request, node_id))


@router.post("/{node_id}/generate", response_model=StatusResult, status_code=202)
async def generate_node(
    node_id: int,
    request: Request,
    fresh: int = 0,
    refresh_sources: int = 0,
    body: Annotated[GenerateRequest | None, Body()] = None,
) -> StatusResult:
    generation = request.app.state.generation
    try:
        source_url = body.source_url if body else None
        status = generation.enqueue(
            node_id,
            fresh=bool(fresh),
            refresh_sources=bool(refresh_sources),
            source_url=source_url,
        )
        return StatusResult(status=status)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from exc
    except NotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/{node_id}/messages", response_model=list[Message])
async def node_messages(node_id: int, request: Request) -> list[dict[str, Any]]:
    db = request.app.state.db
    node = db.one("SELECT course_id FROM nodes WHERE id=?", (node_id,))
    return cast(list[dict[str, Any]], db.messages(node["course_id"], node_id))
