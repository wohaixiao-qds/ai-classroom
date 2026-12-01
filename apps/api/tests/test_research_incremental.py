from __future__ import annotations

import copy
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from app.agent import research
from app.core import llm
from app.core.config import settings
from app.services.evidence import locate_material
from app.services.research_progress import MaterialProgress, ResearchInterrupted


class ResearchIncrementalTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for key in ("data_dir", "traces_dir"):
            guard = patch.object(settings, key, self.root / key)
            guard.start()
            self.addCleanup(guard.stop)
        for name in ("get_llm_client", "_execute", "_require_search"):
            guard = patch.object(research, name, side_effect=AssertionError("禁止真实服务调用"))
            guard.start()
            self.addCleanup(guard.stop)
        self.filename = "topic.course.material.json"
        self.path = research._checkpoint_path(self.filename)
        self.context = {"learning_goal": "根据轨迹诊断停止条件", "scope": "停止条件与超时"}
        self.quote = "A harness executes tools and evaluates termination conditions."
        self.progress = MaterialProgress(self.path, "topic", "course", self.context)
        for index in range(6):
            self.progress.add_page(f"https://example.org/{index}",
                                   f"[Source {index} | https://example.org/{index}]\n"
                                   + (self.quote + " ") * 5)
        self.points = [{"heading": "机制", "text": f"有依据的要点{index}",
                        "url": f"https://example.org/{index % 6}", "quote": self.quote}
                       for index in range(24)]

    def client(self, responses: list[Any]) -> tuple[Any, list[dict[str, Any]]]:
        seen: list[dict[str, Any]] = []

        def create(**kwargs: Any) -> Any:
            seen.append(copy.deepcopy(kwargs))
            value = responses[len(seen) - 1]
            if isinstance(value, Exception):
                raise value
            return value

        client = SimpleNamespace(messages=SimpleNamespace(create=create))
        client.with_options = lambda **_: client
        return client, seen

    @staticmethod
    def save_response(points: list[dict[str, Any]], identifier: str = "save") -> Any:
        return SimpleNamespace(
            content=[SimpleNamespace(type="tool_use", id=identifier,
                                     name="save_material_points", input={"points": points})],
            stop_reason="tool_use", usage=SimpleNamespace(input_tokens=10, output_tokens=10))

    @staticmethod
    def supported(material: dict[str, Any]) -> None:
        for item in material["evidence"]:
            item.update(support="supported", reviewer="test", reason="原文支持")
        material["evidence_review"] = {"reviewer": "test", "items": [], "elapsed_s": 0,
                                       "usage": {"input_tokens": 0, "output_tokens": 0}}

    def run_loop(self, client: Any, *, phase: str = "material:course",
                 **kwargs: Any) -> dict[str, Any]:
        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "_review_material", side_effect=self.supported)):
            return research._loop("prompt", research.validate_material, "topic", phase,
                                  research_context=self.context, material_filename=self.filename,
                                  **kwargs)

    @staticmethod
    def tool_response(*calls: tuple[str, dict[str, Any]]) -> Any:
        return SimpleNamespace(
            content=[SimpleNamespace(type="tool_use", id=f"call-{index}", name=name, input=args)
                     for index, (name, args) in enumerate(calls)],
            stop_reason="tool_use", usage=SimpleNamespace(input_tokens=1, output_tokens=1))

    def delivery_response(self) -> Any:
        return self.tool_response(
            ("save_material_points", {"points": self.points[:12]}),
            ("save_material_points", {"points": self.points[12:]}))

    def test_oversized_batch_enforces_both_budgets_and_removes_tools(self) -> None:
        requests = [("web_search", {"query": f"query-{index}"}) for index in range(10)]
        requests.extend(("fetch_page", {"url": f"https://new.example/{index}"})
                        for index in range(17))
        client, seen = self.client([self.tool_response(*requests), self.delivery_response()])
        executed: list[str] = []

        def execute(name: str, args: dict[str, Any]) -> str:
            executed.append(name)
            saved = json.loads(self.path.read_text())["budget"]
            self.assertEqual(saved[name], executed.count(name))
            return f"[Source | {args.get('url', '')}]\n{self.quote}"

        with patch.object(research, "_execute", side_effect=execute):
            self.run_loop(client, phase="material:course:gap2")
        self.assertEqual(executed.count("web_search"), 8)
        self.assertEqual(executed.count("fetch_page"), 15)
        self.assertEqual({tool["name"] for tool in seen[1]["tools"]},
                         {"read_snapshot", "save_material_points"})
        results = seen[1]["messages"][-1]["content"]
        self.assertEqual(len(results), 27)
        self.assertEqual([result["tool_use_id"] for result in results],
                         [f"call-{index}" for index in range(27)])
        for index in (8, 9, 25, 26):
            self.assertFalse(results[index]["is_error"])
            self.assertFalse(json.loads(results[index]["content"])["executed"])

    def test_failures_cost_budget_and_cached_fetches_are_free(self) -> None:
        self.progress.budget.update(web_search=7, fetch_page=14)
        self.progress.persist()
        cached = self.points[0]["url"]
        response = self.tool_response(
            ("fetch_page", {"url": cached}),
            ("fetch_page", {"url": "https://new.example/fails"}),
            ("fetch_page", {"url": cached}),
            ("fetch_page", {"url": "https://new.example/denied"}),
            ("web_search", {"query": "fails"}), ("web_search", {"query": "denied"}))
        client, seen = self.client([response, self.delivery_response()])

        def fail(name: str, _args: Any) -> str:
            if name == "fetch_page":
                return "(抓取失败:TimeoutError)"
            raise RuntimeError("provider unavailable")

        with patch.object(research, "_execute", side_effect=fail) as execute:
            self.run_loop(client, phase="material:course:gap2")
        self.assertEqual([call.args[0] for call in execute.call_args_list],
                         ["fetch_page", "web_search"])
        saved = json.loads(self.path.read_text())["budget"]
        self.assertEqual((saved["web_search"], saved["fetch_page"]), (8, 15))
        results = seen[1]["messages"][-1]["content"]
        for index in (0, 2):
            cached_read = json.loads(results[index]["content"].split("\n", 1)[1])
            self.assertEqual(cached_read["url"], cached)
            self.assertIn(self.quote, cached_read["excerpts"][0]["text"])
        self.assertTrue(results[1]["is_error"])
        self.assertTrue(results[4]["is_error"])
        for index in (3, 5):
            self.assertFalse(results[index]["is_error"])
            self.assertFalse(json.loads(results[index]["content"])["executed"])

    def test_tool_interruption_does_not_refund_budget_on_resume(self) -> None:
        response = self.tool_response(("fetch_page", {"url": "https://new.example/fails"}))
        client, _ = self.client([response])
        with (patch.object(research, "_execute", side_effect=ConnectionError),
              self.assertRaises(ResearchInterrupted)):
            self.run_loop(client)
        resumed = MaterialProgress(self.path, "topic", "course", self.context)
        self.assertEqual(resumed.budget["fetch_page"], 1)
        self.assertEqual(resumed.budget["rounds"]["main"], 2)
        self.assertNotIn("https://new.example/fails", resumed.pages)

    def test_http_fetch_error_is_returned_to_model_without_aborting_research(self) -> None:
        url = "https://new.example/forbidden"
        response = self.tool_response(("fetch_page", {"url": url}))
        client, seen = self.client([response, self.delivery_response()])
        failure = urllib.error.HTTPError(url, 403, "forbidden", {}, None)

        with patch.object(research, "_execute", side_effect=failure):
            material = self.run_loop(client)

        self.assertEqual(len(material["sources"]), 6)
        self.assertNotIn(url, MaterialProgress(self.path, "topic", "course",
                                               self.context).pages)
        result = seen[1]["messages"][-1]["content"][0]
        self.assertTrue(result["is_error"])
        self.assertIn("HTTP 403", result["content"])
        self.assertEqual(json.loads(self.path.read_text())["budget"]["fetch_page"], 1)

    def test_round_eight_removes_search_even_with_unused_quota(self) -> None:
        self.progress.begin_turn("main", 7)
        first = self.tool_response(
            ("web_search", {"query": "forbidden"}),
            ("save_material_points", {"points": self.points[:12]}))
        client, seen = self.client([first, self.save_response(self.points[12:])])
        self.run_loop(client)
        names = {tool["name"] for tool in seen[0]["tools"]}
        self.assertNotIn("web_search", names)
        self.assertIn("fetch_page", names)
        self.assertFalse(seen[1]["messages"][-1]["content"][0]["is_error"])
        self.assertEqual(json.loads(self.path.read_text())["budget"]["web_search"], 0)

    def test_final_three_rounds_stay_save_only_across_save_and_resume(self) -> None:
        self.progress.begin_turn("main", 13)
        client, seen = self.client([self.save_response(self.points[:12]),
                                    TimeoutError(), TimeoutError()])
        with patch.object(research, "_sleep_backoff"), self.assertRaises(ResearchInterrupted):
            self.run_loop(client)
        self.assertEqual(json.loads(self.path.read_text())["budget"]["rounds"]["main"], 15)
        client, resumed = self.client([self.save_response(self.points[12:])])
        self.run_loop(client)
        for request in [*seen, *resumed]:
            self.assertEqual([tool["name"] for tool in request["tools"]],
                             ["save_material_points"])
        self.assertEqual(json.loads(self.path.read_text())["budget"]["rounds"]["main"], 16)

    def test_resume_does_not_refund_exhausted_rounds_or_expand_limit(self) -> None:
        self.progress.stage_limit("main", 16)
        self.progress.begin_turn("main", 16)
        client, seen = self.client([])
        with self.assertRaises(ResearchInterrupted) as caught:
            self.run_loop(client, max_turns=30)
        self.assertEqual(seen, [])
        self.assertEqual(caught.exception.failure_type, "budget_exhausted")
        self.assertTrue(Path(caught.exception.draft_path or "").exists())

    def test_gap_loop_shares_search_fetch_budget_but_can_target_gaps(self) -> None:
        self.progress.save_points({"points": self.points[:12]})
        self.progress.save_points({"points": self.points[12:]})
        self.progress.budget.update(web_search=6, fetch_page=12, no_progress_turns=2)
        self.progress.begin_turn("main", 16)
        response = self.tool_response(
            ("web_search", {"query": "specific gap"}),
            ("web_search", {"query": "over budget"}),
            ("fetch_page", {"url": "https://new.example/gap"}),
            ("fetch_page", {"url": "https://new.example/over"}))
        client, seen = self.client([
            response, self.save_response([{**self.points[0], "text": "补齐故障轨迹"}])])

        def coverage(material: dict[str, Any], _context: Any) -> list[str]:
            return [] if any(point["text"] == "补齐故障轨迹"
                             for group in material["groups"] for point in group["points"]) else [
                                 "材料覆盖缺口:缺少真实故障轨迹"]

        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "_execute", return_value=f"[Source]\n{self.quote}") as execute,
              patch.object(research, "review_material_coverage", side_effect=coverage),
              patch.object(research, "_review_material", side_effect=self.supported)):
            research.research_material("topic", "course", research_context=self.context)
        self.assertEqual([call.args[0] for call in execute.call_args_list],
                         ["web_search", "fetch_page"])
        budget = json.loads(self.path.read_text())["budget"]
        self.assertEqual((budget["web_search"], budget["fetch_page"]), (7, 13))
        self.assertEqual(budget["rounds"], {"main": 16, "gap1": 2})
        self.assertNotIn("web_search", [tool["name"] for tool in seen[1]["tools"]])

    def test_main_reserves_search_and_fetch_capacity_for_gap_research(self) -> None:
        self.assertEqual(self.progress.tool_names("main", 16), {
            "web_search", "fetch_page", "read_snapshot", "save_material_points",
        })
        self.progress.budget.update(web_search=4, fetch_page=9)
        self.progress.persist()
        self.assertEqual(self.progress.tool_names("main", 16), {
            "read_snapshot", "save_material_points",
        })
        self.assertIsNotNone(self.progress.claim_tool(
            "web_search", {"query": "main"}, saving_only=False))
        self.assertIsNotNone(self.progress.claim_tool(
            "fetch_page", {"url": "https://new.example/main"}, saving_only=False))
        gap = MaterialProgress(self.path, "topic", "course", self.context)
        self.assertEqual(gap.tool_names("gap1", 8), {
            "web_search", "fetch_page", "read_snapshot", "save_material_points",
        })
        gap.begin_turn("gap1", 5)
        self.assertIn("fetch_page", gap.tool_names("gap1", 8))
        gap.budget.update(web_search=7, fetch_page=13)
        gap.persist()
        self.assertEqual(gap.tool_names("gap1", 8), {
            "read_snapshot", "save_material_points",
        })
        gap.begin_turn("gap1", 6)
        self.assertEqual(gap.tool_names("gap1", 8), {"save_material_points"})
        self.assertEqual(MaterialProgress(self.path, "topic", "course", self.context)
                         .tool_names("gap2", 8), {
                             "web_search", "fetch_page", "read_snapshot",
                             "save_material_points",
                         })

    def test_all_gap_rounds_exhausted_cannot_restart_on_resume(self) -> None:
        self.progress.save_points({"points": self.points[:12]})
        self.progress.save_points({"points": self.points[12:]})
        for stage, limit in (("main", 16), ("gap1", 6), ("gap2", 6)):
            self.progress.stage_limit(stage, limit)
            self.progress.begin_turn(stage, limit)
        client, seen = self.client([])
        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "review_material_coverage",
                           return_value=["材料覆盖缺口:仍缺故障轨迹"]),
              self.assertRaises(ResearchInterrupted) as caught):
            research.research_material("topic", "course", research_context=self.context)
        self.assertEqual(seen, [])
        self.assertFalse((settings.data_dir / "research" / self.filename).exists())
        self.assertEqual(caught.exception.failure_type, "material_insufficient")
        self.assertEqual(caught.exception.blockers, ["材料覆盖缺口:仍缺故障轨迹"])
        draft = json.loads(Path(caught.exception.draft_path or "").read_text())
        self.assertEqual(draft["material_status"], "draft")
        self.assertEqual(draft["blockers"], caught.exception.blockers)

    def exhaust_research(self) -> None:
        self.progress.budget.update(web_search=8, fetch_page=15)
        self.progress.begin_turn("main", 16)

    def seed_candidate(self) -> None:
        self.progress.save_points({"points": self.points[:12]})
        self.progress.save_points({"points": self.points[12:]})

    def test_exhausted_research_with_coverage_gap_stops_without_gap_restart(self) -> None:
        self.seed_candidate()
        self.exhaust_research()
        client, seen = self.client([])
        gap = "材料覆盖缺口:缺少真实故障轨迹"
        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "review_material_coverage", return_value=[gap]) as coverage,
              patch.object(research, "_review_material") as review,
              patch.object(research, "emit_progress") as event,
              self.assertRaises(ResearchInterrupted) as caught):
            research.research_material("topic", "course", research_context=self.context)
        coverage.assert_called_once()
        review.assert_not_called()
        self.assertEqual(seen, [])
        self.assertEqual(caught.exception.failure_type, "material_insufficient")
        self.assertEqual(caught.exception.blockers, [gap])
        draft = json.loads(Path(caught.exception.draft_path or "").read_text())
        self.assertEqual(draft["coverage_gaps"], [gap])
        self.assertEqual(draft["budget"]["rounds"], {"main": 16})
        self.assertEqual(event.call_args.args[:2], ("material", "failed"))
        self.assertIn(gap, event.call_args.args[2])
        self.assertFalse((settings.data_dir / "research" / self.filename).exists())

    def test_exhausted_budget_passes_only_after_all_material_gates_pass(self) -> None:
        self.seed_candidate()
        self.exhaust_research()
        client, seen = self.client([])
        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "review_material_coverage", return_value=[]) as coverage,
              patch.object(research, "_review_material", side_effect=self.supported) as review):
            material = research.research_material("topic", "course", research_context=self.context)
        coverage.assert_called_once()
        review.assert_called_once()
        self.assertEqual(seen, [])
        self.assertEqual(len(material["evidence"]), 24)
        self.assertTrue((settings.data_dir / "research" / self.filename).exists())
        restored = json.loads(self.path.read_text())
        self.assertEqual(restored["material_status"], "ready")
        self.assertEqual(restored["blockers"], [])

    def test_exhausted_budget_does_not_waive_density_or_source_gates(self) -> None:
        self.progress.save_points({"points": self.points[:2]})
        self.exhaust_research()
        client, seen = self.client([])
        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "review_material_coverage") as coverage,
              patch.object(research, "_review_material") as review,
              self.assertRaises(ResearchInterrupted) as caught):
            research.research_material("topic", "course", research_context=self.context)
        coverage.assert_not_called()
        review.assert_not_called()
        self.assertEqual(seen, [])
        self.assertEqual(caught.exception.failure_type, "material_insufficient")
        self.assertTrue(any("要点只有 2 条" in error for error in caught.exception.blockers))
        self.assertTrue(any("来源只有 2 个" in error for error in caught.exception.blockers))
        self.assertFalse((settings.data_dir / "research" / self.filename).exists())

    def test_exhausted_budget_does_not_waive_unsupported_evidence(self) -> None:
        self.seed_candidate()
        self.exhaust_research()
        client, seen = self.client([])

        def unsupported(material: dict[str, Any]) -> None:
            self.supported(material)
            material["evidence"][0].update(support="unsupported", reason="摘录不支持因果推断")

        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "review_material_coverage", return_value=[]),
              patch.object(research, "_review_material", side_effect=unsupported),
              self.assertRaises(ResearchInterrupted) as caught):
            research.research_material("topic", "course", research_context=self.context)
        self.assertEqual(seen, [])
        self.assertEqual(caught.exception.failure_type, "material_insufficient")
        self.assertIn(self.progress.state["points"][0]["id"], caught.exception.blockers[0])
        self.assertIn("摘录不支持因果推断", caught.exception.blockers[0])
        draft = json.loads(Path(caught.exception.draft_path or "").read_text())
        self.assertEqual(draft["blockers"], caught.exception.blockers)
        self.assertFalse((settings.data_dir / "research" / self.filename).exists())

    def test_zero_pages_and_points_still_save_draft_with_explicit_blockers(self) -> None:
        self.path.unlink()
        self.progress = MaterialProgress(self.path, "topic", "course", self.context)
        self.exhaust_research()
        client, seen = self.client([])
        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "review_material_coverage") as coverage,
              self.assertRaises(ResearchInterrupted) as caught):
            research.research_material("topic", "course", research_context=self.context)
        self.assertEqual(seen, [])
        coverage.assert_not_called()
        draft = json.loads(Path(caught.exception.draft_path or "").read_text())
        self.assertEqual(draft["points"], [])
        self.assertEqual(draft["pages"], {})
        self.assertIn("尚无已保存且可验证的材料要点", draft["blockers"])
        self.assertTrue(any("sources 缺失" in error for error in draft["blockers"]))
        self.assertEqual(draft["failure"]["type"], "material_insufficient")

    def test_rejected_quote_error_survives_budget_end_in_draft(self) -> None:
        self.progress.budget.update(web_search=8, fetch_page=15)
        self.progress.begin_turn("main", 15)
        client, _ = self.client([
            self.save_response([{**self.points[0], "quote": "invented quote"}])])
        with (patch.object(research, "get_llm_client", return_value=client),
              self.assertRaises(ResearchInterrupted) as caught):
            research.research_material("topic", "course", research_context=self.context)
        draft = json.loads(Path(caught.exception.draft_path or "").read_text())
        self.assertEqual(draft["points"], [])
        self.assertTrue(draft["save_errors"])
        self.assertTrue(any("quote" in error for error in draft["blockers"]))
        self.assertFalse((settings.data_dir / "research" / self.filename).exists())

    def test_prep_guard_rejects_draft_and_cached_unsupported_evidence(self) -> None:
        for marker in ({"state": "draft"}, {"material_status": "draft"}):
            with self.subTest(marker=marker), self.assertRaisesRegex(
                RuntimeError, "research.admission.blocked:"
            ):
                research.require_reviewed_material(marker)
        self.seed_candidate()
        material, errors = locate_material(self.progress.material(), self.progress.pages)
        self.assertEqual(errors, [])
        self.supported(material)
        material["evidence"][0].update(support="unsupported", reason="缺少因果证据")
        with self.assertRaisesRegex(RuntimeError, "research.semantic_review"):
            research.require_reviewed_material(material)

    def test_pipeline_stops_before_prep_and_publish_when_material_is_insufficient(self) -> None:
        from app import pipeline

        self.seed_candidate()
        self.exhaust_research()
        client, _ = self.client([])
        framework = {"topic": "topic", "courses": [{"id": "course", "title": "course"}]}
        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "research_framework", return_value=framework),
              patch.object(research, "course_research_context", return_value=self.context),
              patch.object(research, "review_material_coverage",
                           return_value=["材料覆盖缺口:故障轨迹不足"]),
              patch("app.agent.prep.run_prep") as prep,
              patch("app.services.tts_compile.publish_courses") as publish,
              patch("app.services.vault_sync.sync_outline") as sync,
              self.assertRaises(ResearchInterrupted) as caught):
            pipeline.run_pipeline("topic", subtopic="course", auto=True)
        self.assertEqual(caught.exception.failure_type, "material_insufficient")
        prep.assert_not_called()
        publish.assert_not_called()
        sync.assert_not_called()

    def test_cached_unsupported_material_cannot_bypass_pipeline_guard(self) -> None:
        from app import pipeline

        self.seed_candidate()
        material, _ = locate_material(self.progress.material(), self.progress.pages)
        self.supported(material)
        material["evidence"][0].update(support="unsupported", reason="缺少因果证据")
        framework = {"topic": "topic", "courses": [{"id": "course", "title": "course"}]}
        with (patch.object(research, "cached_framework", return_value=framework),
              patch.object(research, "cached_material", return_value=material),
              patch.object(research, "course_research_context", return_value=self.context),
              patch("app.agent.prep.run_prep") as prep,
              patch("app.services.tts_compile.publish_courses") as publish,
              patch("app.services.vault_sync.sync_outline") as sync,
              self.assertRaisesRegex(RuntimeError, "research.admission.blocked:")):
            pipeline.run_pipeline("topic", subtopic="course", auto=True, reuse=True)
        prep.assert_not_called()
        publish.assert_not_called()
        sync.assert_not_called()

    def test_snapshot_repeat_limit_uses_normalized_actual_range(self) -> None:
        response = self.tool_response(*[("read_snapshot", {
            "url": self.points[0]["url"], "offset": -index, "length": 4000 + index,
        }) for index in range(4)])
        client, seen = self.client([response, self.delivery_response()])
        with patch.object(research, "_execute", return_value="[快照 test]" + self.quote) as execute:
            self.run_loop(client)
        execute.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text())["budget"]["read_snapshot"], 2)
        for denied in seen[1]["messages"][-1]["content"][2:]:
            self.assertFalse(denied["is_error"])
            self.assertFalse(json.loads(denied["content"])["executed"])

    def test_snapshot_total_limit_is_enforced_inside_batch(self) -> None:
        response = self.tool_response(*[("read_snapshot", {
            "url": self.points[0]["url"], "offset": index, "length": 1,
        }) for index in range(26)])
        client, seen = self.client([response, self.delivery_response()])
        with patch.object(research, "_execute", return_value="[快照 test]" + self.quote) as execute:
            self.run_loop(client)
        execute.assert_not_called()
        self.assertNotIn("read_snapshot", [tool["name"] for tool in seen[1]["tools"]])
        self.assertEqual(json.loads(self.path.read_text())["budget"]["read_snapshot"], 24)

    def test_diagnosis_allows_new_source_read_and_bounded_repair_without_search(self) -> None:
        target = self.points[0]["url"]
        invalid = self.save_response([{**self.points[0], "quote": "invented quote"}])
        read = ("read_snapshot", {"url": target})
        repair = self.tool_response(read, ("read_snapshot", {"url": self.points[1]["url"]}),
                                    ("fetch_page", {"url": "https://new.example/no"}))
        client, seen = self.client([self.tool_response(read), self.tool_response(read),
                                    invalid, repair, self.delivery_response()])
        with patch.object(research, "_execute", return_value="[快照 test]" + self.quote) as execute:
            self.run_loop(client)
        execute.assert_not_called()
        self.assertEqual({tool["name"] for tool in seen[3]["tools"]},
                         {"read_snapshot", "save_material_points"})
        state = json.loads(seen[3]["messages"][1]["content"].split("\n")[1])
        self.assertEqual(state["budget"]["no_progress_turns"], 3)
        results = seen[4]["messages"][-1]["content"]
        self.assertIn("excerpts", json.loads(results[1]["content"].split("\n", 1)[1]))
        self.assertFalse(results[2]["is_error"])
        self.assertFalse(json.loads(results[2]["content"])["executed"])
        self.assertEqual(json.loads(self.path.read_text())["budget"]["repair_reads"], 1)

    def test_quote_repair_allowance_is_bounded_and_persistent_in_delivery(self) -> None:
        rejected = self.progress.save_points({"points": [{**self.points[0], "quote": "invented"}]})
        self.assertFalse(rejected["ok"])
        self.progress.begin_turn("main", 14)
        self.assertEqual(self.progress.tool_names("main", 16),
                         {"read_snapshot", "save_material_points"})
        for _ in range(6):
            self.assertIsNone(self.progress.claim_tool(
                "read_snapshot", {"url": self.points[0]["url"]}, saving_only=True))
        resumed = MaterialProgress(self.path, "topic", "course", self.context)
        self.assertIsNotNone(resumed.claim_tool(
            "read_snapshot", {"url": self.points[0]["url"]}, saving_only=True))
        self.assertEqual(resumed.tool_names("main", 16), {"save_material_points"})

    def test_old_checkpoint_keeps_cache_without_inventing_historical_usage(self) -> None:
        saved = json.loads(self.path.read_text())
        saved.pop("budget")
        self.path.write_text(json.dumps(saved))
        resumed = MaterialProgress(self.path, "topic", "course", self.context)
        self.assertEqual(len(resumed.pages), 6)
        self.assertEqual(resumed.budget["fetch_page"], 0)
        self.assertTrue(resumed.budget["historical_usage_unknown"])
        resumed.claim_tool("web_search", {"query": "one"}, saving_only=False)
        self.assertEqual(MaterialProgress(self.path, "topic", "course", self.context)
                         .budget["web_search"], 1)

    def test_corrupt_budget_fails_closed_without_overwriting_checkpoint(self) -> None:
        for corrupt in ({"web_search": -1}, {"fetch_page": True},
                        {"snapshot_reads": []}, {"rounds": {"main": "16"}}):
            with self.subTest(corrupt=corrupt):
                saved = json.loads(self.path.read_text())
                saved["budget"] = corrupt
                original = json.dumps(saved)
                self.path.write_text(original)
                with self.assertRaisesRegex(ValueError, "预算"):
                    MaterialProgress(self.path, "topic", "course", self.context)
                self.assertEqual(self.path.read_text(), original)

    def test_save_is_idempotent_and_does_not_claim_semantic_review(self) -> None:
        first = self.progress.save_points({"points": self.points[:3]})
        second = self.progress.save_points({"points": self.points[:3] * 2})
        self.assertEqual(first["saved_ids"] * 2, second["saved_ids"])
        self.assertEqual(second["points"], 3)
        self.assertEqual(second["semantic_review"], "unreviewed")
        recovered = MaterialProgress(self.path, "topic", "course", self.context)
        self.assertEqual(recovered.material(), self.progress.material())

    def test_update_and_delete_preserve_stable_identity(self) -> None:
        saved = self.progress.save_points({"points": self.points[:2]})
        updated = {**self.points[0], "text": "修正后的有据要点", "id": saved["saved_ids"][0]}
        self.progress.save_points({"points": [updated], "remove_ids": [saved["saved_ids"][1]]})
        self.assertEqual(self.progress.state["points"], [updated])
        self.progress.save_points({"points": [{key: value for key, value in updated.items()
                                              if key != "id"}]})
        self.assertEqual(len(self.progress.state["points"]), 1)

    def test_invalid_quote_preserves_valid_new_points_and_reports_item_index(self) -> None:
        original = json.loads(self.path.read_text())
        result = self.progress.save_points({"points": [self.points[0], {
            **self.points[1], "quote": "This quotation was never present in the page.",
        }]})
        rejected = json.loads(self.path.read_text())
        self.assertEqual(len(rejected["points"]), 1)
        self.assertEqual(result["accepted"], [{"index": 1, "id": rejected["points"][0]["id"]}])
        self.assertEqual(result["rejected"][0]["index"], 2)
        self.assertIn("quote", result["rejected"][0]["reason"])
        self.assertEqual(rejected["pages"], original["pages"])
        self.assertEqual(rejected["budget"]["repair_urls"], [self.points[1]["url"]])
        self.assertEqual(self.progress.state["points"][0]["text"], self.points[0]["text"])

    def test_partial_save_returns_normal_result_with_precise_rejected_item(self) -> None:
        client, seen = self.client([
            self.save_response([self.points[0], {**self.points[1], "quote": "invented quotation"}]),
            self.tool_response(("save_material_points", {"points": self.points[1:13]}),
                               ("save_material_points", {"points": self.points[13:]})),
        ])
        material = self.run_loop(client)
        result = seen[1]["messages"][-1]["content"][0]
        self.assertFalse(result["is_error"])
        feedback = json.loads(result["content"])
        self.assertEqual(len(feedback["accepted"]), 1)
        self.assertEqual(feedback["rejected"][0]["index"], 2)
        self.assertEqual(len(material["evidence"]), 24)

    def test_unfetched_source_and_unknown_update_are_rejected(self) -> None:
        result = self.progress.save_points({"points": [{**self.points[0], "url": "https://fake"}]})
        self.assertIn("尚未成功抓取", result["rejected"][0]["reason"])
        result = self.progress.save_points({"points": [{**self.points[0], "id": "unknown"}]})
        self.assertIn("已保存的 id", result["rejected"][0]["reason"])
        self.assertEqual(result["rejected"][0]["id"], "unknown")

    def test_context_change_and_corrupt_snapshot_block_restore(self) -> None:
        with self.assertRaisesRegex(ValueError, "目标或范围"):
            MaterialProgress(self.path, "topic", "course", {"learning_goal": "changed"})
        saved = json.loads(self.path.read_text())
        saved["pages"]["https://example.org/0"]["body"] = "tampered"
        self.path.write_text(json.dumps(saved))
        with self.assertRaisesRegex(ValueError, "哈希"):
            MaterialProgress(self.path, "topic", "course", self.context)

    def test_program_assembles_saved_batches_without_final_json(self) -> None:
        client, seen = self.client([self.save_response(self.points[:12]),
                                    self.save_response(self.points[12:], "second")])
        material = self.run_loop(client)
        self.assertEqual(len(material["evidence"]), 24)
        self.assertTrue(all(item["support"] == "supported" for item in material["evidence"]))
        self.assertEqual(len(material["sources"]), 6)
        self.assertIn("https://example.org/0", seen[0]["messages"][1]["content"])
        self.assertIn(self.context["learning_goal"], seen[0]["messages"][1]["content"])
        self.assertTrue((settings.data_dir / "research" / self.filename).exists())

    def test_timeout_preserves_points_cause_and_draft_then_resume(self) -> None:
        timeout = TimeoutError("unavailable")
        timeout.__cause__ = ConnectionError("transport")
        client, seen = self.client([self.save_response(self.points[:12]), timeout, timeout])
        with (patch.object(research, "_sleep_backoff"), self.assertRaises(ResearchInterrupted)
              as caught):
            self.run_loop(client)
        self.assertEqual(seen[-1]["timeout"], 300.0)
        draft = json.loads(Path(caught.exception.draft_path or "").read_text())
        self.assertEqual(len(draft["points"]), 12)
        self.assertEqual(draft["failure"]["cause"], "ConnectionError")
        self.assertEqual(draft["state"], "draft")
        client, seen = self.client([self.save_response(self.points[12:])])
        material = self.run_loop(client)
        self.assertEqual(len(material["evidence"]), 24)
        self.assertIn(self.points[0]["text"], seen[0]["messages"][1]["content"])
        self.assertNotIn("failure", json.loads(self.path.read_text()))

    def test_compression_keeps_points_gaps_and_tool_pairs(self) -> None:
        responses = [self.save_response(self.points[:1])]
        for index in range(3):
            responses.append(SimpleNamespace(
                content=[SimpleNamespace(type="tool_use", id=f"read-{index}",
                                         name="read_snapshot",
                                         input={"url": self.points[0]["url"]})],
                stop_reason="tool_use", usage=SimpleNamespace(input_tokens=1, output_tokens=1)))
        responses.append(self.save_response(self.points[1:12]))
        responses.append(self.save_response(self.points[12:]))
        client, seen = self.client(responses)
        with (patch.object(research, "_COMPRESS_TOKENS_LIMIT", 100),
              patch.object(research, "_execute", return_value="[快照 test]" + self.quote)):
            material = self.run_loop(client)
        self.assertEqual(len(material["evidence"]), 24)
        for request in seen[1:]:
            self.assertIn(self.points[0]["text"], request["messages"][1]["content"])
            previous_ids: set[str] = set()
            for message in request["messages"]:
                if not isinstance(message["content"], list):
                    continue
                for block in message["content"]:
                    if block["type"] == "tool_use":
                        previous_ids.add(block["id"])
                    if block["type"] == "tool_result":
                        self.assertIn(block["tool_use_id"], previous_ids)
        self.assertEqual({tool["name"] for tool in seen[3]["tools"]},
                         {"save_material_points", "read_snapshot"})

    def test_coverage_gaps_survive_non_json_and_start_bounded_gap_loop(self) -> None:
        responses = [self.save_response(self.points[:12]), self.save_response(self.points[12:]),
                     SimpleNamespace(content=[SimpleNamespace(type="text", text="还需要资料")],
                                     stop_reason="end_turn",
                                     usage=SimpleNamespace(input_tokens=1, output_tokens=1)),
                     self.save_response([{**self.points[0], "text": "补齐故障轨迹"}])]
        client, seen = self.client(responses)

        def coverage(material: dict[str, Any], _context: Any) -> list[str]:
            texts = [point["text"] for group in material["groups"] for point in group["points"]]
            return [] if "补齐故障轨迹" in texts else ["材料覆盖缺口:缺少真实故障轨迹"]

        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "MAX_TURNS", 3),
              patch.object(research, "review_material_coverage", side_effect=coverage),
              patch.object(research, "_review_material", side_effect=self.supported)):
            material = research.research_material("topic", "course", research_context=self.context)
        self.assertEqual(len(material["evidence"]), 25)
        self.assertEqual(len(seen), 4)
        self.assertIn("缺少真实故障轨迹", seen[-1]["messages"][1]["content"])

    def test_review_failure_is_pending_and_resumes_without_generation(self) -> None:
        for start in (0, 12):
            self.progress.save_points({"points": self.points[start:start + 12]})
        client, seen = self.client([])
        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "_review_material"),
              self.assertRaises(ResearchInterrupted)):
            research._loop("prompt", research.validate_material, "topic", "material:course",
                           research_context=self.context, material_filename=self.filename)
        self.assertFalse((settings.data_dir / "research" / self.filename).exists())
        pending = settings.data_dir / "research" / self.filename.replace(
            ".json", ".pending_review.json")
        self.assertTrue(pending.exists())
        draft = json.loads(self.path.with_name(self.path.name.replace(
            ".checkpoint.json", ".draft.json")).read_text())
        self.assertEqual(draft["failure"]["type"], "review_incomplete")
        self.assertTrue(all("材料证据审查未完成:" in error for error in draft["blockers"]))
        material = self.run_loop(client)
        self.assertEqual(len(material["evidence"]), 24)
        self.assertEqual(seen, [])
        self.assertFalse(pending.exists())

    def test_coverage_review_failure_saves_then_resumes_without_generation(self) -> None:
        for start in (0, 12):
            self.progress.save_points({"points": self.points[start:start + 12]})
        self.progress.feedback(["材料覆盖缺口:上轮尚未补全"], coverage=True)
        client, seen = self.client([])
        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "review_material_coverage",
                           return_value=["材料覆盖审查未完成:TimeoutError,保留材料待补审"]),
              patch.object(research, "_review_material") as review,
              self.assertRaises(ResearchInterrupted) as caught):
            research.research_material("topic", "course", research_context=self.context)
        review.assert_not_called()
        self.assertEqual(caught.exception.failure_type, "coverage_review_incomplete")
        self.assertFalse((settings.data_dir / "research" / self.filename).exists())
        self.assertEqual(len(json.loads(Path(caught.exception.draft_path).read_text())
                             ["points"]), 24)
        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "review_material_coverage", return_value=[]),
              patch.object(research, "_review_material", side_effect=self.supported)):
            material = research.research_material("topic", "course", research_context=self.context)
        self.assertEqual(len(material["evidence"]), 24)
        self.assertEqual(seen, [])

    def test_fetch_then_save_in_one_response_uses_persisted_body(self) -> None:
        self.progress.save_points({"points": self.points[:12]})
        self.progress.save_points({"points": self.points[12:23]})
        url = "https://example.org/new"
        response = self.save_response([{**self.points[23], "url": url}])
        response.content.insert(0, SimpleNamespace(type="tool_use", id="fetch",
                                                  name="fetch_page", input={"url": url}))
        client, _seen = self.client([response])
        with patch.object(research, "_execute", return_value=f"[New | {url}]\n{self.quote}"):
            material = self.run_loop(client)
        self.assertEqual(len(material["evidence"]), 24)
        restored = MaterialProgress(self.path, "topic", "course", self.context)
        self.assertIn(url, restored.pages)
        self.assertEqual(len(restored.state["points"]), 24)

    def test_save_only_phase_rejects_fetch_without_executing_it(self) -> None:
        responses = [SimpleNamespace(
            content=[SimpleNamespace(type="tool_use", id=f"read-{index}",
                                     name="read_snapshot", input={"url": self.points[0]["url"]})],
            stop_reason="tool_use", usage=SimpleNamespace(input_tokens=1, output_tokens=1))
            for index in range(2)]
        forbidden = self.save_response([])
        forbidden.content[0].name = "fetch_page"
        forbidden.content[0].input = {"url": "https://example.org/forbidden"}
        delivery = self.save_response(self.points[:12])
        delivery.content.extend(self.save_response(self.points[12:], "save-second").content)
        client, seen = self.client([*responses, forbidden, delivery])
        with patch.object(research, "_execute", return_value="[快照 test]" + self.quote) as execute:
            material = self.run_loop(client)
        self.assertEqual(len(material["evidence"]), 24)
        execute.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text())["budget"]["read_snapshot"], 2)
        denied = seen[-1]["messages"][-1]["content"][0]
        self.assertFalse(denied["is_error"])
        self.assertFalse(json.loads(denied["content"])["executed"])
        self.assertEqual({tool["name"] for tool in seen[2]["tools"]},
                         {"save_material_points", "read_snapshot"})

    def test_invalid_save_reopens_snapshot_reading_to_fix_quotes(self) -> None:
        reads = [SimpleNamespace(
            content=[SimpleNamespace(type="tool_use", id=f"read-{index}",
                                     name="read_snapshot", input={"url": self.points[0]["url"]})],
            stop_reason="tool_use", usage=SimpleNamespace(input_tokens=1, output_tokens=1))
            for index in range(3)]
        invalid = self.save_response([{**self.points[0], "quote": "invented quote not in body"}])
        delivery = self.save_response(self.points[:12])
        delivery.content.extend(self.save_response(self.points[12:], "save-second").content)
        client, seen = self.client([*reads[:2], invalid, reads[2], delivery])
        with patch.object(research, "_execute", return_value="[快照 test]" + self.quote):
            material = self.run_loop(client)
        self.assertEqual(len(material["evidence"]), 24)
        self.assertEqual({tool["name"] for tool in seen[2]["tools"]},
                         {"save_material_points", "read_snapshot"})
        self.assertIn("read_snapshot", [tool["name"] for tool in seen[3]["tools"]])
        self.assertTrue(seen[3]["messages"][-1]["content"][0]["is_error"])
        rejected = json.loads(seen[3]["messages"][-1]["content"][0]["content"])
        self.assertFalse(rejected["batch_saved"])

    def test_excerpt_selection_uses_actual_read_text_and_survives_resume(self) -> None:
        output = self.progress.read_excerpts(self.points[0]["url"])
        excerpt = json.loads(output.split("\n", 1)[1])["excerpts"][0]
        resumed = MaterialProgress(self.path, "topic", "course", self.context)
        result = resumed.save_points({"points": [{"heading": "执行", "text": "Harness执行工具",
                                                  "excerpt_id": excerpt["excerpt_id"]}]})
        self.assertTrue(result["ok"])
        self.assertEqual(resumed.state["points"][0]["quote"], excerpt["text"])
        self.assertEqual(resumed.state["points"][0]["url"], self.points[0]["url"])
        located, errors = locate_material(resumed.material(), resumed.pages)
        self.assertEqual(errors, [])
        self.assertEqual(located["evidence"][0]["support"], "unreviewed")

    def test_forged_excerpt_and_conflicting_url_or_quote_cannot_save(self) -> None:
        excerpt = json.loads(self.progress.read_excerpts(self.points[0]["url"]).split(
            "\n", 1)[1])["excerpts"][0]
        point = {"heading": "执行", "text": "Harness执行工具", "excerpt_id": excerpt["excerpt_id"]}
        for invalid in ({**point, "excerpt_id": "excerpt-invented"},
                        {**point, "url": self.points[1]["url"]},
                        {**point, "quote": "an invented quotation"}):
            with self.subTest(invalid=invalid):
                result = self.progress.save_points({"points": [invalid]})
                self.assertFalse(result["ok"])
                self.assertEqual(result["accepted"], [])
        self.assertEqual(self.progress.state["points"], [])

    def test_excerpt_does_not_silently_follow_changed_snapshot(self) -> None:
        url = self.points[0]["url"]
        excerpt = json.loads(self.progress.read_excerpts(url).split("\n", 1)[1])["excerpts"][0]
        self.progress.state["pages"][url]["body"] += "changed"
        result = self.progress.save_points({"points": [{"heading": "执行", "text": "执行工具",
                                                       "excerpt_id": excerpt["excerpt_id"]}]})
        self.assertIn("快照已变化", result["rejected"][0]["reason"])
        self.assertEqual(self.progress.state["points"], [])

    def test_corrupt_excerpt_locator_blocks_restore_without_overwriting(self) -> None:
        self.progress.read_excerpts(self.points[0]["url"])
        checkpoint = json.loads(self.path.read_text())
        reference = next(iter(checkpoint["excerpts"].values()))
        reference["start"] = -1
        serialized = json.dumps(checkpoint, ensure_ascii=False)
        self.path.write_text(serialized)
        with self.assertRaisesRegex(ValueError, "原文片段与快照不匹配"):
            MaterialProgress(self.path, "topic", "course", self.context)
        self.assertEqual(self.path.read_text(), serialized)

    def test_bad_update_rolls_back_deletion_and_valid_addition(self) -> None:
        original = self.progress.save_points({"points": self.points[:2]})
        before = copy.deepcopy(self.progress.state["points"])
        result = self.progress.save_points({
            "points": [self.points[2], {**self.points[0], "id": original["saved_ids"][0],
                                       "quote": "quotation not present in original"}],
            "remove_ids": [original["saved_ids"][1]],
        })
        self.assertFalse(result["batch_saved"])
        self.assertTrue(result["transactional"])
        self.assertEqual(result["rejected"][0]["id"], original["saved_ids"][0])
        self.assertEqual(self.progress.state["points"], before)

    def test_unknown_delete_never_resolves_positional_alias(self) -> None:
        self.progress.save_points({"points": self.points[:2]})
        before = copy.deepcopy(self.progress.state["points"])
        with self.assertRaisesRegex(ValueError, "稳定id"):
            self.progress.save_points({"remove_ids": ["g1p1"]})
        self.assertEqual(self.progress.state["points"], before)

    def test_diagnosis_can_read_missing_source_then_save_before_final_three(self) -> None:
        self.progress.save_points({"points": [self.points[0]]})
        self.progress.budget["no_progress_turns"] = 5
        self.progress.begin_turn("main", 10)
        self.assertEqual(self.progress.tool_names("main", 16),
                         {"read_snapshot", "save_material_points"})
        self.assertIsNone(self.progress.claim_tool(
            "read_snapshot", {"url": self.points[1]["url"]}, saving_only=False))
        excerpt = json.loads(self.progress.read_excerpts(self.points[1]["url"]).split(
            "\n", 1)[1])["excerpts"][0]
        self.progress.save_points({"points": [{"heading": "执行", "text": "第二来源支撑执行机制",
                                               "excerpt_id": excerpt["excerpt_id"]}]})
        self.progress.begin_turn("main", 14)
        self.assertEqual(self.progress.tool_names("main", 16), {"save_material_points"})

    def test_compressed_state_keeps_excerpt_text_and_exact_structure_deficits(self) -> None:
        excerpt = json.loads(self.progress.read_excerpts(self.points[0]["url"]).split(
            "\n", 1)[1])["excerpts"][0]
        self.progress.save_points({"points": self.points[:2]})
        resumed = MaterialProgress(self.path, "topic", "course", self.context)
        state = json.loads(resumed.prompt_state(8).split("\n", 1)[1])
        self.assertEqual(state["recent_excerpts"][0]["text"], excerpt["text"])
        self.assertEqual(state["structure_deficits"]["points_missing"], 22)
        self.assertEqual(state["structure_deficits"]["sources_missing"], 4)
        self.assertFalse(state["sources"][2]["has_saved_points"])

    def test_excerpt_grounding_does_not_bypass_semantic_rejection(self) -> None:
        for start in (0, 12):
            self.progress.save_points({"points": self.points[start:start + 12]})
        excerpt = json.loads(self.progress.read_excerpts(self.points[0]["url"]).split(
            "\n", 1)[1])["excerpts"][0]
        self.progress.save_points({"points": [{
            "heading": "越界", "text": "模型保证所有工具永不超时",
            "excerpt_id": excerpt["excerpt_id"],
        }]})

        def unsupported(material: dict[str, Any]) -> None:
            self.supported(material)
            material["evidence"][-1].update(support="unsupported", reason="摘录没有此保证")

        client, _ = self.client([self.tool_response(("save_material_points", {"points": []}))])
        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "_review_material", side_effect=unsupported),
              self.assertRaises(ResearchInterrupted)):
            research._loop("prompt", research.validate_material, "topic", "material:course",
                           research_context=self.context, material_filename=self.filename,
                           max_turns=1)
        self.assertFalse((settings.data_dir / "research" / self.filename).exists())

    def test_loop_reads_then_saves_excerpt_ids_without_model_copying_quotes(self) -> None:
        requests: list[dict[str, Any]] = []

        def create(**kwargs: Any) -> Any:
            requests.append(copy.deepcopy(kwargs))
            if len(requests) == 1:
                return self.tool_response(*[("read_snapshot", {"url": point["url"]})
                                            for point in self.points[:6]])
            results = kwargs["messages"][-1]["content"]
            excerpts = [json.loads(result["content"].split("\n", 1)[1])["excerpts"][0]
                        for result in results]
            points = [{"heading": "执行", "text": f"执行机制的独立教学要点{index}",
                       "excerpt_id": excerpts[index % 6]["excerpt_id"]}
                      for index in range(24)]
            return self.tool_response(("save_material_points", {"points": points[:12]}),
                                      ("save_material_points", {"points": points[12:]}))

        client = SimpleNamespace(messages=SimpleNamespace(create=create))
        client.with_options = lambda **_: client
        material = self.run_loop(client)
        self.assertEqual(len(material["evidence"]), 24)
        self.assertEqual(len(material["sources"]), 6)
        self.assertEqual(len(requests), 2)
        self.assertTrue(all(item["quote_status"] == "matched" for item in material["evidence"]))

    def test_unsupported_evidence_cannot_become_formal_material(self) -> None:
        for start in (0, 12):
            self.progress.save_points({"points": self.points[start:start + 12]})
        client, _ = self.client([SimpleNamespace(
            content=[SimpleNamespace(type="text", text="done")], stop_reason="end_turn",
            usage=SimpleNamespace(input_tokens=1, output_tokens=1))])

        def unsupported(material: dict[str, Any]) -> None:
            self.supported(material)
            material["evidence"][0].update(support="unsupported", reason="摘录不支持推断")

        with (patch.object(research, "get_llm_client", return_value=client),
              patch.object(research, "_review_material", side_effect=unsupported),
              self.assertRaises(ResearchInterrupted)):
            research._loop("prompt", research.validate_material, "topic", "material:course",
                           research_context=self.context, material_filename=self.filename,
                           max_turns=1)
        self.assertFalse((settings.data_dir / "research" / self.filename).exists())

    def test_save_tool_is_not_in_other_agent_catalogs(self) -> None:
        from app.agent import prep, tutor

        prep_tools, _, _ = prep._make_tools([])
        for catalog in (research.RESEARCH_TOOLS, prep_tools, tutor.TOOLS):
            self.assertNotIn("save_material_points", [tool["name"] for tool in catalog])

    def test_model_logging_records_cache_and_timeout_without_exception_body(self) -> None:
        usage = SimpleNamespace(input_tokens=66, output_tokens=20, cache_read_input_tokens=8000,
                                cache_creation_input_tokens=1000)
        backend = Mock()
        backend.messages.create.return_value = SimpleNamespace(usage=usage)
        with patch.object(llm, "_raw_client", return_value=backend), patch("builtins.print") as log:
            llm._ObservedMessages({}).create(timeout=110.0)
        self.assertIn("cache read 8.0k / create 1.0k", str(log.call_args))
        error = TimeoutError("secret body must not be logged")
        error.__cause__ = ConnectionError("secret endpoint")
        backend.messages.create.side_effect = error
        with (patch.object(llm, "_raw_client", return_value=backend),
              patch("builtins.print") as log,
              self.assertRaises(TimeoutError)):
            llm._ObservedMessages({}).create(timeout=110.0)
        self.assertIn("TimeoutError/ConnectionError", str(log.call_args))
        self.assertNotIn("secret", str(log.call_args))


if __name__ == "__main__":
    unittest.main()
