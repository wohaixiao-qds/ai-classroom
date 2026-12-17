import json
import re
import uuid
from typing import Any

from app.backend import Backend
from app.db import Database, course_detail, dumps, node_fields
from app.depth import RULES, depth_instruction, effective_depth
from app.prompts import ROUTE
from app.schemas import RouteOutput
from app.search import canonical_url
from app.services.evidence import normalize


def validate_route(route: RouteOutput) -> None:
    if not 3 <= len(route.nodes) <= 20:
        raise ValueError("路线节点数必须为 3 到 20")
    keys = [node.key for node in route.nodes if node.key]
    if len(keys) != len(set(keys)):
        raise ValueError("路线 key 不能重复")


PRINCIPLES = {"scope_cover", "depth_nodes", "scope_out", "concept_first"}


def validate_route_basis(
    route: RouteOutput, draft: dict[str, Any], research: list[Any], depth: str
) -> None:
    validate_route(route)
    low, high = RULES[depth].route_nodes
    if not low <= len(route.nodes) <= high:
        raise ValueError(f"{depth}路线节点数必须为 {low} 到 {high}")
    for node in route.nodes:
        if not 1 <= len(node.basis) <= 4:
            raise ValueError(f"节点 {node.title} basis 必须为1到4项")
        for token in node.basis:
            category, _, reference = token.partition(":")
            if category == "draft" and reference in draft and draft[reference].get("value"):
                continue
            if (
                category == "research"
                and re.fullmatch(r"R[1-9]\d*", reference)
                and int(reference[1:]) <= len(research)
            ):
                continue
            if category == "principle" and reference in PRINCIPLES:
                continue
            raise ValueError(f"无效路线依据：{token}")
    covered = [normalize(" ".join([node.title, node.goal, *node.keywords])) for node in route.nodes]
    missing = [
        value
        for value in draft.get("scope_in", {}).get("value", [])
        if normalize(value) and not any(normalize(value) in text for text in covered)
    ]
    if missing:
        raise ValueError("包含范围缺项：" + "、".join(missing))
    excluded = {
        normalize(value)
        for value in draft.get("scope_out", {}).get("value", [])
        if normalize(value)
    }
    if any(
        normalize(value) in excluded
        for node in route.nodes
        for value in [node.title, *node.keywords]
    ):
        raise ValueError("路线标题或关键词命中排除范围")
    if any("principle:concept_first" in node.basis for node in route.nodes):
        first_practice = next(
            (i for i, node in enumerate(route.nodes) if node.kind == "实操"), None
        )
        if first_practice is not None and not any(
            node.kind == "概念" for node in route.nodes[:first_practice]
        ):
            raise ValueError("concept_first 要求第一个实操之前有概念节点")


def route_payload(draft: dict[str, Any], research: list[Any]) -> dict[str, Any]:
    depth = effective_depth(draft)
    return {
        "draft": draft,
        "depth": depth,
        "depth_rule": depth_instruction(depth),
        "basis_rule": (
            "每节点1到4项：非空 draft:字段、存在 research:R#、"
            "principle:scope_cover|depth_nodes|scope_out|concept_first。R是线索不是事实证据。"
        ),
        "research": [{"id": f"R{i}", **hit} for i, hit in enumerate(research, 1)],
    }


