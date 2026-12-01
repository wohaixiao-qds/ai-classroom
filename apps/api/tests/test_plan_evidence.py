from __future__ import annotations

import copy
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from test_prep_recovery import plan_issue, response

from app.agent import prep
from app.core.config import settings
from app.core.job_store import material_hash
from app.core.trace import digest
from app.services import evidence_review, publication
from app.services.evidence import locate_material, material_evidence, resolve_plan_evidence
from app.services.harness_reports import verify_stage_admission_report


class PlanEvidenceTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        for name in ("data_dir", "courses_dir", "traces_dir"):
            directory = Path(temporary.name) / name
            directory.mkdir()
            setting = patch.object(settings, name, directory)
            setting.start()
            self.addCleanup(setting.stop)
        for target, value in (("sys.stdin.isatty", False), ("app.agent.prep._course_brief", "")):
            replacement = patch(target, return_value=value)
            replacement.start()
            self.addCleanup(replacement.stop)
        self.headings = ["工具 schema 与描述", "工具 schema 与描述的写法", "运行轨迹"]
        self.quotes = [
            "Describe the tool arguments clearly.",
            "Preserve the full tool description.",
            "The four turns include function_call_output and call_id.",
        ]
        self.material, errors = locate_material(
            {
                "subtopic": "工具循环",
                "sources": [{"id": 1, "title": "原文", "url": "https://test/a"}],
                "groups": [
                    {
                        "heading": heading,
                        "points": [{"text": quote, "quote": quote, "source_id": 1}],
                    }
                    for heading, quote in zip(self.headings, self.quotes, strict=True)
                ],
            },
            {"https://test/a": " ".join(self.quotes)},
        )
        self.assertEqual(errors, [])
        self.plan: list[dict[str, Any]] = [
            {
                "id": f"s{index}",
                "heading": heading,
                "has_quiz": True,
                "covers": heading,
                "evidence_ids": [f"g{index}p1"],
                "goal": "解释本节的操作",
                "complexity": "basic",
                "complexity_reason": "单概念解释",
                "goal_check": {
                    "question": f"如何应用本节操作{index}？",
                    "pass_rule": "说明操作与适用条件",
                },
            }
            for index, heading in enumerate(self.headings, 1)
        ]
        self.tools, self.dispatch, self.state = prep._make_tools(
            self.material["sources"],
            material=self.material,
            material_groups=self.headings,
            evidence_items=material_evidence(self.material),
            learning_goal="逐节说明工具循环",
        )
        self.state["require_complexity"] = True
        self.state["runtime_path"] = settings.data_dir / "research/test.runtime.json"

    @staticmethod
    def supported(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        return {
            "reviewer": "model:isolated-test",
            "input_hash": digest(claims),
            "prompt_hash": digest({"scope": kwargs.get("review_scope", "plan"),
                                   "prompt": "isolated test policy"}),
            "items": [
                {"id": claim["id"], "verdict": "supported", "reason": "测试替身有据"}
                for claim in claims
            ]
        }

    def accept(self) -> None:
        with patch.object(publication, "review_claims", side_effect=self.supported):
            result = self.dispatch["submit_plan"]({"sections": self.plan})
        self.assertIn("规划通过", result)

    def init_course(self) -> dict[str, Any]:
        self.accept()
        self.dispatch["init_course"](
            {"id": "test", "title": "工具循环", "scenario": "自学", "source_notes": ["fixture"]}
        )
        course = prep._load(prep._course_path("test"))
        assert course is not None
        return course

    def part(self, sid: str = "s1", eid: str = "g1p1") -> dict[str, Any]:
        planned = next(item for item in self.plan if item["id"] == sid)
        return {
            "id": sid,
            "heading": planned["heading"],
            "blocks": [
                {"type": "p", "text": self.quotes[0], "evidence_ids": [eid]},
                {"type": "quiz", "id": f"{sid}-cp", **planned["goal_check"]},
            ],
        }

    def test_new_tool_schema_requires_explicit_assignment(self) -> None:
        schema = self.tools[0]["input_schema"]["properties"]["sections"]["items"]
        self.assertIn("evidence_ids", schema["required"])

    def test_new_plan_requires_ids_even_with_covers(self) -> None:
        self.plan[0].pop("evidence_ids")
        with patch.object(publication, "review_claims") as judge:
            result = self.dispatch["submit_plan"]({"sections": self.plan})
        judge.assert_not_called()
        self.assertIn("未声明 evidence_ids", result)
        self.assertIsNone(self.state["plan"])
        self.assertEqual(self.state["section_budgets"], {})

    def test_cross_section_reference_fails_before_reviewer(self) -> None:
        self.plan[0]["goal_check"]["question"] = "根据证据[g3p1]解释四轮轨迹"
        with patch.object(publication, "review_claims") as judge:
            result = self.dispatch["submit_plan"]({"sections": self.plan})
        judge.assert_not_called()
        self.assertIn("evidence_not_assigned", result)
        self.assertIn("g3p1", result)
        self.assertIsNone(self.state["plan"])
        self.plan[0]["evidence_ids"].append("g3p1")
        self.accept()
        self.assertEqual(self.state["plan"][0]["evidence_ids"], ["g1p1", "g3p1"])

    def test_unknown_ids_are_not_silently_filtered(self) -> None:
        self.plan[0]["evidence_ids"] = ["g99p1"]
        with patch.object(publication, "review_claims") as judge:
            result = self.dispatch["submit_plan"]({"sections": self.plan})
        judge.assert_not_called()
        self.assertIn("evidence_unknown", result)
        self.assertIn("g99p1", result)

    def test_invalid_and_duplicate_assignments_are_rejected(self) -> None:
        for ids in (None, "g1p1", ["g1p1", "g1p1"], [{"id": "g1p1"}]):
            with self.subTest(ids=ids):
                proposed = copy.deepcopy(self.plan)
                proposed[0]["evidence_ids"] = ids
                _, issues = resolve_plan_evidence(proposed, self.material)
                self.assertTrue(issues)
                self.assertEqual(issues[0]["failure_type"], "evidence_assignment")

    def test_covers_cannot_forge_group_coverage(self) -> None:
        self.plan[1]["evidence_ids"] = ["g1p1"]
        with patch.object(publication, "review_claims") as judge:
            result = self.dispatch["submit_plan"]({"sections": self.plan})
        judge.assert_not_called()
        self.assertIn(self.headings[1], result)
        self.assertIn("未被任何节覆盖", result)

    def test_legacy_full_names_do_not_collide(self) -> None:
        legacy = copy.deepcopy(self.plan)
        for item in legacy:
            item.pop("evidence_ids")
        resolved, issues = resolve_plan_evidence(legacy, self.material)
        self.assertEqual(issues, [])
        self.assertEqual(
            [item["evidence_ids"] for item in resolved], [["g1p1"], ["g2p1"], ["g3p1"]]
        )
        legacy[0]["covers"] = "工具schema"
        _, issues = resolve_plan_evidence(legacy, self.material)
        self.assertIn("无法唯一匹配完整组名", issues[0]["reason"])

    def test_identical_legacy_names_require_explicit_ids(self) -> None:
        material = copy.deepcopy(self.material)
        material["groups"][1]["heading"] = self.headings[0]
        _, issues = resolve_plan_evidence([{"id": "s1", "covers": self.headings[0]}], material)
        self.assertTrue(issues)
        resolved, issues = resolve_plan_evidence(
            [
                {
                    "id": "s1",
                    "covers": self.headings[0],
                    "evidence_ids": ["g2p1"],
                }
            ],
            material,
        )
        self.assertEqual(issues, [])
        self.assertEqual(resolved[0]["evidence_ids"], ["g2p1"])

    def test_author_plan_and_section_review_share_exact_evidence_package(self) -> None:
        course = self.init_course()
        self.plan[0]["evidence_ids"] = ["g1p1", "g3p1"]
        prep._save_plan("test", self.plan, self.headings, fingerprint=material_hash(self.material))
        with patch.object(publication, "review_claims", side_effect=self.supported) as judge:
            checked = publication.review_plan(self.plan, self.material, "逐节说明")
        report = checked["stage_report"]
        resolved, issues = resolve_plan_evidence(self.plan, self.material)
        self.assertEqual(issues, [])
        self.assertEqual(report["admission_status"], "passed")
        self.assertTrue(verify_stage_admission_report(
            report, stage="planning",
            candidate_hash=digest({"sections": resolved, "learning_goal": "逐节说明"}),
            context_hash=digest({"learning_goal": "逐节说明", "baseline": None}),
            material_hash=material_hash(self.material), require_passed=True,
        ))
        self.assertTrue(Path(checked["stage_report_path"]).is_file())
        self.assertTrue(all(not gate["blocking_reason"] for gate in report["gates"]))
        planning = judge.call_args.args[0][0]["section"]["evidence"]
        actual = publication._section_claims(
            course, self.part(), {item["id"]: item for item in material_evidence(self.material)}
        )[0]["section"]["evidence"]
        self.assertEqual(actual, planning)
        rendered = prep._render_material(self.material, evidence_ids=["g1p1", "g3p1"])
        for item in actual:
            for key in ("quote", "context", "source_hash"):
                self.assertIn(item[key], rendered)
        self.assertNotIn("证据[g2p1]", rendered)

    def test_invalid_plan_has_blocking_gate_report_before_semantic_review(self) -> None:
        proposed = copy.deepcopy(self.plan)
        proposed[0]["evidence_ids"] = ["g99p1"]
        with patch.object(publication, "review_claims") as reviewer:
            checked = publication.review_plan(proposed, self.material, "逐节说明")
        reviewer.assert_not_called()
        report = checked["stage_report"]
        self.assertEqual(report["admission_status"], "blocked")
        self.assertEqual(report["semantic_review"]["status"], "not_run")
        failed = {gate["code"] for gate in report["gates"] if gate["result"] == "blocked"}
        self.assertIn("planning.evidence_assignment", failed)
        self.assertTrue(all("g99p1" not in (gate["blocking_reason"] or "")
                            for gate in report["gates"]))

    def test_expired_deadline_blocks_plan_before_semantic_review(self) -> None:
        audit_path = settings.data_dir / "research" / "expired-plan-review.json"
        with patch.object(publication, "review_claims") as reviewer:
            result = publication.review_plan(
                self.plan, self.material, "逐节说明", audit_path=audit_path,
                deadline=time.perf_counter() - 1,
            )
        reviewer.assert_not_called()
        self.assertEqual(result["failure_type"], "deadline_exhausted")
        self.assertEqual(result["stage_report"]["admission_status"], "blocked")
        self.assertEqual(result["stage_report"]["semantic_review"]["status"], "not_run")
        gate = next(item for item in result["stage_report"]["gates"]
                    if item["code"] == "planning.deadline")
        self.assertEqual(gate["result"], "blocked")
        self.assertTrue(Path(result["stage_report_path"]).is_file())

    def test_deadline_reached_after_review_cannot_admit_plan(self) -> None:
        audit_path = settings.data_dir / "research" / "late-plan-review.json"
        with (
            patch.object(publication, "review_claims", side_effect=self.supported),
            patch.object(publication, "remaining_seconds", side_effect=[10.0, 10.0, 0.0]),
        ):
            result = publication.review_plan(
                self.plan, self.material, "逐节说明", audit_path=audit_path, deadline=100.0,
            )
        self.assertEqual(result["failure_type"], "deadline_exhausted")
        self.assertEqual(result["stage_report"]["admission_status"], "blocked")
        gate = next(item for item in result["stage_report"]["gates"]
                    if item["code"] == "planning.deadline")
        self.assertEqual(gate["result"], "blocked")

    def test_assignments_do_not_expand_to_other_points_in_same_group(self) -> None:
        material = copy.deepcopy(self.material)
        material["groups"][0]["points"].append(copy.deepcopy(material["groups"][0]["points"][0]))
        with patch.object(publication, "review_claims", side_effect=self.supported) as judge:
            publication.review_plan(self.plan, material, "逐节说明")
        selected = judge.call_args.args[0][0]["section"]["evidence"]
        self.assertEqual([item["id"] for item in selected], ["g1p1"])
        rendered = prep._render_material(material, evidence_ids=["g1p1"])
        self.assertNotIn("证据[g1p2]", rendered)

    def test_section_write_cannot_use_another_sections_assigned_evidence(self) -> None:
        self.init_course()
        with patch.object(publication, "review_section") as judge:
            result = self.dispatch["write_section"]({"section": self.part(eid="g2p1")})
        judge.assert_not_called()
        self.assertIn("evidence_not_assigned", result)
        self.assertEqual(self.state["write_attempts"]["s1"], 1)
        saved = prep._load(prep._course_path("test"))
        assert saved is not None
        self.assertEqual(saved["sections"], [])

    def test_independent_review_and_delivery_gate_reject_cross_section_reference(self) -> None:
        course = self.init_course()
        course["sections"] = [self.part(eid="g2p1")]
        with patch.object(publication, "review_claims") as judge:
            errors = publication.review_section(course, course["sections"][0], self.material)
        judge.assert_not_called()
        self.assertIn("evidence_not_assigned", " ".join(errors))
        self.assertIn(
            "evidence_not_assigned",
            " ".join(prep._plan_delivery_errors(course, self.state["plan"])),
        )

    def test_rejected_candidate_persists_before_structural_validation(self) -> None:
        self.plan[0]["has_quiz"] = False
        result = self.dispatch["submit_plan"]({"sections": self.plan})
        self.assertIn("has_quiz=true", result)
        saved = json.loads(Path(self.state["candidate_plan"]["audit_path"]).read_text())
        self.assertEqual(saved["sections"], self.plan)
        self.assertEqual(saved["status"], "rejected")
        runtime = json.loads(Path(self.state["runtime_path"]).read_text())
        self.assertIsNone(runtime["sections"])
        self.assertEqual(runtime["runtime"]["candidate_plan"], saved)
        self.assertEqual(runtime["material_hash"], material_hash(self.material))

    def test_real_serialized_request_is_saved_before_sdk_call(self) -> None:
        captured: list[dict[str, Any]] = []

        def create(**request: Any) -> SimpleNamespace:
            candidate = json.loads(Path(self.state["candidate_plan"]["audit_path"]).read_text())
            audit = json.loads(Path(candidate["review_path"]).read_text())
            attempts = audit["review"]["attempts"]
            self.assertTrue(
                any(
                    item["status"] == "started"
                    and item["request"] == request
                    and item["request_hash"] == digest(request)
                    for item in attempts
                )
            )
            self.assertEqual(audit["material_hash"], material_hash(self.material))
            self.assertEqual(audit["input_hash"], digest(audit["claims"]))
            captured.append(request)
            pending = [
                claim
                for claim in audit["claims"]
                if f'"id": "{claim["id"]}"' in request["messages"][0]["content"]
            ]
            return SimpleNamespace(
                usage=SimpleNamespace(input_tokens=1, output_tokens=1),
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text=json.dumps(self.supported(pending)))],
            )

        client = MagicMock()
        client.with_options.return_value = client
        client.messages.create.side_effect = create
        with patch.object(evidence_review, "get_llm_client", return_value=client):
            result = self.dispatch["submit_plan"]({"sections": self.plan})
        self.assertIn("规划通过", result)
        self.assertTrue(captured)
        candidate = self.state["candidate_plan"]
        audit = json.loads(Path(candidate["review_path"]).read_text())
        self.assertIn("prompt_hash", audit["review"])
        self.assertIn("reviewer", audit["review"])
        self.assertTrue(all(item["status"] == "finished" for item in audit["review"]["attempts"]))
        with patch.object(evidence_review, "get_llm_client") as unused:
            replayed = evidence_review.review_claims(
                audit["claims"], course_mode=True, review_scope="plan", previous=audit["review"]
            )
        unused.assert_not_called()
        self.assertEqual(replayed["items"], audit["review"]["items"])

    def test_audit_failure_prevents_any_model_request(self) -> None:
        with (
            patch.object(publication, "_save_review", side_effect=OSError("disk full")),
            patch.object(evidence_review, "get_llm_client") as client,
        ):
            with self.assertRaises(OSError):
                publication.review_plan(self.plan, self.material, "逐节说明")
        client.assert_not_called()

    def test_request_checkpoint_failure_prevents_sdk_call(self) -> None:
        def checkpoint(value: dict[str, Any]) -> None:
            if value.get("attempts"):
                raise OSError("request persistence failed")

        with patch.object(evidence_review, "get_llm_client") as client:
            with self.assertRaisesRegex(OSError, "request persistence failed"):
                evidence_review.review_claims(
                    [{"id": "s1:plan"}],
                    course_mode=True,
                    review_scope="plan",
                    checkpoint=checkpoint,
                )
        client.assert_not_called()

    def test_semantic_rejection_preserves_candidate_and_does_not_allocate(self) -> None:
        def reject(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            value = self.supported(claims)
            value["items"][0].update(
                verdict="partial",
                issue_type="goal_mismatch",
                reason="目标要求停止条件,题目未考查停止条件",
                issues=[plan_issue(claims[0], "目标要求停止条件,题目未考查停止条件",
                                   "goal_mismatch")],
            )
            return value

        with patch.object(publication, "review_claims", side_effect=reject):
            result = self.dispatch["submit_plan"]({"sections": self.plan})
        self.assertIn("目标要求停止条件", result)
        self.assertIsNone(self.state["plan"])
        self.assertEqual(self.state["section_budgets"], {})
        candidate = self.state["candidate_plan"]
        self.assertEqual(candidate["status"], "rejected")
        audit = json.loads(Path(candidate["review_path"]).read_text())
        self.assertEqual(audit["issues"][0]["failure_type"], "goal_mismatch")
        self.assertIn("不得删减整课目标", audit["issues"][0]["action"])

    def test_missing_real_evidence_stops_without_spending_more_author_calls(self) -> None:
        def reject(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            if kwargs.get("review_scope") == "material_gap":
                return {"items": [{"id": claim["id"], "verdict": "unsupported",
                    "reason": "缺少可核对的真实故障轨迹,成功示例不能代替", "evidence_ids": [],
                    "required_goal_quote": "分析真实故障轨迹"} for claim in claims]}
            value = self.supported(claims)
            value["items"][-1].update(
                verdict="partial",
                issue_type="missing_evidence",
                reason="缺少可核对的真实故障轨迹,成功示例不能代替",
                issues=[plan_issue(claims[-1], "缺少可核对的真实故障轨迹,成功示例不能代替",
                                   "missing_evidence")],
            )
            return value

        client = MagicMock()
        client.with_options.return_value = client
        client.messages.create.return_value = response(("submit_plan", {"sections": self.plan}))
        with (
            patch.object(prep, "get_llm_client", return_value=client),
            patch.object(publication, "review_claims", side_effect=reject),
        ):
            result = prep.run_prep(self.material, source="test", learning_goal="分析真实故障轨迹")
        self.assertFalse(result["ok"])
        self.assertEqual(client.messages.create.call_count, 1)
        self.assertIn("缺少可核对的真实故障轨迹", result["report"])
        self.assertEqual(result["section_budgets"], {})

    def test_material_change_blocks_restore_and_review_before_any_model_request(self) -> None:
        course = self.init_course()
        changed = copy.deepcopy(self.material)
        changed["subtopic"] = "另一份材料"
        with patch.object(prep, "get_llm_client") as author:
            with self.assertRaisesRegex(ValueError, "冻结材料已变化"):
                prep.run_prep(changed, resume_course_id="test", source="test")
        author.assert_not_called()
        with patch.object(publication, "review_claims") as judge:
            errors = publication.review_section(course, self.part(), changed)
        judge.assert_not_called()
        self.assertIn("冻结材料已变化", " ".join(errors))

    def test_rejected_plan_and_budget_survive_restore_without_refill(self) -> None:
        self.plan[0]["evidence_ids"] = ["g99p1"]
        self.dispatch["submit_plan"]({"sections": self.plan})
        self.state["stage_calls"] = {"plan": 3}
        self.state["write_attempts"] = {"s1": 2}
        self.state["persist"]()
        saved = json.loads(Path(self.state["runtime_path"]).read_text())
        _, _, fresh = prep._make_tools([], material=self.material)
        prep._restore_runtime(fresh, saved)
        self.assertEqual(fresh["stage_calls"], {"plan": 3})
        self.assertEqual(fresh["write_attempts"], {"s1": 2})
        self.assertEqual(fresh["plan_candidates"], self.state["plan_candidates"])
        self.assertEqual(fresh["candidate_plan"]["status"], "rejected")
        self.assertIsNone(fresh["plan"])

    def test_actual_exhausted_candidate_resume_makes_no_author_or_reviewer_call(self) -> None:
        self.plan[0]["evidence_ids"] = ["g99p1"]
        client = MagicMock()
        client.with_options.return_value = client
        client.messages.create.return_value = response(("submit_plan", {"sections": self.plan}))
        with (
            patch.object(prep, "get_llm_client", return_value=client),
            patch.object(publication, "review_claims") as judge,
        ):
            first = prep.run_prep(self.material, source="test", learning_goal="逐节说明")
        judge.assert_not_called()
        self.assertEqual(client.messages.create.call_count, prep.MAX_PLAN_TURNS
                         + prep.MAX_PROTOCOL_RETRIES)
        self.assertIn("evidence_unknown", first["report"])
        before = json.loads(Path(first["draft_path"]).read_text())
        with (
            patch.object(prep, "get_llm_client") as author,
            patch.object(publication, "review_claims") as judge,
        ):
            resumed = prep.run_prep(self.material, source="test", learning_goal="逐节说明")
        author.assert_not_called()
        judge.assert_not_called()
        after = json.loads(Path(resumed["draft_path"]).read_text())
        self.assertEqual(before["runtime"]["stage_calls"], after["runtime"]["stage_calls"])
        self.assertEqual(before["runtime"]["plan_candidates"], after["runtime"]["plan_candidates"])
        self.assertEqual(resumed["plan_candidate_path"], first["plan_candidate_path"])

    def test_resume_records_current_review_path(self) -> None:
        course = self.init_course()
        old_path = self.state["plan_review_path"]
        course["sections"] = [self.part(f"s{index}", f"g{index}p1") for index in range(1, 4)]
        prep._course_path("test").write_text(json.dumps(course))
        with (
            patch.object(prep, "get_llm_client") as author,
            patch.object(publication, "review_claims", side_effect=self.supported),
        ):
            result = prep.run_prep(self.material, resume_course_id="test", source="test")
        author.assert_not_called()
        self.assertTrue(result["ok"], result["report"])
        self.assertNotEqual(old_path, result["plan_review_path"])
        review = json.loads(Path(result["plan_review_path"]).read_text())
        self.assertEqual(review["status"], "review_passed")
        saved = json.loads(prep._plan_path("test").read_text())
        self.assertEqual(saved["runtime"]["plan_review_path"], result["plan_review_path"])

    def test_corrupt_saved_assignment_is_rejected_as_damaged_contract(self) -> None:
        self.init_course()
        path = prep._plan_path("test")
        saved = json.loads(path.read_text())
        saved["sections"][0]["evidence_ids"] = None
        path.write_text(json.dumps(saved))
        with self.assertRaisesRegex(ValueError, "课程规划损坏"):
            publication._contract("test")


if __name__ == "__main__":
    unittest.main()
