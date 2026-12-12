import asyncio
import json
from typing import Any

from app.backend import LLMError
from app.fake import FAKE_TEXT
from app.schemas import SearchHit
from app.services.generation import GenerationService


def test_enqueue_is_idempotent(client: Any) -> None:
    course = client.post("/api/courses").json()
    cid = course["id"]
    for text in ("我想学 Python", "做项目"):
        client.post(f"/api/courses/{cid}/chat", json={"text": text})
    route = client.post(f"/api/courses/{cid}/route").json()
    node_id = route["nodes"][0]["id"]
    first = client.post(f"/api/nodes/{node_id}/generate")
    second = client.post(f"/api/nodes/{node_id}/generate")
    assert first.status_code == second.status_code == 202


def test_repeated_generate_and_generate_all_enqueue_each_node_once(client: Any) -> None:
    _, nodes = _course_with_route(client)
    db = client.app.state.db
    backend = client.app.state.backend
    single = GenerationService(db, backend)
    assert single.enqueue(nodes[0]["id"]) == "queued"
    assert single.enqueue(nodes[0]["id"]) == "queued"
    assert single.queue.qsize() == 1

    all_nodes_course_id, all_nodes = _course_with_route(client)
    service = GenerationService(db, backend)

    async def enqueue_all() -> int:
        return await service.generate_all(all_nodes_course_id)

    first = asyncio.run(enqueue_all())
    second = asyncio.run(enqueue_all())
    assert first == len(all_nodes)
    assert second == 0
    assert service.queue.qsize() == len(all_nodes)
    assert db.one("SELECT status FROM nodes WHERE id=?", (nodes[0]["id"],))["status"] == "queued"


def test_fresh_generation_conflict_preserves_existing_node_data(client: Any) -> None:
    course_id, nodes = _course_with_route(client)
    target = nodes[0]
    db = client.app.state.db
    service = GenerationService(db, client.app.state.backend)
    with db.transaction() as con:
        con.execute(
            "UPDATE nodes SET status='working',stage='knowledge',knowledge_json=?,"
            "slides_md=?,content_stale=1 WHERE id=?",
            ('{"keep":true}', "# Keep", target["id"]),
        )
        con.execute(
            "INSERT INTO sources(node_id,url,title,site,snippet,status,detail,text,chars) "
            "VALUES (?,'https://example.test','资料','example.test','摘要','ok','','正文',2)",
            (target["id"],),
        )
        con.execute(
            "INSERT INTO messages(course_id,node_id,role,content) "
            "VALUES (?,?,'assistant','保留回答')",
            (course_id, target["id"]),
        )
    before = db.one("SELECT * FROM nodes WHERE id=?", (target["id"],))

    try:
        service.enqueue(target["id"], fresh=True)
    except ValueError as exc:
        assert "正在排队或生成" in str(exc)
    else:
        raise AssertionError("fresh must conflict while node generation is running")

    after = db.one("SELECT * FROM nodes WHERE id=?", (target["id"],))
    assert after == before
    assert len(db.all("SELECT * FROM sources WHERE node_id=?", (target["id"],))) == 1
    assert db.one("SELECT content FROM messages WHERE node_id=?", (target["id"],))["content"] == (
        "保留回答"
    )


def _course_with_route(client: Any) -> tuple[int, list[dict[str, Any]]]:
    course = client.post("/api/courses").json()
    course_id = course["id"]
    client.post(f"/api/courses/{course_id}/chat", json={"text": "我想学并发"})
    route = client.post(f"/api/courses/{course_id}/route").json()
    return course_id, route["nodes"]


def test_dequeued_generation_result_is_discarded_if_node_key_changes(client: Any) -> None:
    course_id, nodes = _course_with_route(client)
    target = nodes[-1]
    replacement_key = "replacement-node-key"
    db = client.app.state.db
    backend = client.app.state.backend
    gate = backend.plan(
        "search",
        pause=True,
        value=[SearchHit(title="sample", url="https://example.test", snippet="sample")],
    )
    with db.transaction() as con:
        con.execute("UPDATE nodes SET status='queued' WHERE id=?", (target["id"],))

    async def run() -> None:
        task = asyncio.create_task(
            client.app.state.generation._generate(target["id"], target["key"])
        )
        await gate.entered.wait()
        with db.transaction() as con:
            con.execute("DELETE FROM nodes WHERE id=? AND key=?", (target["id"], target["key"]))
            con.execute(
                "INSERT INTO nodes(course_id,key,position,title,goal,kind,why,keywords_json) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (
                    course_id,
                    replacement_key,
                    target["position"],
                    "替换节点",
                    "验证旧任务结果被丢弃",
                    "概念",
                    "并发测试",
                    "[]",
                ),
            )
        gate.release.set()
        await task

    asyncio.run(run())
    replacement = db.one("SELECT * FROM nodes WHERE key=?", (replacement_key,))
    assert replacement["id"] == target["id"]
    assert replacement["status"] == "empty"
    assert replacement["knowledge_json"] is None
    assert db.all("SELECT * FROM sources WHERE node_id=?", (target["id"],)) == []


