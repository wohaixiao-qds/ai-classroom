from __future__ import annotations

import copy
import json
import unittest
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import test_llm_response
import test_plan_evidence
import test_prep_call_recovery
from test_prep_recovery import plan_issue, response

from app.agent import prep
from app.core import llm
from app.services import evidence_review, publication


class TransportReserveTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_prep_call_recovery.PrepCallRecoveryTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def remaining_last_turn(self) -> None:
        path = prep._plan_path("test")
        saved = json.loads(path.read_text())
        saved["runtime"]["stage_calls"] = {"section:s1": 4}
        path.write_text(json.dumps(saved))

    def test_last_content_turn_can_recover_one_transport_failure(self) -> None:
        self.remaining_last_turn()
        result = self.fixture.run_calls(
            [llm.LLMResponseError("stream_error"), *self.fixture.completed_sections()]
        )
        self.assertTrue(result["ok"], result["report"])
        self.assertEqual(result["stage_calls"]["section:s1"], 6)
        self.assertEqual(result["transport_retries"], {"section:s1": 1})
        self.assertEqual(result["course"]["sections"][0]["id"], "s1")
        saved = json.loads(prep._plan_path("test").read_text())
        self.assertEqual(saved["runtime"]["transport_retries"], result["transport_retries"])

    def test_repeated_transport_failure_stops_and_resume_cannot_reset_reserve(self) -> None:
        self.remaining_last_turn()
        result = self.fixture.run_calls([llm.LLMResponseError("stream_error")] * 2)
        self.assertFalse(result["ok"])
        self.assertEqual(self.fixture.client.messages.create.call_count, 2)
        self.assertEqual(result["transport_retries"]["section:s1"], 1)
        self.fixture.client.messages.create.reset_mock()
        resumed = self.fixture.run_calls([])
        self.fixture.client.messages.create.assert_not_called()
        self.assertFalse(resumed["ok"])
        self.assertEqual(resumed["transport_retries"], result["transport_retries"])

    def test_historical_failure_does_not_get_retroactive_reserve(self) -> None:
        path = prep._plan_path("test")
        saved = json.loads(path.read_text())
        saved["runtime"]["stage_calls"] = {"section:s1": 5}
        saved["runtime"]["call_failures"] = {
            "section:s1": [{"call": 5, "kind": "stream_error", "retryable": True}]
        }
        saved["runtime"].pop("transport_retries", None)
        path.write_text(json.dumps(saved))
        result = self.fixture.run_calls(self.fixture.completed_sections()[1:])
        self.assertFalse(result["ok"])
        self.assertEqual(self.fixture.client.messages.create.call_count, 2)
        self.assertEqual([part["id"] for part in result["course"]["sections"]], ["s2", "s3"])
        self.assertEqual(result["transport_retries"], {})

    def test_reserve_without_matching_transport_failure_is_corrupt(self) -> None:
        path = prep._plan_path("test")
        saved = json.loads(path.read_text())
        saved["runtime"]["transport_retries"] = {"section:s1": 1}
        path.write_text(json.dumps(saved))
        with self.assertRaisesRegex(ValueError, "传输重试预算"):
            self.fixture.run_calls([])
        self.fixture.client.messages.create.assert_not_called()

    def test_protocol_parse_error_does_not_consume_transport_reserve(self) -> None:
        result = self.fixture.run_calls(
            [test_prep_call_recovery.json_error(), *self.fixture.completed_sections()]
        )
        self.assertTrue(result["ok"], result["report"])
        self.assertEqual(result["transport_retries"], {})


class PlanRepairRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_plan_evidence.PlanEvidenceTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def rejection(self, claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        value = self.fixture.supported(claims)
        claim = next(item for item in claims if item["id"] == "s1:plan")
        value["items"][0].update(
            verdict="partial",
            reason="复杂度理由表述需修正",
            issues=[plan_issue(claim, "复杂度理由表述需修正", field="complexity_reason")],
        )
        return value

    def rejected_draft(self) -> None:
        with patch.object(publication, "review_claims", side_effect=self.rejection):
            self.fixture.dispatch["submit_plan"]({"sections": self.fixture.plan})

    def payload(self, **changes: Any) -> dict[str, Any]:
        return {
            "patches": [{"id": "s1", **changes}],
            "expected_candidate_hash": self.fixture.state["planning_draft"]["candidate_hash"],
        }

    def test_rejected_complexity_reason_can_change_but_level_and_other_sections_stay(self) -> None:
        self.rejected_draft()
        before = copy.deepcopy(self.fixture.state["planning_draft"]["sections"])
        with patch.object(
            publication, "review_claims", side_effect=self.fixture.supported
        ) as judge:
            result = self.fixture.dispatch["submit_plan"](
                self.payload(complexity_reason="单概念工具参数解释,不要求跨协议推演")
            )
        self.assertIn("规划通过", result)
        judge.assert_called_once()
        self.assertEqual(self.fixture.state["plan"][0]["complexity"], before[0]["complexity"])
        self.assertEqual(self.fixture.state["plan"][1:], before[1:])

    def test_complexity_level_and_unrejected_reason_stay_protected(self) -> None:
        self.rejected_draft()
        for changes in ({"complexity": "complex"}, {"complexity_reason": ""}):
            with self.subTest(changes=changes):
                with patch.object(publication, "review_claims") as judge:
                    result = self.fixture.dispatch["submit_plan"](self.payload(**changes))
                self.assertIn("invalid_plan_patch", result)
                judge.assert_not_called()
        draft = copy.deepcopy(self.fixture.state["planning_draft"])
        draft["issues"][0]["target_field"] = "goal_check.question"
        with self.assertRaisesRegex(ValueError, "仅可修正被拒"):
            prep._merge_plan_patches(
                draft, [{"id": "s1", "complexity_reason": "擅改"}], draft["candidate_hash"]
            )

    def test_protocol_credit_then_last_turn_transport_recovery_can_deliver(self) -> None:
        calls = 0
        reviews = 0
        client = MagicMock()
        client.with_options.return_value = client

        def judge(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            nonlocal reviews
            reviews += 1
            return self.rejection(claims) if reviews == 1 else self.fixture.supported(claims)

        def author(**kwargs: Any) -> SimpleNamespace:
            nonlocal calls
            calls += 1
            if calls == 1:
                return response(("submit_plan", {"sections": []}))
            if calls == 2:
                invalid = copy.deepcopy(self.fixture.plan)
                invalid[0]["evidence_ids"] = ["g99p99"]
                return response(("submit_plan", {"sections": invalid}))
            if calls == 3:
                return response(("submit_plan", {"sections": self.fixture.plan}))
            if calls in (4, 5):
                self.assertEqual({tool["name"] for tool in kwargs["tools"]},
                                 {"submit_plan"})
                schema = kwargs["tools"][0]["input_schema"]
                self.assertEqual(set(schema["properties"]), {"patches", "expected_candidate_hash"})
                if calls == 4:
                    raise llm.LLMResponseError("stream_error")
                return response(("submit_plan", self.payload(complexity_reason="单概念参数解释")))
            if calls == 6:
                return response(
                    (
                        "init_course",
                        {
                            "id": "test",
                            "title": "测试",
                            "scenario": "自学",
                            "source_notes": ["fixture"],
                        },
                    )
                )
            index = calls - 6
            sid = f"s{index}"
            part = self.fixture.part(sid, f"g{index}p1")
            part["blocks"][0]["text"] = self.fixture.quotes[index - 1]
            part["blocks"].pop()
            planned = next(item for item in self.fixture.state["plan"] if item["id"] == sid)
            return response(
                (
                    "write_section",
                    {
                        "section": part,
                        "goal_check_ref": prep._goal_check_ref(self.fixture.state, planned),
                    },
                )
            )

        client.messages.create.side_effect = author
        with (
            patch.object(
                prep,
                "_make_tools",
                return_value=(self.fixture.tools, self.fixture.dispatch, self.fixture.state),
            ),
            patch.object(prep, "get_llm_client", return_value=client),
            patch.object(publication, "review_claims", side_effect=judge),
        ):
            result = prep.run_prep(self.fixture.material, source="test", learning_goal="逐节说明")
        self.assertTrue(result["ok"], result["report"])
        self.assertEqual(result["stage_calls"]["plan"], 5)
        self.assertEqual(self.fixture.state["protocol_retries"], {"plan": 1})
        self.assertEqual(result["transport_retries"], {"plan": 1})
        self.assertEqual(len(result["course"]["sections"]), 3)
        self.assertEqual(self.fixture.state["plan_lookups"], 0)


class ReviewFeedbackTests(unittest.TestCase):
    def setUp(self) -> None:
        self.claim = {
            "id": "s1:plan",
            "text": json.dumps(
                {
                    "goal": "逐步解释",
                    "goal_check": {"question": "如何验证？", "pass_rule": "说明验证步骤"},
                    "complexity": "basic",
                    "complexity_reason": "单概念解释",
                },
                ensure_ascii=False,
            ),
        }
        self.item: dict[str, Any] = {
            "id": "s1:plan",
            "verdict": "partial",
            "reason": "判分有缺口",
            "issues": [plan_issue(self.claim, "判分有缺口")],
        }
        self.client = MagicMock()
        self.client.with_options.return_value = self.client

    @staticmethod
    def reply(item: dict[str, Any]) -> SimpleNamespace:
        return SimpleNamespace(
            stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
            content=[
                SimpleNamespace(type="text", text=json.dumps({"items": [item]}, ensure_ascii=False))
            ],
        )

    def test_exact_validation_failure_is_fed_back_without_turning_rejection_into_pass(self) -> None:
        invalid = copy.deepcopy(self.item)
        invalid["issues"][0]["original_text"] = "编造的定位原句"
        self.client.messages.create.side_effect = [self.reply(invalid), self.reply(self.item)]
        checkpoints: list[dict[str, Any]] = []
        with patch.object(evidence_review, "get_llm_client", return_value=self.client):
            result = evidence_review.review_claims(
                [self.claim],
                course_mode=True,
                review_scope="plan",
                checkpoint=lambda value: checkpoints.append(copy.deepcopy(value)),
            )
        self.assertEqual(self.client.messages.create.call_count, 2)
        self.assertEqual(result["items"][0]["verdict"], "partial")
        request = self.client.messages.create.call_args.kwargs
        self.assertIn("original_text_mismatch", request["messages"][-1]["content"])
        self.assertIn("说明验证步骤", request["messages"][-1]["content"])
        first = result["attempts"][0]
        self.assertIn("编造的定位原句", first["invalid_response_text"])
        self.assertEqual(first["validation_errors"]["s1:plan"][0]["code"], "original_text_mismatch")
        self.assertTrue(checkpoints)

    def test_repeated_missing_structure_is_bounded_and_never_passes(self) -> None:
        invalid = {"id": "s1:plan", "verdict": "partial", "reason": "没有结构化问题"}
        self.client.messages.create.return_value = self.reply(invalid)
        with patch.object(evidence_review, "get_llm_client", return_value=self.client):
            result = evidence_review.review_claims(
                [self.claim], course_mode=True, review_scope="plan"
            )
        self.assertEqual(self.client.messages.create.call_count, 4)
        self.assertEqual(result["items"][0]["verdict"], "unreviewed")
        for call in self.client.messages.create.call_args_list[1:]:
            self.assertIn("missing_issues", call.kwargs["messages"][-1]["content"])

    def test_precise_field_and_type_diagnostics_do_not_raise_on_untrusted_output(self) -> None:
        for field, value, expected in (
            ("issue_type", ["bad"], "invalid_issue_type"),
            ("target_field", ["bad"], "invalid_target_field"),
            ("section_ids", ["s99"], "invalid_section_ids"),
            ("action", "", "missing_text"),
        ):
            with self.subTest(field=field):
                item = copy.deepcopy(self.item)
                item["issues"][0][field] = value
                errors = evidence_review._plan_issue_errors(item, self.claim)
                self.assertIn(expected, [error["code"] for error in errors])


class StreamDiagnosticTests(unittest.TestCase):
    def test_sse_api_error_retains_safe_cause_type(self) -> None:
        fixture = test_llm_response.LLMResponseTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.body = (
            b'event: error\ndata: {"type":"error","error":'
            b'{"type":"overloaded_error","message":"fixture-private-error"}}\n\n'
        )
        with self.assertRaises(llm.LLMResponseError) as caught:
            fixture.create()
        failure = llm.describe_call_error(caught.exception)
        assert failure is not None
        self.assertEqual(failure["kind"], "stream_error")
        self.assertTrue(failure["diagnostic"]["cause_type"])
        self.assertNotIn("fixture-private", json.dumps(failure))
        self.assertNotIn("fixture-private", fixture.logs.getvalue())


if __name__ == "__main__":
    unittest.main()
