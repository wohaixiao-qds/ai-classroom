import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from app.schemas import Draft

DDL = """
CREATE TABLE courses (
 id INTEGER PRIMARY KEY, title TEXT NOT NULL, draft_json TEXT NOT NULL,
 ask_count INTEGER NOT NULL DEFAULT 0, ready INTEGER NOT NULL DEFAULT 0,
 route_version INTEGER NOT NULL DEFAULT 0, route_notice TEXT,
 route_research_json TEXT NOT NULL DEFAULT '[]', assumptions_json TEXT NOT NULL DEFAULT '[]',
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE nodes (
 id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
 key TEXT NOT NULL UNIQUE, position INTEGER NOT NULL, title TEXT NOT NULL, goal TEXT NOT NULL,
 kind TEXT NOT NULL, why TEXT NOT NULL, keywords_json TEXT NOT NULL,
 basis_json TEXT NOT NULL DEFAULT '[]',
 status TEXT NOT NULL DEFAULT 'empty', stage TEXT NOT NULL DEFAULT 'sources', error TEXT,
 knowledge_json TEXT, slides_md TEXT, content_stale INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE sources (
 id INTEGER PRIMARY KEY, node_id INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
 label TEXT, url TEXT NOT NULL, title TEXT NOT NULL, site TEXT NOT NULL, published_at TEXT,
 snippet TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL, text TEXT NOT NULL,
 chars INTEGER NOT NULL, fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 content_hash TEXT NOT NULL DEFAULT '', tier TEXT NOT NULL DEFAULT 'C'
);
CREATE TABLE messages (
 id INTEGER PRIMARY KEY, course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
 node_id INTEGER REFERENCES nodes(id) ON DELETE CASCADE, role TEXT NOT NULL, content TEXT NOT NULL,
 links_json TEXT NOT NULL DEFAULT '[]', error TEXT,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX nodes_course ON nodes(course_id, position);
CREATE INDEX sources_node ON sources(node_id);
CREATE INDEX messages_conversation ON messages(course_id, node_id, id);
PRAGMA user_version=2;
"""
OPENING = "想学什么？说说你的目标，我们一起把它变成一条能走下去的学习路线。"


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    def connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.path, timeout=5)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        return con

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as con:
            version = con.execute("PRAGMA user_version").fetchone()[0]
            tables = con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if version not in (0, 1, 2) or (version == 0 and tables):
                raise RuntimeError("数据库版本不匹配，未修改数据；请核对应用版本与数据库备份")
            con.execute("PRAGMA journal_mode=WAL")
            if version == 0:
                con.executescript(DDL)
            elif version == 1:
                # SQLite DDL is transactional when BEGIN is explicit (no executescript here).
                con.execute("BEGIN IMMEDIATE")
                con.execute("ALTER TABLE sources ADD COLUMN content_hash TEXT NOT NULL DEFAULT ''")
                con.execute("ALTER TABLE sources ADD COLUMN tier TEXT NOT NULL DEFAULT 'C'")
                con.execute("ALTER TABLE nodes ADD COLUMN basis_json TEXT NOT NULL DEFAULT '[]'")
                con.execute("PRAGMA user_version=2")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        con = self.connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    def all(self, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        con = self.connect()
        try:
            return [dict(row) for row in con.execute(sql, args).fetchall()]
        finally:
            con.close()

    def one(self, sql: str, args: tuple[Any, ...] = ()) -> dict[str, Any]:
        rows = self.all(sql, args)
        if not rows:
            raise HTTPException(404, "这门学习或这一节不存在，请回到学习列表")
        return rows[0]

    def create_course(self) -> int:
        with self.transaction() as con:
            cursor = con.execute(
                "INSERT INTO courses(title,draft_json) VALUES (?,?)",
                ("新学习", Draft().model_dump_json()),
            )
            assert cursor.lastrowid is not None
            course_id = cursor.lastrowid
            con.execute(
                "INSERT INTO messages(course_id,role,content) VALUES (?,'assistant',?)",
                (course_id, OPENING),
            )
        return course_id

    def messages(self, course_id: int, node_id: int | None = None) -> list[dict[str, Any]]:
        rows = self.all(
            "SELECT * FROM messages WHERE course_id=? AND node_id IS ? ORDER BY id",
            (course_id, node_id),
        )
        return [
            {
                "id": row["id"],
                "role": row["role"],
                "content": row["content"],
                "links": json.loads(row["links_json"]),
                "error": row["error"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def recover(self) -> None:
        with self.transaction() as con:
            con.execute(
                "UPDATE nodes SET status='error',error=? WHERE status IN ('working','queued')",
                ("服务重启时被打断，点重试继续",),
            )
            rows = con.execute(
                "SELECT m.* FROM messages m WHERE m.node_id IS NOT NULL AND m.role='user' "
                "AND m.id=(SELECT MAX(id) FROM messages WHERE node_id=m.node_id)"
            ).fetchall()
            for row in rows:
                con.execute(
                    "INSERT INTO messages(course_id,node_id,role,content,error) "
                    "VALUES (?,?,'assistant','',?)",
                    (row["course_id"], row["node_id"], "服务重启，这条提问没有得到回答"),
                )


def node_fields(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "course_id": row["course_id"],
        "key": row["key"],
        "position": row["position"],
        "title": row["title"],
        "goal": row["goal"],
        "kind": row["kind"],
        "why": row["why"],
        "status": row["status"],
        "stage": row["stage"],
        "error": row["error"],
        "keywords": json.loads(row["keywords_json"]),
        "basis": json.loads(row.get("basis_json", "[]")),
        "content_stale": bool(row["content_stale"]),
    }


def course_detail(db: Database, course_id: int) -> dict[str, Any]:
    row = db.one("SELECT * FROM courses WHERE id=?", (course_id,))
    return {
        **row,
        "draft": json.loads(row["draft_json"]),
        "ready": bool(row["ready"]),
        "assumptions": json.loads(row["assumptions_json"]),
        "research": json.loads(row["route_research_json"]),
        "nodes": [
            node_fields(node)
            for node in db.all(
                "SELECT * FROM nodes WHERE course_id=? ORDER BY position", (course_id,)
            )
        ],
    }