class RouteService:
    def __init__(self, db: Database, backend: Backend) -> None:
        self.db, self.backend = db, backend

    async def create(self, course_id: int) -> dict[str, Any]:
        course = course_detail(self.db, course_id)
        if course["nodes"]:
            raise ConflictError("已经有路线，请在现有路线下调整")
        if not str(course["draft"]["topic"]["value"]).strip():
            raise ConflictError("请先说说要学什么，再出路线")
        self.backend.ensure_configured()
        draft = course["draft"]
        queries = [f"{draft['topic']['value']} 学习路线", f"{draft['topic']['value']} 教程"]
        if draft["scope_in"]["value"]:
            queries.append(f"{draft['topic']['value']} {draft['scope_in']['value'][0]}")
        research = []
        notice = None
        for query in queries[:3]:
            try:
                research.extend(await self.backend.search(query, count=6))
            except Exception:
                notice = "联网搜索不可用，这条路线没有参考网上的资料"
                research = []
                break
        unique = {canonical_url(hit.url): hit.model_dump() for hit in research}
        research_data = list(unique.values())[:18]
        user = json.dumps(route_payload(draft, research_data), ensure_ascii=False)
        route = await self.backend.complete_json(
            kind="route",
            system=ROUTE,
            user=user,
            schema=RouteOutput,
            validate=lambda result: validate_route_basis(
                result, draft, research_data, effective_depth(draft)
            ),
        )
        try:
            with self.db.transaction() as con:
                if con.execute(
                    "SELECT 1 FROM nodes WHERE course_id=? LIMIT 1", (course_id,)
                ).fetchone():
                    raise ConflictError("已经有路线，请在现有路线下调整")
                for position, node in enumerate(route.nodes):
                    con.execute(
                        "INSERT INTO nodes(course_id,key,position,title,goal,kind,why,"
                        "keywords_json,basis_json) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            course_id,
                            uuid.uuid4().hex[:12],
                            position,
                            node.title,
                            node.goal,
                            node.kind,
                            node.why,
                            dumps(node.keywords),
                            dumps(node.basis),
                        ),
                    )
                con.execute(
                    "UPDATE courses SET route_version=route_version+1,route_notice=?,"
                    "route_research_json=?,assumptions_json=?,updated_at=CURRENT_TIMESTAMP "
                    "WHERE id=?",
                    (
                        notice,
                        dumps(research_data),
                        dumps(route.assumptions),
                        course_id,
                    ),
                )
        except ConflictError:
            raise
        except Exception as exc:
            raise RuntimeError("路线提交失败，已回滚") from exc
        return course_detail(self.db, course_id)

    async def revise(self, course_id: int, text: str) -> dict[str, Any]:
        with self.db.transaction() as con:
            course = con.execute("SELECT * FROM courses WHERE id=?", (course_id,)).fetchone()
            if course is None:
                self.db.one("SELECT id FROM courses WHERE id=?", (course_id,))
                raise AssertionError("unreachable")
            original = [
                node_fields(dict(row))
                for row in con.execute(
                    "SELECT * FROM nodes WHERE course_id=? ORDER BY position", (course_id,)
                ).fetchall()
            ]
            version = int(course["route_version"])
            draft = json.loads(course["draft_json"])
            research = json.loads(course["route_research_json"])
        if not original:
            raise ConflictError("还没有路线，请先出路线")
        route_fields = ("key", "title", "goal", "kind", "why", "keywords", "basis")
        payload = json.dumps(
            {
                **route_payload(draft, research),
                "text": text,
                "route_version": version,
                "nodes": [{field: node[field] for field in route_fields} for node in original],
            },
            ensure_ascii=False,
        )
        self.backend.ensure_configured()
        allowed_keys = {row["key"] for row in original}

        def validate_revised(route: RouteOutput) -> None:
            validate_route_basis(route, draft, research, effective_depth(draft))
            unknown = [
                node.key for node in route.nodes if node.key and node.key not in allowed_keys
            ]
            if unknown:
                raise ValueError("调整路线只能保留已有 key；新增节点不要带 key")

        route = await self.backend.complete_json(
            kind="revise",
            system=ROUTE,
            user=payload,
            schema=RouteOutput,
            validate=validate_revised,
        )
        try:
            with self.db.transaction() as con:
                changed = con.execute(
                    "UPDATE courses SET route_version=route_version+1,updated_at=CURRENT_TIMESTAMP "
                    "WHERE id=? AND route_version=?",
                    (course_id, version),
                ).rowcount
                if changed != 1:
                    raise ConflictError("路线已经变了，这次调整没有应用。请看最新路线后重新说一遍")
                old_by_key = {row["key"]: row for row in original}
                kept_keys = {node.key for node in route.nodes if node.key}
                # Delete first: SQLite may reuse a removed row id for a new node. Its key changes.
                if kept_keys:
                    placeholders = ",".join("?" for _ in kept_keys)
                    con.execute(
                        f"DELETE FROM nodes WHERE course_id=? AND key NOT IN ({placeholders})",
                        (course_id, *kept_keys),
                    )
                else:
                    con.execute("DELETE FROM nodes WHERE course_id=?", (course_id,))
                for position, node in enumerate(route.nodes):
                    if node.key and node.key in old_by_key:
                        old = old_by_key[node.key]
                        old_keywords = old["keywords"]
                        inputs_changed = (
                            old["title"] != node.title
                            or old["goal"] != node.goal
                            or old["kind"] != node.kind
                            or old_keywords != node.keywords
                        )
                        current = con.execute(
                            "SELECT status,stage FROM nodes WHERE course_id=? AND key=?",
                            (course_id, node.key),
                        ).fetchone()
                        stale = (
                            inputs_changed
                            and current is not None
                            and (current["status"] == "working" or current["stage"] != "sources")
                        )
                        con.execute(
                            "UPDATE nodes SET position=?,title=?,goal=?,kind=?,why=?,"
                            "keywords_json=?,basis_json=?,content_stale=CASE WHEN ? THEN 1 "
                            "ELSE content_stale END,"
                            "updated_at=CURRENT_TIMESTAMP "
                            "WHERE course_id=? AND key=?",
                            (
                                position,
                                node.title,
                                node.goal,
                                node.kind,
                                node.why,
                                dumps(node.keywords),
                                dumps(node.basis),
                                int(stale),
                                course_id,
                                node.key,
                            ),
                        )
                    else:
                        con.execute(
                            "INSERT INTO nodes(course_id,key,position,title,goal,kind,why,"
                            "keywords_json,basis_json) "
                            "VALUES (?,?,?,?,?,?,?,?,?)",
                            (
                                course_id,
                                uuid.uuid4().hex[:12],
                                position,
                                node.title,
                                node.goal,
                                node.kind,
                                node.why,
                                dumps(node.keywords),
                                dumps(node.basis),
                            ),
                        )
                con.execute(
                    "UPDATE courses SET assumptions_json=? WHERE id=?",
                    (dumps(route.assumptions), course_id),
                )
        except ConflictError:
            raise
        except Exception as exc:
            raise RuntimeError("路线提交失败，已回滚") from exc
        return course_detail(self.db, course_id)


class ConflictError(Exception):
    pass
