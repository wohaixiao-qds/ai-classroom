import time
from typing import Any


def test_generation_three_steps_and_retry(client: Any) -> None:
    course = client.post("/api/courses").json()
    cid = course["id"]
    for text in ("我想学 Python", "做项目"):
        client.post(f"/api/courses/{cid}/chat", json={"text": text})
    route = client.post(f"/api/courses/{cid}/route").json()
    node_id = route["nodes"][0]["id"]
    assert client.post(f"/api/nodes/{node_id}/generate").status_code == 202
    for _ in range(100):
        node = client.get(f"/api/nodes/{node_id}").json()
        if node["status"] in ("ready", "error"):
            break
        time.sleep(0.01)
    assert node["status"] == "ready", node.get("error")
    assert node["knowledge"]["concepts"] and node["knowledge"]["practices"]
    assert 6 <= len(node["slides"]) <= 25
    assert client.post(f"/api/nodes/{node_id}/generate", params={"fresh": 1}).status_code == 202
