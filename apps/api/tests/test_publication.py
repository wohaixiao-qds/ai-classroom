"""发布入口不可绕过,内容变化使审查失效;全部模型替身和临时产物。"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, PropertyMock, patch

from app.core.config import settings
from app.core.trace import digest
from app.services.evidence import locate_material
from app.services.harness_reports import build_semantic_review_record
from app.services.publication import (
    PublicationBlocked,
    assert_publishable,
    ensure_publication,
    is_review_draft,
    report_path,
    review_course,
    review_section,
)
from app.services.tts_compile import publish_courses


class PublicationTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for key in ("courses_dir", "data_dir", "traces_dir"):
            path = Path(tmp.name) / key
            path.mkdir()
            patcher = patch.object(settings, key, path)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.material, errors = locate_material(
            {
                "sources": [{"id": 1, "url": "https://example.org/a", "title": "原始资料"}],
                "groups": [
                    {
                        "heading": "增量",
                        "points": [
                            {
                                "text": "只追加增量。",
                                "source_id": 1,
                                "quote": "Append changes and preserve history.",
                            }
                        ],
                    }
                ],
            },
            {
                "https://example.org/a": "Append changes and preserve history."
            },
        )
        self.assertEqual(errors, [])
        self.course: dict[str, Any] = {
            "id": "sample",
            "title": "增量更新",
            "version": 2,
            "scenario": "自学",
            "meta": {
                "source_notes": ["fixture.material.json"],
                "sources": self.material["sources"],
                "evidence": self.material["evidence"],
            },
            "sections": [
                {
                    "id": "s1",
                    "heading": "增量",
                    "blocks": [
                        {"type": "p", "text": "只追加增量。", "evidence_ids": ["g1p1"]},
                        {
                            "type": "quiz",
                            "id": "s1-cp",
                            "question": "如何保持历史？",
                            "pass_rule": "只追加",
                        },
                        {"type": "flashcards", "cards": [{"front": "增量？", "back": "只追加"}]},
                    ],
                }
            ],
        }
        self.path = settings.courses_dir / "sample.csl.json"
        self.path.write_text(json.dumps(self.course))

    def approve(self, claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.assertTrue(kwargs["course_mode"])
        return {
            "reviewer": "model:test",
            "input_hash": digest(claims),
            "prompt_hash": digest({"scope": kwargs.get("review_scope", "block"),
                                   "prompt": "isolated fixture policy"}),
            "items": [
                {"id": c["id"], "verdict": "supported", "reason": "证据支持"} for c in claims
            ],
        }

    def test_all_blocks_reviewed_then_publication_is_allowed(self) -> None:
        with patch("app.services.publication.review_claims", side_effect=self.approve) as model:
            report = review_course(self.course, self.material)
        self.assertEqual(report["status"], "program_passed")
        self.assertEqual(report["publication_status"], "allowed")
        self.assertEqual(report["version"], 3)
        self.assertTrue(all(gate["result"] == "passed"
                            for gate in report["gate_report"]["gates"]))
        self.assertEqual(
            {gate["code"] for gate in report["gate_report"]["gates"]},
            {"course.structure", "course.evidence_links", "research.source_snapshots",
             "learning.plan_delivery", "runtime.deadline"},
        )
        self.assertTrue(all(len(gate["input_hash"]) == 64
                            for gate in report["gate_report"]["gates"]))
        self.assertEqual(report["semantic_review_record"]["status"], "passed")
        self.assertTrue(report["semantic_review_record"]["record_hash"])
        self.assertEqual(report["semantic_claim_hashes"]["blocks"],
                         report["model_review"]["input_hash"])
        claims = model.call_args.args[0]
        self.assertEqual(len(claims), 3)
        self.assertIn("只追加", claims[1]["text"])
        self.assertIn("只追加", claims[2]["text"])
        assert_publishable(self.course)
        dst = settings.data_dir / "published"
        with (
            patch.object(
                type(settings), "web_public_courses", new_callable=PropertyMock, return_value=dst
            ),
            patch("app.core.job_store.incomplete_course_ids", return_value=set()),
        ):
            publish_courses("sample")
        self.assertTrue((dst / self.path.name).exists())

    def test_changed_question_or_source_invalidates_approval(self) -> None:
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            review_course(self.course, self.material)
        mutations: tuple[Callable[[dict[str, Any]], None], ...] = (
            lambda c: c["sections"][0]["blocks"][1].update(pass_rule="删除历史"),
            lambda c: c["meta"]["evidence"][0].update(quote="伪造"),
        )
        for mutate in mutations:
            changed = copy.deepcopy(self.course)
            mutate(changed)
            with self.assertRaises(PublicationBlocked):
                assert_publishable(changed)

    def test_self_declared_approval_without_report_is_rejected(self) -> None:
        self.course["meta"]["publication_review"] = {"status": "model_reviewed"}
        with self.assertRaises(PublicationBlocked):
            assert_publishable(self.course)

    def test_forged_snapshot_blocks_before_model_call(self) -> None:
        self.material["source_snapshots"]["https://example.org/a"]["text"] = "tampered"
        with patch("app.services.publication.review_claims") as model:
            report = review_course(self.course, self.material)
        self.assertEqual(report["status"], "blocked")
        model.assert_not_called()

    def test_unsupported_or_uncertain_blocks_block_publication(self) -> None:
        for verdict in ("partial", "uncertain", "unsupported", "unreviewed"):

            def review(
                claims: list[dict[str, Any]], expected: str = verdict, **kwargs: Any
            ) -> dict[str, Any]:
                output = self.approve(claims, **kwargs)
                output["items"][0]["verdict"] = expected
                return output

            with patch("app.services.publication.review_claims", side_effect=review):
                report = review_course(self.course, self.material)
            # 逐块原文支撑硬闸:说不清出处的块打回,结论留档进诊断。
            self.assertEqual(report["status"], "blocked")
            self.assertEqual(report["program_status"], "passed")
            self.assertIn(report["semantic_review_status"], {"blocked", "partial"})
            self.assertTrue(all(gate["result"] == "passed"
                                for gate in report["gate_report"]["gates"]))
            self.assertEqual(report["publication_status"], "blocked")
            self.assertTrue(
                any(f"[{verdict}]" in e for e in report["errors"]),
                f"{verdict} 应进 errors 驱动定点修订",
            )
            with self.assertRaises(PublicationBlocked):
                assert_publishable(self.course)
        with patch("app.services.publication.review_claims", return_value={"items": []}):
            report = review_course(self.course, self.material)
        self.assertEqual(report["publication_status"], "blocked")
        with self.assertRaises(PublicationBlocked):
            assert_publishable(self.course)

    def test_untraced_fact_block_is_rejected_by_validator_and_gate(self) -> None:
        from app.services.csl_validator import validate_course

        untraced = copy.deepcopy(self.course)
        untraced["sections"][0]["blocks"][0]["evidence_ids"] = []
        result = validate_course(untraced, check_model_support=False)
        self.assertTrue(any("可溯源" in e for e in result["errors"]))
        declared = copy.deepcopy(untraced)
        declared["sections"][0]["blocks"][0]["exemplary"] = True
        ok = validate_course(declared, check_model_support=False)
        self.assertFalse([e for e in ok["errors"] if "可溯源" in e])

    def test_review_section_gates_and_caches_verdicts(self) -> None:
        from app.services.publication import review_section

        def partial(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            result = self.approve(claims, **kwargs)
            result["items"][0]["verdict"] = "partial"
            result["items"][0]["reason"] = "补充断言缺证据"
            return result

        with patch("app.services.publication.review_claims", side_effect=partial):
            errors = review_section(self.course, self.course["sections"][0], self.material)
        self.assertTrue(any("[partial]" in e for e in errors))
        partial_cache = json.loads(
            report_path("sample").with_suffix(".checkpoint.json").read_text())
        self.assertEqual(partial_cache["items"][0]["verdict"], "partial")

        def exempt(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            result = self.approve(claims, **kwargs)
            result["items"][0]["verdict"] = "not_applicable"
            return result

        declared = copy.deepcopy(self.course)
        declared["sections"][0]["blocks"][0]["evidence_ids"] = []
        declared["sections"][0]["blocks"][0]["exemplary"] = True
        with patch("app.services.publication.review_claims", side_effect=exempt):
            errors = review_section(declared, declared["sections"][0], self.material)
        self.assertEqual(errors, [])
        cached = json.loads(
            report_path("sample").with_suffix(".checkpoint.json").read_text())
        self.assertEqual(cached["items"][0]["verdict"], "not_applicable")
        self.assertIn("claim_hashes", cached)  # 真实链路由 review_claims 填充逐块哈希

    def test_not_applicable_requires_declared_exemplary(self) -> None:
        def exempt(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            result = self.approve(claims, **kwargs)
            result["items"][0]["verdict"] = "not_applicable"
            return result

        with patch("app.services.publication.review_claims", side_effect=exempt):
            report = review_course(self.course, self.material)
        self.assertEqual(report["status"], "blocked")
        self.assertTrue(any("exemplary" in e for e in report["errors"]))
        with self.assertRaises(PublicationBlocked):
            assert_publishable(self.course)
        # 写作时申报 exemplary 的示例块:not_applicable 合法,放行。
        declared = copy.deepcopy(self.course)
        declared["sections"][0]["blocks"][0]["exemplary"] = True
        declared["sections"][0]["blocks"][0]["evidence_ids"] = []
        with patch("app.services.publication.review_claims", side_effect=exempt):
            ok_report = review_course(declared, self.material)
        self.assertEqual(ok_report["status"], "program_passed")
        assert_publishable(declared)

    def test_repairs_are_bounded_to_two_and_preserve_draft(self) -> None:
        report = {"status": "blocked", "items": [{"verdict": "partial"}], "errors": ["缺少条件"]}
        with (
            patch("app.services.publication.review_course", return_value=report) as judge,
            patch(
                "app.agent.prep.run_prep", return_value={"ok": True, "course": self.course}
            ) as author,
        ):
            with self.assertRaises(PublicationBlocked):
                ensure_publication(self.course, self.material)
        self.assertEqual(judge.call_count, 3)
        self.assertEqual(author.call_count, 2)
        self.assertEqual(author.call_args.kwargs["resume_course_id"], "sample")
        self.assertTrue(self.path.exists())

    def test_failed_publish_preserves_previous_published_bytes(self) -> None:
        dst = settings.data_dir / "published"
        dst.mkdir()
        old = dst / self.path.name
        old.write_text("previous published version")
        with (
            patch.object(
                type(settings), "web_public_courses", new_callable=PropertyMock, return_value=dst
            ),
            patch("app.core.job_store.incomplete_course_ids", return_value=set()),
        ):
            with self.assertRaises(PublicationBlocked):
                publish_courses("sample")
        self.assertEqual(old.read_text(), "previous published version")
        self.assertFalse(report_path("sample").exists())

    def test_stopped_task_cannot_replace_published_course(self) -> None:
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            review_course(self.course, self.material)
        dst = settings.data_dir / "published"
        dst.mkdir()
        old = dst / self.path.name
        old.write_text("previous published version")
        with (
            patch.object(type(settings), "web_public_courses", new_callable=PropertyMock,
                         return_value=dst),
            patch("app.core.job_store.incomplete_course_ids", return_value=set()),
            patch("app.core.job_progress.ensure_job_active", side_effect=ValueError("已停止")),
        ):
            with self.assertRaisesRegex(ValueError, "已停止"):
                publish_courses("sample")
        self.assertEqual(old.read_text(), "previous published version")

    def test_stopped_task_cannot_save_final_review(self) -> None:
        with (
            patch("app.services.publication.review_claims", side_effect=self.approve),
            patch("app.core.job_progress.ensure_job_active", side_effect=ValueError("已停止")),
        ):
            with self.assertRaisesRegex(ValueError, "已停止"):
                review_course(self.course, self.material)
        self.assertFalse(report_path("sample").exists())

    def test_bulk_publish_does_not_bypass_missing_report(self) -> None:
        dst = settings.data_dir / "published"
        with (
            patch.object(type(settings), "web_public_courses", new_callable=PropertyMock,
                         return_value=dst),
            patch("app.core.job_store.incomplete_course_ids", return_value=set()),
        ):
            publish_courses()
        self.assertFalse((dst / self.path.name).exists())
        self.assertTrue(self.path.exists())

    def test_new_draft_is_hidden_from_catalog_and_outline_before_first_review(self) -> None:
        from app.routes.outline import _existing_courses_index
        from app.services.catalog import _load_courses

        self.course["meta"]["publication_required"] = True
        self.path.write_text(json.dumps(self.course))
        with (
            patch("app.core.job_store.incomplete_course_ids", return_value=set()),
            patch("app.routes.outline.incomplete_course_ids", return_value=set()),
            patch("app.services.catalog._vault_map", return_value={}),
        ):
            self.assertEqual(_load_courses()[0], [])
            self.assertEqual(_existing_courses_index()[2], set())

    def test_legacy_unreviewed_courses_remain_distinct_from_new_drafts(self) -> None:
        from app.services.publication import is_review_draft

        self.assertFalse(is_review_draft(self.course))
        self.course["meta"]["publication_required"] = True
        self.assertTrue(is_review_draft(self.course))
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            review_course(self.course, self.material)
        self.assertFalse(is_review_draft(self.course))

    def test_final_judge_does_not_inherit_material_review_opinions(self) -> None:
        self.material["evidence"][0].update(support="supported", reviewer="author-model",
                                           reason="作者认为一切都正确")
        with patch("app.services.publication.review_claims", side_effect=self.approve) as model:
            review_course(self.course, self.material)
        evidence = model.call_args.args[0][0]["section"]["evidence"][0]
        self.assertNotIn("support", evidence)
        self.assertNotIn("reason", evidence)
        self.assertNotIn("point", evidence)

    def test_changed_source_url_is_rejected_before_judging(self) -> None:
        self.course["meta"]["sources"] = copy.deepcopy(self.course["meta"]["sources"])
        self.course["meta"]["sources"][0]["url"] = "https://invented.example/claim"
        with patch("app.services.publication.review_claims") as model:
            report = review_course(self.course, self.material)
        self.assertEqual(report["status"], "blocked")
        model.assert_not_called()

    def real_review_client(self, rejected: set[str] | None = None) -> MagicMock:
        client = MagicMock()
        client.with_options.return_value = client

        def respond(**kwargs: Any) -> SimpleNamespace:
            claims = json.loads(kwargs["messages"][0]["content"].splitlines()[-1])
            items = [{"id": claim["id"], "verdict": "partial" if claim["id"] in (rejected or set())
                      else "supported", "reason": "缺少条件" if claim["id"] in (rejected or set())
                      else "当前输入支持"} for claim in claims]
            return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps({
                "items": items}, ensure_ascii=False))], stop_reason="end_turn",
                usage=SimpleNamespace(input_tokens=0, output_tokens=0))

        client.messages.create.side_effect = respond
        return client

    def save_plan(self, *, goal: str = "保持历史并说明操作") -> dict[str, Any]:
        plan = {"version": 1, "course_id": "sample", "learning_goal": goal, "sections": [{
            "id": "s1", "heading": "增量", "goal": "说明追加操作", "has_quiz": True,
            "covers": "增量", "goal_check": {"question": "如何保持历史？", "pass_rule": "只追加"},
        }]}
        path = settings.data_dir / "research/sample.plan.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(plan))
        return plan

    def test_partial_section_keeps_passed_blocks_and_only_rejudges_changed_input(self) -> None:
        client = self.real_review_client({"s1:2"})
        with patch("app.services.evidence_review.get_llm_client", return_value=client):
            errors = review_section(self.course, self.course["sections"][0], self.material)
        self.assertTrue(errors)
        cache = json.loads(report_path("sample").with_suffix(".checkpoint.json").read_text())
        self.assertTrue(cache["prompt_hash"])
        self.assertEqual(len(cache["claim_hashes"]), 3)
        self.course["sections"][0]["blocks"][1]["question"] = "说明追加后如何保留历史？"
        client = self.real_review_client()
        with patch("app.services.evidence_review.get_llm_client", return_value=client):
            errors = review_section(self.course, self.course["sections"][0], self.material)
            self.assertEqual(errors, [])
            self.assertEqual(client.messages.create.call_count, 1)
            payload = json.loads(client.messages.create.call_args.kwargs["messages"][0][
                "content"].splitlines()[-1])
            self.assertEqual([claim["id"] for claim in payload], ["s1:2"])
            client.messages.create.reset_mock()
            report = review_course(self.course, self.material)
        client.messages.create.assert_not_called()
        self.assertEqual(report["publication_status"], "allowed")

    def test_section_scope_excludes_global_goal_and_goal_gate_can_still_block_course(self) -> None:
        self.save_plan(goal="先说明追加,再诊断超时")

        def judge(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            value = self.approve(claims, **kwargs)
            if kwargs.get("review_scope") == "goals":
                value["items"][0].update(verdict="partial", reason="缺少超时诊断教学与考查")
            return value

        with patch("app.services.publication.review_claims", side_effect=judge) as model:
            report = review_course(self.course, self.material)
        self.assertEqual(model.call_count, 2)
        block_claims = model.call_args_list[0].args[0]
        self.assertTrue(all("learning_goal" not in claim for claim in block_claims))
        self.assertTrue(all(claim["section"]["goal"] == "说明追加操作" for claim in block_claims))
        self.assertEqual(model.call_args_list[1].kwargs["review_scope"], "goals")
        self.assertEqual(report["publication_status"], "blocked")
        self.assertTrue(any("超时诊断" in error for error in report["errors"]))
        with self.assertRaises(PublicationBlocked):
            assert_publishable(self.course)

    def test_missing_planned_section_blocks_before_any_model_call(self) -> None:
        plan = self.save_plan()
        plan["sections"].append({"id": "s5", "heading": "超时诊断", "has_quiz": True,
                                 "covers": "超时", "goal_check": {
                                     "question": "定位轨迹", "pass_rule": "说明超时信号"}})
        (settings.data_dir / "research/sample.plan.json").write_text(json.dumps(plan))
        with patch("app.services.publication.review_claims") as model:
            report = review_course(self.course, self.material)
        model.assert_not_called()
        self.assertEqual(report["publication_status"], "blocked")
        self.assertEqual(report["program_status"], "blocked")
        delivery_gate = next(gate for gate in report["gate_report"]["gates"]
                             if gate["code"] == "learning.plan_delivery")
        self.assertEqual(delivery_gate["result"], "blocked")
        self.assertTrue(delivery_gate["input_hash"])
        self.assertTrue(any("s5" in error and "尚未交付" in error for error in report["errors"]))

    def test_gate_and_review_reports_are_bound_to_candidate_and_history_bytes(self) -> None:
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            review_course(self.course, self.material)
        assert_publishable(self.course)
        report_file = report_path("sample")
        report = json.loads(report_file.read_text())
        report["gate_report"]["gates"][0]["input_hash"] = "0" * 64
        report_file.write_text(json.dumps(report))
        with self.assertRaises(PublicationBlocked):
            assert_publishable(self.course)

    def test_program_check_must_match_the_deterministic_gate_record(self) -> None:
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            review_course(self.course, self.material)
        report_file = report_path("sample")
        report = json.loads(report_file.read_text())
        report["program_checks"][0]["input_hash"] = "0" * 64
        report_file.write_text(json.dumps(report))
        history = report_file.with_name(f"sample-{digest(report)[:12]}.json")
        history.write_text(json.dumps(report))
        self.course["meta"]["publication_review"]["report_hash"] = digest(report)
        with self.assertRaises(PublicationBlocked):
            assert_publishable(self.course)

    def test_required_goal_review_rejects_missing_or_substituted_claim_ids(self) -> None:
        self.save_plan()
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            review_course(self.course, self.material)
        report_file = report_path("sample")
        report = json.loads(report_file.read_text())
        report["goal_review"]["items"] = [{
            "id": "course:unexpected", "verdict": "supported", "reason": "测试替身有据",
        }]
        report["semantic_review_record"] = build_semantic_review_record(
            status="passed",
            candidate_hash=report["content_hash"],
            contract_hash=report["contract_hash"],
            material_hash=report["material_hash"],
            required_scopes=["blocks", "goals"],
            claim_hashes=report["semantic_claim_hashes"],
            reviews={"blocks": report["model_review"], "goals": report["goal_review"]},
            block_items=report["model_review"]["items"],
            goal_items=report["goal_review"]["items"],
            model_policy=str(settings.evidence_review_model or settings.llm_model),
        )
        report_file.write_text(json.dumps(report))
        history = report_file.with_name(f"sample-{digest(report)[:12]}.json")
        history.write_text(json.dumps(report))
        self.course["meta"]["publication_review"]["report_hash"] = digest(report)
        with self.assertRaises(PublicationBlocked):
            assert_publishable(self.course)

    def test_explicit_goal_without_saved_plan_remains_a_required_review_scope(self) -> None:
        self.assertFalse((settings.data_dir / "research/sample.plan.json").exists())
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            report = review_course(self.course, self.material, learning_goal="保持历史并说明操作")
        self.assertEqual(report["publication_status"], "allowed")
        self.assertEqual(report["semantic_review_record"]["required_scopes"], ["blocks", "goals"])
        self.assertEqual(report["goal_review"]["items"][0]["id"], "course:goals")
        assert_publishable(self.course)

    def test_explicit_goal_review_still_requires_one_supported_goal_item(self) -> None:
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            original = review_course(self.course, self.material, learning_goal="保持历史并说明操作")
        goal_items = original["goal_review"]["items"]
        invalid_items = (
            [],
            [{**goal_items[0], "verdict": "partial"}],
            [{**goal_items[0], "id": "course:unexpected"}],
            [*goal_items, *goal_items],
        )
        for items in invalid_items:
            with self.subTest(items=items):
                report = copy.deepcopy(original)
                report["goal_review"]["items"] = items
                report["semantic_review_record"] = build_semantic_review_record(
                    status="passed",
                    candidate_hash=report["content_hash"],
                    contract_hash=report["contract_hash"],
                    material_hash=report["material_hash"],
                    required_scopes=["blocks", "goals"],
                    claim_hashes=report["semantic_claim_hashes"],
                    reviews={"blocks": report["model_review"], "goals": report["goal_review"]},
                    block_items=report["model_review"]["items"],
                    goal_items=items,
                    model_policy=str(settings.evidence_review_model or settings.llm_model),
                )
                report_file = report_path("sample")
                report_file.write_text(json.dumps(report))
                report_file.with_name(f"sample-{digest(report)[:12]}.json").write_text(
                    json.dumps(report))
                self.course["meta"]["publication_review"]["report_hash"] = digest(report)
                with self.assertRaises(PublicationBlocked):
                    assert_publishable(self.course)

    def test_removing_explicit_goal_review_does_not_shrink_recorded_scope(self) -> None:
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            report = review_course(self.course, self.material, learning_goal="保持历史并说明操作")
        report.pop("goal_review")
        report_file = report_path("sample")
        report_file.write_text(json.dumps(report))
        report_file.with_name(f"sample-{digest(report)[:12]}.json").write_text(json.dumps(report))
        self.course["meta"]["publication_review"]["report_hash"] = digest(report)
        with self.assertRaises(PublicationBlocked):
            assert_publishable(self.course)

    def test_saved_goal_cannot_be_bypassed_by_a_block_only_record(self) -> None:
        self.save_plan()
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            report = review_course(self.course, self.material)
        report["goal_review"] = {}
        report["semantic_review_record"] = build_semantic_review_record(
            status="passed",
            candidate_hash=report["content_hash"],
            contract_hash=report["contract_hash"],
            material_hash=report["material_hash"],
            required_scopes=["blocks"],
            claim_hashes=report["semantic_claim_hashes"],
            reviews={"blocks": report["model_review"]},
            block_items=report["model_review"]["items"],
            goal_items=[],
            model_policy=str(settings.evidence_review_model or settings.llm_model),
        )
        report_file = report_path("sample")
        report_file.write_text(json.dumps(report))
        report_file.with_name(f"sample-{digest(report)[:12]}.json").write_text(json.dumps(report))
        self.course["meta"]["publication_review"]["report_hash"] = digest(report)
        with self.assertRaises(PublicationBlocked):
            assert_publishable(self.course)

    def test_gate_failure_is_not_reclassified_as_semantic_review_failure(self) -> None:
        self.course["sections"][0]["blocks"][0]["evidence_ids"] = ["missing"]
        with patch("app.services.publication.review_claims") as model:
            report = review_course(self.course, self.material)
        model.assert_not_called()
        self.assertEqual(report["program_status"], "blocked")
        self.assertEqual(report["semantic_review_status"], "not_run")
        self.assertEqual(report["publication_status"], "blocked")

    def test_valid_v2_report_stays_visible_but_cannot_be_republished_as_v3(self) -> None:
        self.course["meta"]["publication_required"] = True
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            review_course(self.course, self.material)
        path = report_path("sample")
        report = json.loads(path.read_text())
        report["version"] = 2
        report.pop("gate_report")
        report.pop("semantic_review_record")
        report.pop("semantic_claim_hashes")
        report.pop("semantic_review_status")
        report["program_checks"] = [
            {"id": "structure", "status": "passed"},
            {"id": "evidence_links", "status": "passed"},
            {"id": "source_snapshots", "status": "passed"},
            {"id": "block_support", "status": "passed"},
        ]
        path.write_text(json.dumps(report))
        self.course["meta"]["publication_review"]["report_hash"] = digest(report)
        self.assertFalse(is_review_draft(self.course))
        with self.assertRaises(PublicationBlocked):
            assert_publishable(self.course)

    def test_missing_semantic_prompt_fingerprint_blocks_publication(self) -> None:
        def incomplete(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            value = self.approve(claims, **kwargs)
            value.pop("prompt_hash")
            return value

        with patch("app.services.publication.review_claims", side_effect=incomplete):
            report = review_course(self.course, self.material)
        self.assertEqual(report["program_status"], "passed")
        self.assertEqual(report["semantic_review_status"], "failed")
        self.assertEqual(report["publication_status"], "blocked")
        self.assertIn("语义审查缺少与当前候选绑定的输入或规则指纹", report["errors"])
        with self.assertRaises(PublicationBlocked):
            assert_publishable(self.course)

    def test_plan_change_invalidates_previously_allowed_publication(self) -> None:
        plan = self.save_plan()
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            review_course(self.course, self.material)
        assert_publishable(self.course)
        plan["sections"][0]["goal_check"]["pass_rule"] = "只需说定义"
        (settings.data_dir / "research/sample.plan.json").write_text(json.dumps(plan))
        with self.assertRaises(PublicationBlocked):
            assert_publishable(self.course)

    def test_corrupt_plan_blocks_existing_publication_report(self) -> None:
        self.save_plan()
        with patch("app.services.publication.review_claims", side_effect=self.approve):
            review_course(self.course, self.material)
        (settings.data_dir / "research/sample.plan.json").write_text("{broken")
        with self.assertRaisesRegex(PublicationBlocked, "规划损坏"):
            assert_publishable(self.course)

    def test_goal_service_failure_stops_without_requesting_author_revision(self) -> None:
        self.save_plan()

        def judge(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            if kwargs.get("review_scope") == "goals":
                raise TimeoutError("fixture review unavailable")
            return self.approve(claims, **kwargs)

        with (patch("app.services.publication.review_claims", side_effect=judge),
              patch("app.agent.prep.run_prep") as author):
            with self.assertRaises(PublicationBlocked):
                ensure_publication(self.course, self.material)
        author.assert_not_called()
        report = json.loads(report_path("sample").read_text())
        self.assertEqual(report["model_review_status"], "partial")
        self.assertEqual(report["goal_review"]["items"][0]["verdict"], "unreviewed")

    def test_goal_review_reuses_exact_input_and_rechecks_changed_course(self) -> None:
        self.save_plan()
        client = self.real_review_client()
        with patch("app.services.evidence_review.get_llm_client", return_value=client):
            report = review_course(self.course, self.material)
            self.assertEqual(report["publication_status"], "allowed")
            self.assertEqual(client.messages.create.call_count, 2)
            client.messages.create.reset_mock()
            report = review_course(self.course, self.material)
            self.assertEqual(report["publication_status"], "allowed")
            client.messages.create.assert_not_called()
            self.course["sections"][0]["blocks"][0]["text"] = "只追加增量并保留已有历史。"
            review_course(self.course, self.material)
            self.assertEqual(client.messages.create.call_count, 2)

    def test_goal_gap_preserves_draft_without_rewriting_unrelated_sections(self) -> None:
        self.save_plan(goal="分析真实运行轨迹")
        sections_before = copy.deepcopy(self.course["sections"])

        def judge(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            value = self.approve(claims, **kwargs)
            if kwargs.get("review_scope") == "goals":
                value["items"][0].update(verdict="partial", reason="缺少真实轨迹,示例不能代替")
            return value

        with (patch("app.services.publication.review_claims", side_effect=judge),
              patch("app.agent.prep.run_prep") as author):
            with self.assertRaises(PublicationBlocked):
                ensure_publication(self.course, self.material)
        author.assert_not_called()
        self.assertEqual(self.course["sections"], sections_before)
        report = json.loads(report_path("sample").read_text())
        self.assertEqual(report["publication_status"], "blocked")
        self.assertTrue(any("真实轨迹" in error for error in report["errors"]))

    def test_changed_section_goal_model_and_rules_invalidate_cached_block_reviews(self) -> None:
        from app.services import evidence_review

        plan = self.save_plan()
        client = self.real_review_client()
        with patch.object(evidence_review, "get_llm_client", return_value=client):
            review_section(self.course, self.course["sections"][0], self.material)
            plan["sections"][0]["goal"] = "解释保留历史的追加操作"
            (settings.data_dir / "research/sample.plan.json").write_text(json.dumps(plan))
            client.messages.create.reset_mock()
            review_section(self.course, self.course["sections"][0], self.material)
            self.assertEqual(client.messages.create.call_count, 1)
            payload = json.loads(client.messages.create.call_args.kwargs["messages"][0][
                "content"].splitlines()[-1])
            self.assertEqual(len(payload), 3)
            for setting, value in (("model", "changed-model"), ("rules", "changed-rules")):
                context = (patch.object(settings, "llm_model", value) if setting == "model" else
                           patch.object(evidence_review, "_PROMPT",
                                        evidence_review._PROMPT + value))
                with context:
                    client.messages.create.reset_mock()
                    review_section(self.course, self.course["sections"][0], self.material)
                    self.assertEqual(client.messages.create.call_count, 1)
