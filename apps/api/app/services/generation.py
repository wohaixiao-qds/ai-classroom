import asyncio
import json
import logging
import re
import sqlite3
from collections.abc import Callable
from typing import Any, TypeVar
from urllib.parse import urlsplit

from app.backend import Backend
from app.db import Database
from app.prompts import KNOWLEDGE, SLIDES
from app.schemas import Experience, Knowledge, Pitfall, SearchHit
from app.search import canonical_url
from app.services.deck import compose_slides, validate_model_slides

log = logging.getLogger(__name__)
Entry = TypeVar("Entry", Pitfall, Experience)


class GenerationService:
    def __init__(self, db: Database, backend: Backend) -> None:
        self.db, self.backend = db, backend
        self.queue: asyncio.Queue[tuple[int, str]] = asyncio.Queue()
        self.worker: asyncio.Task[None] | None = None
        self.dropped_by_node: dict[int, dict[str, int]] = {}

    async def start(self) -> None:
        self.worker = asyncio.create_task(self._run(), name="node-generation-queue")

    async def close(self) -> None:
        if self.worker:
            self.worker.cancel()
            try:
                await self.worker
            except asyncio.CancelledError:
                pass

    def enqueue(self, node_id: int, fresh: bool = False) -> str:
        row = self.db.one("SELECT status FROM nodes WHERE id=?", (node_id,))
        if row["status"] in ("queued", "working", "ready") and not fresh:
            return str(row["status"])
        if row["status"] in ("queued", "working") and fresh:
            raise ValueError("正在排队或生成，暂时不能重新生成")
        self.backend.ensure_configured()
        should_queue = False
        with self.db.transaction() as con:
            active_tutor = getattr(self, "is_tutoring", lambda _: False)(node_id)
            current = con.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
            if current is None:
                raise KeyError("这一节不存在")
            if current["status"] in ("queued", "working"):
                if not fresh:
                    return str(current["status"])
                raise ValueError("正在排队或生成，暂时不能重新生成")
            if active_tutor:
                raise ValueError("正在生成或回答，暂时不能重新生成")
            if current["status"] == "ready" and not fresh:
                return "ready"
            if fresh:
                con.execute("DELETE FROM sources WHERE node_id=?", (node_id,))
                con.execute("DELETE FROM messages WHERE node_id=?", (node_id,))
                con.execute(
                    "UPDATE nodes SET status='queued',stage='sources',error=NULL,"
                    "knowledge_json=NULL,"
                    "slides_md=NULL,content_stale=0,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (node_id,),
                )
            else:
                con.execute(
                    "UPDATE nodes SET status='queued',error=NULL,"
                    "updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (node_id,),
                )
            should_queue = True
            key = str(current["key"])
        if should_queue:
            self.queue.put_nowait((node_id, key))
        return "queued"

    async def generate_all(self, course_id: int) -> int:
        rows = self.db.all(
            "SELECT id FROM nodes WHERE course_id=? AND status IN ('empty','error') "
            "ORDER BY position",
            (course_id,),
        )
        count = 0
        for row in rows:
            if self.enqueue(row["id"]) == "queued":
                count += 1
        return count

    async def wait_idle(self) -> None:
        await self.queue.join()

    async def _run(self) -> None:
        while True:
            node_id, key = await self.queue.get()
            try:
                await self._generate(node_id, key)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("节点生成队列任务失败")
            finally:
                self.queue.task_done()

    async def _generate(self, node_id: int, key: str) -> None:
        with self.db.transaction() as con:
            row = con.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
            if row is None or row["key"] != key or row["status"] != "queued":
                return
            node = {**dict(row), "keywords": json.loads(row["keywords_json"])}
            course = con.execute("SELECT * FROM courses WHERE id=?", (row["course_id"],)).fetchone()
            draft = json.loads(course["draft_json"])
            con.execute(
                "UPDATE nodes SET status='working',updated_at=CURRENT_TIMESTAMP "
                "WHERE id=? AND key=?",
                (node_id, key),
            )
        try:
            stage = self.db.one("SELECT stage FROM nodes WHERE id=? AND key=?", (node_id, key))[
                "stage"
            ]
            if stage == "sources":
                await self._sources(node, key)
                if not self._still_exists(node_id, key):
                    return
                stage = "knowledge"
            if stage == "knowledge":
                sources = self.db.all(
                    "SELECT * FROM sources WHERE node_id=? AND label IS NOT NULL ORDER BY id",
                    (node_id,),
                )
                if not sources:
                    raise RuntimeError("搜到了几条，但正文都没取到")
                source_text = "\n\n".join(
                    f"[資料开始 {source['label']}] {source['title']} | {source['url']}\n"
                    f"{source['text']}\n[资料结束]"
                    for source in sources
                )
                payload = (
                    f"节点: {node['title']}\n目标: {node['goal']}\n类型: {node['kind']}\n"
                    f"关键词: {node['keywords']}\n主题: {draft['topic']['value']}\n"
                    f"深度: {draft['depth']['value']}\n{source_text}"
                )
                dropped = {"pitfalls": 0, "experiences": 0}
                knowledge = await self.backend.complete_json(
                    kind="knowledge",
                    system=KNOWLEDGE,
                    user=payload,
                    schema=Knowledge,
                    validate=self._validate_knowledge(sources, dropped),
                )
                self.dropped_by_node[node_id] = dropped
                with self.db.transaction() as con:
                    if not self._exists(con, node_id, key):
                        return
                    con.execute(
                        "UPDATE nodes SET knowledge_json=?,stage='slides',"
                        "updated_at=CURRENT_TIMESTAMP "
                        "WHERE id=? AND key=?",
                        (
                            json.dumps(
                                {"knowledge": knowledge.model_dump(), "dropped": dropped},
                                ensure_ascii=False,
                            ),
                            node_id,
                            key,
                        ),
                    )
                stage = "slides"
            row = self.db.one("SELECT * FROM nodes WHERE id=? AND key=?", (node_id, key))
            if row["stage"] == "slides":
                knowledge_blob = json.loads(row["knowledge_json"])
                knowledge = Knowledge.model_validate(knowledge_blob["knowledge"])
                budget = 25 - len(knowledge.pitfalls) - len(knowledge.experiences)
                payload = (
                    f"节点: {node['title']}\n目标: {node['goal']}\n知识点: "
                    f"{knowledge.model_dump_json()}\n页数范围: 6 到 {budget} 页，坑与经验页不计入。"
                )

                def validate(markdown: str) -> None:
                    validate_model_slides(markdown, knowledge.pitfalls, knowledge.experiences)

                markdown = await self.backend.complete_text(
                    kind="slides",
                    system=SLIDES,
                    user=payload,
                    validate=validate,
                )
                try:
                    final_md = compose_slides(markdown, knowledge.pitfalls, knowledge.experiences)
                except ValueError as exc:
                    raise ValueError(f"课件拼装后校验没过：{exc}") from exc
                with self.db.transaction() as con:
                    if not self._exists(con, node_id, key):
                        return
                    con.execute(
                        "UPDATE nodes SET slides_md=?,stage='slides',status='ready',error=NULL,"
                        "updated_at=CURRENT_TIMESTAMP WHERE id=? AND key=?",
                        (final_md, node_id, key),
                    )
        except Exception as exc:
            with self.db.transaction() as con:
                if self._exists(con, node_id, key):
                    con.execute(
                        "UPDATE nodes SET status='error',error=?,stage=?,"
                        "updated_at=CURRENT_TIMESTAMP "
                        "WHERE id=? AND key=?",
                        (str(exc)[:300], self._current_stage(con, node_id, key), node_id, key),
                    )

    async def _sources(self, node: dict[str, Any], key: str) -> None:
        with self.db.transaction() as con:
            if not self._exists(con, node["id"], key):
                return
            con.execute("DELETE FROM sources WHERE node_id=?", (node["id"],))
        queries = [
            node["title"],
            f"{node['title']} 踩坑 经验",
            f"{node['title']} 最佳实践 生产环境",
        ]
        unique: dict[str, SearchHit] = {}
        failures = []
        for index, query in enumerate(queries):
            if not self._still_exists(node["id"], key):
                return
            try:
                results = await self.backend.search(query, count=6)
            except Exception as exc:
                failures.append(str(exc)[:100])
                continue
            if not self._still_exists(node["id"], key):
                return
            quota = (4, 2, 2)[index]
            taken = 0
            for hit in results:
                normalized = canonical_url(hit.url)
                if normalized not in unique and hit.url.startswith(("http://", "https://")):
                    unique[normalized] = hit
                    taken += 1
                    if taken == quota or len(unique) == 8:
                        break
            if len(unique) == 8:
                break
        unique = dict(list(unique.items())[:8])
        if not unique:
            raise RuntimeError("搜索没有找到可用资料：" + ("；".join(failures) or "没有搜索结果"))
        fetched_records: list[dict[str, object]] = []
        for raw_hit in unique.values():
            if not self._still_exists(node["id"], key):
                return
            hit = raw_hit
            page = await self.backend.fetch_page(hit.url)
            if not self._still_exists(node["id"], key):
                return
            text = page.text[:6000] if page and page.status == "ok" else ""
            status = page.status if page else "unsupported"
            detail = page.detail
            fetched_records.append(
                {
                    "url": hit.url,
                    "title": hit.title,
                    "site": urlsplit(hit.url).hostname or "",
                    "published_at": hit.published_at,
                    "snippet": hit.snippet[:300],
                    "status": status,
                    "detail": detail,
                    "text": text,
                }
            )
        with self.db.transaction() as con:
            if not self._exists(con, node["id"], key):
                return
            adopted = 0
            for record in fetched_records:
                text = str(record["text"])
                usable = str(record["status"]) == "ok" and len(text.strip()) >= 300
                if str(record["status"]) == "ok" and not usable:
                    record["status"] = "too_short"
                    record["detail"] = "正文不足 300 字"
                assigned = f"S{adopted + 1}" if usable and adopted < 6 else None
                if assigned:
                    adopted += 1
                con.execute(
                    "INSERT INTO sources(node_id,label,url,title,site,published_at,snippet,"
                    "status,detail,text,chars) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        node["id"],
                        assigned,
                        record["url"],
                        record["title"],
                        record["site"],
                        record["published_at"],
                        record["snippet"],
                        record["status"],
                        record["detail"],
                        text if assigned else "",
                        len(text),
                    ),
                )
            if adopted:
                con.execute(
                    "UPDATE nodes SET stage='knowledge',updated_at=CURRENT_TIMESTAMP "
                    "WHERE id=? AND key=?",
                    (node["id"], key),
                )
        if not adopted:
            raise RuntimeError("搜到了几条，但正文都没取到")

    @staticmethod
    def _exists(con: sqlite3.Connection, node_id: int, key: str) -> bool:
        return (
            con.execute("SELECT 1 FROM nodes WHERE id=? AND key=?", (node_id, key)).fetchone()
            is not None
        )

    def _still_exists(self, node_id: int, key: str) -> bool:
        rows = self.db.all("SELECT 1 AS present FROM nodes WHERE id=? AND key=?", (node_id, key))
        return bool(rows)

    @staticmethod
    def _current_stage(con: sqlite3.Connection, node_id: int, key: str) -> str:
        row = con.execute("SELECT stage FROM nodes WHERE id=? AND key=?", (node_id, key)).fetchone()
        return str(row[0]) if row else "sources"

    @staticmethod
    def _validate_knowledge(
        sources: list[dict[str, Any]], dropped: dict[str, int]
    ) -> Callable[[Knowledge], None]:
        records = {source["label"]: source["text"] for source in sources}

        def normalize(value: str) -> str:
            return re.sub(r"\s+", "", value).casefold()

        def filter_entries(group: list[Entry], fields: tuple[str, ...], prefix: str) -> list[Entry]:
            valid: list[Entry] = []
            bucket = "pitfalls" if prefix == "P" else "experiences"
            dropped[bucket] = 0
            for entry in group:
                quote = normalize(entry.quote)
                if any(not getattr(entry, field).strip() for field in fields) or len(quote) < 8:
                    dropped[bucket] += 1
                    continue
                ids = [
                    source_id
                    for source_id in dict.fromkeys(entry.source_ids)
                    if source_id in records and quote in normalize(records[source_id])
                ]
                if ids:
                    entry.source_ids = ids
                    entry.id = f"{prefix}{len(valid) + 1}"
                    valid.append(entry)
                else:
                    dropped[bucket] += 1
            return valid

        def validate(knowledge: Knowledge) -> None:
            knowledge.pitfalls = filter_entries(
                knowledge.pitfalls, ("title", "symptom", "cause", "fix"), "P"
            )
            knowledge.experiences = filter_entries(
                knowledge.experiences, ("title", "advice", "applies_when"), "E"
            )

        return validate
