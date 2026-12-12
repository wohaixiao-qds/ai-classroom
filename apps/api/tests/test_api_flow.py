import time
from typing import Any


def test_fake_full_flow(client: Any) -> None:
    course = client.post("/api/courses").json()
    cid = course["id"]
    assert (
        client.post(f"/api/courses/{cid}/chat", json={"text": "我想学 Python"}).status_code == 200
    )
    assert client.post(f"/api/courses/{cid}/chat", json={"text": "做项目"}).status_code == 200
    route = client.post(f"/api/courses/{cid}/route")
    assert route.status_code == 200 and len(route.json()["nodes"]) >= 3
    node_id = route.json()["nodes"][0]["id"]
    assert client.post(f"/api/nodes/{node_id}/generate").status_code == 202
    for _ in range(200):
        node = client.get(f"/api/nodes/{node_id}").json()
        if node["status"] in ("ready", "error"):
            break
        time.sleep(0.01)
    assert node["status"] == "ready", node.get("error")
    assert node["knowledge"]["concepts"] and node["knowledge"]["practices"]
    assert 6 <= len(node["slides"]) <= 25
    answer = client.post(f"/api/nodes/{node_id}/ask", json={"text": "课件以外的最新资料在哪里？"})
    assert answer.status_code == 200
    assert "event: delta" in answer.text and "event: links" in answer.text
    assert "event: done" in answer.text
    messages = client.get(f"/api/nodes/{node_id}/messages").json()
    assert messages[-1]["role"] == "assistant" and messages[-1]["error"] is None
