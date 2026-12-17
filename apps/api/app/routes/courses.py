from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import ValidationError

from app.backend import LLMError, LLMOutputError, NotConfigured
from app.db import course_detail
from app.schemas import Course, CourseSummary, IntentResult, Message, RouteResult, TextInput
from app.services.intent import IntentConflictError
from app.services.route import ConflictError
from app.source_policy import source_capacity_full

router = APIRouter(prefix="/api/courses")


def services(request: Request) -> tuple[Any, Any, Any]:
    return request.app.state.db, request.app.state.intent, request.app.state.route


@router.post("", response_model=Course, status_code=status.HTTP_201_CREATED)
async def create_course(request: Request) -> Course:
    db, _, _ = services(request)
    return Course.model_validate(course_detail(db, db.create_course()))


@router.get("", response_model=list[CourseSummary])
async def list_courses(request: Request) -> list[CourseSummary]:
    db, _, _ = services(request)
    rows = db.all(
        "SELECT c.id,c.title,c.created_at,c.updated_at,COUNT(n.id) node_count,"
        "SUM(CASE WHEN n.status='ready' THEN 1 ELSE 0 END) ready_count "
        "FROM courses c LEFT JOIN nodes n ON n.course_id=c.id GROUP BY c.id ORDER BY c.id DESC"
    )
    return [CourseSummary.model_validate(row) for row in rows]


@router.get("/{course_id}", response_model=Course)
async def get_course(course_id: int, request: Request) -> Course:
    db, _, _ = services(request)
    detail = course_detail(db, course_id)
    source_rows = db.all(
        "SELECT s.* FROM sources s JOIN nodes n ON n.id=s.node_id WHERE n.course_id=?",
        (course_id,),
    )
    sources_by_node: dict[int, list[dict[str, Any]]] = {}
    for source in source_rows:
        sources_by_node.setdefault(source["node_id"], []).append(dict(source))
    for node in detail["nodes"]:
        node["generation_progress"] = (
            request.app.state.generation.progress(node["id"], node["key"])
            if node["status"] == "working" else None
        )
        node["source_capacity_full"] = source_capacity_full(
            sources_by_node.get(node["id"], [])
        )
    return Course.model_validate(detail)


@router.get("/{course_id}/messages", response_model=list[Message])
async def course_messages(course_id: int, request: Request) -> list[dict[str, Any]]:
    db, _, _ = services(request)
    db.one("SELECT id FROM courses WHERE id=?", (course_id,))
    return cast(list[dict[str, Any]], db.messages(course_id))


@router.post("/{course_id}/chat", response_model=IntentResult)
async def chat(course_id: int, body: TextInput, request: Request) -> IntentResult:
    _, intent, _ = services(request)
    try:
        return cast(IntentResult, await intent.chat(course_id, body.text))
    except IntentConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except NotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
    except (LLMError, LLMOutputError, ValidationError, ValueError) as exc:
        raise HTTPException(502, str(exc)) from exc
    except Exception:
        raise


@router.post("/{course_id}/route", response_model=RouteResult)
async def route(course_id: int, request: Request) -> RouteResult:
    _, _, service = services(request)
    try:
        data = await service.create(course_id)
        return RouteResult(
            nodes=data["nodes"], assumptions=data["assumptions"], notice=data["route_notice"]
        )
    except ConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(500, str(exc)) from exc
    except NotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
    except (LLMError, LLMOutputError, ValidationError, ValueError) as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/{course_id}/route/revise", response_model=RouteResult)
async def revise_route(course_id: int, body: TextInput, request: Request) -> RouteResult:
    _, _, service = services(request)
    try:
        data = await service.revise(course_id, body.text)
        return RouteResult(
            nodes=data["nodes"], assumptions=data["assumptions"], notice=data["route_notice"]
        )
    except ConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(500, str(exc)) from exc
    except NotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
    except (LLMError, LLMOutputError, ValidationError, ValueError) as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/{course_id}/nodes/generate-all")
async def generate_all(course_id: int, request: Request) -> dict[str, int]:
    db, _, _ = services(request)
    request.app.state.db.one("SELECT id FROM courses WHERE id=?", (course_id,))
    try:
        count = await request.app.state.generation.generate_all(course_id)
        return {"queued": count}
    except NotConfigured as exc:
        raise HTTPException(503, str(exc)) from exc
