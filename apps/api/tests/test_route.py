import asyncio
from typing import Any

import pytest

from app.services.route import ConflictError


def _course_with_route(client: Any) -> int:
    course = client.post("/api/courses").json()
    cid = course["id"]
    for text in ("我想学 Python", "做项目"):
        client.post(f"/api/courses/{cid}/chat", json={"text": text})
    assert client.post(f"/api/courses/{cid}/route").status_code == 200
    return int(cid)


def test_route_version_and_revision(client: Any) -> None:
    cid = _course_with_route(client)
    assert client.get(f"/api/courses/{cid}").json()["route_version"] == 1
    revised = client.post(f"/api/courses/{cid}/route/revise", json={"text": "加强复盘"})
    assert revised.status_code == 200
    assert client.get(f"/api/courses/{cid}").json()["route_version"] == 2
    again = client.post(f"/api/courses/{cid}/route")
    assert again.status_code == 409
    assert client.get(f"/api/courses/{cid}").json()["route_version"] == 2


def test_successful_revision_increments_five_to_six_only_once(client: Any) -> None:
    cid = _course_with_route(client)
    with client.app.state.db.transaction() as con:
        con.execute("UPDATE courses SET route_version=5 WHERE id=?", (cid,))
    assert (
        client.post(f"/api/courses/{cid}/route/revise", json={"text": "加强复盘"}).status_code
        == 200
    )
    assert client.get(f"/api/courses/{cid}").json()["route_version"] == 6


def test_concurrent_initial_routes_only_commit_once(client: Any) -> None:
    cid = client.post("/api/courses").json()["id"]
    client.post(f"/api/courses/{cid}/chat", json={"text": "学习并发"})
    service = client.app.state.route
    backend = client.app.state.backend
    first_gate = backend.plan("route", pause=True)
    second_gate = backend.plan("route", pause=True)

    async def run() -> None:
        first = asyncio.create_task(service.create(cid))
        await first_gate.entered.wait()
        second = asyncio.create_task(service.create(cid))
        await second_gate.entered.wait()
        first_gate.release.set()
        await first
        second_gate.release.set()
        with pytest.raises(ConflictError):
            await second

    asyncio.run(run())
    course = client.get(f"/api/courses/{cid}").json()
    assert course["route_version"] == 1
    assert len(course["nodes"]) == 5


def test_chat_during_initial_route_keeps_new_draft_and_route_research(client: Any) -> None:
    cid = client.post("/api/courses").json()["id"]
    client.post(f"/api/courses/{cid}/chat", json={"text": "学习并发"})
    gate = client.app.state.backend.plan("route", pause=True)

    async def run() -> None:
        task = asyncio.create_task(client.app.state.route.create(cid))
        await gate.entered.wait()
        result = await client.app.state.intent.chat(cid, "已有 Python 基础")
        assert result.draft.basis.value == "已有 Python 基础"
        gate.release.set()
        await task

    asyncio.run(run())
    course = client.get(f"/api/courses/{cid}").json()
    assert course["route_version"] == 1
    assert course["draft"]["basis"]["value"] == "已有 Python 基础"
    assert course["research"]
    again = client.post(f"/api/courses/{cid}/route")
    assert again.status_code == 409
    assert client.get(f"/api/courses/{cid}").json()["route_version"] == 1


def test_revise_without_route_is_conflict(client: Any) -> None:
    cid = client.post("/api/courses").json()["id"]
    assert client.post(f"/api/courses/{cid}/route/revise", json={"text": "新增"}).status_code == 409


def test_route_concurrent_revision_conflict(client: Any) -> None:
    cid = _course_with_route(client)
    service = client.app.state.route
    nodes = client.get(f"/api/courses/{cid}").json()["nodes"]
    output = {
        "nodes": [
            {field: node[field] for field in ("key", "title", "goal", "kind", "why", "keywords")}
            for node in nodes
        ],
        "assumptions": [],
    }
    first_step = service.backend.plan("revise", pause=True, value=output)
    second_step = service.backend.plan("revise", pause=True, value=output)

    async def run() -> None:
        first = asyncio.create_task(service.revise(cid, "甲"))
        await service.backend.steps["revise"][0].entered.wait()
        second = asyncio.create_task(service.revise(cid, "乙"))
        await second_step.entered.wait()
        first_step.release.set()
        await first
        second_step.release.set()
        with pytest.raises(ConflictError):
            await second

    asyncio.run(run())
    assert client.get(f"/api/courses/{cid}").json()["route_version"] == 2


