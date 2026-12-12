from fastapi import APIRouter, Request

from app.schemas import Health

router = APIRouter(prefix="/api")


@router.get("/health", response_model=Health)
async def health(request: Request) -> Health:
    settings = request.app.state.settings
    return Health(ok=True, mode=settings.app_mode, llm_configured=not settings.missing)
