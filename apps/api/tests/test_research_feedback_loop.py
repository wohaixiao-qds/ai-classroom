"""Research quality feedback through the real loop, Store, ledger and SDK wire."""

from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import test_harness_vertical
from test_research_admission import passing_coverage_receipt

from app.agent import research
from app.core import harness_store
from app.core.trace import digest
from app.schemas.harness_reports import ResearchCoverageReceipt
from app.services import evidence_review, harness_runtime
from app.services.research_progress import MaterialProgress, ResearchInterrupted


class ResearchFeedbackLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_harness_vertical.HarnessVerticalTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.verdict = "partial"
        self.repair = True
        self.feedback: list[dict[str, Any]] = []
        self.claims: list[dict[str, Any]] = []
        self.coverage_requests: list[dict[str, Any]] = []
        self.review_unavailable = False
        self.omit_requirement = False
        self.coverage_verdict = "covered"
        self.source_gap = False
        self.source_gap_turns = 0
        self.client_transport = self.fixture.client._client._transport
        self.client_transport.handler = self.handler

    def handler(self, request: httpx.Request) -> httpx.Response:
        data = json.loads(request.content)
        selected = {item["name"] for item in data.get("tools", [])}
        if "save_material_points" in selected and self.source_gap:
            self.source_gap_turns += 1
            self.fixture.research_turns += 1
            state, _ = json.JSONDecoder().raw_decode(
                data["messages"][1]["content"].split("\n", 1)[1])
            self.feedback.append(state)
            if self.source_gap_turns == 1:
                self.assertIn("fetch_page", selected)
                return self.fixture.tool_reply("fetch_page", {"url": self.fixture.urls[5]},
                                               stream=False)
            point = copy.deepcopy(state["points"][5])
            point["url"] = self.fixture.urls[5]
            return self.fixture.tool_reply("save_material_points", {"points": [point]},
                                           stream=False)
        if "save_material_points" in selected and self.fixture.research_turns >= 3:
            self.fixture.research_turns += 1
            state, _ = json.JSONDecoder().raw_decode(
                data["messages"][1]["content"].split("\n", 1)[1])
            self.feedback.append(copy.deepcopy(state))
            if self.repair:
                point = copy.deepcopy(state["points"][0])
                point["text"] = "仅对已给定的轨迹核查终止条件"
                return self.fixture.tool_reply("save_material_points", {"points": [point]},
                                               stream=False)
            return httpx.Response(200, json=self.fixture.message([
                {"type": "text", "text": "现有材料不足以改正该断言"}]))
        if not selected:
            text = data["messages"][0]["content"]
            marker = text.find('[{"id": ')
            if marker >= 0:
                if self.review_unavailable:
                    return httpx.Response(503, json={"type": "error", "error": {
                        "type": "overloaded_error", "message": "offline fixture unavailable"}})
                claims = json.loads(text[marker:])
                self.claims.extend(copy.deepcopy(claims))
                items = [{"id": claim["id"],
                          "verdict": self.verdict if claim["text"]
                          == self.fixture.points[0]["text"] else "supported",
                          "reason": "缺少仅限本次轨迹的限定条件" if claim["text"]
                          == self.fixture.points[0]["text"] else "固定夹具原文支持"}
                         for claim in claims]
                return httpx.Response(200, json=self.fixture.message([
                    {"type": "text", "text": json.dumps({"items": items}, ensure_ascii=False)}]))
            constraints, _ = json.JSONDecoder().raw_decode(
                text.split("课程约束(程序注入的权威约定,不可改写):\n", 1)[1])
            self.coverage_requests.append(constraints)
            if self.omit_requirement or self.coverage_verdict != "covered":
                rows = [{"id": item["id"], "status": self.coverage_verdict,
                         "reason": "缺少该必需操作的可核对轨迹", "point_ids": []}
                        for item in constraints["required_items"]]
                answer = {"gaps": [], **({} if self.omit_requirement else {"requirements": rows})}
                return httpx.Response(200, json=self.fixture.message([
                    {"type": "text", "text": json.dumps(answer, ensure_ascii=False)}]))
        return self.fixture.handler(request)

    def test_partial_is_repaired_before_research_acceptance(self) -> None:
        started, _ = self.fixture.research_step()

        self.assertEqual(self.fixture.research_turns, 4)
        self.assertEqual(len(self.feedback), 1)
        state = self.feedback[0]
        self.assertIn("partial", " ".join(state["validation_errors"]))
        self.assertIn("缺少仅限本次轨迹的限定条件", " ".join(state["validation_errors"]))
        self.assertIn(state["points"][0]["id"], " ".join(state["validation_errors"]))
        snapshot = harness_store.get_runtime_snapshot(started["task_id"])
        item = next(row for row in snapshot["work_items"] if row["kind"] == "research")
        material = json.loads(
            (self.fixture.fixture.artifact_root / item["accepted_ref"]).read_text())
        self.assertEqual(material["groups"][0]["points"][0]["text"],
                         "仅对已给定的轨迹核查终止条件")
        unchanged = [p for group in material["groups"] for p in group["points"]][1:]
        self.assertEqual([p["text"] for p in unchanged],
                         [p["text"] for p in self.fixture.points][1:])
        self.assertTrue(all(item["support"] == "supported" for item in material["evidence"]))
        self.assertEqual(state["budget"]["fetch_page"], 6)
        ledger = json.loads(next(self.fixture.fixture.ledger_root.rglob("*.json")).read_text())
        self.assertEqual({row["budget_run_id"] for row in snapshot["attempts"]},
                         {started["budget_run"]["budget_run_id"]})
        self.assertTrue(ledger["usage_complete"])
        self.assertGreater(ledger["active_time_seconds"], 0)
        for claim in self.claims:
            source = claim["source"]
            self.assertIn(source["url"], self.fixture.urls)
            self.assertEqual(source["title"], "原文")
            self.assertEqual(len(source["sha256"]), 64)
            self.assertEqual(source["quote_end"] - source["quote_start"], len(claim["quote"]))

    def assert_content_stops(self, verdict: str) -> None:
        self.verdict, self.repair = verdict, False
        with self.assertRaises(ResearchInterrupted) as caught:
            self.fixture.research_step()
        self.assertEqual(self.fixture.research_turns, 16)
        self.assertIn(verdict, str(caught.exception))
        self.assertIn("缺少仅限本次轨迹的限定条件", str(caught.exception))
        draft = json.loads(Path(caught.exception.draft_path).read_text())
        self.assertEqual(draft["material_status"], "draft")
        self.assertEqual(draft["budget"]["rounds"], {"main": 16})
        self.assertEqual(draft["budget"]["fetch_page"], 6)
        self.assertFalse(list(Path(self.fixture.fixture.temp.name).glob("research/*.material.json")))

    def test_partial_without_repair_stops_with_original_reason(self) -> None:
        self.assert_content_stops("partial")

    def test_uncertain_without_repair_stops_with_original_reason(self) -> None:
        self.assert_content_stops("uncertain")

    def test_unsupported_without_repair_stops_with_original_reason(self) -> None:
        self.assert_content_stops("unsupported")

    def test_review_unavailable_keeps_candidate_without_reauthoring(self) -> None:
        self.review_unavailable = True
        with self.assertRaises(ResearchInterrupted) as caught:
            self.fixture.research_step()
        self.assertEqual(caught.exception.failure_type, "review_incomplete")
        self.assertEqual(self.fixture.research_turns, 3)
        self.assertEqual(self.feedback, [])
        self.assertEqual(len(list(Path(self.fixture.fixture.temp.name).glob(
            "research/*.pending_review.json"))), 1)
        ledger = json.loads(next(self.fixture.fixture.ledger_root.rglob("*.json")).read_text())
        self.assertFalse(ledger["usage_complete"])
        failed = [item for item in ledger["attempts"] if item["status"] == "failed"]
        # Six first batches and the existing shared retry pool of 3.
        self.assertEqual(len(failed), 9)

    def test_coverage_request_contains_every_approved_contract_field(self) -> None:
        self.fixture.research_step()
        contract = self.fixture.fixture.contract
        self.assertTrue(self.coverage_requests)
        for constraints in self.coverage_requests:
            self.assertEqual(constraints["contract"], contract.model_dump(mode="json"))
            required = constraints["required_items"]
            self.assertTrue(all(any(item["id"] == "operation:" + operation.id
                                    for item in required) for operation in contract.operations))
            self.assertTrue(all(any(item["id"] == "criterion:" + criterion.id
                                    for item in required) for criterion in contract.pass_criteria
                                if criterion.required))
            self.assertIn("applicability", [item["id"] for item in required])

    def test_missing_requirement_decisions_do_not_accept_empty_gaps(self) -> None:
        self.omit_requirement = True
        with self.assertRaises(ResearchInterrupted) as caught:
            self.fixture.research_step()
        self.assertEqual(caught.exception.failure_type, "coverage_review_incomplete")
        self.assertEqual(self.fixture.research_turns, 3)
        self.assertEqual(self.claims, [])

    def test_contract_projection_rejects_missing_stale_and_unapproved_inputs(self) -> None:
        contract = self.fixture.fixture.contract
        context = harness_runtime.bind_research_context_to_contract(contract, {})
        for change in ({"harness_contract": None},
                       {"harness_contract_ref": {**context["harness_contract_ref"], "version": 9}},
                       {"harness_contract": contract.model_copy(
                           update={"approval": None}).model_dump(mode="json")}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                research._coverage_review_request({}, {**context, **change})
        self.assertEqual(self.coverage_requests, [])

    def test_source_deficit_can_use_original_gap_reserve_without_new_budget(self) -> None:
        self.source_gap = True
        self.verdict = "supported"
        topic, subtopic = "来源缺口", "停止条件"
        context = harness_runtime.bind_research_context_to_contract(
            self.fixture.fixture.contract, {})
        path = research._checkpoint_path(research.material_filename(topic, subtopic))
        progress = MaterialProgress(path, topic, subtopic, context)
        for url in self.fixture.urls[:5]:
            progress.add_page(url, f"[原文 | {url}]\n" + self.fixture.quote * 3)
        points = [{**point, "url": self.fixture.urls[index % 5]}
                  for index, point in enumerate(self.fixture.points)]
        progress.save_points({"points": points[:12]})
        progress.save_points({"points": points[12:]})
        progress.budget.update(fetch_page=9, no_progress_turns=2)
        progress.stage_limit("main", 16)
        progress.begin_turn("main", 16)
        progress.remember_search("已选原文 " + self.fixture.urls[5])
        material = research.research_material(topic, subtopic, research_context=context)
        restored = MaterialProgress(path, topic, subtopic, context)
        self.assertEqual(len(material["sources"]), 6)
        self.assertEqual(restored.budget["fetch_page"], 10)
        self.assertEqual(restored.budget["rounds"], {"main": 16, "gap1": 2})
        self.assertIn("来源只有 5", " ".join(self.feedback[0]["coverage_gaps"]))
        self.assertEqual(self.feedback[0]["source_candidates"][0]["url"], self.fixture.urls[5])

    def test_rereading_and_unrelated_edit_do_not_resolve_targeted_deficits(self) -> None:
        root = Path(self.fixture.fixture.temp.name)
        progress = MaterialProgress(root / "progress.json", "topic", "course", {})
        for url in self.fixture.urls[:5]:
            progress.add_page(url, f"[原文 | {url}]\n" + self.fixture.quote * 3)
        points = [{**point, "url": self.fixture.urls[index % 5]}
                  for index, point in enumerate(self.fixture.points)]
        progress.save_points({"points": points[:12]})
        progress.save_points({"points": points[12:]})
        progress.feedback(research.validate_material(progress.material()), coverage=True)
        before = progress.progress_fingerprint()
        progress.read_excerpts(self.fixture.urls[0])
        progress.record_turn(before)
        self.assertIn("来源只有 5", " ".join(progress.gaps))
        first = progress.state["points"][0]
        progress.feedback([f"材料证据不支持:{first['id']}(partial) 缺限定条件"])
        before = progress.progress_fingerprint()
        other = copy.deepcopy(progress.state["points"][1])
        other["text"] += "无关修改"
        progress.save_points({"points": [other]})
        progress.record_turn(before)
        self.assertEqual(progress.budget["no_progress_turns"], 2)

    def test_unrelated_fetched_page_does_not_hide_unfetched_source_candidate(self) -> None:
        self.source_gap = True
        self.verdict = "supported"
        topic, subtopic = "已有候选补源", "停止条件"
        context = harness_runtime.bind_research_context_to_contract(
            self.fixture.fixture.contract, {})
        path = research._checkpoint_path(research.material_filename(topic, subtopic))
        progress = MaterialProgress(path, topic, subtopic, context)
        for url in self.fixture.urls[:5]:
            progress.add_page(url, f"[原文 | {url}]\n" + self.fixture.quote * 3)
        progress.add_page("https://vertical.fixture/unrelated", "无关页面,不能支持任何材料点")
        points = [{**point, "url": self.fixture.urls[index % 5]}
                  for index, point in enumerate(self.fixture.points)]
        progress.save_points({"points": points[:12]})
        progress.save_points({"points": points[12:]})
        progress.budget.update(fetch_page=6, no_progress_turns=2)
        progress.stage_limit("main", 16)
        progress.begin_turn("main", 5)
        self.assertNotIn("fetch_page", progress.tool_names("main", 16))
        progress.remember_search("已选待核对来源 " + self.fixture.urls[5])
        self.assertEqual(len(progress.material()["sources"]), 5)
        # A candidate cannot bypass the original phase quota or final saving rounds.
        progress.budget["fetch_page"] = 9
        self.assertNotIn("fetch_page", progress.tool_names("main", 16))
        progress.budget["fetch_page"] = 6
        progress.begin_turn("main", 14)
        self.assertNotIn("fetch_page", progress.tool_names("main", 16))
        progress.begin_turn("main", 5)
        self.assertIn("fetch_page", progress.tool_names("main", 16))
        material = research.research_material(topic, subtopic, research_context=context)
        restored = MaterialProgress(path, topic, subtopic, context)
        self.assertEqual(len(material["sources"]), 6)
        self.assertEqual(restored.budget["fetch_page"], 7)
        self.assertEqual(restored.budget["rounds"], {"main": 7})
        self.assertEqual(self.feedback[0]["budget"]["no_progress_turns"], 2)

    def test_v2_receipt_hash_binds_requirement_decisions(self) -> None:
        payload = {"status": "blocked", "decision_count": 1,
                   "requirement_decisions": [{"id": "operation:trace", "status": "missing",
                       "reason": "缺少真实轨迹", "point_ids": []}]}
        receipt = {"schema_version": 2, "required": True,
                   **{key: "0" * 64 for key in ("context_hash", "material_hash", "input_hash",
                       "prompt_hash", "request_hash", "rules_hash")},
                   "model_policy": "fixture", "requirement_ids": ["operation:trace"],
                   **payload, "decisions_hash": digest(payload)}
        ResearchCoverageReceipt.model_validate(receipt)
        for mutation in ("reason", "status", "point_ids", "false_passed"):
            with self.subTest(mutation=mutation):
                changed = copy.deepcopy(receipt)
                row = changed["requirement_decisions"][0]
                if mutation == "false_passed":
                    changed.update(status="passed", decision_count=0)
                    row.update(status="covered", point_ids=["g1p1"])
                elif mutation == "reason":
                    row["reason"] = "替换审查理由"
                elif mutation == "status":
                    row["status"] = "needs_revision"
                else:
                    row["point_ids"] = ["g1p2"]
                with self.assertRaisesRegex(ValueError, "decisions hash"):
                    ResearchCoverageReceipt.model_validate(changed)

    def test_material_prompt_changes_without_changing_shared_publication_prompt(self) -> None:
        self.assertEqual(digest(evidence_review._PROMPT),
                         "f99e6ed8f2417bac663060018df27b4828c4df443ea1c127dcd2628ac80bb3d3")
        self.assertNotEqual(evidence_review.material_review_policy_binding()["prompt_hash"],
                            digest(evidence_review._PROMPT))

    def accepted_material(self) -> dict[str, Any]:
        started, _ = self.fixture.research_step()
        snapshot = harness_store.get_runtime_snapshot(started["task_id"])
        item = next(row for row in snapshot["work_items"] if row["kind"] == "research")
        return json.loads((self.fixture.fixture.artifact_root / item["accepted_ref"]).read_text())

    def test_missing_or_revision_requirement_stays_blocked_even_with_empty_gaps(self) -> None:
        material = self.accepted_material()
        for verdict in ("missing", "needs_revision"):
            with self.subTest(verdict=verdict), patch.object(research, "_COVERAGE_MEMO", {}):
                self.coverage_verdict = verdict
                candidate = copy.deepcopy(material)
                errors = research.review_material_coverage(candidate, candidate["research_context"])
                self.assertTrue(errors)
                self.assertIn("operation:", errors[0])
                self.assertIn("缺少该必需操作的可核对轨迹", errors[0])
                self.assertEqual(candidate["research_coverage_review"]["status"], "blocked")
                with self.assertRaisesRegex(RuntimeError, "research.coverage_receipt"):
                    research.require_reviewed_material(candidate)

    def test_old_or_omitted_requirement_receipt_cannot_authorize_new_candidate(self) -> None:
        material = self.accepted_material()
        for mutation in ("omit", "old_version", "unknown_point"):
            with self.subTest(mutation=mutation):
                candidate = copy.deepcopy(material)
                receipt = candidate["research_coverage_review"]
                if mutation == "omit":
                    receipt["requirement_decisions"].pop()
                elif mutation == "old_version":
                    receipt["schema_version"] = 1
                else:
                    receipt["requirement_decisions"][0]["point_ids"] = ["g999p1"]
                with self.assertRaisesRegex(RuntimeError, "research.coverage_receipt"):
                    research.require_reviewed_material(candidate)

    def test_changed_source_identity_and_old_review_input_cannot_reuse_receipt(self) -> None:
        material = self.accepted_material()
        original = copy.deepcopy(material)
        changed = copy.deepcopy(material)
        changed["sources"][0]["title"] = "冒充另一个来源"
        # Rebind only the synthetic coverage fixture to isolate the point-review input check.
        changed["research_coverage_review"] = passing_coverage_receipt(
            changed, changed["research_context"])
        with self.assertRaisesRegex(RuntimeError, "research.semantic_review"):
            research.require_reviewed_material(changed)
        old = copy.deepcopy(material)
        old_claims = [{key: value for key, value in claim.items() if key != "source"}
                      for claim in evidence_review.material_review_claims(old)]
        old["evidence_review"].update(input_hash=digest(old_claims),
                                      prompt_hash=digest(evidence_review._PROMPT))
        with self.assertRaisesRegex(RuntimeError, "research.semantic_review"):
            research.require_reviewed_material(old)
        count = len(self.claims)
        research._review_material(old)
        self.assertEqual(len(self.claims) - count, 24)
        self.assertEqual(material, original)  # Historical bytes/receipt were not migrated in place.


if __name__ == "__main__":
    unittest.main()
