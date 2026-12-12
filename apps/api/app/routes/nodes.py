import json
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request

from app.backend import NotConfigured
from app.db import node_fields
from app.schemas import Message, NodeDetail, StatusResult

router = APIRouter(prefix="/api/nodes")


def node_detail(request: Request, node_id: int) -> dict[str, Any]:
    db = request.app.state.db
    row = db.one("SELECT * FROM nodes WHERE id=?", (node_id,))
    sources = db.all(
        "SELECT id,node_id,label,url,title,site,published_at,snippet,status,detail,chars,"
        "fetched_at "
        "FROM sources WHERE node_id=? ORDER BY id",
        (node_id,),
    )
    saved = json.loads(row["knowledge_json"]) if row["knowledge_json"] else None
    knowledge = saved.get("knowledge") if saved else None
    slides = request.app.state.deck_split(row["slides_md"]) if row["slides_md"] else None
    return {
        **node_fields(row),
        "knowledge": knowledge,
        "dropped": saved.get("dropped", {"pitfalls": 0, "experiences": 0}) if saved else None,
        "slides": slides,
        "sources": sources,
    }


@router.get("/{node_id}", response_model=NodeDetail)
async def get_node(node_id: int, request: Request) -> NodeDetail:
    return NodeDetail.model_validate(node_detail(request, node_id))


@router.post("/{node_id}/generate", response_model=StatusResult, status_code=202)
async def generate_node(node_id: int, request: Request, fresh: int = 0) -> StatusResult:
    generation = request.app.state.generation
    try:
        status = generation.enqueue(node_id, fresh=bool(fresh))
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
