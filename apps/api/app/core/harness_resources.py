"""Explicit finite resource policies; legacy Tasks keep their original authorization."""
from app.core.config import settings

HY4_CALIBRATION: dict[str, str | int] = {
    "version": "hy4-calibration-v1",
    "active_seconds": 9000,
    "prep_seconds": 7200,
    "research_author_turns": 20,
    "prep_logical_calls": 240,
    "prep_attempts": 270,
    "prep_token_units": 12_000_000,
    "model_attempts": 360,
}


def resource_policy() -> dict[str, str | int] | None:
    if settings.harness_resource_policy == "legacy-v1":
        return None
    return dict(HY4_CALIBRATION)
