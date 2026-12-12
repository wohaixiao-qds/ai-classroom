import json
import threading

from app.backend import Backend
from app.db import Database, course_detail
from app.prompts import INTENT
from app.schemas import Draft, IntentOutput, IntentResult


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
            merged = self._merge(draft, output.draft)
            topic = str(merged.topic.value).strip()
            ready = bool(topic) and (output.ready or ask_count >= 5)
            reply = output.reply
            if topic and course["ask_count"] >= 5 and asked:
                reply = (
                    "能问的我都问过了，先按现在的定位来。哪里不对直接告诉我，或者确认开始出路线。"
                )
            with self.db.transaction() as con:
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
