"""Read confirmed Harness candidates or existing legacy courses without publishing copies."""

from __future__ import annotations

import json
from typing import Any, cast

from app.core import harness_store
from app.core.artifacts import course_path
from app.core.config import settings


def _confirmed_course(selection: dict[str, Any], raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as error:
        raise harness_store.HarnessValidationError("Confirmed course JSON is invalid") from error
    if not isinstance(value, dict):
        raise harness_store.HarnessValidationError("Confirmed course must be a JSON object")
    meta = value.get("meta")
    task_id, revision_id = selection.get("task_id"), selection.get("revision_id")
    if (not isinstance(task_id, str) or not task_id
            or not isinstance(revision_id, str) or not revision_id
            or value.get("id") != revision_id or not isinstance(meta, dict)
            or meta.get("harness_task_id") != task_id
            or meta.get("harness_revision_id") != revision_id):
        raise harness_store.HarnessValidationError(
            "Confirmed course identity differs from its Task/Revision selection")
    return cast(dict[str, Any], value)


def _read_course(course_id: str) -> tuple[bytes, dict[str, Any]]:
    selected = harness_store.read_confirmed_course_by_revision(course_id)
    if selected is not None:
        return selected[1], _confirmed_course(*selected)
    path = course_path(settings.courses_dir, course_id)
    raw = path.read_bytes()
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("Course must be a JSON object")
    meta = value.get("meta")
    if "harness_task_id" in value or (isinstance(meta, dict) and "harness_task_id" in meta):
        raise harness_store.HarnessValidationError(
            "Harness course has no active confirmation; refusing a legacy copy")
    return raw, cast(dict[str, Any], value)


def load_course(course_id: str) -> dict[str, Any]:
    """Resolve a Revision through its active confirmation; only unknown IDs use legacy files."""
    return _read_course(course_id)[1]


def load_course_bytes(course_id: str) -> bytes:
    """Return the same verified candidate buffer, preserving its exact published bytes."""
    return _read_course(course_id)[0]


def list_courses() -> list[dict[str, Any]]:
    """List active Harness courses and readable legacy files; inactive candidates stay hidden."""
    # Validate the active snapshot first. Corruption must not silently fall back to old copies.
    courses = [_confirmed_course(*selected)
               for selected in harness_store.list_active_preview_candidates()]
    active_ids = {str(course["id"]) for course in courses}
    for path in sorted(settings.courses_dir.glob("*.csl.json")):
        course_id = path.name.removesuffix(".csl.json")
        if course_id in active_ids:
            continue
        try:
            course = load_course(course_id)
        except (OSError, ValueError, harness_store.HarnessStoreError):
            continue  # An inactive/invalid local draft is not a learning course.
        courses.append(course)
    return courses
