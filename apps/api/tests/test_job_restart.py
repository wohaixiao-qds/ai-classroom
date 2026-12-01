from __future__ import annotations

import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, PropertyMock, patch

import test_plan_evidence
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.agent import prep, research
from app.core import catalog_store, job_store
from app.core.artifacts import atomic_json
from app.core.call_budget import CallBudget
from app.core.config import settings
from app.core.prep_state import capability, save_state
from app.routes import catalog, jobs, outline
from app.schemas.catalog import CatalogAction
from app.services import job_lifecycle
from app.services.evidence import locate_material


class FirstAuthorRequest(BaseException):
    pass


class JobRestartTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_plan_evidence.PlanEvidenceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.enterContext(patch.object(catalog_store, "_DB", settings.data_dir / "catalog.db"))
        self.published = settings.data_dir / "published"
        self.published.mkdir()
        self.enterContext(patch.object(type(settings), "web_public_courses",
                                       new_callable=PropertyMock, return_value=self.published))
        self.kind, self.target = "request_prep", "fixture"
        self.action = catalog_store.record_action(self.kind, self.target)
        self.binding = job_store.bind_material(self.kind, self.target, self.fixture.material)
        self.owned = {**self.binding, "action_id": self.action["id"]}
        self.checkpoint = settings.data_dir / "research" / "old.runtime.json"
        atomic_json(self.checkpoint, {
            "course_id": None, "sections": None, "material_hash": self.binding["material_hash"],
            "runtime": {"schema_version": 2, "stop_code": "budget_exhausted",
                        "elapsed_s": 500.0, "stage_calls": {"plan": 3}}}, binding=self.owned)
        self.budget = CallBudget(settings.data_dir / "research/budgets"
                                 / f"prep-{self.binding['id']}.json", self.owned)
        self.budget.logical()
        save_state(self.owned, {"phase": "stopped", "stop_code": "budget_exhausted",
                   "resume_policy": "new_budget_required", "issues": ["尚未通过规划"],
                   "artifact_locations": {"checkpoint": str(self.checkpoint)},
                   "remaining_budget": {"seconds": 1300}})
        catalog_store.set_status(self.target, "failed", "旧规划耗尽", action_id=self.action["id"])
        self.before = {path: path.read_bytes() for path in settings.data_dir.rglob("*.json")}
        self.validate = self.enterContext(
            patch.object(research, "validate_material", return_value=[]))
        self.review = self.enterContext(patch.object(research, "require_reviewed_material"))
        self.start = self.enterContext(patch.object(job_lifecycle, "start_job"))
        self.enterContext(patch.object(job_lifecycle, "process_alive", return_value=False))

    def restart(self) -> dict[str, Any]:
        return job_lifecycle.restart_job(self.kind, self.target, int(self.action["id"]))

    def assert_original_files(self) -> None:
        for path, data in self.before.items():
            self.assertEqual(path.read_bytes(), data, str(path))

    def test_restart_preserves_exact_material_history_and_original_files(self) -> None:
        result = self.restart()
        current = job_store.get_binding(self.kind, self.target)
        assert current is not None
        self.assertNotEqual(current["id"], self.binding["id"])
        self.assertNotEqual(current["course_id"], self.binding["course_id"])
        self.assertEqual(current["material_json"], self.binding["material_json"])
        self.assertEqual(current["material_hash"], self.binding["material_hash"])
        self.assertIsNone(current["plan_hash"])
        self.assertEqual(capability(current)["resume_policy"], "continue_checkpoint")
        with catalog_store._conn() as connection:
            archived = connection.execute("SELECT * FROM job_run_history").fetchone()
            self.assertEqual(json.loads(archived["binding_json"]), self.binding)
            previous = connection.execute("SELECT status,detail FROM catalog_actions WHERE id=?",
                                          (self.action["id"],)).fetchone()
        self.assertEqual(tuple(previous), ("failed", "旧规划耗尽"))
        self.assertEqual(archived["last_action_id"], self.action["id"])
        self.assertEqual(archived["next_action_id"], result["action_id"])
        self.assert_original_files()
        self.start.assert_called_once_with(self.kind, self.target, action_id=result["action_id"])

    def test_repeated_restart_request_does_not_rotate_or_spawn_again(self) -> None:
        first, second = self.restart(), self.restart()
        self.assertEqual(first["action_id"], second["action_id"])
        self.assertEqual(len(job_store.run_history(self.kind, self.target)), 1)
        self.start.assert_called_once()

    def test_concurrent_restart_requests_create_only_one_new_run(self) -> None:
        def attempt() -> int | None:
            try:
                return int(self.restart()["action_id"])
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(lambda _: attempt(), range(2)))
        self.assertTrue(any(value is not None for value in results))
        self.assertEqual(len(job_store.run_history(self.kind, self.target)), 1)
        self.start.assert_called_once()

    def test_transaction_failure_rolls_back_history_action_and_binding(self) -> None:
        with catalog_store._conn() as connection:
            connection.execute("CREATE TRIGGER reject_rotation BEFORE UPDATE ON job_bindings "
                               "BEGIN SELECT RAISE(ABORT, 'test rotation failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.restart()
        self.assertEqual(job_store.get_binding(self.kind, self.target), self.binding)
        latest = catalog_store.latest_job(self.kind, self.target)
        assert latest is not None
        self.assertEqual(latest["id"], self.action["id"])
        self.assertEqual(job_store.run_history(self.kind, self.target), [])
        self.start.assert_not_called()

    def test_stale_action_id_is_rejected_without_new_work(self) -> None:
        with self.assertRaisesRegex(ValueError, "任务已变化"):
            job_lifecycle.restart_job(self.kind, self.target, int(self.action["id"]) + 1)
        self.start.assert_not_called()

    def test_running_or_still_alive_task_cannot_restart(self) -> None:
        for status in ("running", "failed"):
            catalog_store.set_status(self.target, status, action_id=self.action["id"])
            with patch.object(job_lifecycle, "process_alive", return_value=True):
                with self.assertRaisesRegex(ValueError, "尚未结束"):
                    self.restart()
        self.start.assert_not_called()

    def test_finished_or_non_budget_failure_cannot_restart(self) -> None:
        catalog_store.set_status(self.target, "done", action_id=self.action["id"])
        with self.assertRaisesRegex(ValueError, "尚未结束"):
            self.restart()
        catalog_store.set_status(self.target, "failed", action_id=self.action["id"])
        with patch.object(job_lifecycle, "capability", return_value={
                "stop_code": "needs_material", "resume_policy": "new_material_required"}):
            with self.assertRaisesRegex(ValueError, "new_material_required"):
                self.restart()
        self.start.assert_not_called()

    def _save_retryable_stream_failure(self, kind: str = "stream_error") -> Path:
        review = settings.data_dir / "research/plan-reviews/retry-review.json"
        review.parent.mkdir(parents=True, exist_ok=True)
        review.write_text(json.dumps({
            "status": "review_passed", "material_hash": self.binding["material_hash"],
            "errors": [],
        }))
        self.checkpoint.write_text(json.dumps({
            "material_hash": self.binding["material_hash"],
            "sections": [{"id": "s1", "heading": "已审规划"}],
            "runtime": {
                "schema_version": 2, "phase": "stopped", "stop_code": "author_failed",
                "elapsed_s": 120.0, "plan_errors": [], "section_stops": {},
                "written_sections": [], "stage_calls": {"section:s1": 2},
                "call_failures": {"section:s1": [
                    {"call": 1, "kind": kind, "retryable": True},
                    {"call": 2, "kind": kind, "retryable": True},
                ]},
            },
        }))
        course = Path(settings.courses_dir) / f"{self.binding['course_id']}.csl.json"
        course.write_text(json.dumps({
            "id": self.binding["course_id"], "sections": [],
            "meta": {"job_binding_id": self.binding["id"]},
        }))
        self.addCleanup(course.unlink, missing_ok=True)
        catalog_store.set_status(self.target, "running", action_id=self.action["id"])
        save_state(self.owned, {
            "phase": "stopped", "stop_code": "author_failed",
            "resume_policy": "inspect_artifacts", "issues": ["重试性流错误"],
            "artifact_locations": {"checkpoint": str(self.checkpoint), "review": str(review)},
        })
        catalog_store.set_status(self.target, "failed", action_id=self.action["id"])
        return course

    def test_restart_allows_only_reviewed_empty_course_after_transient_stream_errors(self) -> None:
        course = self._save_retryable_stream_failure()
        original = course.read_bytes()
        result = self.restart()
        current = job_store.get_binding(self.kind, self.target)
        assert current is not None
        self.assertNotEqual(current["id"], self.binding["id"])
        self.assertEqual(current["material_json"], self.binding["material_json"])
        self.assertEqual(course.read_bytes(), original)
        self.assertEqual(len(job_store.run_history(self.kind, self.target)), 1)
        self.start.assert_called_once_with(self.kind, self.target, action_id=result["action_id"])

    def test_restart_rejects_non_stream_failure_even_when_marked_retryable(self) -> None:
        self._save_retryable_stream_failure("invalid_stream_json")
        with self.assertRaisesRegex(ValueError, "仅预算耗尽或可安全重试"):
            self.restart()
        self.assertEqual(job_store.get_binding(self.kind, self.target), self.binding)
        self.assertEqual(job_store.run_history(self.kind, self.target), [])
        self.start.assert_not_called()

    def test_tampered_checkpoint_or_invalid_material_cannot_restart(self) -> None:
        self.checkpoint.write_text("{}")
        with self.assertRaisesRegex(ValueError, "inspect_artifacts"):
            self.restart()
        self.checkpoint.write_bytes(self.before[self.checkpoint])
        self.validate.return_value = ["材料缺失"]
        with self.assertRaisesRegex(ValueError, "材料缺失"):
            self.restart()
        self.start.assert_not_called()

    def test_published_course_is_never_replaced(self) -> None:
        path = self.published / f"{self.binding['course_id']}.csl.json"
        path.write_text("published")
        with self.assertRaisesRegex(ValueError, "已有发布"):
            self.restart()
        self.assertEqual(path.read_text(), "published")
        self.start.assert_not_called()

    def test_archived_draft_stays_hidden_when_new_run_finishes(self) -> None:
        result = self.restart()
        current = job_store.get_binding(self.kind, self.target)
        assert current is not None
        catalog_store.set_status(self.target, "done", action_id=result["action_id"])
        incomplete = job_store.incomplete_course_ids()
        self.assertIn(self.binding["course_id"], incomplete)
        self.assertNotIn(current["course_id"], incomplete)

    def test_old_worker_cannot_commit_after_restart(self) -> None:
        self.restart()
        with self.assertRaisesRegex(RuntimeError, "新的执行尝试"):
            atomic_json(self.checkpoint, {"late": True}, binding=self.owned)
        self.assert_original_files()

    def test_new_run_reaches_first_author_with_version_one_and_separate_ledger(self) -> None:
        result = self.restart()
        current = job_store.get_binding(self.kind, self.target)
        assert current is not None
        current["action_id"] = result["action_id"]
        client = MagicMock()
        client.with_options.return_value = client
        client.messages.create.side_effect = FirstAuthorRequest()
        captured: dict[str, Any] = {}
        original = prep._make_tools

        def make(*args: Any, **kwargs: Any) -> Any:
            tools = original(*args, **kwargs)
            captured["state"] = tools[2]
            return tools

        with (patch.object(prep, "_make_tools", side_effect=make),
              patch.object(prep, "get_llm_client", return_value=client)):
            with self.assertRaises(FirstAuthorRequest):
                prep.run_prep(self.fixture.material, learning_goal="逐节说明", source="test",
                              job_binding=current)
        state = captured["state"]
        self.assertEqual(state["planning_policy"]["version"], 1)
        self.assertEqual(state["planning_policy"]["max_extra_calls"], 2)
        self.assertEqual(state["stage_calls"]["plan"], 1)
        self.assertNotEqual(Path(state["runtime_path"]), self.checkpoint)
        new_budget = CallBudget(settings.data_dir / "research/budgets"
                                / f"prep-{current['id']}.json")
        self.assertNotEqual(new_budget.data["root_run"], self.budget.data["root_run"])
        self.assert_original_files()

    def test_exhausted_normal_catalog_request_is_rejected_before_creating_action(self) -> None:
        with self.assertRaises(HTTPException) as error:
            catalog.catalog_action(CatalogAction(kind="request_prep", target=self.target))
        self.assertEqual(error.exception.status_code, 409)
        self.assertIn("new_budget_required", error.exception.detail)
        latest = catalog_store.latest_job(self.kind, self.target)
        assert latest is not None
        self.assertEqual(latest["id"], self.action["id"])
        self.start.assert_not_called()

    def test_exhausted_outline_point_order_is_rejected_before_creating_action(self) -> None:
        self.kind, self.target = "outline_prep", "主题::第一课"
        self.action = catalog_store.record_action(self.kind, self.target)
        self.binding = job_store.bind_material(self.kind, self.target, self.fixture.material)
        catalog_store.set_status(self.target, "failed", action_id=self.action["id"])
        with (patch.object(outline, "_load_outline",
                           return_value={"courses": [{"title": "第一课"}]}),
              patch.object(job_lifecycle, "capability", return_value={
                  "stop_code": "budget_exhausted", "resume_policy": "new_budget_required"}),
              patch.object(outline, "start_job") as start):
            with self.assertRaises(HTTPException) as error:
                outline.prep_course("主题", outline.OutlinePrepReq(title="第一课"))
        self.assertEqual(error.exception.status_code, 409)
        start.assert_not_called()
        latest = catalog_store.latest_job(self.kind, self.target)
        assert latest is not None
        self.assertEqual(latest["id"], self.action["id"])

    def test_changed_outline_contract_does_not_create_new_run(self) -> None:
        self.kind, self.target = "outline_prep", "主题::第一课"
        with catalog_store._conn() as connection:
            connection.execute("UPDATE catalog_actions SET kind=?,target=? WHERE id=?",
                               (self.kind, self.target, self.action["id"]))
            connection.execute("UPDATE job_bindings SET kind=?,target=? WHERE id=?",
                               (self.kind, self.target, self.binding["id"]))
        with patch("app.services.outline_attribution._load_outline", return_value={"courses": []}):
            with self.assertRaisesRegex(ValueError, "大纲目标或范围已变化"):
                self.restart()
        self.assertEqual(job_store.run_history(self.kind, self.target), [])
        self.start.assert_not_called()

    def test_changed_material_hash_is_not_silently_reused(self) -> None:
        with catalog_store._conn() as connection:
            connection.execute("UPDATE job_bindings SET material_json='{}' WHERE id=?",
                               (self.binding["id"],))
        with self.assertRaisesRegex(ValueError, "冻结材料指纹不符"):
            self.restart()
        self.start.assert_not_called()

    def test_detail_exposes_history_ids_without_material_contents(self) -> None:
        self.restart()
        detail = job_lifecycle.detail_job(self.kind, self.target)
        self.assertEqual(detail["previous_runs"][0]["binding_id"], self.binding["id"])
        self.assertNotIn("material_json", json.dumps(detail["previous_runs"]))

    def test_http_restart_requires_expected_id_and_is_idempotent(self) -> None:
        application = FastAPI()
        application.include_router(jobs.router)
        with TestClient(application) as client:
            params = {"kind": self.kind, "target": self.target}
            self.assertEqual(client.post("/api/v1/jobs/restart", params=params).status_code, 422)
            params["expected_action_id"] = str(self.action["id"])
            first = client.post("/api/v1/jobs/restart", params=params)
            second = client.post("/api/v1/jobs/restart", params=params)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json()["action_id"], second.json()["action_id"])
        self.start.assert_called_once()

    def test_verified_append_only_material_supplement_is_accepted(self) -> None:
        from app.core.trace import digest

        previous = json.loads(self.binding["material_json"])
        previous["research_context"] = {"goal": "fixture"}
        previous["research_context_hash"] = digest(previous["research_context"])
        url = "http://localhost:5273/agent-run-evidence/task-49.json"
        body = json.dumps({"actual_trace": "submit_plan ended failed needs_material"})
        material = json.loads(json.dumps(previous))
        source_id = max(item["id"] for item in material["sources"]) + 1
        material["sources"].append({"id": source_id, "title": "第一方实际 Agent 运行记录",
                                    "url": url})
        point = {"text": "任务49的真实轨迹记录 submit_plan 被执行后因 needs_material 停止。",
                 "quote": '"actual_trace": "submit_plan ended failed needs_material"',
                 "source_id": source_id}
        material["groups"][0]["points"].append(point)
        pages = {key: value["text"] for key, value in material["source_snapshots"].items()}
        pages[url] = body
        rebuilt, errors = locate_material(material, pages)
        self.assertEqual(errors, [])
        material["source_snapshots"] = rebuilt["source_snapshots"]
        new_id = f"g1p{len(material['groups'][0]['points'])}"
        new_evidence = next(item for item in rebuilt["evidence"] if item["id"] == new_id)
        new_evidence.update(support="supported", reviewer="test", reason="fixture proof")
        material["evidence"] = [*previous["evidence"], new_evidence]
        job_lifecycle._validate_material_supplement(previous, material)

    def test_material_supplement_rejects_changing_existing_point(self) -> None:
        previous = json.loads(self.binding["material_json"])
        changed = json.loads(json.dumps(previous))
        changed["groups"][0]["points"][0]["text"] += "改写"
        with self.assertRaisesRegex(ValueError, "不能更改既有"):
            job_lifecycle._validate_material_supplement(previous, changed)

    def _outline_supplement(self) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        from app.agent.research import course_research_context
        from app.core.trace import digest

        kind, target = "outline_prep", "主题::第一课"
        framework: dict[str, Any] = {"topic": "主题", "courses": [{
            "id": "first", "title": "第一课", "goal": "解释证据门禁的边界",
            "why": "区分资料不足与执行故障", "scope": "只讲材料缺口处理",
            "prereqs": [],
        }]}
        context = course_research_context(framework, framework["courses"][0])
        previous = json.loads(json.dumps(self.fixture.material))
        previous["research_context"] = context
        previous["research_context_hash"] = digest(context)
        action = catalog_store.record_action(kind, target, "第一课")
        binding = job_store.bind_material(kind, target, previous)
        owned = {**binding, "action_id": action["id"]}
        budget = CallBudget(settings.data_dir / "research/budgets"
                            / f"prep-{binding['id']}.json", owned)
        budget.logical()
        checkpoint = settings.data_dir / "research" / "outline.runtime.json"
        atomic_json(checkpoint, {
            "course_id": None, "sections": None, "material_hash": binding["material_hash"],
            "runtime": {"schema_version": 2, "stop_code": "needs_material",
                        "elapsed_s": 90.0, "stage_calls": {"plan": 2}},
        }, binding=owned)
        save_state(owned, {
            "phase": "stopped", "stop_code": "needs_material",
            "resume_policy": "new_material_required", "issues": ["缺少可核实轨迹"],
            "artifact_locations": {"checkpoint": str(checkpoint)},
        })
        self.assertEqual(capability(binding)["stop_code"], "needs_material",
                         capability(binding))
        catalog_store.set_status(target, "failed", "needs_material", action_id=action["id"])

        material = json.loads(json.dumps(previous))
        url = "https://test/actual-run"
        source_id = max(item["id"] for item in material["sources"]) + 1
        material["sources"].append({"id": source_id, "title": "实际运行记录", "url": url})
        point = {"text": "一次真实运行因材料缺口停止。", "quote": "记录显示真实运行因材料缺口停止",
                 "source_id": source_id}
        material["groups"][0]["points"].append(point)
        pages = {key: value["text"] for key, value in material["source_snapshots"].items()}
        pages[url] = "记录显示真实运行因材料缺口停止。"
        rebuilt, errors = locate_material(material, pages)
        self.assertEqual(errors, [])
        material["source_snapshots"] = rebuilt["source_snapshots"]
        evidence_id = f"g1p{len(material['groups'][0]['points'])}"
        evidence = next(item for item in rebuilt["evidence"] if item["id"] == evidence_id)
        evidence.update(support="supported", reviewer="fixture", reason="精确记录该事实")
        material["evidence"] = [*previous["evidence"], evidence]
        return framework, previous, material

    def test_verified_material_restart_archives_old_binding_and_uses_new_budget(self) -> None:
        framework, previous, material = self._outline_supplement()
        action = catalog_store.latest_job("outline_prep", "主题::第一课")
        assert action is not None
        with (patch("app.services.outline_attribution._load_outline", return_value=framework),
              patch.object(job_lifecycle, "start_job") as start):
            result = job_lifecycle.restart_job_with_material(
                "outline_prep", "主题::第一课", int(action["id"]), material)

        current = job_store.get_binding("outline_prep", "主题::第一课")
        assert current is not None
        self.assertNotEqual(current["id"], self.binding["id"])
        self.assertEqual(current["material_hash"], job_store.material_hash(material))
        self.assertEqual(json.loads(current["material_json"]), material)
        history = job_store.run_history("outline_prep", "主题::第一课")
        self.assertEqual(len(history), 1)
        with catalog_store._conn() as connection:
            archived = connection.execute(
                "SELECT binding_json FROM job_run_history WHERE kind=? AND target=?",
                ("outline_prep", "主题::第一课"),
            ).fetchone()
        archived_binding = json.loads(archived["binding_json"])
        self.assertEqual(json.loads(archived_binding["material_json"]), previous)
        self.assertEqual(result["material_hash"], current["material_hash"])
        start.assert_called_once_with("outline_prep", "主题::第一课",
                                      action_id=result["action_id"])

    def test_material_restart_rejects_invalid_supplement_without_mutation(self) -> None:
        framework, _, material = self._outline_supplement()
        material["groups"][0]["points"][0]["text"] += "改写"
        action = catalog_store.latest_job("outline_prep", "主题::第一课")
        assert action is not None
        original_binding = job_store.get_binding("outline_prep", "主题::第一课")
        with catalog_store._conn() as connection:
            original_action_count = connection.execute(
                "SELECT COUNT(*) FROM catalog_actions WHERE kind=? AND target=?",
                ("outline_prep", "主题::第一课"),
            ).fetchone()[0]
        with (patch("app.services.outline_attribution._load_outline", return_value=framework),
              patch.object(job_lifecycle, "start_job") as start):
            with self.assertRaisesRegex(ValueError, "不能更改既有材料组或要点"):
                job_lifecycle.restart_job_with_material(
                    "outline_prep", "主题::第一课", int(action["id"]), material)
        self.assertEqual(job_store.get_binding("outline_prep", "主题::第一课"), original_binding)
        with catalog_store._conn() as connection:
            action_count = connection.execute(
                "SELECT COUNT(*) FROM catalog_actions WHERE kind=? AND target=?",
                ("outline_prep", "主题::第一课"),
            ).fetchone()[0]
        self.assertEqual(action_count, original_action_count)
        start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
