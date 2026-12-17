import asyncio
import json
import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from app import depth as depth_rules
from app.backend import Backend
from app.db import Database
from app.knowledge_fields import FACTUAL_FIELDS, FIELDS_VERSION, GROUPS
from app.prompts import EVIDENCE_REVIEW, KNOWLEDGE, KNOWLEDGE_SUPPLEMENT
from app.schemas import Knowledge, KnowledgeSupplement, ReviewOutput, SearchHit
from app.search import canonical_url
from app.services.deck import compose_from_knowledge
from app.services.evidence import (
    build_evidence_map,
    build_review_input,
    canonical_json,
    revalidate_knowledge,
    sufficient_sources,
    text_hash,
)
from app.source_policy import (
    TIER_A_DOMAINS,
    host_for_url,
    source_capacity_full,
    source_eligible,
    tier_for_url,
)

log = logging.getLogger(__name__)

_RESEARCH_STOPWORDS = frozenset(
    field for fields in FACTUAL_FIELDS.values() for field in fields
) | {"代码实践", "坑点经验", "坑", "经验", "踩坑"}


class _SemanticReviewError(RuntimeError):
    pass


def _research_terms(node: dict[str, Any]) -> list[str]:
    terms: list[str] = []
    for raw in node.get("keywords") or []:
        term = str(raw).strip()
        if not term or term.lower() in _RESEARCH_STOPWORDS:
            continue
        if term not in terms:
            terms.append(term)
    return terms[:3]


def _source_queries(node: dict[str, Any]) -> list[str]:
    terms = _research_terms(node)
    topic = str(node.get("topic") or "").strip()
    goal = str(node.get("goal") or "").strip()
    title = str(node["title"]).strip()
    focus = terms or [title]
    queries = [
        [topic, *focus],
        [topic, goal or title, *terms[:1], "方法"],
        [topic, title, *terms, "代码 示例" if node.get("kind") == "实操" else "原理 边界"],
    ]
    return [" ".join(dict.fromkeys(part for part in parts if part)) for parts in queries]


def _validate_direct_source_url(url: str) -> None:
    try:
        parts = urlsplit(url)
        hostname = (parts.hostname or "").lower()
        port = parts.port
    except ValueError as exc:
        raise ValueError("invalid source URL") from exc
    if (
        parts.scheme.lower() != "https"
        or len(url) > 2048
        or not hostname
        or hostname not in TIER_A_DOMAINS
        or parts.username is not None
        or parts.password is not None
        or port is not None
        or "?" in url
        or "#" in url
        or any(char.isspace() or ord(char) < 32 for char in url)
        or "\\" in url
        or parts.query
        or parts.fragment
        or parts.netloc.lower() != hostname
    ):
        raise ValueError("invalid source URL")


def _knowledge_deficits(knowledge: Knowledge, depth: str) -> dict[str, int]:
    rule = depth_rules.RULES[depth]
    concepts = max(0, rule.concepts[0] - len(knowledge.concepts))
    practices = max(0, rule.practices[0] - len(knowledge.practices))
    codes = max(0, rule.code_count - sum(bool(entry.code.strip()) for entry in knowledge.practices))
    return {
        "concepts": concepts,
        "practices": max(
            practices, min(codes, max(0, rule.practices[1] - len(knowledge.practices)))
        ),
        "codes": codes,
        "insights": max(
            0, rule.insights[0] - len(knowledge.pitfalls) - len(knowledge.experiences)
        ),
    }


def _knowledge_overages(knowledge: Knowledge, depth: str) -> list[str]:
    rule = depth_rules.RULES[depth]
    overages = []
    for label, count, bounds in (
        ("概念", len(knowledge.concepts), rule.concepts),
        ("实践", len(knowledge.practices), rule.practices),
        ("坑+经验", len(knowledge.pitfalls) + len(knowledge.experiences), rule.insights),
    ):
        if count > bounds[1]:
            overages.append(f"{label} {count} 条，最多 {bounds[1]} 条")
    pages = depth_rules.expected_pages(knowledge, depth)
    if pages > rule.pages[1]:
        overages.append(f"课件 {pages} 页，最多 {rule.pages[1]} 页")
    return overages


