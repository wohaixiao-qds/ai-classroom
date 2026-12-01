"""Actual Research and Prep planning loops under one Task, with an SDK protocol fixture."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import test_harness_startup
from anthropic import Anthropic
from test_harness_end_to_end import streamed_tool

from app.agent import prep, research, tools
from app.core import call_budget, harness_store, llm
from app.core.config import settings
from app.core.trace import digest
from app.services import harness_runtime as runtime
from app.services.research_progress import CheckpointCommitError


class HarnessVerticalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_harness_startup.HarnessStartupTests()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.enterContext(patch.object(
            settings, "courses_dir", Path(self.fixture.temp.name) / "courses"))
        # Caches must not authorize a review performed in another test or Task.
        for module, name in ((research, "_COVERAGE_MEMO"), (tools, "_QUERY_CACHE"),
                             (tools, "_ENGINE_BAN")):
            self.enterContext(patch.object(module, name, {}))
        self.urls = [f"https://vertical.fixture/source-{i}" for i in range(6)]
        self.quote = "The harness records tool outcomes and verifies termination conditions."
        self.points = [{"heading": f"材料{index // 8 + 1}",
                        "text": f"可核验的执行与终止要点{index}",
                        "url": self.urls[index % 6], "quote": self.quote}
                       for index in range(24)]
        self.authors: list[str] = []
        self.reviewed: list[str] = []
        self.requests: list[dict[str, Any]] = []
        self.research_turns = 0
        self.fetches: list[str] = []
        self.section_issues: dict[str, dict[str, Any]] = {}

        def provider(query: str, recency: str | None = None) -> str:
            self.assertIsInstance(query, str)
            return "\n".join(self.urls)

        def extract(url: str) -> str:
            self.assertIn(url, self.urls)
            self.fetches.append(url)
            return f"[原文 | {url}]\n" + (self.quote + " ") * 30

        self.enterContext(patch.object(tools, "_ENGINES", [("fixture", provider, lambda: True)]))
        self.enterContext(patch.object(tools, "anysearch_extract", side_effect=extract))
        self.client = Anthropic(api_key="isolated-fixture", base_url="https://vertical.fixture",
            max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(self.handler)))
        self.addCleanup(self.client.close)
        self.enterContext(patch.object(llm, "_raw_client", return_value=self.client))

    def handler(self, request: httpx.Request) -> httpx.Response:
        data = json.loads(request.content)
        self.requests.append(copy.deepcopy(data))
        selected = {item["name"] for item in data.get("tools", [])}
        if "save_material_points" in selected:
            self.research_turns += 1
            if self.research_turns == 1:
                self.authors.extend(["research:fetch_page"] * 6)
                return httpx.Response(200, json=self.message([
                    {"type": "tool_use", "id": f"fetch-{i}", "name": "fetch_page",
                     "input": {"url": url}} for i, url in enumerate(self.urls)], "tool_use"))
            elif self.research_turns in (2, 3):
                start = (self.research_turns - 2) * 12
                name, arguments = "save_material_points", {"points": self.points[start:start + 12]}
            else:
                raise AssertionError("Research unexpectedly reauthored the fixed material")
            self.authors.append("research:" + name)
            return self.tool_reply(name, arguments, stream=bool(data.get("stream")))
        if "submit_plan" in selected:
            self.authors.append("plan:submit_plan")
            self.assertEqual(selected, {"submit_plan", "find_material_evidence"})
            plan = [{"id": f"s{i}", "heading": f"材料{i}", "covers": f"材料{i}",
                     "has_quiz": True, "evidence_ids": [f"g{i}p1"], "goal": "解释执行与终止",
                     "complexity": "basic", "complexity_reason": "单概念解释与直接验证",
                     "goal_check": {"checks": [{"operation": "解释执行与终止",
                         "question": "如何核查工具结果与停止条件？",
                         "pass_rule": "明确记录结果并核查停止条件"}]}}
                    for i in range(1, 4)]
            return self.tool_reply("submit_plan", {"sections": plan}, stream=True)
        if "write_section" in selected:
            self.assertEqual(selected, {"write_section"})
            prompt = data["messages"][0]["content"]
            planned, _ = json.JSONDecoder().raw_decode(prompt.split("本节约定:", 1)[1])
            reference, _ = json.JSONDecoder().raw_decode(prompt.split("冻结考核引用:", 1)[1])
            sid = planned["id"]
            self.authors.append("section:" + sid)
            generation = self.authors.count("section:" + sid)
            section = {"id": sid, "heading": planned["heading"], "blocks": [
                {"type": "p", "text": self.quote + (" 已修订。" if generation > 1 else ""),
                 "evidence_ids": planned["evidence_ids"]},
            ]}
            return self.tool_reply("write_section", {
                "section": section, "goal_check_ref": reference}, stream=True)
        self.assertFalse(selected, f"Plan owner received a nonplanning tool: {selected}")
        text = data["messages"][0]["content"]
        marker = text.find('[{"id": ')
        if marker < 0:
            self.assertIn("gaps", text)
            answer = {"gaps": []}
            constraints, _ = json.JSONDecoder().raw_decode(
                text.split("课程约束(程序注入的权威约定,不可改写):\n", 1)[1])
            if constraints.get("required_items"):
                answer["requirements"] = [{"id": item["id"], "status": "covered",
                    "reason": "固定SDK夹具,不代表人工判断", "point_ids": ["g1p1"]}
                    for item in constraints["required_items"]]
        else:
            claims = json.loads(text[marker:])
            self.reviewed.extend(item["id"] for item in claims)
            items = [{"id": item["id"], "verdict": "supported",
                      "reason": "冻结原文支持此固定案例", "issues": []} for item in claims]
            for item in items:
                issue = self.section_issues.pop(item["id"], None)
                if issue is not None:
                    item.update(issue)
            answer = {"items": items}
        return httpx.Response(200, json=self.message([
            {"type": "text", "text": json.dumps(answer, ensure_ascii=False)}]))

    @staticmethod
    def message(content: list[dict[str, Any]], stop: str = "end_turn") -> dict[str, Any]:
        return {"id": "msg-fixture", "type": "message", "role": "assistant",
                "model": "fixture", "content": content, "stop_reason": stop,
                "stop_sequence": None, "usage": {"input_tokens": 7, "output_tokens": 9,
                    "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}

    def tool_reply(self, name: str, arguments: dict[str, Any], *, stream: bool) -> httpx.Response:
        if stream:
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=streamed_tool(name, arguments))
        return httpx.Response(200, json=self.message([
            {"type": "tool_use", "id": f"tool-{len(self.authors)}", "name": name,
             "input": arguments}], "tool_use"))

    def research_step(self, *, legacy_policy: bool = False) -> tuple[dict[str, Any], Any]:
        if legacy_policy:
            original = harness_store._revision_manifest
            with patch.object(harness_store, "_revision_manifest", side_effect=lambda contract,
                    contract_hash, **_kwargs: original(contract, contract_hash)):
                started = self.fixture.start()
        else:
            started = self.fixture.start()
        task_id = started["task_id"]
        step = runtime.run_next_work_item(task_id, workers={
            "research": lambda execution, token: runtime.run_research_work_item(
                execution, token, topic="离线纵向链路", subtopic="工具与终止条件",
                context={"outline_topic": "离线纵向链路", "prerequisites": []}),
        }, idempotency_key="vertical-research", ledger_root=self.fixture.ledger_root)
        self.assertEqual(step.result.outcome, "succeeded")
        return started, step

    def plan_attempt(self, started: dict[str, Any], key: str) -> runtime.HarnessExecution:
        plan = runtime.preview_recovery_plan(
            started["task_id"], ledger_root=self.fixture.ledger_root)
        work = next(w for w in plan["work_items"] if w["kind"] == "plan")
        execution = runtime.start_planned_attempt(
            plan, work["work_item_id"], idempotency_key=key,
            ledger_root=self.fixture.ledger_root)
        assert isinstance(execution, runtime.HarnessExecution)
        return execution

    def local_budget(self, started: dict[str, Any]) -> call_budget.CallBudget:
        scope = (started["task_id"], started["revision_id"])
        identity = digest(call_budget._prep_local_scope(scope))
        return call_budget.CallBudget(
            settings.data_dir / "research/budgets/harness" / f"prep-{identity}.json",
            harness_scope=scope, review_policy=harness_store.get_current_revision(
                started["task_id"])["manifest"].get("prep_review_retry_policy"))

    def test_exhausted_review_retry_blocks_only_incomplete_candidate_before_claim(self) -> None:
        class PersistentIssue(dict[str, dict[str, Any]]):
            def pop(self, key: str, default: Any = None) -> Any:
                return self.get(key, default)

        started, _ = self.research_step(legacy_policy=True)
        task_id = started["task_id"]
        runtime.run_next_work_item(task_id, workers={"plan": runtime.run_plan_work_item},
            idempotency_key="retry-plan", ledger_root=self.fixture.ledger_root)
        self.section_issues = PersistentIssue({"s1:1": {
            "verdict": "unreviewed", "reason": "fixture incomplete response"}})
        failed = runtime.run_next_work_item(task_id,
            workers={"section": runtime.run_section_work_item},
            idempotency_key="retry-section", ledger_root=self.fixture.ledger_root)
        self.assertEqual(failed.result.outcome, "blocked")
        budget = self.local_budget(started)
        self.assertEqual(budget.snapshot()["review_retries"], 3)
        before = budget.path.read_bytes()
        requests_before = len(self.requests)
        attempts_before = harness_store.get_runtime_snapshot(task_id)["attempts"]
        plan = runtime.preview_recovery_plan(task_id, ledger_root=self.fixture.ledger_root)
        work = next(w for w in plan["work_items"]
                    if w["work_item_id"] == failed.work_item["work_item_id"])
        self.assertEqual(work["decision"], "blocked")
        self.assertEqual(work["reason_code"], "local_review_retry_exhausted")
        with self.assertRaisesRegex(runtime.RecoveryPlanError, "local_review_retry_exhausted"):
            runtime.start_planned_attempt(plan, work["work_item_id"],
                idempotency_key="must-not-claim", ledger_root=self.fixture.ledger_root)
        self.assertEqual(harness_store.get_runtime_snapshot(task_id)["attempts"], attempts_before)
        self.assertEqual(len(self.requests), requests_before)
        self.assertEqual(budget.path.read_bytes(), before)
        self.assertEqual(plan["status"], "ready_to_continue")
        selected = runtime.next_dispatchable_work_item(plan)
        self.assertNotEqual(selected["work_item_id"], work["work_item_id"])
        self.assertEqual(selected["kind"], "section")
        self.section_issues = {}
        valid = runtime.run_claimed_work_item(plan, selected["work_item_id"],
            worker=runtime.run_section_work_item, idempotency_key="legal-next-first-review",
            ledger_root=self.fixture.ledger_root)
        self.assertEqual(valid.outcome, "succeeded", valid.value)
        self.assertEqual(self.local_budget(started).snapshot()["review_retries"], 3)
        from app.services import executor

        next_plan = runtime.preview_recovery_plan(task_id, ledger_root=self.fixture.ledger_root)
        expected = runtime.next_dispatchable_work_item(next_plan)
        request_count = len(self.requests)
        prior_attempts = {row["attempt_id"] for row in
                          harness_store.get_runtime_snapshot(task_id)["attempts"]}
        with patch.object(executor.subprocess, "Popen",
                          side_effect=RuntimeError("no child")) as spawn:
            with self.assertRaisesRegex(RuntimeError, "no child"):
                executor.start_harness_step(next_plan, idempotency_key="default-next",
                    ledger_root=self.fixture.ledger_root)
        self.assertEqual(spawn.call_count, 1)
        attempts = harness_store.get_runtime_snapshot(task_id)["attempts"]
        created = [row for row in attempts if row["attempt_id"] not in prior_attempts]
        self.assertEqual([row["work_item_id"] for row in created], [expected["work_item_id"]])
        self.assertNotEqual(expected["work_item_id"], work["work_item_id"])
        self.assertEqual(len(self.requests), request_count)

    def test_local_budget_drift_invalidates_plan_before_claim(self) -> None:
        started, _ = self.research_step()
        plan = runtime.preview_recovery_plan(started["task_id"],
            ledger_root=self.fixture.ledger_root)
        work = next(w for w in plan["work_items"] if w["kind"] == "plan")
        budget = self.local_budget(started)
        self.assertTrue(budget.retry_review())
        before = budget.path.read_bytes()
        attempts = harness_store.get_runtime_snapshot(started["task_id"])["attempts"]
        with self.assertRaisesRegex(runtime.RecoveryPlanError, "stale"):
            runtime.start_planned_attempt(plan, work["work_item_id"],
                idempotency_key="drift-before-claim", ledger_root=self.fixture.ledger_root)
        self.assertEqual(budget.path.read_bytes(), before)
        self.assertEqual(harness_store.get_runtime_snapshot(started["task_id"])["attempts"],
                         attempts)

    def test_local_budget_drift_at_claim_lock_is_rejected_before_cas(self) -> None:
        started, _ = self.research_step()
        plan = runtime.preview_recovery_plan(started["task_id"],
            ledger_root=self.fixture.ledger_root)
        work = runtime.next_dispatchable_work_item(plan)
        budget = self.local_budget(started)
        original = runtime.artifact_lock

        @contextmanager
        def drift_at_lock(path: Path):
            if path == budget.path:
                budget.retry_review()
            with original(path):
                yield

        before = harness_store.get_runtime_snapshot(started["task_id"])["attempts"]
        with patch.object(runtime, "artifact_lock", drift_at_lock):
            with self.assertRaisesRegex(runtime.RecoveryPlanError, "stale"):
                runtime.start_planned_attempt(plan, work["work_item_id"],
                    idempotency_key="claim-window-drift", ledger_root=self.fixture.ledger_root)
        self.assertEqual(harness_store.get_runtime_snapshot(started["task_id"])["attempts"],
                         before)

    def test_local_budget_drift_after_claim_refuses_child_attach(self) -> None:
        started, _ = self.research_step()
        plan = runtime.preview_recovery_plan(started["task_id"],
            ledger_root=self.fixture.ledger_root)
        work = runtime.next_dispatchable_work_item(plan)
        execution = runtime.start_planned_attempt(plan, work["work_item_id"],
            idempotency_key="attach-budget-drift", ledger_root=self.fixture.ledger_root,
            defer_pid_registration=True)
        assert isinstance(execution, runtime.HarnessExecution)
        harness_store.bind_attempt_pid(attempt_id=execution.identity.attempt_id,
            owner_token=execution.owner_token, pid=os.getpid())
        budget = self.local_budget(started)
        self.assertTrue(budget.retry_review())
        raw = budget.path.read_bytes()
        attempts = harness_store.get_runtime_snapshot(started["task_id"])["attempts"]
        request_count = len(self.requests)
        with self.assertRaisesRegex(runtime.RecoveryPlanError,
                                    "Handoff local budget state changed"):
            runtime.attach_harness_execution({"schema_version": 1,
                "attempt_id": execution.identity.attempt_id, "owner_token": execution.owner_token,
                "plan": plan, "research_inputs": None}, pid=os.getpid(),
                ledger_root=self.fixture.ledger_root)
        self.assertEqual(budget.path.read_bytes(), raw)
        self.assertEqual(harness_store.get_runtime_snapshot(started["task_id"])["attempts"],
                         attempts)
        self.assertEqual(len(self.requests), request_count)

    def test_pure_projection_matches_plan_and_section_sdk_payload(self) -> None:
        started, _ = self.research_step()
        task_id = started["task_id"]
        for kind, worker in (("plan", runtime.run_plan_work_item),
                             ("section", runtime.run_section_work_item)):
            snapshot = harness_store.get_runtime_snapshot(task_id)
            work = next(w for w in snapshot["work_items"] if w["kind"] == kind)

            def files() -> dict[str, str]:
                return {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in settings.data_dir.rglob("*") if p.is_file()}

            before = files()
            if kind == "plan":
                material, contract, _research = runtime._plan_material(
                    snapshot, work["work_item_id"])
                projection = prep.project_harness_author_request(material, contract.goal)
            else:
                inputs = runtime._frozen_prep_inputs(snapshot, work["work_item_id"])
                projection = prep.project_harness_author_request(
                    inputs["material"], inputs["learning_goal"], checkpoint=inputs["initial_state"],
                    section_context={"plan": inputs["plan"], "course": inputs["course"],
                                     "section_id": inputs["planned"]["id"]})
            self.assertEqual(files(), before)
            plan = runtime.preview_recovery_plan(task_id, ledger_root=self.fixture.ledger_root)
            selected = runtime.next_dispatchable_work_item(plan)
            self.assertEqual(selected["local_resources"]["request_hash"],
                             digest(projection["request"]))
            request_count = len(self.requests)
            step = runtime.run_next_work_item(task_id, workers={kind: worker},
                idempotency_key=f"projection-{kind}", ledger_root=self.fixture.ledger_root)
            self.assertEqual(step.result.outcome, "succeeded", step.result.value)
            # The existing collector adds only stream=True after local preallocation.
            self.assertEqual(self.requests[request_count],
                             {**projection["request"], "stream": True})

    def test_precise_author_units_reject_minus_one_and_allow_exact_next_request(self) -> None:
        started, _ = self.research_step()
        task_id = started["task_id"]
        snapshot = harness_store.get_runtime_snapshot(task_id)
        work = next(w for w in snapshot["work_items"] if w["kind"] == "plan")
        material, contract, _research = runtime._plan_material(snapshot, work["work_item_id"])
        request = prep.project_harness_author_request(material, contract.goal)["request"]
        units = call_budget.model_request_units(request)
        self.assertGreater(units, 41060)
        budget = self.local_budget(started)
        logical = budget.logical()
        before_requests = len(self.requests)
        for delta in (-1, 0):
            reserved = (budget.data["limits"]["token_units"]
                        - budget.data["limits"]["final_token_units"] - units - delta)
            budget.data["attempts"] = [{"id": "unknown-input-bound", "logical_call_id": logical,
                "stage": "plan", "input_bound_bytes": reserved, "reserved_units": reserved,
                "status": "failed", "usage": None, "usage_complete": False}]
            budget.data["usage_complete"] = False
            budget.save()
            plan = runtime.preview_recovery_plan(task_id, ledger_root=self.fixture.ledger_root)
            if delta < 0:
                self.assertEqual(plan["reason_code"], "local_token_units_exhausted")
                with self.assertRaises(runtime.RecoveryPlanError):
                    runtime.start_planned_attempt(plan, work["work_item_id"],
                        idempotency_key="units-minus-one", ledger_root=self.fixture.ledger_root)
                self.assertEqual(len(self.requests), before_requests)
            else:
                self.assertEqual(plan["status"], "ready_to_continue")
                result = runtime.run_claimed_work_item(plan, work["work_item_id"],
                    worker=runtime.run_plan_work_item, idempotency_key="units-exact",
                    ledger_root=self.fixture.ledger_root)
                # The next author runs; this does not promise resources for its later review.
                self.assertEqual(result.outcome, "blocked")
                self.assertEqual(len(self.requests), before_requests + 1)
                self.assertEqual(self.requests[-1], {**request, "stream": True})

    def test_exhausted_retries_preserve_new_plan_and_section_first_review(self) -> None:
        started, _ = self.research_step(legacy_policy=True)
        budget = self.local_budget(started)
        for _ in range(3):
            self.assertTrue(budget.retry_review())
        for kind, worker in (("plan", runtime.run_plan_work_item),
                             ("section", runtime.run_section_work_item)):
            step = runtime.run_next_work_item(started["task_id"], workers={kind: worker},
                idempotency_key=f"fresh-{kind}", ledger_root=self.fixture.ledger_root)
            self.assertEqual(step.result.outcome, "succeeded", step.result.value)
        self.assertEqual(self.local_budget(started).snapshot()["review_retries"], 3)

    def test_local_call_attempt_and_unknown_units_block_before_claim(self) -> None:
        started, _ = self.research_step()
        budget = self.local_budget(started)
        budget.logical()
        baseline = budget.snapshot()
        for axis, reason in (("logical_calls", "local_logical_calls_exhausted"),
                             ("attempts", "local_attempts_exhausted"),
                             ("token_units", "local_token_units_exhausted")):
            with self.subTest(axis=axis):
                budget.data = copy.deepcopy(baseline)
                if axis == "logical_calls":
                    budget.data[axis] = [{"id": f"fixture-{i}", "stage": "plan"}
                        for i in range(88)]
                else:
                    count = 96 if axis == "attempts" else 1
                    units = 1 if axis == "attempts" else 3_600_000
                    budget.data["attempts"] = [{
                        "id": f"attempt-{i}", "logical_call_id": baseline["logical_calls"][0]["id"],
                        "stage": "plan", "input_bound_bytes": units,
                        "reserved_units": units, "status": "failed", "usage": None,
                        "usage_complete": False} for i in range(count)]
                    budget.data["usage_complete"] = False
                budget.save()
                before = budget.path.read_bytes()
                plan = runtime.preview_recovery_plan(started["task_id"],
                    ledger_root=self.fixture.ledger_root)
                work = next(w for w in plan["work_items"] if w["kind"] == "plan")
                self.assertEqual(work["reason_code"], reason)
                self.assertEqual(plan["status"], "blocked")
                self.assertEqual(plan["reason_code"], reason)
                with self.assertRaisesRegex(runtime.RecoveryPlanError, reason):
                    runtime.start_planned_attempt(plan, work["work_item_id"],
                        idempotency_key=f"exhausted-{axis}", ledger_root=self.fixture.ledger_root)
                from app.services import executor

                requests_before = len(self.requests)
                attempts_before = harness_store.get_runtime_snapshot(started["task_id"])["attempts"]
                with patch.object(executor.subprocess, "Popen") as spawn:
                    with self.assertRaisesRegex(runtime.RecoveryPlanError, reason):
                        executor.start_harness_step(plan, idempotency_key=f"no-worker-{axis}",
                            ledger_root=self.fixture.ledger_root)
                spawn.assert_not_called()
                self.assertEqual(len(self.requests), requests_before)
                self.assertEqual(
                    harness_store.get_runtime_snapshot(started["task_id"])["attempts"],
                    attempts_before)
                self.assertEqual(budget.path.read_bytes(), before)

    def test_completed_section_receipt_replays_with_exhausted_local_calls_and_retries(self) -> None:
        started, _ = self.research_step(legacy_policy=True)
        task_id = started["task_id"]
        runtime.run_next_work_item(task_id, workers={"plan": runtime.run_plan_work_item},
            idempotency_key="offline-plan", ledger_root=self.fixture.ledger_root)
        with self.assertRaisesRegex(RuntimeError, "before accept"), patch.object(
            harness_store, "accept_candidate", side_effect=RuntimeError("before accept")
        ):
            runtime.run_next_work_item(task_id, workers={"section": runtime.run_section_work_item},
                idempotency_key="offline-save", ledger_root=self.fixture.ledger_root)
        budget = self.local_budget(started)
        for _ in range(3):
            budget.retry_review()
        while len(budget.data["logical_calls"]) < 100:
            budget.data["logical_calls"].append({
                "id": f"fixture-{len(budget.data['logical_calls'])}", "stage": "fixture"})
        budget.save()
        before = budget.path.read_bytes()
        requests = len(self.requests)
        plan = runtime.preview_recovery_plan(task_id, ledger_root=self.fixture.ledger_root)
        work = next(w for w in plan["work_items"] if w["status"] == "candidate_saved")
        self.assertEqual(work["decision"], "review_only")
        raw = (harness_store._ARTIFACT_ROOT / harness_store.get_work_item(
            work["work_item_id"])["candidate_ref"]).read_bytes()
        result = runtime.run_claimed_work_item(plan, work["work_item_id"],
            worker=runtime.run_section_work_item, idempotency_key="offline-replay",
            ledger_root=self.fixture.ledger_root)
        self.assertEqual(result.outcome, "succeeded", result.value)
        self.assertEqual(len(self.requests), requests)
        self.assertEqual(budget.path.read_bytes(), before)
        accepted = harness_store.get_work_item(work["work_item_id"])
        self.assertEqual(
            (harness_store._ARTIFACT_ROOT / accepted["accepted_ref"]).read_bytes(), raw)

    def test_final_first_review_can_use_reserved_calls_after_retry_pool_exhaustion(self) -> None:
        started = self.complete_sections(legacy_policy=True)
        budget = self.local_budget(started)
        for _ in range(3):
            budget.retry_review()
        while len(budget.data["logical_calls"]) < 88:
            budget.data["logical_calls"].append({
                "id": f"fixture-{len(budget.data['logical_calls'])}", "stage": "fixture"})
        budget.save()
        plan = runtime.preview_recovery_plan(started["task_id"],
            ledger_root=self.fixture.ledger_root)
        work = runtime.next_dispatchable_work_item(plan)
        self.assertEqual(work["kind"], "final_review")
        self.assertEqual(plan["local_budget"]["remaining"]["logical_calls"], 0)
        self.assertEqual(plan["local_budget"]["final_remaining"]["logical_calls"], 12)
        result = runtime.run_claimed_work_item(plan, work["work_item_id"],
            worker=runtime.run_final_review_work_item, idempotency_key="reserved-final",
            ledger_root=self.fixture.ledger_root)
        self.assertEqual(result.outcome, "succeeded", result.value)
        self.assertEqual(self.local_budget(started).snapshot()["review_retries"], 3)

    def test_actual_research_to_plan_accepts_and_expands_with_one_identity_and_ledger(self) -> None:
        started, research_step = self.research_step()
        task_id = started["task_id"]
        self.assertEqual(research_step.result.outcome, "succeeded")
        research_hash = harness_store.get_work_item(
            research_step.work_item["work_item_id"])["accepted_hash"]
        plan_step = runtime.run_next_work_item(
            task_id, workers={"plan": runtime.run_plan_work_item},
            idempotency_key="vertical-plan", ledger_root=self.fixture.ledger_root)
        self.assertEqual(plan_step.result.outcome, "succeeded", plan_step.result.value)
        snapshot = harness_store.get_runtime_snapshot(task_id)
        by_kind: dict[str, list[dict[str, Any]]] = {}
        for item in snapshot["work_items"]:
            by_kind.setdefault(item["kind"], []).append(item)
        self.assertEqual(by_kind["research"][0]["accepted_hash"], research_hash)
        self.assertEqual(by_kind["plan"][0]["status"], "accepted")
        self.assertEqual(len(by_kind["section"]), 3)
        self.assertTrue(all(item["status"] == "pending" for item in by_kind["section"]))
        self.assertEqual(self.authors, ["research:fetch_page"] * 6
                         + ["research:save_material_points"] * 2 + ["plan:submit_plan"])
        self.assertEqual(self.fetches, self.urls)
        self.assertIn("plan:coverage", self.reviewed)
        self.assertEqual(len(set(x for x in self.reviewed if x.startswith("g"))), 24)
        self.assertEqual(len(snapshot["attempts"]), 2)
        self.assertTrue(all(item["status"] == "succeeded" for item in snapshot["attempts"]))
        self.assertEqual(len({item["budget_run_id"] for item in snapshot["attempts"]}), 1)
        self.assertEqual({item["revision_id"] for item in snapshot["attempts"]},
                         {started["revision_id"]})
        ledger_path = next(self.fixture.ledger_root.rglob("*.json"))
        ledger = json.loads(ledger_path.read_bytes())
        self.assertTrue(ledger["usage_complete"])
        self.assertEqual(sum(item["operation"] == "model" for item in ledger["logical_calls"]),
                         len(self.requests))
        self.assertEqual(sum(item["kind"] == "model" for item in ledger["attempts"]),
                         len(self.requests))
        self.assertEqual({item["execution"]["worker_attempt_id"] for item in ledger["attempts"]},
                         {item["attempt_id"] for item in snapshot["attempts"]})
        checkpoint = harness_store.read_latest_checkpoint(by_kind["plan"][0]["work_item_id"])
        self.assertIsNotNone(checkpoint)
        self.assertEqual(checkpoint["envelope"]["state"]["runtime"]["stage_calls"], {"plan": 1})
        self.assertFalse(list(settings.courses_dir.glob("*.csl.json")))

    def test_rejected_section_waits_for_other_first_drafts_then_revises_with_same_allowance(
        self,
    ) -> None:
        started, _ = self.research_step()
        task_id = started["task_id"]
        runtime.run_next_work_item(task_id, workers={"plan": runtime.run_plan_work_item},
            idempotency_key="revision-plan", ledger_root=self.fixture.ledger_root)
        self.section_issues["s1:1"] = {"verdict": "partial", "reason": "正文遗漏核验动作",
                                        "issue_type": "goal_mismatch", "target_field": "text"}
        workers = {"section": runtime.run_section_work_item}
        first = runtime.run_next_work_item(task_id, workers=workers,
            idempotency_key="rejected-first", ledger_root=self.fixture.ledger_root)
        self.assertEqual(first.result.outcome, "blocked", first.result.value)
        rejected = harness_store.get_work_item(first.work_item["work_item_id"])
        self.assertEqual(rejected["status"], "needs_revision")
        self.assertEqual(harness_store.get_task(task_id)["status"], "running")
        original = (harness_store._ARTIFACT_ROOT / rejected["candidate_ref"]).read_bytes()
        for number in (2, 3):
            step = runtime.run_next_work_item(task_id, workers=workers,
                idempotency_key=f"other-first-{number}", ledger_root=self.fixture.ledger_root)
            self.assertEqual(step.result.outcome, "succeeded", step.result.value)
        revised = runtime.run_next_work_item(task_id, workers=workers,
            idempotency_key="bounded-revision", ledger_root=self.fixture.ledger_root)
        self.assertEqual(revised.result.outcome, "succeeded", revised.result.value)
        accepted = harness_store.get_work_item(rejected["work_item_id"])
        self.assertEqual(accepted["status"], "accepted")
        self.assertNotEqual(accepted["accepted_hash"], rejected["candidate_hash"])
        self.assertEqual((harness_store._ARTIFACT_ROOT / rejected["candidate_ref"]).read_bytes(),
                         original)
        self.assertEqual([x for x in self.authors if x.startswith("section:")],
                         ["section:s1", "section:s2", "section:s3", "section:s1"])
        checkpoint = harness_store.read_latest_checkpoint(rejected["work_item_id"])
        state = checkpoint["envelope"]["state"]["runtime"]
        self.assertEqual(state["stage_calls"]["section:s1"], 2)
        self.assertEqual(state["write_attempts"]["s1"], 2)
        self.assertEqual(state["section_budgets"]["s1"]["writes"], prep.MAX_SECTION_WRITES)
        self.assertEqual(len({a["budget_run_id"] for a in
                             harness_store.get_runtime_snapshot(task_id)["attempts"]}), 1)

    def test_frozen_assessment_error_stops_before_other_sections_or_plan_mutation(self) -> None:
        started, _ = self.research_step()
        task_id = started["task_id"]
        runtime.run_next_work_item(task_id, workers={"plan": runtime.run_plan_work_item},
            idempotency_key="frozen-check-plan", ledger_root=self.fixture.ledger_root)
        plan_before = next(w for w in harness_store.get_runtime_snapshot(task_id)["work_items"]
                           if w["kind"] == "plan")
        self.section_issues["s1:2"] = {"verdict": "unsupported", "reason": "冻结题干缺证",
            "issue_type": "evidence_unsupported", "target_field": "goal_check.question"}
        step = runtime.run_next_work_item(task_id,
            workers={"section": runtime.run_section_work_item},
            idempotency_key="frozen-check-stop", ledger_root=self.fixture.ledger_root)
        self.assertEqual(step.result.outcome, "blocked", step.result.value)
        self.assertEqual(step.result.terminal["reason_code"], "accepted_plan_revision_required")
        snapshot = harness_store.get_runtime_snapshot(task_id)
        self.assertEqual(snapshot["task"]["status"], "blocked")
        self.assertEqual(next(w for w in snapshot["work_items"] if w["kind"] == "plan"),
                         plan_before)
        with self.assertRaisesRegex(runtime.RecoveryPlanError, "explicit continuation"):
            runtime.run_next_work_item(task_id, workers={"section": runtime.run_section_work_item},
                idempotency_key="must-not-wake", ledger_root=self.fixture.ledger_root)
        self.assertEqual([x for x in self.authors if x.startswith("section:")], ["section:s1"])
        from app.schemas.harness import approve_contract

        blocked_plan = runtime.preview_recovery_plan(task_id, ledger_root=self.fixture.ledger_root)
        contract = approve_contract(self.fixture.contract.model_copy(update={
            "version": 2, "goal": "核查执行过程与终止条件，重新确认考核", "approval": None,
        }), confirmed_by="isolated-learner", confirmed_at=datetime(2026, 11, 29, tzinfo=UTC))
        arguments = {"authorized_by": "isolated-learner",
            "authorization_reason": "explicit correction of the frozen assessment",
            "idempotency_key": "correct-frozen-plan", "ledger_root": self.fixture.ledger_root}
        revised = runtime.create_new_revision_from_plan(blocked_plan, contract, **arguments)
        replay = runtime.create_new_revision_from_plan(blocked_plan, contract, **arguments)
        self.assertTrue(revised["created"])
        self.assertFalse(replay["created"])
        self.assertEqual(revised["revision_id"], replay["revision_id"])
        self.assertNotEqual(revised["revision_id"], started["revision_id"])
        self.assertEqual(harness_store.get_work_item(plan_before["work_item_id"])
                         ["accepted_hash"], plan_before["accepted_hash"])
        self.assertEqual([x for x in self.authors if x.startswith("section:")], ["section:s1"])

    def test_plan_interruption_resumes_registered_reviewed_state_without_author_or_budget_reset(
        self,
    ) -> None:
        started, research_step = self.research_step()
        research_before = harness_store.get_work_item(research_step.work_item["work_item_id"])
        first = self.plan_attempt(started, "plan-before-accept")
        with self.assertRaisesRegex(RuntimeError, "fixture interruption"), first, patch.object(
            runtime, "accept_reviewed_plan_candidate",
            side_effect=RuntimeError("fixture interruption")
        ):
            runtime.run_plan_work_item(first, first.owner_token)
        checkpoint = harness_store.read_latest_checkpoint(first.identity.work_item_id)
        self.assertEqual(checkpoint["envelope"]["state"]["runtime"]["stage_calls"], {"plan": 1})
        authors_before = list(self.authors)
        second = self.plan_attempt(started, "plan-resume")
        self.assertEqual(first.identity.budget_run_id, second.identity.budget_run_id)
        self.assertEqual(second.work_plan["decision"], "revise")
        with second:
            result = runtime.run_plan_work_item(second, second.owner_token)
            self.assertEqual(result.outcome, "succeeded")
            second.complete()
        self.assertEqual(self.authors, authors_before)
        self.assertEqual(
            harness_store.get_work_item(research_before["work_item_id"]), research_before)
        latest = harness_store.read_latest_checkpoint(first.identity.work_item_id)
        self.assertEqual(latest["envelope"]["state"]["runtime"]["stage_calls"], {"plan": 1})
        self.assertGreater(second.ledger.snapshot()["active_time_seconds"], 0)
        self.assertEqual(second.settlement["status"], "succeeded")

    def test_saved_plan_recovery_uses_registered_audit_without_sdk_or_rewriting(self) -> None:
        started, _ = self.research_step()
        first = self.plan_attempt(started, "plan-save-before-accept")
        with self.assertRaisesRegex(RuntimeError, "fixture interruption"), first, patch.object(
            harness_store, "accept_candidate", side_effect=RuntimeError("fixture interruption")
        ):
            runtime.run_plan_work_item(first, first.owner_token)
        work = harness_store.get_work_item(first.identity.work_item_id)
        self.assertEqual(work["status"], "candidate_saved")
        candidate_path = harness_store._ARTIFACT_ROOT / work["candidate_ref"]
        raw = candidate_path.read_bytes()
        checkpoint_before = harness_store.read_latest_checkpoint(first.identity.work_item_id)
        request_count = len(self.requests)
        second = self.plan_attempt(started, "saved-plan-review")
        self.assertEqual(second.work_plan["decision"], "review_only")
        with second, patch.object(prep, "run_prep", side_effect=AssertionError("author forbidden")):
            result = runtime.run_plan_work_item(second, second.owner_token)
            second.complete()
        self.assertEqual(result.value["work_item"]["accepted_ref"], work["candidate_ref"])
        self.assertEqual(candidate_path.read_bytes(), raw)
        self.assertEqual(harness_store.read_latest_checkpoint(first.identity.work_item_id),
                         checkpoint_before)
        self.assertEqual(len(self.requests), request_count)
        self.assertEqual(first.identity.budget_run_id, second.identity.budget_run_id)

    def test_plan_checkpoint_registration_failure_stops_before_sdk_and_corruption_blocks_claim(
        self,
    ) -> None:
        started, _ = self.research_step()
        first = self.plan_attempt(started, "checkpoint-failure")
        request_count = len(self.requests)
        with self.assertRaises(CheckpointCommitError), first, patch.object(
            harness_store, "save_checkpoint", side_effect=OSError("fixture disk failure")
        ):
            runtime.run_plan_work_item(first, first.owner_token)
        self.assertIsNone(harness_store.read_latest_checkpoint(first.identity.work_item_id))
        self.assertEqual(len(self.requests), request_count)
        second = self.plan_attempt(started, "registered-before-interruption")
        with self.assertRaisesRegex(RuntimeError, "fixture interruption"), second, patch.object(
            runtime, "accept_reviewed_plan_candidate",
            side_effect=RuntimeError("fixture interruption")
        ):
            runtime.run_plan_work_item(second, second.owner_token)
        latest = harness_store.read_latest_checkpoint(second.identity.work_item_id)
        (harness_store._ARTIFACT_ROOT / latest["artifact_ref"]).write_text("corrupt")
        before = harness_store.get_runtime_snapshot(started["task_id"])
        plan = runtime.preview_recovery_plan(
            started["task_id"], ledger_root=self.fixture.ledger_root)
        decision = next(w for w in plan["work_items"] if w["kind"] == "plan")
        self.assertEqual(decision["decision"], "inspect")
        self.assertEqual(decision["reason_code"], "plan_checkpoint_integrity_failed")
        with self.assertRaises(runtime.RecoveryPlanError):
            runtime.start_planned_attempt(plan, second.identity.work_item_id,
                idempotency_key="corrupt-claim", ledger_root=self.fixture.ledger_root)
        self.assertEqual(harness_store.get_runtime_snapshot(started["task_id"]), before)

    def test_sections_resume_after_acceptance_and_saved_candidate_without_reauthoring(self) -> None:
        from app.services import harness_section_review

        started, _ = self.research_step()
        task_id = started["task_id"]
        runtime.run_next_work_item(task_id, workers={"plan": runtime.run_plan_work_item},
            idempotency_key="sections-plan", ledger_root=self.fixture.ledger_root)
        workers = {"section": runtime.run_section_work_item}
        first = runtime.run_next_work_item(task_id, workers=workers,
            idempotency_key="section-one", ledger_root=self.fixture.ledger_root)
        self.assertEqual(first.result.outcome, "succeeded", first.result.value)
        accepted = harness_store.get_work_item(first.work_item["work_item_id"])
        first_path = harness_store._ARTIFACT_ROOT / accepted["accepted_ref"]
        first_bytes = first_path.read_bytes()
        with self.assertRaisesRegex(RuntimeError, "fixture interruption"), patch.object(
            harness_section_review, "review_section_candidate",
            side_effect=RuntimeError("fixture interruption")
        ):
            runtime.run_next_work_item(task_id, workers=workers,
                idempotency_key="section-two-before-review", ledger_root=self.fixture.ledger_root)
        snapshot = harness_store.get_runtime_snapshot(task_id)
        saved = next(w for w in snapshot["work_items"] if w["status"] == "candidate_saved")
        raw = (harness_store._ARTIFACT_ROOT / saved["candidate_ref"]).read_bytes()
        authors_before = list(self.authors)
        plan = runtime.preview_recovery_plan(task_id, ledger_root=self.fixture.ledger_root)
        decision = next(w for w in plan["work_items"] if w["work_item_id"] == saved["work_item_id"])
        self.assertEqual(decision["decision"], "review_only")
        resumed = runtime.run_claimed_work_item(plan, saved["work_item_id"],
            worker=runtime.run_section_work_item, idempotency_key="section-two-review",
            ledger_root=self.fixture.ledger_root)
        self.assertEqual(resumed.outcome, "succeeded", resumed.value)
        self.assertEqual(self.authors, authors_before)
        self.assertEqual((harness_store._ARTIFACT_ROOT / saved["candidate_ref"]).read_bytes(), raw)
        third = runtime.run_next_work_item(task_id, workers=workers,
            idempotency_key="section-three", ledger_root=self.fixture.ledger_root)
        self.assertEqual(third.result.outcome, "succeeded", third.result.value)
        self.assertEqual(first_path.read_bytes(), first_bytes)
        self.assertEqual(harness_store.get_work_item(accepted["work_item_id"]), accepted)
        self.assertEqual([x for x in self.authors if x.startswith("section:")],
                         ["section:s1", "section:s2", "section:s3"])
        final = harness_store.get_runtime_snapshot(task_id)
        self.assertEqual(len({a["budget_run_id"] for a in final["attempts"]}), 1)
        self.assertEqual(sum(w["kind"] == "section" and w["status"] == "accepted"
                             for w in final["work_items"]), 3)
        checkpoint = harness_store.read_latest_checkpoint(saved["work_item_id"])
        self.assertEqual(checkpoint["envelope"]["state"]["runtime"]["stage_calls"]["section:s2"], 1)
        self.assertFalse(list(settings.courses_dir.glob("*.csl.json")))

    def complete_sections(self, *, legacy_policy: bool = False) -> dict[str, Any]:
        started, _ = self.research_step(legacy_policy=legacy_policy)
        for number, worker in enumerate([runtime.run_plan_work_item]
                                       + [runtime.run_section_work_item] * 3):
            kind = "plan" if number == 0 else "section"
            result = runtime.run_next_work_item(started["task_id"], workers={kind: worker},
                idempotency_key=f"ready-for-final-{number}", ledger_root=self.fixture.ledger_root)
            self.assertEqual(result.result.outcome, "succeeded", result.result.value)
        return started

    def test_actual_final_preview_confirmation_and_tutor_use_same_candidate_bytes(self) -> None:
        from app.agent.tutor import course_text_of
        from app.routes.catalog import read_course
        from app.services.citation_guard import course_index_of
        from app.services.course_reader import load_course

        started = self.complete_sections()
        task_id = started["task_id"]
        final = runtime.run_next_work_item(task_id,
            workers={"final_review": runtime.run_final_review_work_item},
            idempotency_key="actual-final", ledger_root=self.fixture.ledger_root)
        self.assertEqual(final.result.outcome, "succeeded", final.result.value)
        authors_before = list(self.authors)
        requests_before = len(self.requests)
        final_work = harness_store.get_work_item(final.work_item["work_item_id"])
        raw = (harness_store._ARTIFACT_ROOT / final_work["accepted_ref"]).read_bytes()
        with self.assertRaises(harness_store.HarnessConflict):
            load_course(started["revision_id"])
        preview = runtime.run_next_work_item(task_id,
            workers={"publication_preview": runtime.run_publication_preview_work_item},
            idempotency_key="actual-preview", ledger_root=self.fixture.ledger_root)
        self.assertEqual(preview.result.outcome, "succeeded", preview.result.value)
        preview_work = harness_store.get_work_item(preview.work_item["work_item_id"])
        self.assertEqual(preview_work["accepted_ref"], final_work["accepted_ref"])
        self.assertEqual(preview_work["accepted_hash"], final_work["accepted_hash"])
        task = harness_store.get_task(task_id)
        self.assertEqual(task["status"], "ready_to_preview")
        arguments = {"task_id": task_id, "expected_revision_id": started["revision_id"],
            "expected_owner_epoch": task["owner_epoch"],
            "expected_candidate_hash": final_work["accepted_hash"],
            "confirmed_by": "isolated-learner", "idempotency_key": "actual-confirm"}
        self.assertTrue(runtime.confirm_preview(**arguments)["created"])
        self.assertFalse(runtime.confirm_preview(**arguments)["created"])
        course = load_course(started["revision_id"])
        self.assertEqual(json.loads(raw), course)
        self.assertEqual(read_course(started["revision_id"]).body, raw)
        self.assertIn(self.quote, course_text_of(course["id"], "s1", course=course))
        self.assertEqual(course_index_of(course["id"], course=course),
                         "[第1节]\n[第2节]\n[第3节]")
        self.assertEqual(self.authors, authors_before)
        self.assertEqual(len(self.requests), requests_before)
        self.assertFalse(list(settings.courses_dir.glob("*.csl.json")))

    def test_saved_final_recovery_replays_report_without_model_or_candidate_rewrite(self) -> None:
        started = self.complete_sections()
        task_id = started["task_id"]
        with self.assertRaisesRegex(RuntimeError, "saved-final-interruption"), patch.object(
            harness_store, "accept_candidate", side_effect=RuntimeError("saved-final-interruption")
        ):
            runtime.run_next_work_item(task_id,
                workers={"final_review": runtime.run_final_review_work_item},
                idempotency_key="saved-final", ledger_root=self.fixture.ledger_root)
        work = next(w for w in harness_store.get_runtime_snapshot(task_id)["work_items"]
                    if w["kind"] == "final_review")
        self.assertEqual(work["status"], "candidate_saved")
        raw = (harness_store._ARTIFACT_ROOT / work["candidate_ref"]).read_bytes()
        requests_before, authors_before = len(self.requests), list(self.authors)
        plan = runtime.preview_recovery_plan(task_id, ledger_root=self.fixture.ledger_root)
        resumed = runtime.run_claimed_work_item(plan, work["work_item_id"],
            worker=runtime.run_final_review_work_item, idempotency_key="resume-final",
            ledger_root=self.fixture.ledger_root)
        self.assertEqual(resumed.outcome, "succeeded", resumed.value)
        self.assertEqual((harness_store._ARTIFACT_ROOT / work["candidate_ref"]).read_bytes(), raw)
        self.assertEqual(len(self.requests), requests_before)
        self.assertEqual(self.authors, authors_before)

    def ready_preview(self) -> tuple[dict[str, Any], dict[str, Any]]:
        started = self.complete_sections()
        for kind, worker in (("final_review", runtime.run_final_review_work_item),
                             ("publication_preview", runtime.run_publication_preview_work_item)):
            step = runtime.run_next_work_item(started["task_id"], workers={kind: worker},
                idempotency_key=f"ready-{kind}", ledger_root=self.fixture.ledger_root)
            self.assertEqual(step.result.outcome, "succeeded", step.result.value)
        snapshot = harness_store.get_runtime_snapshot(started["task_id"])
        preview = next(w for w in snapshot["work_items"] if w["kind"] == "publication_preview")
        return started, {"task_id": started["task_id"],
            "expected_revision_id": started["revision_id"],
            "expected_owner_epoch": snapshot["task"]["owner_epoch"],
            "expected_candidate_hash": preview["accepted_hash"],
            "confirmed_by": "isolated-learner", "idempotency_key": "verified-confirm"}

    def test_confirmation_rechecks_candidate_plan_and_review_files_without_model(self) -> None:
        from app.services.publication import PublicationBlocked

        started, arguments = self.ready_preview()
        snapshot = harness_store.get_runtime_snapshot(started["task_id"])
        final = next(w for w in snapshot["work_items"] if w["kind"] == "final_review")
        plan = next(w for w in snapshot["work_items"] if w["kind"] == "plan")
        report = (harness_store._ARTIFACT_ROOT / started["task_id"] / started["revision_id"]
                  / final["work_item_id"] / "reviews" / "course.json")
        paths = [report, report.with_name("course.checkpoint.json"),
                 harness_store._ARTIFACT_ROOT / final["accepted_ref"],
                 harness_store._ARTIFACT_ROOT / plan["accepted_ref"]]
        checkpoint = harness_store.read_latest_checkpoint(plan["work_item_id"])
        assert checkpoint is not None
        paths.append(Path(checkpoint["envelope"]["state"]["runtime"]["plan_review_path"]))
        # Select the actual SDK receipt rather than assuming an author file name.
        paths[1] = next(path for path in report.parent.iterdir()
                        if path.name.endswith(".checkpoint.json"))
        requests_before = len(self.requests)
        for path in paths:
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.write_bytes(b"{}")
                try:
                    with self.assertRaises((runtime.RecoveryPlanError, PublicationBlocked,
                                            harness_store.HarnessStoreError)):
                        runtime.confirm_preview(**arguments)
                    self.assertIsNone(harness_store.get_task(started["task_id"])[
                        "active_revision_id"])
                finally:
                    path.write_bytes(original)
        store_confirm = harness_store.confirm_preview
        original = report.read_bytes()

        def changed_before_transaction(**kwargs: Any) -> dict[str, Any]:
            report.write_bytes(b"{}")
            return store_confirm(**kwargs)

        with patch.object(harness_store, "confirm_preview", side_effect=changed_before_transaction):
            with self.assertRaisesRegex(runtime.RecoveryPlanError, "changed during confirmation"):
                runtime.confirm_preview(**arguments)
        self.assertIsNone(harness_store.get_task(started["task_id"])["active_revision_id"])
        report.write_bytes(original)
        self.assertTrue(runtime.confirm_preview(**arguments)["created"])
        self.assertEqual(len(self.requests), requests_before)

    def test_actual_new_revision_preserves_active_bytes_until_rejected_preview_is_confirmed(
        self,
    ) -> None:
        from app.schemas.harness import approve_contract
        from app.services.course_reader import load_course, load_course_bytes

        started, first_confirmation = self.ready_preview()
        task_id, first_id = started["task_id"], started["revision_id"]
        first_snapshot = harness_store.get_runtime_snapshot(task_id)
        first_preview = next(w for w in first_snapshot["work_items"]
                             if w["kind"] == "publication_preview")
        first_path = harness_store._ARTIFACT_ROOT / first_preview["accepted_ref"]
        first_raw = first_path.read_bytes()
        self.assertTrue(runtime.confirm_preview(**first_confirmation)["created"])
        self.assertEqual(load_course_bytes(first_id), first_raw)

        contract = approve_contract(self.fixture.contract.model_copy(update={
            "version": 2, "goal": "解释并核查工具结果、执行过程与终止条件", "approval": None,
        }), confirmed_by="isolated-learner", confirmed_at=datetime(2026, 11, 29, tzinfo=UTC))
        self.assertEqual(contract.version, 2)
        original_plan = runtime.preview_recovery_plan(task_id, ledger_root=self.fixture.ledger_root)
        arguments = {"authorized_by": "isolated-learner",
            "authorization_reason": "explicitly approved version-two learning contract",
            "idempotency_key": "actual-version-two", "ledger_root": self.fixture.ledger_root}
        revised = runtime.create_new_revision_from_plan(original_plan, contract, **arguments)
        replay = runtime.create_new_revision_from_plan(original_plan, contract, **arguments)
        self.assertTrue(revised["created"])
        self.assertFalse(replay["created"])
        self.assertEqual(revised["revision_id"], replay["revision_id"])
        with self.assertRaises(harness_store.HarnessConflict):
            runtime.create_new_revision_from_plan(original_plan, contract, **{**arguments,
                "authorization_reason": "different operation under the same request key"})
        second_id = revised["revision_id"]
        self.assertNotEqual(second_id, first_id)

        def assert_first_active() -> None:
            current = harness_store.get_task(task_id)
            self.assertEqual(current["current_revision_id"], second_id)
            self.assertEqual(current["active_revision_id"], first_id)
            self.assertEqual(load_course(first_id), json.loads(first_raw))
            self.assertEqual(load_course_bytes(first_id), first_raw)
            self.assertEqual(first_path.read_bytes(), first_raw)
            with self.assertRaises(harness_store.HarnessConflict):
                load_course(second_id)
            with self.assertRaises(harness_store.HarnessConflict):
                load_course_bytes(second_id)

        assert_first_active()
        authors_per_revision = (["research:fetch_page"] * 6
            + ["research:save_material_points"] * 2 + ["plan:submit_plan"]
            + ["section:s1", "section:s2", "section:s3"])
        self.assertEqual(self.authors, authors_per_revision)
        # Reset only the protocol's next Research reply, retaining all actual author calls.
        self.research_turns = 0
        research_step = runtime.run_next_work_item(task_id, workers={
            "research": lambda execution, token: runtime.run_research_work_item(
                execution, token, topic="离线纵向链路", subtopic="工具与终止条件",
                context={"outline_topic": "离线纵向链路", "prerequisites": []}),
        }, idempotency_key="actual-version-two-research", ledger_root=self.fixture.ledger_root)
        self.assertEqual(research_step.result.outcome, "succeeded", research_step.result.value)
        assert_first_active()
        stages = [("plan", runtime.run_plan_work_item)] + [
            ("section", runtime.run_section_work_item)] * 3 + [
            ("final_review", runtime.run_final_review_work_item),
            ("publication_preview", runtime.run_publication_preview_work_item)]
        for index, (kind, worker) in enumerate(stages):
            step = runtime.run_next_work_item(task_id, workers={kind: worker},
                idempotency_key=f"actual-version-two-{index}-{kind}",
                ledger_root=self.fixture.ledger_root)
            self.assertEqual(step.result.outcome, "succeeded", step.result.value)
            assert_first_active()
        self.assertEqual(self.authors, authors_per_revision * 2)
        snapshot = harness_store.get_runtime_snapshot(task_id)
        self.assertEqual(snapshot["task"]["status"], "ready_to_preview")
        self.assertTrue(all(w["status"] == "accepted" for w in snapshot["work_items"]))
        second_preview = next(w for w in snapshot["work_items"]
                              if w["kind"] == "publication_preview")
        second_path = harness_store._ARTIFACT_ROOT / second_preview["accepted_ref"]
        second_raw = second_path.read_bytes()
        self.assertNotEqual(second_raw, first_raw)
        requests_before, authors_before = len(self.requests), list(self.authors)
        rejected = runtime.reject_preview(
            task_id=task_id, expected_revision_id=second_id,
            expected_owner_epoch=snapshot["task"]["owner_epoch"],
            expected_candidate_hash=second_preview["accepted_hash"],
            decided_by="isolated-learner", reason="保留已确认版,暂不切换",
            idempotency_key="actual-version-two-reject")
        self.assertEqual(rejected["decision"], "rejected")
        assert_first_active()
        self.assertEqual(second_path.read_bytes(), second_raw)

        task = harness_store.get_task(task_id)
        confirmation = {"task_id": task_id, "expected_revision_id": second_id,
            "expected_owner_epoch": task["owner_epoch"],
            "expected_candidate_hash": second_preview["accepted_hash"],
            "confirmed_by": "isolated-learner", "idempotency_key": "actual-version-two-confirm"}
        self.assertTrue(runtime.confirm_preview(**confirmation)["created"])
        self.assertFalse(runtime.confirm_preview(**confirmation)["created"])
        self.assertEqual(harness_store.get_task(task_id)["active_revision_id"], second_id)
        self.assertEqual(load_course(second_id), json.loads(second_raw))
        self.assertEqual(load_course_bytes(second_id), second_raw)
        with self.assertRaises(harness_store.HarnessConflict):
            load_course(first_id)
        with self.assertRaises(harness_store.HarnessConflict):
            load_course_bytes(first_id)
        self.assertEqual(first_path.read_bytes(), first_raw)
        self.assertEqual(self.authors, authors_before)
        self.assertEqual(len(self.requests), requests_before)
        self.assertFalse(list(settings.courses_dir.glob("*.csl.json")))

    def test_rejected_preview_can_create_explicit_revision_without_rewriting_candidate(
        self,
    ) -> None:
        from app.schemas.harness import approve_contract

        started, confirmation = self.ready_preview()
        task_id = started["task_id"]
        snapshot = harness_store.get_runtime_snapshot(task_id)
        preview = next(w for w in snapshot["work_items"] if w["kind"] == "publication_preview")
        path = harness_store._ARTIFACT_ROOT / preview["accepted_ref"]
        raw = path.read_bytes()
        runtime.reject_preview(task_id=task_id, expected_revision_id=started["revision_id"],
            expected_owner_epoch=confirmation["expected_owner_epoch"],
            expected_candidate_hash=preview["accepted_hash"], decided_by="isolated-learner",
            reason="调整已批准目标后重新准备", idempotency_key="reject-before-revision")
        plan = runtime.preview_recovery_plan(task_id, ledger_root=self.fixture.ledger_root)
        self.assertEqual(plan["status"], "awaiting_user")
        contract = approve_contract(self.fixture.contract.model_copy(update={
            "version": 2, "goal": "解释并逐项核查工具结果和停止条件", "approval": None,
        }), confirmed_by="isolated-learner", confirmed_at=datetime(2026, 11, 29, tzinfo=UTC))
        requests = len(self.requests)
        arguments = {"authorized_by": "isolated-learner",
            "authorization_reason": "explicit revision after preview rejection",
            "idempotency_key": "rejected-preview-revision", "ledger_root": self.fixture.ledger_root}
        result = runtime.create_new_revision_from_plan(plan, contract, **arguments)
        self.assertTrue(result["created"])
        replay = runtime.create_new_revision_from_plan(plan, contract, **arguments)
        self.assertFalse(replay["created"])
        self.assertEqual(harness_store.get_task(task_id)["current_revision_id"],
                         result["revision_id"])
        self.assertIsNone(harness_store.get_task(task_id)["active_revision_id"])
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(len(self.requests), requests)
        self.assertFalse(list(settings.courses_dir.glob("*.csl.json")))


if __name__ == "__main__":
    unittest.main()
