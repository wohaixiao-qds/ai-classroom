import sqlite3
from pathlib import Path

import pytest

from app.db import Database


def test_database_schema_and_route_version(db_path: Path) -> None:
    db = Database(db_path)
    db.initialize()
    course_id = db.create_course()
    row = db.one("SELECT route_version FROM courses WHERE id=?", (course_id,))
    assert row["route_version"] == 0
    with db.transaction() as con:
        con.execute(
            "INSERT INTO nodes(course_id,key,position,title,goal,kind,why,keywords_json) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (course_id, "k", 0, "标题", "目标", "概念", "原因", "[]"),
        )
    with db.transaction() as con:
        con.execute("DELETE FROM courses WHERE id=?", (course_id,))
    assert db.all("SELECT * FROM nodes") == []


def test_database_rejects_unknown_schema(tmp_path: Path) -> None:
    path = tmp_path / "bad.db"
    con = sqlite3.connect(path)
    con.execute("PRAGMA user_version=99")
    con.commit()
    con.close()
    with pytest.raises(RuntimeError):
        Database(path).initialize()


def test_recovery_uses_message_ids_when_timestamps_are_equal(db_path: Path) -> None:
    db = Database(db_path)
    db.initialize()
    course_id = db.create_course()
    with db.transaction() as con:
        cursor = con.execute(
            "INSERT INTO nodes(course_id,key,position,title,goal,kind,why,keywords_json) "
            "VALUES (?, 'recover', 0, '标题', '目标', '概念', '原因', '[]')",
            (course_id,),
        )
        assert cursor.lastrowid is not None
        node_id = cursor.lastrowid
        for role, content in [
            ("user", "上一问"),
            ("assistant", "上一答"),
            ("user", "最后一问"),
        ]:
            con.execute(
                "INSERT INTO messages(course_id,node_id,role,content,created_at) "
                "VALUES (?,?,?,?, '2026-01-01 00:00:00')",
                (course_id, node_id, role, content),
            )
        con.execute("UPDATE nodes SET status='working' WHERE id=?", (node_id,))

    db.recover()
    messages = db.messages(course_id, node_id)
    assert [message["role"] for message in messages[-2:]] == ["user", "assistant"]
    assert messages[-1]["content"] == ""
    assert messages[-1]["error"] == "服务重启，这条提问没有得到回答"
    assert db.one("SELECT status FROM nodes WHERE id=?", (node_id,))["status"] == "error"