@pytest.mark.parametrize("first_finishes_first", [True, False])
def test_competing_revisions_keep_the_first_committed_route(
    client: Any, first_finishes_first: bool
) -> None:
    cid = _course_with_route(client)
    service = client.app.state.route
    original = client.get(f"/api/courses/{cid}").json()["nodes"]
    outputs = []
    for title in ("先提交标题", "后提交标题"):
        nodes = [
            {field: node[field] for field in ("key", "title", "goal", "kind", "why", "keywords")}
            for node in original
        ]
        nodes[0]["title"] = title
        outputs.append({"nodes": nodes, "assumptions": []})
    first_gate = service.backend.plan("revise", pause=True, value=outputs[0])
    second_gate = service.backend.plan("revise", pause=True, value=outputs[1])

    async def run() -> None:
        first = asyncio.create_task(service.revise(cid, "甲"))
        await first_gate.entered.wait()
        second = asyncio.create_task(service.revise(cid, "乙"))
        await second_gate.entered.wait()
        winner, loser = (first, second) if first_finishes_first else (second, first)
        (first_gate if first_finishes_first else second_gate).release.set()
        await winner
        (second_gate if first_finishes_first else first_gate).release.set()
        with pytest.raises(ConflictError):
            await loser

    asyncio.run(run())
    course = client.get(f"/api/courses/{cid}").json()
    assert course["route_version"] == 2
    assert course["nodes"][0]["title"] == ("先提交标题" if first_finishes_first else "后提交标题")


@pytest.mark.parametrize("commit_order", ["add-first", "keep-first"])
def test_competing_revisions_preserve_or_reject_added_node(client: Any, commit_order: str) -> None:
    cid = _course_with_route(client)
    service = client.app.state.route
    original = client.get(f"/api/courses/{cid}").json()["nodes"]
    keep = [
        {field: node[field] for field in ("key", "title", "goal", "kind", "why", "keywords")}
        for node in original
    ]
    added = [dict(node) for node in keep]
    added[-1] = {
        "title": "并发新增节点",
        "goal": "验证新增节点会被保留",
        "kind": "概念",
        "why": "测试路线冲突",
        "keywords": ["并发"],
    }
    add_gate = service.backend.plan("revise", pause=True, value={"nodes": added, "assumptions": []})
    keep_gate = service.backend.plan("revise", pause=True, value={"nodes": keep, "assumptions": []})

    async def run() -> None:
        adding = asyncio.create_task(service.revise(cid, "添加"))
        await add_gate.entered.wait()
        keeping = asyncio.create_task(service.revise(cid, "保留"))
        await keep_gate.entered.wait()
        if commit_order == "add-first":
            add_gate.release.set()
            await adding
            keep_gate.release.set()
            with pytest.raises(ConflictError):
                await keeping
        else:
            keep_gate.release.set()
            await keeping
            add_gate.release.set()
            with pytest.raises(ConflictError):
                await adding

    asyncio.run(run())
    course = client.get(f"/api/courses/{cid}").json()
    assert course["route_version"] == 2
    assert any(node["title"] == "并发新增节点" for node in course["nodes"]) == (
        commit_order == "add-first"
    )


def test_route_commit_failure_rolls_back_nodes_and_version(client: Any) -> None:
    cid = client.post("/api/courses").json()["id"]
    client.post(f"/api/courses/{cid}/chat", json={"text": "我想学事务"})
    db = client.app.state.db
    with db.transaction() as con:
        con.execute(
            "CREATE TRIGGER fail_route_node BEFORE INSERT ON nodes "
            "WHEN NEW.title='触发回滚' BEGIN SELECT RAISE(ABORT,'test failure'); END"
        )
    output = {
        "nodes": [
            {
                "title": "触发回滚",
                "goal": "验证提交回滚",
                "kind": "概念",
                "why": "测试事务",
                "keywords": ["回滚"],
            },
            {
                "title": "第二节点",
                "goal": "验证节点数量",
                "kind": "实操",
                "why": "测试事务",
                "keywords": ["回滚"],
            },
            {
                "title": "第三节点",
                "goal": "验证原子提交",
                "kind": "概念",
                "why": "测试事务",
                "keywords": ["回滚"],
            },
        ],
        "assumptions": [],
    }
    client.app.state.backend.plan("route", value=output)
    result = client.post(f"/api/courses/{cid}/route")
    assert result.status_code == 500
    course = client.get(f"/api/courses/{cid}").json()
    assert course["route_version"] == 0
    assert course["nodes"] == []


