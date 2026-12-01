from __future__ import annotations

import contextlib
import io
import json
import traceback
import unittest
from typing import Any
from unittest.mock import patch

import httpx
from anthropic import Anthropic

from app.core import llm


def stream_body(
    arguments: str = '{"id":"s1"}',
    *,
    stop: str = "tool_use",
    finish: bool = True,
    close_block: bool = True,
) -> bytes:
    events: list[dict[str, Any]] = [
        {
            "type": "message_start",
            "message": {
                "id": "msg-fixture",
                "type": "message",
                "role": "assistant",
                "model": "fixture",
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 7, "output_tokens": 0},
            },
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "tool_use",
                "id": "tool-fixture",
                "name": "write_section",
                "input": {},
            },
        },
    ]
    split = max(1, len(arguments) // 2)
    for fragment in (arguments[:split], arguments[split:]):
        events.append(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": fragment},
            }
        )
    if close_block:
        events.append({"type": "content_block_stop", "index": 0})
    events.append(
        {
            "type": "message_delta",
            "delta": {"stop_reason": stop, "stop_sequence": None},
            "usage": {"output_tokens": 32},
        }
    )
    if finish:
        events.append({"type": "message_stop"})
    return "".join(
        f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
    ).encode()


class LLMResponseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.responses: list[httpx.Response] = []
        self.body = stream_body()
        self.content_type = "text/event-stream"
        self.status_code = 200
        self.logs = io.StringIO()

        def respond(request: httpx.Request) -> httpx.Response:
            self.requests.append(json.loads(request.content))
            response = httpx.Response(
                self.status_code,
                content=self.body,
                headers={
                    "content-type": self.content_type,
                    "request-id": "req-fixture",
                },
            )
            self.responses.append(response)
            return response

        self.client = Anthropic(
            api_key="fixture-credential",
            base_url="https://invalid.local/secret-endpoint",
            max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(respond)),
        )
        self.addCleanup(self.client.close)
        self.enterContext(patch.object(llm, "_raw_client", return_value=self.client))
        self.enterContext(contextlib.redirect_stdout(self.logs))

    def create(self, *, collect_stream: bool = True) -> Any:
        return llm._ObservedMessages({}).create(
            model="fixture",
            max_tokens=128,
            collect_stream=collect_stream,
            messages=[{"role": "user", "content": "fixture-private-prompt"}],
            tools=[{"name": "write_section", "input_schema": {"type": "object"}}],
        )

    def test_collects_real_sdk_stream_without_nonstream_conversion(self) -> None:
        message = self.create()
        self.assertTrue(self.requests[0]["stream"])
        self.assertNotIn("collect_stream", self.requests[0])
        self.assertEqual(message.content[0].input, {"id": "s1"})
        self.assertEqual(message.stop_reason, "tool_use")
        self.assertEqual(message.usage.input_tokens, 7)
        self.assertEqual(message.usage.output_tokens, 32)
        self.assertTrue(self.responses[0].is_closed)

    def test_empty_http_200_is_a_diagnosable_response_error(self) -> None:
        self.body, self.content_type = b"", "application/json"
        with self.assertRaises(llm.LLMResponseError) as caught:
            self.create()
        failure = llm.describe_call_error(caught.exception)
        assert failure is not None
        self.assertTrue(failure["retryable"])
        self.assertEqual(failure["diagnostic"]["status_code"], 200)
        self.assertEqual(failure["diagnostic"]["content_type"], "application/json")
        self.assertEqual(failure["diagnostic"]["response_bytes"], 0)
        self.assertEqual(len(self.requests), 1)

    def test_partial_json_cannot_be_accepted_by_the_sdk_partial_parser(self) -> None:
        self.body = stream_body('{"id":"s1","private":"fixture-private-value"')
        with self.assertRaises(llm.LLMResponseError):
            self.create()
        self.assertNotIn("fixture-private", self.logs.getvalue())
        self.assertTrue(self.responses[0].is_closed)

    def test_sdk_parse_exception_does_not_leak_arguments_or_prompt(self) -> None:
        self.body = stream_body('{"private":"fixture-private-value","bad":invalid}')
        with self.assertRaises(llm.LLMResponseError) as caught:
            self.create()
        rendered = "".join(traceback.format_exception(caught.exception))
        for secret in ("fixture-private", "fixture-credential", "secret-endpoint"):
            self.assertNotIn(secret, self.logs.getvalue())
            self.assertNotIn(secret, rendered)

    def test_valid_looking_tool_is_rejected_when_stream_ends_early(self) -> None:
        self.body = stream_body(finish=False)
        with self.assertRaises(llm.LLMResponseError) as caught:
            self.create()
        self.assertEqual(caught.exception.kind, "incomplete_stream")
        self.assertEqual(caught.exception.usage["output_tokens"], 32)
        self.assertFalse(caught.exception.usage_complete)

    def test_missing_block_stop_is_rejected(self) -> None:
        self.body = stream_body(close_block=False)
        with self.assertRaises(llm.LLMResponseError) as caught:
            self.create()
        self.assertEqual(caught.exception.kind, "incomplete_message")

    def test_invalid_stream_block_index_is_a_safe_protocol_failure(self) -> None:
        self.body = stream_body().replace(b'"index": 0', b'"index": 9')
        with self.assertRaises(llm.LLMResponseError) as caught:
            self.create()
        self.assertEqual(caught.exception.kind, "invalid_stream_json")

    def test_stream_error_event_is_retryable_without_leaking_server_message(self) -> None:
        self.body = (
            b'event: error\ndata: {"type":"error","error":'
            b'{"type":"overloaded_error","message":"fixture-private-value"}}\n\n'
        )
        with self.assertRaises(llm.LLMResponseError) as caught:
            self.create()
        self.assertEqual(caught.exception.kind, "stream_error")
        self.assertEqual(caught.exception.diagnostic["status_code"], 200)
        self.assertNotIn("fixture-private", self.logs.getvalue())

    def test_transport_failure_inside_stream_preserves_known_usage(self) -> None:
        prefix = stream_body().split(b"event: content_block_start", 1)[0]

        class BrokenStream(httpx.SyncByteStream):
            def __iter__(self) -> Any:
                yield prefix
                raise httpx.ReadError("fixture-private-wire-error")

        def respond(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, stream=BrokenStream()
            )

        with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
            with self.client.with_options(http_client=transport) as client:
                with patch.object(llm, "_raw_client", return_value=client):
                    with self.assertRaises(llm.LLMResponseError) as caught:
                        self.create()
        self.assertEqual(caught.exception.kind, "stream_transport_error")
        self.assertEqual(caught.exception.usage["input_tokens"], 7)
        self.assertNotIn("fixture-private", self.logs.getvalue())

    def test_token_cut_is_reported_to_caller_without_executing_or_repairing_json(self) -> None:
        self.body = stream_body('{"id":"s1"', stop="max_tokens")
        message = self.create()
        self.assertEqual(message.stop_reason, "max_tokens")
        self.assertEqual(message.usage.output_tokens, 32)

    def test_non_object_tool_arguments_are_rejected(self) -> None:
        self.body = stream_body('["s1"]')
        with self.assertRaises(llm.LLMResponseError):
            self.create()

    def test_http_failure_diagnostic_does_not_include_server_body(self) -> None:
        self.status_code, self.content_type = 503, "application/json; private=secret"
        self.body = b'{"error":{"type":"api_error","message":"fixture-private-value"}}'
        with self.assertRaises(Exception) as caught:
            self.create()
        failure = llm.describe_call_error(caught.exception)
        assert failure is not None
        self.assertTrue(failure["retryable"])
        self.assertEqual(failure["diagnostic"]["status_code"], 503)
        self.assertNotIn("fixture-private", self.logs.getvalue())
        self.assertEqual(len(self.requests), 1)

    def test_default_nonstream_call_is_unchanged(self) -> None:
        self.content_type = "application/json"
        self.body = json.dumps(
            {
                "id": "msg-fixture",
                "type": "message",
                "role": "assistant",
                "model": "fixture",
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 7, "output_tokens": 1},
            }
        ).encode()
        self.assertEqual(self.create(collect_stream=False).content[0].text, "ok")
        self.assertFalse(self.requests[0].get("stream", False))


if __name__ == "__main__":
    unittest.main()
