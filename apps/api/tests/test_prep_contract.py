from __future__ import annotations

import copy
import json
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import test_plan_evidence
from test_prep_recovery import response

from app.agent import prep
from app.core import llm
from app.core.deadline import DeadlineExceeded, call_before_deadline
from app.core.trace import digest
from app.services import evidence_review, publication


class PrepContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_plan_evidence.PlanEvidenceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.course = self.fixture.init_course()
        self.judge = self.enterContext(
            patch.object(publication, "review_claims", side_effect=self.fixture.supported)
        )

    def test_explicit_reference_reuses_reviewed_check_without_mutating_input(self) -> None:
        part = self.fixture.part()
        part["blocks"].pop()
        original = copy.deepcopy(part)
        result = self.fixture.dispatch["write_section"](
            {
                "section": part,
                "goal_check_ref": prep._goal_check_ref(self.fixture.state, self.fixture.plan[0]),
            }
        )
        self.assertIn("已写入", result)
        self.assertEqual(part, original)
        course = prep._load(prep._course_path("test"))
        assert course is not None
        quiz = course["sections"][0]["blocks"][-1]
        self.assertEqual(quiz["question"], self.fixture.plan[0]["goal_check"]["question"])
        self.assertEqual(quiz["pass_rule"], self.fixture.plan[0]["goal_check"]["pass_rule"])
        self.assertNotIn("goal_check_ref", json.dumps(course))

    def test_stale_reference_is_rejected_and_full_candidate_saved(self) -> None:
        part = self.fixture.part()
        part["blocks"].pop()
        reference = prep._goal_check_ref(self.fixture.state, self.fixture.plan[0])
        assert reference is not None
        reference["revision"] += 1
        feedback = json.loads(
            self.fixture.dispatch["write_section"]({"section": part, "goal_check_ref": reference})
        )
        self.assertEqual(feedback["failure_type"], "plan_mismatch")
        saved = json.loads(Path(feedback["candidate_path"]).read_text())
        self.assertEqual(saved["section"], part)
        self.assertEqual(saved["goal_check_ref"], reference)
        self.judge.assert_not_called()

    def test_reference_never_overwrites_an_authored_quiz(self) -> None:
        part = self.fixture.part()
        part["blocks"][-1]["pass_rule"] = "作者擅改的标准"
        feedback = json.loads(
            self.fixture.dispatch["write_section"](
                {
                    "section": part,
                    "goal_check_ref": prep._goal_check_ref(
                        self.fixture.state, self.fixture.plan[0]
                    ),
                }
            )
        )
        self.assertEqual(feedback["failure_type"], "plan_mismatch")
        self.assertEqual(feedback["submitted_goal_checks"][0]["pass_rule"], "作者擅改的标准")
        self.assertEqual(feedback["expected_goal_check"], self.fixture.plan[0]["goal_check"])

    def test_reference_preserves_explicit_quiz_metadata(self) -> None:
        part = self.fixture.part()
        part["blocks"][-1] = {
            "type": "quiz",
            "id": "s1-cp",
            "hint": "先找适用条件",
            "evidence_ids": ["g1p1"],
            "exemplary": True,
        }
        self.fixture.dispatch["write_section"](
            {
                "section": part,
                "goal_check_ref": prep._goal_check_ref(self.fixture.state, self.fixture.plan[0]),
            }
        )
        course = prep._load(prep._course_path("test"))
        assert course is not None
        quiz = course["sections"][0]["blocks"][-1]
        self.assertEqual(quiz["hint"], "先找适用条件")
        self.assertEqual(quiz["evidence_ids"], ["g1p1"])
        self.assertTrue(quiz["exemplary"])

    def test_boolean_revision_and_malformed_blocks_are_rejected_safely(self) -> None:
        reference = prep._goal_check_ref(self.fixture.state, self.fixture.plan[0])
        assert reference is not None
        reference["revision"] = True
        feedback = json.loads(
            self.fixture.dispatch["write_section"](
                {
                    "section": {"id": "s1", "heading": "测试", "blocks": 1},
                    "goal_check_ref": reference,
                }
            )
        )
        self.assertEqual(feedback["failure_type"], "plan_mismatch")
        self.assertTrue(Path(feedback["candidate_path"]).exists())

    def test_plain_mismatch_cannot_change_the_plan(self) -> None:
        part = self.fixture.part()
        part["blocks"][-1]["question"] += "改写"
        self.fixture.dispatch["write_section"]({"section": part})
        changed = copy.deepcopy(self.fixture.plan)
        changed[0]["goal_check"]["question"] += "改写"
        self.judge.reset_mock()
        result = self.fixture.dispatch["submit_plan"](
            {"sections": changed, "revision_reason": "让规划匹配正文", "expected_revision": 1}
        )
        self.assertIn("作者偏离规划不能修改考核", result)
        self.judge.assert_not_called()
        self.assertEqual(self.fixture.state["plan_revision"], 1)

    def test_only_reviewed_current_quiz_issue_opens_revision(self) -> None:
        def reject(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            items = self.fixture.supported(claims)["items"]
            items[-1].update(
                verdict="unsupported",
                reason="考核所用条件超出原文",
                issue_type="evidence_unsupported",
                target_field="goal_check.pass_rule",
            )
            return {"items": items}

        with patch.object(publication, "review_claims", side_effect=reject):
            self.fixture.dispatch["write_section"]({"section": self.fixture.part()})
        issues = prep._revision_issues(self.fixture.state, "s1")
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["contract_hash"], digest(self.fixture.plan[0]["goal_check"]))
        changed = copy.deepcopy(self.fixture.plan)
        changed[0]["goal_check"]["pass_rule"] = "按原文保留操作和条件"
        result = self.fixture.dispatch["submit_plan"](
            {"sections": changed, "revision_reason": "纠正原文指出的条件", "expected_revision": 1}
        )
        self.assertIn("规划通过", result)
        self.assertFalse(prep._revision_issues(self.fixture.state, "s1"))

    def test_content_issue_cannot_masquerade_as_a_contract_issue(self) -> None:
        part = self.fixture.part()

        def reject(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            items = self.fixture.supported(claims)["items"]
            items[0].update(
                verdict="unsupported",
                reason="只有正文错误",
                issue_type="evidence_unsupported",
                target_field="goal_check.pass_rule",
            )
            return {"items": items}

        with patch.object(publication, "review_claims", side_effect=reject):
            self.fixture.dispatch["write_section"]({"section": part})
        self.assertEqual(prep._revision_issues(self.fixture.state, "s1"), [])

    def test_single_section_revision_reuses_other_plan_claims(self) -> None:
        client = MagicMock()
        client.with_options.return_value = client

        def answer(**kwargs: Any) -> SimpleNamespace:
            content = kwargs["messages"][0]["content"]
            claims = json.loads(content.split("待审数据:\n", 1)[1].split("\n")[-1])
            return SimpleNamespace(
                stop_reason="end_turn",
                usage=SimpleNamespace(),
                content=[
                    SimpleNamespace(
                        type="text",
                        text=json.dumps(self.fixture.supported(claims), ensure_ascii=False),
                    )
                ],
            )

        client.messages.create.side_effect = answer
        with patch.object(publication, "review_claims", wraps=evidence_review.review_claims):
            with patch.object(evidence_review, "get_llm_client", return_value=client):
                first = publication.review_plan(
                    self.fixture.plan, self.fixture.material, "逐节说明"
                )
                changed = copy.deepcopy(self.fixture.plan)
                changed[0]["goal_check"]["question"] += "并解释条件"
                client.messages.create.reset_mock()
                second = publication.review_plan(
                    changed, self.fixture.material, "逐节说明", first["review"], self.fixture.plan
                )
        self.assertEqual(second["errors"], [])
        checked = [cid for attempt in second["review"]["attempts"] for cid in attempt["ids"]]
        self.assertEqual(set(checked), {"s1:plan", "s1:revision", "plan:coverage"})
        self.assertNotIn("s2:plan", checked)
        self.assertNotIn("s3:plan", checked)
        with patch.object(publication, "review_claims", wraps=evidence_review.review_claims):
            with patch.object(evidence_review, "get_llm_client", return_value=client):
                third_plan = copy.deepcopy(changed)
                third_plan[1]["goal_check"]["question"] += "并说明边界"
                third = publication.review_plan(
                    third_plan, self.fixture.material, "逐节说明", second["review"], changed
                )
        self.assertEqual(third["errors"], [])
        checked = [cid for attempt in third["review"]["attempts"] for cid in attempt["ids"]]
        self.assertEqual(set(checked), {"s2:plan", "s2:revision", "plan:coverage"})

    def test_expired_section_review_never_writes_candidate(self) -> None:
        self.fixture.state["deadline"] = time.perf_counter() - 1
        self.fixture.state["active_deadline"] = self.fixture.state["deadline"]
        feedback = json.loads(
            self.fixture.dispatch["write_section"]({"section": self.fixture.part()})
        )
        self.assertEqual(feedback["failure_type"], "deadline_exhausted")
        self.assertIn("墙钟", self.fixture.state["halt_reason"])
        course = prep._load(prep._course_path("test"))
        assert course is not None
        self.assertEqual(course["sections"], [])
        self.judge.assert_not_called()

    def test_section_deadline_keeps_other_sections_available(self) -> None:
        self.fixture.state["deadline"] = time.perf_counter() + 10
        self.fixture.state["active_deadline"] = time.perf_counter() - 1
        feedback = json.loads(
            self.fixture.dispatch["write_section"]({"section": self.fixture.part()})
        )
        self.assertEqual(feedback["failure_type"], "section_deadline")
        self.assertFalse(self.fixture.state["halt_reason"])
        self.assertIn("s1", self.fixture.state["section_stops"])

    def test_complexity_time_includes_review_and_legacy_resume_keeps_usage(self) -> None:
        plan = copy.deepcopy(self.fixture.plan)
        plan[0]["complexity"] = "complex"
        budget = prep._allocate_sections(plan)
        self.assertGreater(budget["s1"]["seconds"], budget["s2"]["seconds"])
        self.assertLessEqual(
            sum(item["seconds"] for item in budget.values()), prep.MAX_PREP_SECONDS * 0.75
        )
        saved = prep._load(prep._plan_path("test"))
        assert saved is not None
        for item in saved["runtime"]["section_budgets"].values():
            item.pop("seconds")
        saved["runtime"]["stage_usage"] = {"section:s1": {"tool_seconds": 32.0}}
        prep._restore_runtime(self.fixture.state, saved)
        self.assertEqual(self.fixture.state["stage_usage"]["section:s1"]["tool_seconds"], 32)
        self.assertIn("seconds", self.fixture.state["section_budgets"]["s1"])

    def test_expired_final_review_blocks_publication_without_model_call(self) -> None:
        self.judge.reset_mock()
        with self.assertRaises(publication.PublicationBlocked):
            publication.ensure_publication(
                self.course, self.fixture.material, deadline=time.perf_counter() - 1
            )
        self.judge.assert_not_called()
        report = json.loads(publication.report_path("test").read_text())
        self.assertIn("工作期限", str(report["errors"]))
        saved = prep._load(prep._plan_path("test"))
        assert saved is not None
        self.assertIn("墙钟", saved["runtime"]["halt_reason"])

    def test_author_deadline_saves_gaps_and_never_executes_late_tool(self) -> None:
        release = threading.Event()
        finished = threading.Event()
        self.addCleanup(release.set)
        payload = response(("write_section", {"section": self.fixture.part()}))

        def collect(*args: Any) -> SimpleNamespace:
            release.wait(2)
            finished.set()
            return payload

        raw = MagicMock()
        raw.with_options.return_value = raw
        with (
            patch.object(llm, "_raw_client", return_value=raw),
            patch.object(llm, "_collect_message", side_effect=collect),
            patch.object(prep, "get_llm_client", return_value=llm._ObservedClient()),
            patch.object(prep, "FINALIZE_RESERVE_SECONDS", 0),
        ):
            result = prep.run_prep(
                self.fixture.material,
                resume_course_id="test",
                source="test",
                deadline=time.perf_counter() + 0.05,
            )
        self.assertFalse(result["ok"])
        self.assertIn("墙钟", result["report"])
        self.assertEqual(result["course"]["sections"], [])
        path = prep._course_path("test")
        before = path.read_bytes()
        release.set()
        self.assertTrue(finished.wait(1))
        for worker in threading.enumerate():
            if worker.name == "model-deadline":
                worker.join(1)
        self.assertEqual(path.read_bytes(), before)
        saved = prep._load(prep._plan_path("test"))
        assert saved is not None
        self.assertIn("墙钟", saved["runtime"]["halt_reason"])
        self.assertFalse(saved["runtime"]["write_attempts"])


class DeadlineTests(unittest.TestCase):
    def test_expired_model_wrapper_does_not_build_a_client(self) -> None:
        with patch.object(llm, "_raw_client") as client:
            with self.assertRaises(DeadlineExceeded):
                llm._ObservedClient().messages.create(deadline=time.perf_counter() - 1)
        client.assert_not_called()

    def test_expired_deadline_does_not_start_work(self) -> None:
        work = MagicMock()
        with self.assertRaises(DeadlineExceeded):
            call_before_deadline(work, time.perf_counter() - 1)
        work.assert_not_called()

    def test_deadline_returns_before_a_blocked_request(self) -> None:
        release = threading.Event()
        finished = threading.Event()
        self.addCleanup(release.set)

        def request() -> str:
            release.wait(2)
            finished.set()
            return "late response"

        started = time.perf_counter()
        with self.assertRaises(DeadlineExceeded):
            call_before_deadline(request, started + 0.03)
        self.assertLess(time.perf_counter() - started, 1)
        self.assertFalse(finished.is_set())
        release.set()
        self.assertTrue(finished.wait(1))

    def test_provider_error_is_not_confused_with_deadline(self) -> None:
        def fail() -> None:
            raise ValueError("fixture programming error")

        with self.assertRaisesRegex(ValueError, "fixture programming error"):
            call_before_deadline(fail, time.perf_counter() + 1)

    def test_late_reviewer_cannot_write_results_or_checkpoints(self) -> None:
        release = threading.Event()
        finished = threading.Event()
        self.addCleanup(release.set)
        raw = MagicMock()
        raw.with_options.return_value = raw

        def respond(**kwargs: Any) -> SimpleNamespace:
            release.wait(2)
            finished.set()
            return SimpleNamespace(
                usage=SimpleNamespace(),
                stop_reason="end_turn",
                content=[
                    SimpleNamespace(
                        type="text",
                        text=json.dumps(
                            {"items": [{"id": "one", "verdict": "supported", "reason": "late"}]}
                        ),
                    )
                ],
            )

        raw.messages.create.side_effect = respond
        snapshots: list[dict[str, Any]] = []
        with (
            patch.object(llm, "_raw_client", return_value=raw),
            patch.object(evidence_review, "get_llm_client", return_value=llm._ObservedClient()),
        ):
            result = evidence_review.review_claims(
                [{"id": "one", "text": "待审"}],
                deadline=time.perf_counter() + 0.03,
                checkpoint=lambda value: snapshots.append(copy.deepcopy(value)),
            )
        self.assertEqual(result["items"][0]["verdict"], "unreviewed")
        self.assertTrue(result["deadline_exhausted"])
        before = copy.deepcopy(snapshots)
        release.set()
        self.assertTrue(finished.wait(1))
        for worker in threading.enumerate():
            if worker.name == "model-deadline":
                worker.join(1)
        self.assertEqual(snapshots, before)
        self.assertEqual(raw.messages.create.call_count, 1)


if __name__ == "__main__":
    unittest.main()