def test_content_generated_while_goal_changes_stays_marked_stale(client: Any) -> None:
    course_id, nodes = _course_with_route(client)
    target = nodes[0]
    db = client.app.state.db
    backend = client.app.state.backend
    gate = backend.plan("knowledge", pause=True)
    with db.transaction() as con:
        con.execute(
            "UPDATE nodes SET status='queued',stage='knowledge' WHERE id=?", (target["id"],)
        )
        con.execute(
            "INSERT INTO sources(node_id,label,url,title,site,snippet,status,detail,text,chars) "
            "VALUES (?,'S1','https://example.test','演示资料','example.test','摘要','ok','','? ',"
            "2)",
            (target["id"],),
        )
    revised = [
        {field: node[field] for field in ("key", "title", "goal", "kind", "why", "keywords")}
        for node in nodes
    ]
    revised[0]["goal"] = "根据新的学习目标完成可观察验证"

    async def run() -> None:
        task = asyncio.create_task(
            client.app.state.generation._generate(target["id"], target["key"])
        )
        await gate.entered.wait()
        backend.plan("revise", value={"nodes": revised, "assumptions": []})
        await client.app.state.route.revise(course_id, "修改第一个节点目标")
        gate.release.set()
        await task

    asyncio.run(run())
    saved = db.one("SELECT * FROM nodes WHERE id=? AND key=?", (target["id"], target["key"]))
    assert saved["status"] == "ready", saved["error"]
    assert saved["content_stale"] == 1
    assert json.loads(saved["knowledge_json"])


def test_queued_source_stage_uses_revised_goal_without_marking_content_stale(
    client: Any,
) -> None:
    course_id, nodes = _course_with_route(client)
    target = nodes[0]
    db = client.app.state.db
    backend = client.app.state.backend
    with db.transaction() as con:
        con.execute("UPDATE nodes SET status='queued',stage='sources' WHERE id=?", (target["id"],))
    revised = [
        {field: node[field] for field in ("key", "title", "goal", "kind", "why", "keywords")}
        for node in nodes
    ]
    revised[0]["goal"] = "按更新后的目标完成验证"
    backend.plan("revise", value={"nodes": revised, "assumptions": []})

    async def revise_and_generate() -> None:
        await client.app.state.route.revise(course_id, "更新第一个节点目标")

    asyncio.run(revise_and_generate())
    revised_node = db.one("SELECT * FROM nodes WHERE id=? AND key=?", (target["id"], target["key"]))
    assert revised_node["content_stale"] == 0

    async def generate() -> None:
        await client.app.state.generation._generate(target["id"], target["key"])

    asyncio.run(generate())
    saved = db.one("SELECT * FROM nodes WHERE id=? AND key=?", (target["id"], target["key"]))
    assert saved["status"] == "ready", saved["error"]
    assert saved["content_stale"] == 0
    knowledge_call = next(call for call in backend.calls if call["kind"] == "knowledge")
    assert "按更新后的目标完成验证" in knowledge_call["user"]


def test_retry_resumes_from_failed_step_and_keeps_previous_sources(client: Any) -> None:
    _, nodes = _course_with_route(client)
    target = nodes[0]
    db = client.app.state.db
    backend = client.app.state.backend
    searches_before = sum(call["kind"] == "search" for call in backend.calls)
    fetches_before = sum(call["kind"] == "fetch" for call in backend.calls)
    with db.transaction() as con:
        con.execute(
            "UPDATE nodes SET status='queued',stage='knowledge' WHERE id=?", (target["id"],)
        )
        con.execute(
            "INSERT INTO sources(node_id,label,url,title,site,snippet,status,detail,text,chars) "
            "VALUES (?,'S1','https://example.test','演示资料','example.test','摘要','ok','',?,?)",
            (target["id"], FAKE_TEXT, len(FAKE_TEXT)),
        )
    backend.plan("knowledge", value=LLMError("临时模型错误"))

    async def generate() -> None:
        await client.app.state.generation._generate(target["id"], target["key"])

    asyncio.run(generate())
    failed = db.one("SELECT * FROM nodes WHERE id=? AND key=?", (target["id"], target["key"]))
    assert failed["status"] == "error"
    assert failed["stage"] == "knowledge"
    assert len(db.all("SELECT * FROM sources WHERE node_id=?", (target["id"],))) == 1

    with db.transaction() as con:
        con.execute("UPDATE nodes SET status='queued' WHERE id=?", (target["id"],))
    asyncio.run(generate())
    completed = db.one("SELECT * FROM nodes WHERE id=? AND key=?", (target["id"], target["key"]))
    assert completed["status"] == "ready", completed["error"]
    assert len([call for call in backend.calls if call["kind"] == "knowledge"]) == 2
    assert sum(call["kind"] == "search" for call in backend.calls) == searches_before
    assert sum(call["kind"] == "fetch" for call in backend.calls) == fetches_before