def test_revision_commit_failure_rolls_back_route_and_cascades(client: Any) -> None:
    cid = _course_with_route(client)
    db = client.app.state.db
    before = client.get(f"/api/courses/{cid}").json()
    second = before["nodes"][1]
    with db.transaction() as con:
        con.execute("UPDATE courses SET route_version=5 WHERE id=?", (cid,))
        con.execute(
            "INSERT INTO sources(node_id,url,title,site,snippet,status,detail,text,chars) "
            "VALUES (?, 'https://example.test', '资料', 'example.test', "
            "'摘要', 'ok', '', '正文', 2)",
            (second["id"],),
        )
        con.execute(
            "INSERT INTO messages(course_id,node_id,role,content) VALUES (?,?,'user','保留记录')",
            (cid, second["id"]),
        )
        con.execute(
            "CREATE TRIGGER fail_revision BEFORE UPDATE OF title ON nodes "
            "WHEN NEW.title='触发回滚' BEGIN SELECT RAISE(ABORT,'test failure'); END"
        )
    nodes = [
        {field: node[field] for field in ("key", "title", "goal", "kind", "why", "keywords")}
        for node in before["nodes"]
        if node["id"] != second["id"]
    ]
    nodes[0]["title"] = "触发回滚"
    client.app.state.backend.plan("revise", value={"nodes": nodes, "assumptions": []})
    result = client.post(f"/api/courses/{cid}/route/revise", json={"text": "改名"})
    assert result.status_code == 500
    after = client.get(f"/api/courses/{cid}").json()
    assert after["route_version"] == 5
    assert after["nodes"] == before["nodes"]
    assert db.one("SELECT COUNT(*) AS n FROM sources WHERE node_id=?", (second["id"],))["n"] == 1
    assert (
        db.one("SELECT content FROM messages WHERE node_id=? AND role='user'", (second["id"],))[
            "content"
        ]
        == "保留记录"
    )


def test_revision_preserves_kept_content_marks_stale_and_cascades_removed_node(
    client: Any,
) -> None:
    cid = _course_with_route(client)
    db = client.app.state.db
    before = client.get(f"/api/courses/{cid}").json()
    first, second, removed = before["nodes"][:3]
    with db.transaction() as con:
        con.execute(
            "UPDATE nodes SET status='error',stage='knowledge',knowledge_json=? WHERE id=?",
            ('{"kept":true}', first["id"]),
        )
        con.execute("UPDATE nodes SET status='queued',stage='sources' WHERE id=?", (second["id"],))
        for node_id in (first["id"], removed["id"]):
            con.execute(
                "INSERT INTO sources(node_id,url,title,site,snippet,status,detail,text,chars) "
                "VALUES (?, 'https://example.test', '资料', 'example.test', '摘要', 'ok', '', "
                "'正文', 2)",
                (node_id,),
            )
            con.execute(
                "INSERT INTO messages(course_id,node_id,role,content) "
                "VALUES (?,?,'assistant','保留答疑')",
                (cid, node_id),
            )
    revised_nodes = [
        {field: node[field] for field in ("key", "title", "goal", "kind", "why", "keywords")}
        for node in (first, second)
    ]
    revised_nodes[0]["goal"] = "完成更新后的目标并验证结果"
    revised_nodes[1]["goal"] = "完成尚无产出的新目标并验证结果"
    revised_nodes.append(
        {
            "title": "新节点",
            "goal": "建立路线的新节点并进行实践",
            "kind": "实操",
            "why": "补充路线",
            "keywords": ["新增"],
        }
    )
    client.app.state.backend.plan("revise", value={"nodes": revised_nodes, "assumptions": []})
    response = client.post(f"/api/courses/{cid}/route/revise", json={"text": "调整目标"})
    assert response.status_code == 200
    course = client.get(f"/api/courses/{cid}").json()
    current = {node["key"]: node for node in course["nodes"]}
    assert course["route_version"] == 2
    assert current[first["key"]]["content_stale"] is True
    assert current[second["key"]]["content_stale"] is False
    assert db.one("SELECT knowledge_json FROM nodes WHERE id=?", (first["id"],))["knowledge_json"]
    assert db.one("SELECT COUNT(*) AS n FROM sources WHERE node_id=?", (first["id"],))["n"] == 1
    assert db.one("SELECT COUNT(*) AS n FROM messages WHERE node_id=?", (first["id"],))["n"] == 1
    assert db.all("SELECT * FROM nodes WHERE key=?", (removed["key"],)) == []
    assert db.all("SELECT * FROM sources WHERE node_id=?", (removed["id"],)) == []
    assert db.all("SELECT * FROM messages WHERE node_id=?", (removed["id"],)) == []
