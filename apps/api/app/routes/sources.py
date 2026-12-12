from fastapi import APIRouter, Request

from app.schemas import SourceDetail

router = APIRouter(prefix="/api/sources")


@router.get("/{source_id}", response_model=SourceDetail)
async def get_source(source_id: int, request: Request) -> SourceDetail:
    row = request.app.state.db.one("SELECT * FROM sources WHERE id=?", (source_id,))
    return SourceDetail.model_validate(row)
