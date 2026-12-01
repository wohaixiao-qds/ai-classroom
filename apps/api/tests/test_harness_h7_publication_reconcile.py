"""H7: recover the legacy status write after an exact, already-approved publish."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import PropertyMock, patch

import httpx
import test_harness_end_to_end
import test_llm_response
from anthropic import Anthropic

import app.job_runner as job_runner
from app.core import catalog_store, llm
from app.core.config import settings
from app.core.job_store import bind_material, get_binding


class PublicationWritebackRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.lifecycle = test_harness_end_to_end.HarnessEndToEndTests("runTest")
        self.lifecycle.setUp()
        self.addCleanup(self.lifecycle.doCleanups)
        self.fixture = self.lifecycle.fixture

    def test_status_write_failure_replays_publish_without_authoring_or_losing_old_course(
        self,
    ) -> None:
        fixture = self.fixture
        kind, target = "request_prep", "h7-approved-publication"
        action = catalog_store.record_action(kind, target, "offline fixture")
        self.assertTrue(action["created"])
        bound_material = dict(fixture.material, _material_path=target)
        bind_material(kind, target, bound_material)

        destination = Path(settings.data_dir) / "temporary-web-public"
        destination.mkdir()
        previous = destination / "previous-approved-course.csl.json"
        previous_bytes = b"previous confirmed course bytes"
        previous.write_bytes(previous_bytes)

        authored: list[str] = []
        reviewed: list[str] = []

        def provider(request: httpx.Request) -> httpx.Response:
            data = json.loads(request.content)
            tools = {tool["name"] for tool in data.get("tools", [])}
            if tools:
                if "submit_plan" in tools:
                    name, arguments = "submit_plan", {"sections": fixture.plan}
                elif "init_course" in tools:
                    name, arguments = "init_course", {"id": "h7-course", "title": "协议课",
                        "scenario": "自学", "source_notes": [target], "depends_on": []}
                else:
                    number = 1 + authored.count("write_section")
                    section = fixture.part(f"s{number}", f"g{number}p1")
                    section["heading"] = fixture.plan[number - 1]["heading"]
                    section["blocks"][0]["text"] = fixture.quotes[number - 1]
                    section["blocks"][-1].update(fixture.plan[number - 1]["goal_check"])
                    name, arguments = "write_section", {"section": section}
                authored.append(name)
                return httpx.Response(200, headers={"content-type": "text/event-stream"},
                    content=test_harness_end_to_end.streamed_tool(name, arguments))
            prompt = data["messages"][0]["content"]
            claims = json.loads(prompt[prompt.index('[{"id": '):])
            reviewed.extend(claim["id"] for claim in claims)
            items = [{"id": claim["id"], "verdict": "supported", "reason": "固定夹具支持",
                      "issues": []} for claim in claims]
            return httpx.Response(200, json={"id": "msg-review", "type": "message",
                "role": "assistant", "model": "fixture", "stop_reason": "end_turn",
                "stop_sequence": None, "content": [{"type": "text", "text": json.dumps({
                    "items": items})}], "usage": {"input_tokens": 10, "output_tokens": 10,
                        "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}})

        sdk_requests = 0

        def record_request(request: httpx.Request) -> httpx.Response:
            nonlocal sdk_requests
            sdk_requests += 1
            return provider(request)

        client = Anthropic(api_key="fixture", base_url="https://fixture.invalid",
            max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(record_request)))
        self.addCleanup(client.close)

        original = sys.argv
        sys.argv = ["job_runner", kind, target, str(action["id"])]
        self.addCleanup(setattr, sys, "argv", original)

        done_write_attempts = 0
        real_set_status = catalog_store.set_status

        def fail_first_done_write(
            status_target: str, status: str, detail: str | None = None, *,
            action_id: int | None = None,
        ) -> None:
            nonlocal done_write_attempts
            if status == "done":
                done_write_attempts += 1
                if done_write_attempts == 1:
                    raise OSError("injected status write failure after publication")
            real_set_status(status_target, status, detail, action_id=action_id)

        def fixture_note(relative_path: str) -> dict[str, object]:
            self.assertEqual(relative_path, target)
            return dict(fixture.material, _material_path=target)

        with (
            patch.object(type(settings), "web_public_courses", new_callable=PropertyMock,
                         return_value=destination),
            patch("app.core.job_store.incomplete_course_ids", return_value=set()),
            patch("app.agent.prep._material_from_note", side_effect=fixture_note),
            patch.object(llm, "_raw_client", return_value=client),
            patch("app.services.outline_attribution.attribute_all",
                  return_value={"placements": [], "unplaceable": []}),
            patch.object(job_runner, "set_status", side_effect=fail_first_done_write),
        ):
            with self.assertRaisesRegex(OSError, "injected status write failure"):
                job_runner._main()

            current_binding = get_binding(kind, target)
            self.assertIsNotNone(current_binding)
            assert current_binding is not None
            published_id = current_binding["course_id"]
            published = destination / f"{published_id}.csl.json"
            source = settings.courses_dir / published.name
            source_bytes = source.read_bytes()
            first_published_bytes = published.read_bytes()
            self.assertEqual(first_published_bytes, source_bytes)
            first_request_count = sdk_requests
            self.assertEqual(catalog_store.latest_job(kind, target)["status"], "running")
            self.assertEqual(previous.read_bytes(), previous_bytes)

            self.assertEqual(job_runner._main(), 0)
            self.assertEqual(published.read_bytes(), first_published_bytes)
            self.assertEqual(source.read_bytes(), source_bytes)
            self.assertEqual(catalog_store.latest_job(kind, target)["status"], "done")
            self.assertEqual(sdk_requests, first_request_count)

        self.assertEqual(authored, ["submit_plan", "init_course"] + ["write_section"] * 3)
        self.assertTrue(any(claim.endswith(":plan") for claim in reviewed))
        self.assertTrue(any(claim.startswith("s1:") for claim in reviewed))
        self.assertEqual(done_write_attempts, 2)
        self.assertEqual(previous.read_bytes(), previous_bytes)


class ProviderFailureTaxonomyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_llm_response.LLMResponseTests("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_http_failure_classes_are_bounded_and_keep_usage_unknown(self) -> None:
        fixture = self.fixture
        with (patch.object(llm.settings, "zhipu_api_key_backup", ""),
              patch.object(llm, "_using_backup", False)):
            for status, retryable in ((401, False), (403, False), (408, True), (418, False),
                                      (429, True), (500, True), (503, True), (599, True)):
                with self.subTest(status=status):
                    fixture.status_code = status
                    fixture.content_type = "application/json"
                    fixture.body = b'{"error":{"type":"fixture"}}'
                    fixture.requests.clear()
                    with self.assertRaises(Exception) as caught:
                        fixture.create()
                    failure = llm.describe_call_error(caught.exception)
                    self.assertIsNotNone(failure)
                    assert failure is not None
                    self.assertEqual(failure["diagnostic"]["status_code"], status)
                    self.assertEqual(failure["retryable"], retryable)
                    self.assertFalse(failure["usage_complete"])
                    self.assertEqual(failure["known_usage"], {})
                    self.assertEqual(len(fixture.requests), 1)

    def test_pre_response_timeout_is_retryable_once_with_usage_unknown(self) -> None:
        requests: list[str] = []

        def timeout(request: httpx.Request) -> httpx.Response:
            requests.append(request.url.path)
            raise httpx.ReadTimeout("isolated timeout", request=request)

        client = Anthropic(api_key="fixture", base_url="https://fixture.invalid", max_retries=0,
                           http_client=httpx.Client(transport=httpx.MockTransport(timeout)))
        self.addCleanup(client.close)
        with patch.object(llm, "_raw_client", return_value=client):
            with self.assertRaises(Exception) as caught:
                self.fixture.create()
        failure = llm.describe_call_error(caught.exception)
        self.assertIsNotNone(failure)
        assert failure is not None
        self.assertTrue(failure["retryable"])
        self.assertFalse(failure["usage_complete"])
        self.assertEqual(failure["known_usage"], {})
        self.assertEqual(len(requests), 1)