def _knowledge_required_field_errors(knowledge: Knowledge, depth: str) -> list[str]:
    rule = depth_rules.RULES[depth]
    errors = []
    for label, entries, fields in (
        ("概念", knowledge.concepts, rule.concept_fields),
        ("实践", knowledge.practices, rule.practice_fields),
    ):
        for index, entry in enumerate(entries, 1):
            missing = [field for field in fields if not getattr(entry, field).strip()]
            if missing:
                errors.append(f"{label}{index} 缺少 {','.join(missing)}")
    return errors


def _supplement_failure_message(
    knowledge: Knowledge,
    depth: str,
    sources: list[dict[str, Any]],
    *,
    failed_rounds: list[int] | None = None,
    dropped: dict[str, int] | None = None,
    review: dict[str, Any] | None = None,
) -> str:
    rule = depth_rules.RULES[depth]
    gaps = []
    for label, count, minimum in (
        ("概念", len(knowledge.concepts), rule.concepts[0]),
        ("实践", len(knowledge.practices), rule.practices[0]),
        ("带代码实践", sum(bool(entry.code.strip()) for entry in knowledge.practices),
         rule.code_count),
        ("坑+经验", len(knowledge.pitfalls) + len(knowledge.experiences), rule.insights[0]),
    ):
        if count < minimum:
            gaps.append(f"{label} {count}/{minimum}")
    pages = depth_rules.expected_pages(knowledge, depth)
    if not rule.pages[0] <= pages <= rule.pages[1]:
        gaps.append(f"课件 {pages}/{rule.pages[0]}–{rule.pages[1]} 页")
    diagnosis = ""
    if dropped is not None and review is not None:
        deficits = _knowledge_deficits(knowledge, depth)
        for label, groups, kinds, missing in (
            ("概念", ("concepts",), ("concept",), deficits["concepts"]),
            ("实践", ("practices",), ("practice",), deficits["practices"] or deficits["codes"]),
            ("坑+经验", ("pitfalls", "experiences"), ("pitfall", "experience"),
             deficits["insights"]),
        ):
            if missing:
                filtered = sum(dropped.get(group, 0) for group in groups)
                rejected = sum(
                    item.get("type") in kinds for item in review.get("rejected", [])
                )
                diagnosis += (
                    f"末轮{label}：证据过滤移除 {filtered} 项，"
                    f"语义复核未通过 {rejected} 项。"
                )
    full = sum(bool(source.get("label")) and source_eligible(source)[0] for source in sources) >= 6
    action = (
        "合格来源名额已满（6份），不要再次补搜；可沿用现有资料重试。"
        if full else "可沿用现有资料重试，或重新搜集资料再生成（保留已有资料）。"
    )
    failures = (
        "；".join(f"第{round_number}轮补足失败" for round_number in failed_rounds) + "。"
        if failed_rounds else ""
    )
    return (
        "补足两轮后仍未满足所选深度：" + "；".join(gaps) + "。"
        + failures + diagnosis + action + "未写入知识点和课件。"
    )


