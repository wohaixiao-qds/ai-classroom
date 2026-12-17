import json
import logging
import re
import threading
from typing import Any

from app.backend import Backend
from app.db import Database, course_detail
from app.depth import effective_depth
from app.prompts import INTENT
from app.schemas import Draft, DraftItem, IntentOutput, IntentResult
from app.services.evidence import normalize

log = logging.getLogger(__name__)
DEPTH_TEMPLATE = re.compile(
    r"^把学习深度改为「(了解|能上手|能独立做项目|精通)」，其他定位保持不变。$"
)


def validate_draft_provenance(
    draft: Draft, history: list[dict[str, Any]], text: str
) -> tuple[Draft, int]:
    user_texts = [normalize(message["content"]) for message in history if message["role"] == "user"]
    user_texts.append(normalize(text))
    cleaned = draft.model_copy(deep=True)
    downgraded = 0
    for name in Draft.model_fields:
        item = getattr(cleaned, name)
        quote = normalize(item.quote)
        exists = bool(quote) and any(quote in source for source in user_texts)
        values = item.value if isinstance(item.value, list) else [item.value]
        if item.origin == "user" and (
            not exists
            or not values
            or any(not normalize(value) or normalize(value) not in quote for value in values)
        ):
            item.origin = "assistant" if item.value else "unknown"
            item.quote = ""
            downgraded += 1
        elif not exists:
            item.quote = ""
    return cleaned, downgraded


class IntentConflictError(ValueError):
    pass


class IntentService:
    def __init__(self, db: Database, backend: Backend) -> None:
        self.db, self.backend = db, backend
        self._active: set[int] = set()
        self._lock = threading.Lock()

    async def chat(self, course_id: int, text: str) -> IntentResult:
        with self._lock:
            if course_id in self._active:
                raise IntentConflictError("上一句还没有回复，稍等再发")
            self._active.add(course_id)
        try:
            course = course_detail(self.db, course_id)
            history = self.db.messages(course_id)
            draft = Draft.model_validate(course["draft"])
            payload = json.dumps(
                {
                    "text": text,
                    "history": history,
                    "draft": draft.model_dump(),
                    "remaining_questions": max(0, 5 - course["ask_count"]),
                    "instruction": "提问次数用完，不要再问，按现有信息给出定位"
                    if course["ask_count"] >= 5
                    else "每轮最多问一个问题",
                },
                ensure_ascii=False,
            )
            self.backend.ensure_configured()
            output = await self.backend.complete_json(
                kind="intent", system=INTENT, user=payload, schema=IntentOutput
            )
            asked = output.asked or output.reply.rstrip().endswith(("?", "？"))
            ask_count = min(5, course["ask_count"] + (1 if asked else 0))
            cleaned, downgraded = validate_draft_provenance(output.draft, history, text)
            log.info("定位原话降级字段数=%s", downgraded)
            merged = self._merge(draft, cleaned)
            template = DEPTH_TEMPLATE.fullmatch(text.strip())
            if template:
                merged = draft.model_copy(deep=True)
                merged.depth = DraftItem(value=template.group(1), origin="user", quote=text)
            depth_changed = effective_depth(draft.model_dump()) != effective_depth(
                merged.model_dump()
            )
            topic = str(merged.topic.value).strip()
            ready = bool(topic) and (output.ready or ask_count >= 5)
            reply = output.reply
            if topic and course["ask_count"] >= 5 and asked:
                reply = (
                    "能问的我都问过了，先按现在的定位来。哪里不对直接告诉我，或者确认开始出路线。"
                )
            with self.db.transaction() as con:
                if depth_changed:
                    con.execute(
                        "UPDATE nodes SET content_stale=1 WHERE course_id=? "
                        "AND (status='working' OR stage!='sources')",
                        (course_id,),
                    )
                con.execute(
                    "INSERT INTO messages(course_id,role,content) VALUES (?, 'user', ?)",
                    (course_id, text),
                )
                con.execute(
                    "INSERT INTO messages(course_id,role,content) VALUES (?, 'assistant', ?)",
                    (course_id, reply),
                )
                con.execute(
                    "UPDATE courses SET title=?,draft_json=?,ask_count=?,ready=?,"
                    "updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (
                        topic[:30] or "新学习",
                        merged.model_dump_json(),
                        ask_count,
                        int(ready),
                        course_id,
                    ),
                )
            result = output.model_dump()
            result.update(reply=reply, asked=asked, ready=ready, draft=merged, ask_count=ask_count)
            return IntentResult.model_validate(result)
        finally:
            with self._lock:
                self._active.discard(course_id)

    @staticmethod
    def _merge(old: Draft, new: Draft) -> Draft:
        data = {}
        for name in Draft.model_fields:
            current = getattr(new, name)
            previous = getattr(old, name)
            value = current.value
            empty = value == "" or value == [] or current.origin == "unknown"
            data[name] = previous if empty and previous.value not in ("", []) else current
        return Draft.model_validate({key: value.model_dump() for key, value in data.items()})