class GenerationService:
    def __init__(self, db: Database, backend: Backend) -> None:
        self.db, self.backend = db, backend
        self.queue: asyncio.Queue[tuple[int, str, str | None]] = asyncio.Queue()
        self.worker: asyncio.Task[None] | None = None
        self.dropped_by_node: dict[int, dict[str, int]] = {}
        self.progress_by_node: dict[tuple[int, str], dict[str, Any]] = {}

    def progress(self, node_id: int, key: str) -> dict[str, Any] | None:
        return self.progress_by_node.get((node_id, key))

    def _set_progress(
        self, node_id: int, key: str, phase: str, round_number: int | None = None
    ) -> None:
        self.progress_by_node[(node_id, key)] = {
            "phase": phase,
            "round": round_number,
        }

    async def start(self) -> None:
        self.worker = asyncio.create_task(self._run(), name="node-generation-queue")

    async def close(self) -> None:
        if self.worker:
            self.worker.cancel()
            try:
                await self.worker
            except asyncio.CancelledError:
                pass

    def enqueue(
        self,
        node_id: int,
        fresh: bool = False,
        refresh_sources: bool = False,
        source_url: str | None = None,
    ) -> str:
        if fresh and refresh_sources:
            raise ValueError("fresh 与 refresh_sources 不能同时使用")
        if source_url is not None:
            try:
                _validate_direct_source_url(source_url)
            except ValueError:
                raise ValueError("定向来源地址无效") from None
            if fresh or not refresh_sources:
                raise ValueError("定向来源仅支持保留资料的补搜")
        row = self.db.one("SELECT status FROM nodes WHERE id=?", (node_id,))
        if row["status"] in ("queued", "working") and refresh_sources:
            raise ValueError("正在排队或生成，暂时不能重新搜集资料")
        if row["status"] == "ready" and refresh_sources:
            raise ValueError("已完成节点不能补搜资料；如需重新生成，请使用重新生成")
        if row["status"] in ("queued", "working", "ready") and not fresh and not refresh_sources:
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
                if not fresh and not refresh_sources:
                    return str(current["status"])
                raise ValueError("正在排队或生成，暂时不能重新生成")
            if active_tutor:
                raise ValueError("正在生成或回答，暂时不能重新生成")
            if current["status"] == "ready" and not fresh and not refresh_sources:
                return "ready"
            if source_url is not None:
                if current["status"] != "error":
                    raise ValueError("定向补充来源仅支持失败节点")
                source_rows = con.execute(
                    "SELECT * FROM sources WHERE node_id=?", (node_id,)
                ).fetchall()
                if source_capacity_full([dict(source) for source in source_rows]):
                    raise ValueError("合格来源名额已满，不能定向补搜")
                if any(
                    source["label"] and canonical_url(source["url"]) == canonical_url(source_url)
                    for source in source_rows
                ):
                    raise ValueError("该来源已收录；请沿用现有资料重试")
            if fresh:
                con.execute("DELETE FROM sources WHERE node_id=?", (node_id,))
                con.execute("DELETE FROM messages WHERE node_id=?", (node_id,))
                con.execute(
                    "UPDATE nodes SET status='queued',stage='sources',error=NULL,"
                    "knowledge_json=NULL,"
                    "slides_md=NULL,content_stale=0,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (node_id,),
                )
            elif refresh_sources:
                con.execute(
                    "UPDATE nodes SET status='queued',stage='sources',error=NULL,"
                    "updated_at=CURRENT_TIMESTAMP WHERE id=?",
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
            self.queue.put_nowait((node_id, key, source_url))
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
            node_id, key, source_url = await self.queue.get()
            try:
                await self._generate(node_id, key, source_url)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("节点生成队列任务失败")
            finally:
                self.queue.task_done()

    async def _generate(
        self, node_id: int, key: str, source_url: str | None = None
    ) -> None:
        progress_key = (node_id, key)
        try:
            with self.db.transaction() as con:
                row = con.execute("SELECT * FROM nodes WHERE id=?", (node_id,)).fetchone()
                if row is None or row["key"] != key or row["status"] != "queued":
                    return
                node = {**dict(row), "keywords": json.loads(row["keywords_json"])}
                course = con.execute(
                    "SELECT * FROM courses WHERE id=?", (row["course_id"],)
                ).fetchone()
                draft = json.loads(course["draft_json"])
                node["topic"] = draft.get("topic", {}).get("value", "")
                depth = depth_rules.effective_depth(draft)
                con.execute(
                    "UPDATE nodes SET status='working',updated_at=CURRENT_TIMESTAMP "
                    "WHERE id=? AND key=? AND status='queued'",
                    (node_id, key),
                )
            stage = self.db.one("SELECT stage FROM nodes WHERE id=? AND key=?", (node_id, key))[
                "stage"
            ]
            if stage == "sources":
                self._set_progress(node_id, key, "sources")
                await self._sources(node, key, source_url)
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
                eligible_sources = [
                    dict(source) for source in sources if source_eligible(dict(source))[0]
                ]
                if not sufficient_sources(eligible_sources, "concept"):
                    raise RuntimeError(
                        "现有资料不满足概念与实践的来源门槛；请补充合格来源后重试。"
                    )
                source_text = "\n\n".join(
                    f"[资料开始 {source['label']}] {source['title']} | {source['url']}\n"
                    f"级别：{tier_for_url(source['url'])}；发布日期：{source['published_at']}\n"
                    f"{source['text']}\n[资料结束]"
                    for source in sources
                )
                payload = (
                    f"节点: {node['title']}\n目标: {node['goal']}\n类型: {node['kind']}\n"
                    f"关键词: {node['keywords']}\n主题: {draft['topic']['value']}\n"
                    f"深度: {depth}\n深度规则: {depth_rules.depth_instruction(depth)}\n"
                    f"{source_text}"
                )
                dropped = {group: 0 for group, _, _ in GROUPS}
                evidence_map: dict[str, Any] = {}
                filter_feedback: list[str] = []
                self._set_progress(node_id, key, "writing")
                knowledge = await self.backend.complete_json(
                    kind="knowledge",
                    system=KNOWLEDGE,
                    user=payload,
                    schema=Knowledge,
                    validate=self._validate_knowledge(
                        sources,
                        dropped,
                        evidence_map=evidence_map,
                        depth=depth,
                        filter_feedback=filter_feedback,
                    ),
                )
                self._set_progress(node_id, key, "review")
                knowledge, review = await self._review(knowledge, evidence_map, sources)
                supplement_errors: list[int] = []
                for round_number in range(1, 3):
                    try:
                        depth_rules.validate_depth(knowledge, depth)
                        break
                    except ValueError as exc:
                        required_errors = _knowledge_required_field_errors(knowledge, depth)
                        if required_errors:
                            raise ValueError(
                                "语义复核后缺少所选深度的必填字段，不能仅靠新增条目补足："
                                + "；".join(required_errors)
                            ) from exc
                        overages = _knowledge_overages(knowledge, depth)
                        if overages:
                            raise ValueError(
                                "生成内容超出所选深度上限，未写入知识点和课件："
                                + "；".join(overages)
                                + "。请重新生成或调整深度。"
                            ) from exc
                        deficits = _knowledge_deficits(knowledge, depth)
                        if not any(deficits.values()):
                            raise ValueError(f"语义复核后{exc}；未写入知识点和课件。") from exc
                        try:
                            def notify_progress(
                                phase: str, current_round: int = round_number
                            ) -> None:
                                self._set_progress(node_id, key, phase, current_round)

                            self._set_progress(node_id, key, "supplement", round_number)
                            (
                                knowledge,
                                evidence_map,
                                review,
                                supplement_dropped,
                            ) = await self._supplement(
                                node, depth, knowledge, sources, deficits, review,
                                filter_feedback,
                                notify_progress,
                            )
                        except _SemanticReviewError:
                            raise
                        except Exception as supplement_exc:
                            supplement_errors.append(round_number)
                            if round_number == 2:
                                raise ValueError(
                                    _supplement_failure_message(
                                        knowledge, depth, sources, failed_rounds=supplement_errors
                                    )
                                ) from supplement_exc
                            continue
                        for group, count in supplement_dropped.items():
                            dropped[group] += count
                        if round_number == 2:
                            try:
                                depth_rules.validate_depth(knowledge, depth)
                            except ValueError as final_exc:
                                raise ValueError(
                                    _supplement_failure_message(
                                        knowledge, depth, sources,
                                        dropped=supplement_dropped, review=review,
                                    )
                                ) from final_exc
                self.dropped_by_node[node_id] = dropped
                saved_review = {key: value for key, value in review.items() if key != "rejected"}
                with self.db.transaction() as con:
                    if not self._exists(con, node_id, key):
                        return
                    con.execute(
                        "UPDATE nodes SET knowledge_json=?,stage='slides',"
                        "updated_at=CURRENT_TIMESTAMP "
                        "WHERE id=? AND key=?",
                        (
                            json.dumps(
                                {
                                    "knowledge": knowledge.model_dump(),
                                    "dropped": dropped,
                                    "evidence": evidence_map,
                                    "review": saved_review,
                                    "depth": depth,
                                },
                                ensure_ascii=False,
                            ),
                            node_id,
                            key,
                        ),
                    )
                stage = "slides"
            row = self.db.one("SELECT * FROM nodes WHERE id=? AND key=?", (node_id, key))
            if row["stage"] == "slides":
                self._set_progress(node_id, key, "slides")
                knowledge_blob = json.loads(row["knowledge_json"])
                if not isinstance(knowledge_blob, dict):
                    raise RuntimeError("课件恢复失败：保存的知识记录格式无效")
                knowledge = Knowledge.model_validate(knowledge_blob["knowledge"])
                if knowledge_blob.get("depth") != depth:
                    raise RuntimeError(
                        "课件恢复失败：保存内容深度与当前目标不一致，请重新生成知识点"
                    )
                depth_rules.validate_depth(knowledge, depth)
                restored_review = knowledge_blob.get("review")
                if not isinstance(restored_review, dict) or restored_review.get("status") != "ok":
                    raise RuntimeError("课件恢复失败：保存内容缺少成功的语义复核")
                saved_sources = self.db.all(
                    "SELECT * FROM sources WHERE node_id=? ORDER BY id", (node_id,)
                )
                checked = revalidate_knowledge(knowledge_blob, saved_sources)
                entry_count = sum(len(getattr(knowledge, group)) for group, _, _ in GROUPS)
                if checked["legacy"] or len(checked["usable"]) != entry_count:
                    raise RuntimeError("课件恢复失败：保存内容的证据或语义复核已失效")
                final_md = compose_from_knowledge(
                    knowledge,
                    node["title"],
                    node["goal"],
                    knowledge_blob["depth"],
                    knowledge_blob["evidence"],
                )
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
                con.execute(
                    "UPDATE nodes SET status='error',error=?,updated_at=CURRENT_TIMESTAMP "
                    "WHERE id=? AND key=? AND status IN ('queued','working')",
                    (str(exc)[:300], node_id, key),
                )
        finally:
            self.progress_by_node.pop(progress_key, None)

    async def _sources(
        self, node: dict[str, Any], key: str, source_url: str | None = None
    ) -> None:
        try:
            await self._collect_sources(node, key, source_url)
        except Exception:
            with self.db.transaction() as con:
                rows = con.execute(
                    "SELECT * FROM sources WHERE node_id=? AND label IS NOT NULL",
                    (node["id"],),
                ).fetchall()
                retained = [dict(row) for row in rows if source_eligible(dict(row))[0]]
                if sufficient_sources(retained, "concept"):
                    con.execute(
                        "UPDATE nodes SET stage='knowledge',updated_at=CURRENT_TIMESTAMP "
                        "WHERE id=? AND key=? AND stage='sources'",
                        (node["id"], key),
                    )
            raise

    async def _collect_sources(
        self, node: dict[str, Any], key: str, source_url: str | None = None
    ) -> None:
        existing = self.db.all(
            "SELECT url,label,status,text,published_at,detail FROM sources WHERE node_id=?",
            (node["id"],),
        )
        retained = [row for row in existing if row["label"] and source_eligible(row)[0]]
        if source_capacity_full(existing):
            raise RuntimeError("已收录 6 份合格标号资料，来源名额已满；请沿用现有资料重试。")
        existing_urls = {
            canonical_url(row["url"]) for row in existing if row["status"] == "ok"
        }
        existing_hosts = {
            host_for_url(row["url"])
            for row in existing
            if row["label"] and source_eligible(dict(row))[0]
        }
        queries = [] if source_url else _source_queries(node)
        unique: dict[str, SearchHit] = {}
        failures = []
        if source_url:
            try:
                if any(
                    row["label"] and canonical_url(row["url"]) == canonical_url(source_url)
                    for row in existing
                ):
                    raise ValueError("该来源已在资料库中")
                parts = urlsplit(source_url)
                hit = SearchHit(
                    title=f"{host_for_url(source_url)}{parts.path or '/'}", url=source_url
                )
                unique[canonical_url(hit.url)] = hit
            except ValueError as exc:
                raise RuntimeError("定向来源无效或已收录；请检查公开文档地址") from exc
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
                if (
                    normalized not in existing_urls
                    and normalized not in unique
                    and hit.url.startswith(("http://", "https://"))
                ):
                    unique[normalized] = hit
                    taken += 1
                    if taken == quota or len(unique) == 8:
                        break
            if len(unique) == 8:
                break
        ordered_hits = sorted(
            unique.values(),
            key=lambda hit: (
                tier_for_url(hit.url) != "A",
                host_for_url(hit.url) in existing_hosts,
            ),
        )
        unique = {canonical_url(hit.url): hit for hit in ordered_hits[:8]}
        if not unique:
            detail = "；".join(failures) or "没有搜索结果"
            recovery = (
                "已有合格资料已保留，可沿用现有资料重试，或调整关键词后再次补搜。"
                if sufficient_sources(retained, "concept")
                else "请调整关键词或修复搜索配置后重新搜集资料。"
            )
            if any("HTTP 403" in failure for failure in failures):
                raise RuntimeError(
                    "资料搜集失败：搜索服务返回 HTTP 403，通常是搜索 API Key 无效、"
                    "账号无权限或服务未开通。请检查 config/secrets.env 中的搜索服务配置，"
                    f"{recovery}服务返回：{detail}"
                )
            message = "资料补搜没有找到新来源" if existing else "搜索没有找到可用资料"
            raise RuntimeError(f"{message}；{recovery}{detail}")
        fetched_records: list[dict[str, Any]] = []
        for raw_hit in unique.values():
            if not self._still_exists(node["id"], key):
                return
            hit = raw_hit
            try:
                page = (
                    await self.backend.fetch_page(hit.url, follow_redirects=False)
                    if source_url is not None else await self.backend.fetch_page(hit.url)
                )
            except Exception:
                if source_url is not None:
                    raise RuntimeError("定向来源抓取失败；现有资料已保留") from None
                raise
            if not self._still_exists(node["id"], key):
                return
            text = page.text[:6000] if page and page.status == "ok" else ""
            status = page.status if page else "unsupported"
            detail = (
                "定向来源正文未通过抓取或资格检查"
                if source_url is not None and status != "ok" else page.detail
            )
            fetched_records.append(
                {
                    "url": hit.url,
                    "title": hit.title,
                    "site": host_for_url(hit.url),
                    "tier": tier_for_url(hit.url),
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
            existing_rows = con.execute(
                "SELECT id,label,url,status,text,published_at,detail FROM sources "
                "WHERE node_id=? ORDER BY id",
                (node["id"],),
            ).fetchall()
            if source_url is not None:
                if source_capacity_full([dict(row) for row in existing_rows]):
                    raise RuntimeError("合格来源名额已满；现有资料已保留，可沿用现有资料重试")
                if any(
                    row["label"] and canonical_url(row["url"]) == canonical_url(source_url)
                    for row in existing_rows
                ):
                    raise RuntimeError("该来源已收录；现有资料已保留，可沿用现有资料重试")
            adopted = sum(
                bool(row["label"] and source_eligible(dict(row))[0]) for row in existing_rows
            )
            new_adopted = 0
            next_label = max(
                (int(row["label"][1:]) for row in existing_rows
                 if isinstance(row["label"], str) and row["label"].startswith("S")
                 and row["label"][1:].isdigit()),
                default=0,
            ) + 1
            unlabelled = {
                canonical_url(row["url"]): row["id"]
                for row in existing_rows
                if not row["label"]
            }
            for record in fetched_records:
                text = str(record["text"])
                usable, reason = source_eligible(record)
                if record["status"] == "ok" and not usable:
                    record["status"] = "too_short" if len(text.strip()) < 300 else "stale"
                    record["detail"] = reason
                assigned = f"S{next_label}" if usable and adopted < 6 else None
                if assigned:
                    adopted += 1
                    new_adopted += 1
                    next_label += 1
                values = (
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
                    text_hash(text) if assigned else "",
                    record["tier"],
                )
                existing_id = unlabelled.get(canonical_url(record["url"]))
                if existing_id is not None:
                    con.execute(
                        "UPDATE sources SET label=?,url=?,title=?,site=?,published_at=?,"
                        "snippet=?,status=?,detail=?,text=?,chars=?,content_hash=?,tier=? "
                        "WHERE id=? AND node_id=? AND label IS NULL",
                        (*values, existing_id, node["id"]),
                    )
                else:
                    con.execute(
                        "INSERT INTO sources(node_id,label,url,title,site,published_at,snippet,"
                        "status,detail,text,chars,content_hash,tier) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (node["id"], *values),
                    )
            if new_adopted:
                con.execute(
                    "UPDATE nodes SET stage='knowledge',updated_at=CURRENT_TIMESTAMP "
                    "WHERE id=? AND key=?",
                    (node["id"], key),
                )
        if not new_adopted:
            if source_url is not None:
                raise RuntimeError(
                    "定向来源未通过正文抓取或资格检查，未新增合格资料；现有资料已保留。"
                    "可沿用现有资料重试，或更换符合要求的公开文档。"
                )
            rejection_reasons = list(
                dict.fromkeys(
                    str(record["detail"])
                    for record in fetched_records
                    if record["status"] in ("stale", "too_short") and record["detail"]
                )
            )
            if any(record["status"] == "stale" for record in fetched_records):
                details = "；".join(rejection_reasons) or "正文来源未达到收录标准"
                raise RuntimeError(
                    "资料搜集失败：已抓取网页正文，但全部未通过来源质量/时效规则。"
                    f"{details}。请换用近期且可信的资料后重试。"
                )
            if any(record["status"] == "too_short" for record in fetched_records):
                details = "；".join(rejection_reasons) or "正文不足 300 字"
                raise RuntimeError(
                    f"资料搜集失败：已打开网页，但正文太短，无法作为教学依据。{details}。"
                    "请重新搜集资料后重试。"
                )
            recovery = (
                "已有合格资料已保留，可沿用现有资料重试，或更换来源后再次补搜。"
                if sufficient_sources(retained, "concept")
                else "请更换来源后重新搜集资料。"
            )
            raise RuntimeError(f"本轮没有新增合格资料；{recovery}搜索结果正文都无法获取。")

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
        sources: list[dict[str, Any]],
        dropped: dict[str, int],
        evidence_map: dict[str, Any] | None = None,
        depth: str = depth_rules.DEFAULT_DEPTH,
        filter_feedback: list[str] | None = None,
    ) -> Callable[[Knowledge], None]:
        def validate(knowledge: Knowledge) -> None:
            for group, _, _ in GROUPS:
                dropped[group] = 0
            if evidence_map is not None:
                evidence_map.clear()
            built = build_evidence_map(sources, knowledge, dropped, filter_feedback)
            required_errors = _knowledge_required_field_errors(knowledge, depth)
            if required_errors:
                raise ValueError("生成内容缺少所选深度的必填字段：" + "；".join(required_errors))
            try:
                depth_rules.validate_depth(knowledge, depth)
            except ValueError:
                if _knowledge_overages(knowledge, depth):
                    raise
                if not any(_knowledge_deficits(knowledge, depth).values()):
                    raise
            if evidence_map is not None:
                evidence_map.update(built)

        return validate

    async def _review(
        self, candidate: Knowledge, evidence_map: dict[str, Any], sources: list[dict[str, Any]]
    ) -> tuple[Knowledge, dict[str, Any]]:
        review_input = build_review_input(candidate, evidence_map, sources)
        common = {
            "reviewer": "model",
            "reviewed_at": datetime.now(UTC).isoformat(),
            "input_hash": text_hash(canonical_json(review_input)),
            "fields_version": FIELDS_VERSION,
        }
        ids = {entry.id for group, _, _ in GROUPS for entry in getattr(candidate, group)}
        if not ids:
            return candidate, {
                **common,
                "status": "skipped_empty",
                "reason": "没有通过证据过滤的候选",
            }

        def validate(output: ReviewOutput) -> None:
            found = [item.id for item in output.items]
            if set(found) != ids or len(found) != len(ids):
                raise ValueError("语义复核必须逐条返回所有输入 id 恰好一次，不能添加 id")
            if any(not item.reason.strip() for item in output.items):
                raise ValueError("语义复核理由不能为空")

        try:
            output = await self.backend.complete_json(
                kind="evidence_review",
                system=EVIDENCE_REVIEW,
                user=canonical_json(review_input),
                schema=ReviewOutput,
                validate=validate,
            )
        except Exception as exc:
            raise _SemanticReviewError(
                f"语义复核未完成，不能保存知识点或课件：{str(exc)[:240]}"
            ) from exc
        review = {
            **common,
            "status": "ok",
            "items": [item.model_dump() for item in output.items],
            "counts": {
                verdict: sum(item.verdict == verdict for item in output.items)
                for verdict in ("supported", "partial", "unsupported", "uncertain")
            },
        }
        by_id = {item.id: item for item in output.items}
        review["rejected"] = [
            {
                "id": item["id"],
                "type": item["type"],
                "verdict": by_id[item["id"]].verdict,
                "reason": by_id[item["id"]].reason,
                "fields": item["fields"],
                "evidence": [
                    {
                        "source_title": evidence["source_title"],
                        "source_url": evidence["source_url"],
                        "source_tier": evidence["tier"],
                        "quote": evidence["quote"],
                    }
                    for evidence in item["evidence"]
                ],
            }
            for item in review_input["items"]
            if by_id[item["id"]].verdict != "supported"
        ]
        for group, _, _ in GROUPS:
            entries = getattr(candidate, group)
            for entry in entries:
                entry.review_verdict = by_id[entry.id].verdict
                entry.review_reason = by_id[entry.id].reason
            setattr(
                candidate,
                group,
                [entry for entry in entries if by_id[entry.id].verdict == "supported"],
            )
        return candidate, review

    async def _supplement(
        self,
        node: dict[str, Any],
        depth: str,
        retained: Knowledge,
        sources: list[dict[str, Any]],
        deficits: dict[str, int],
        review: dict[str, Any],
        filter_feedback: list[str],
        notify_progress: Callable[[str], None] | None = None,
    ) -> tuple[Knowledge, dict[str, Any], dict[str, Any], dict[str, int]]:
        replace_count = min(
            deficits["codes"],
            sum(not entry.code.strip() for entry in retained.practices),
            max(0, deficits["codes"] - deficits["practices"]),
        )
        payload = {
            "node": {key: node[key] for key in ("title", "goal", "kind", "keywords")},
            "topic": node.get("topic", ""),
            "depth": depth,
            "depth_rules": depth_rules.depth_instruction(depth),
            "deficits": deficits,
            "replace_practices_without_code": replace_count,
            "retained_knowledge": retained.model_dump(),
            "rejected_items": review.get("rejected", []),
            "evidence_filter_feedback": list(filter_feedback),
            "sources": [
                {
                    "label": source["label"],
                    "title": source["title"],
                    "url": source["url"],
                    "host": host_for_url(source["url"]),
                    "tier": tier_for_url(source["url"]),
                    "text": source["text"],
                }
                for source in sources
            ],
        }

        def validate(additions: KnowledgeSupplement) -> None:
            required_errors = _knowledge_required_field_errors(additions, depth)
            if required_errors:
                raise ValueError("补充内容缺少必填字段：" + "；".join(required_errors))
            if len(additions.concepts) != deficits["concepts"]:
                raise ValueError(f"补充概念数量应为 {deficits['concepts']}")
            expected_practices = deficits["practices"] + replace_count
            if len(additions.practices) != expected_practices:
                raise ValueError(f"补充实践数量应为 {expected_practices}")
            if len(additions.pitfalls) + len(additions.experiences) != deficits["insights"]:
                raise ValueError(f"补充坑点和经验数量应合计为 {deficits['insights']}")
            codes = sum(bool(entry.code.strip()) for entry in additions.practices)
            if codes < deficits["codes"]:
                raise ValueError(f"补充实践中至少 {deficits['codes']} 项需要可运行代码")

        additions = await self.backend.complete_json(
            kind="knowledge_supplement",
            system=KNOWLEDGE_SUPPLEMENT,
            user=canonical_json(payload),
            schema=KnowledgeSupplement,
            validate=validate,
        )
        combined = retained.model_copy(deep=True)
        replacement_indexes = [
            index for index, entry in enumerate(combined.practices) if not entry.code.strip()
        ][:replace_count]
        for index, practice in zip(
            replacement_indexes, additions.practices[:replace_count], strict=True
        ):
            combined.practices[index] = practice
        for group, _, _ in GROUPS:
            additions_group = getattr(additions, group)
            if group == "practices":
                additions_group = additions_group[replace_count:]
            getattr(combined, group).extend(additions_group)
        supplement_dropped = {group: 0 for group, _, _ in GROUPS}
        evidence_map = build_evidence_map(
            sources, combined, supplement_dropped, filter_feedback
        )
        if notify_progress:
            notify_progress("supplement_review")
        combined, review = await self._review(combined, evidence_map, sources)
        return combined, evidence_map, review, supplement_dropped
