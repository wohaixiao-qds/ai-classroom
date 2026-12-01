"""Isolated explicit-contract Task bootstrap and first Attempt tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.agent import research as research_agent
from app.core import harness_store
from app.core.config import settings
from app.core.trace import digest
from app.schemas.harness import LearningContract, approve_contract
from app.services import harness_runtime, publication
from app.services.evidence import locate_material, material_evidence
from app.services.evidence_review import material_review_policy_binding, plan_review_policy_binding


class HarnessStartupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.db_path = root / "classroom.db"
        self.artifact_root = root / "harness-artifacts"
        self.ledger_root = root / "harness-ledgers"
        self.store_db = patch.object(harness_store, "_DB", self.db_path)
        self.store_db.start()
        self.addCleanup(self.store_db.stop)
        self.artifact_patch = patch.object(harness_store, "_ARTIFACT_ROOT", self.artifact_root)
        self.artifact_patch.start()
        self.addCleanup(self.artifact_patch.stop)
        self.settings_patch = patch.object(settings, "data_dir", root)
        self.settings_patch.start()
        self.addCleanup(self.settings_patch.stop)
        self.enterContext(patch.object(settings, "traces_dir", root / "traces"))
        harness_store.initialize()
        seeds_path = Path(__file__).resolve().parents[1] / "evals" / "harness_cases.v1.json"
        seed = json.loads(seeds_path.read_text(encoding="utf-8"))["positive_seeds"][0]
        draft = LearningContract.model_validate(seed["contract_draft"])
        self.contract = approve_contract(
            draft,
            confirmed_by="fixture-learner",
            confirmed_at=datetime(2026, 11, 28, tzinfo=UTC),
        )

    def start(
        self, *, key: str = "explicit-start", contract: LearningContract | None = None
    ) -> dict[str, Any]:
        return harness_runtime.start_approved_harness_task(
            project_key="isolated-project",
            contract=self.contract if contract is None else contract,
            authorized_by="fixture-learner",
            authorization_reason="approved isolated Harness fixture",
            idempotency_key=key,
        )

    def test_task_and_dependency_graph_are_created_atomically_and_replay_safely(self) -> None:
        result = self.start()
        replay = self.start()

        self.assertTrue(result["created"])
        self.assertFalse(replay["created"])
        self.assertEqual(result["task_id"], replay["task_id"])
        self.assertEqual(result["contract_hash"], replay["contract_hash"])
        by_key = {item["work_key"]: item for item in result["work_items"]}
        self.assertEqual({item["kind"] for item in result["work_items"]}, {"research", "plan"})
        self.assertEqual(
            by_key["prep:plan"]["dependencies"],
            [by_key["research:material"]["work_item_id"]],
        )

    def test_unapproved_contract_and_invalid_graph_create_no_task(self) -> None:
        draft = self.contract.model_copy(update={"approval": None})
        with self.assertRaisesRegex(harness_runtime.RecoveryPlanError, "approved"):
            self.start(contract=draft)
        with harness_store._read_connection() as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM harness_tasks").fetchone()[0], 0
            )

        cycle = [
            {
                "work_key": "first",
                "kind": "research",
                "input_fingerprint": "1" * 64,
                "depends_on": ["second"],
            },
            {
                "work_key": "second",
                "kind": "plan",
                "input_fingerprint": "2" * 64,
                "depends_on": ["first"],
            },
        ]
        with self.assertRaisesRegex(harness_store.HarnessValidationError, "cycle"):
            harness_store.create_task(
                project_key="isolated-project",
                contract=self.contract,
                authorized_by="fixture-learner",
                authorization_reason="invalid graph fixture",
                idempotency_key="invalid-graph",
                initial_work_items=cycle,
            )
        with harness_store._read_connection() as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM harness_tasks").fetchone()[0], 0
            )

    def test_idempotency_key_binds_the_entire_initial_work_item_graph(self) -> None:
        started = self.start()
        specs = harness_runtime._initial_work_items(self.contract)
        changed = [dict(item) for item in specs]
        changed[0] = dict(changed[0]) | {"input_fingerprint": "f" * 64}
        with self.assertRaisesRegex(harness_store.HarnessConflict, "different authorized input"):
            harness_store.create_task(
                project_key="isolated-project",
                contract=self.contract,
                authorized_by="fixture-learner",
                authorization_reason="approved isolated Harness fixture",
                idempotency_key="explicit-start",
                initial_work_items=changed,
            )
        self.assertEqual(self.start()["task_id"], started["task_id"])

    def test_new_task_without_legacy_action_can_claim_first_and_recovery_attempts(self) -> None:
        started = self.start()
        plan = harness_runtime.preview_recovery_plan(
            started["task_id"], ledger_root=self.ledger_root
        )
        self.assertEqual(plan["status"], "ready_to_continue")
        self.assertIsNone(plan["legacy_action_id"])
        research = next(item for item in started["work_items"] if item["kind"] == "research")
        first = harness_runtime.start_planned_attempt(
            plan,
            research["work_item_id"],
            idempotency_key="research-first",
            ledger_root=self.ledger_root,
        )
        self.assertIsInstance(first, harness_runtime.HarnessExecution)
        assert isinstance(first, harness_runtime.HarnessExecution)
        self.assertIsNone(first.identity.action_id)
        with first:
            first.complete("blocked", terminal={"stage_code": "fixture_pause"})

        resumed_plan = harness_runtime.preview_recovery_plan(
            started["task_id"], ledger_root=self.ledger_root
        )
        self.assertEqual(resumed_plan["status"], "ready_to_continue")
        second = harness_runtime.start_planned_attempt(
            resumed_plan,
            research["work_item_id"],
            idempotency_key="research-resume",
            ledger_root=self.ledger_root,
        )
        self.assertIsInstance(second, harness_runtime.HarnessExecution)
        assert isinstance(second, harness_runtime.HarnessExecution)
        self.assertEqual(second.identity.action_id, None)
        self.assertEqual(second.identity.recovery_plan_hash, resumed_plan["plan_hash"])
        self.assertNotEqual(
            harness_runtime._attempt_artifact_ref(first.identity),
            harness_runtime._attempt_artifact_ref(second.identity),
        )

    def test_only_a_passing_plan_report_atomically_expands_the_real_course_graph(self) -> None:
        started = self.start()
        work_by_kind = {item["kind"]: item for item in started["work_items"]}
        context: dict[str, Any] = {
            "outline_topic": "isolated harness bootstrap",
            "prerequisites": [],
        }
        context = harness_runtime.bind_research_context_to_contract(self.contract, context)
        quote = "A sufficiently detailed source quotation supports this material point."
        sources = [
            {"id": index, "title": f"Source {index}",
             "url": f"https://example.test/source-{index}"}
            for index in range(1, 7)
        ]
        draft: dict[str, Any] = {
            "topic": "isolated harness bootstrap",
            "sources": sources,
            "groups": [{
                "heading": "Scope and evidence",
                "points": [{"text": f"supported point {index}",
                            "source_id": (index % 6) + 1, "quote": quote}
                           for index in range(24)],
            }],
            "research_context": context,
            "research_context_hash": digest(context),
        }
        located, errors = locate_material(draft, {
            str(source["url"]): " ".join([quote] * 30) for source in sources
        })
        self.assertEqual(errors, [])
        material = located
        claims = [{"id": item["id"], "text": item["point"],
                   "quote": item["quote"], "context": item["context"]}
                  for item in material_evidence(material)]
        review_policy = material_review_policy_binding()
        review_items = []
        for evidence in material["evidence"]:
            evidence.update(support="supported", reviewer=review_policy["reviewer"],
                            reason="fixture supports the point")
            review_items.append({"id": evidence["id"], "verdict": "supported",
                                 "reason": "fixture supports the point"})
        material["evidence_review"] = {
            "reviewer": review_policy["reviewer"],
            "input_hash": digest(claims),
            "prompt_hash": review_policy["prompt_hash"],
            "items": review_items,
        }
        material["research_coverage_review"] = {
            "schema_version": 1,
            **research_agent._coverage_review_binding(material, context),
            "status": "passed",
            "decision_count": 0,
            "decisions_hash": digest([]),
        }
        research_plan = harness_runtime.preview_recovery_plan(
            started["task_id"], ledger_root=self.ledger_root
        )
        research = harness_runtime.start_planned_attempt(
            research_plan,
            work_by_kind["research"]["work_item_id"],
            idempotency_key="research-accepted",
            owner_token="research-owner",
            ledger_root=self.ledger_root,
        )
        assert isinstance(research, harness_runtime.HarnessExecution)
        with research:
            research_acceptance = harness_runtime.accept_reviewed_research_material(
                execution=research,
                owner_token="research-owner",
                material=material,
            )
            self.assertEqual(research_acceptance["work_item"]["status"], "accepted")
            self.assertIn(
                research.identity.attempt_id,
                research_acceptance["work_item"]["candidate_ref"],
            )
            research.complete("succeeded")

        plan = harness_runtime.preview_recovery_plan(
            started["task_id"], ledger_root=self.ledger_root
        )
        plan_execution = harness_runtime.start_planned_attempt(
            plan,
            work_by_kind["plan"]["work_item_id"],
            idempotency_key="plan-first",
            owner_token="plan-owner",
            ledger_root=self.ledger_root,
        )
        assert isinstance(plan_execution, harness_runtime.HarnessExecution)
        evidence_ids = [item["id"] for item in material_evidence(material)]
        sections = [
            {
                "id": f"section-{index}",
                "heading": f"Section {index}",
                "has_quiz": True,
                "evidence_ids": [evidence_ids[index - 1]],
                "goal_check": {
                    "question": f"Apply the learning operation for section {index}.",
                    "pass_rule": "Explain the operation and its supported boundary.",
                },
            }
            for index in range(1, 4)
        ]

        def supported_plan_review(claims: list[dict[str, Any]], **_kwargs: Any) -> dict[str, Any]:
            return {
                **plan_review_policy_binding(),
                "input_hash": digest(claims),
                "items": [
                    {"id": item["id"], "verdict": "supported", "reason": "fixture", "issues": []}
                    for item in claims
                ],
            }

        review_root = Path(self.temp.name) / "research" / "plan-reviews"
        review_root.mkdir(parents=True, exist_ok=True)
        passed_audit_path = review_root / "passed-review.json"
        with patch.object(publication, "review_claims", side_effect=supported_plan_review):
            checked = publication.review_plan(
                sections,
                material,
                self.contract.goal,
                audit_path=passed_audit_path,
            )
        self.assertEqual(checked["errors"], [])
        audit = json.loads(passed_audit_path.read_text(encoding="utf-8"))
        sections = audit["resolved_sections"]

        forged_audit = dict(audit)
        forged_report = dict(audit["stage_admission_report"])
        forged_report["gates"] = [dict(gate) for gate in forged_report["gates"]]
        forged_report["gates"][0]["input_hash"] = "0" * 64
        forged_payload = {key: value for key, value in forged_report.items()
                          if key != "report_hash"}
        forged_report["report_hash"] = digest(forged_payload)
        forged_report_path = (
            Path(self.temp.name) / "research" / "harness-reports"
            / f"planning-{forged_report['report_hash']}.json"
        )
        forged_report_path.parent.mkdir(parents=True, exist_ok=True)
        forged_report_path.write_text(json.dumps(forged_report), encoding="utf-8")
        forged_audit["stage_admission_report"] = forged_report
        forged_audit["stage_admission_report_path"] = str(forged_report_path)
        forged_audit_path = review_root / "forged-review.json"
        forged_audit_path.write_text(json.dumps(forged_audit), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "does not reproduce"):
            publication.verify_plan_review_audit(
                forged_audit_path,
                sections=sections,
                material=material,
                learning_goal=self.contract.goal,
            )

        blocked_sections = [dict(item) for item in sections]
        blocked_sections[0] = dict(blocked_sections[0]) | {"evidence_ids": ["g999p1"]}
        blocked_audit_path = review_root / "blocked-review.json"
        blocked = publication.review_plan(
            blocked_sections,
            material,
            self.contract.goal,
            audit_path=blocked_audit_path,
        )
        self.assertTrue(blocked["errors"])
        with plan_execution:
            research_ref = research_acceptance["work_item"]["candidate_ref"]
            research_path = self.artifact_root / research_ref
            original_research = research_path.read_bytes()
            for changed in ("bytes", "stale_snapshot", "accepted_ref", "accepted_hash"):
                with self.subTest(changed=changed):
                    snapshot = harness_store.get_runtime_snapshot(started["task_id"])
                    dependency = next(
                        item for item in snapshot["work_items"] if item["kind"] == "research"
                    )
                    if changed in ("bytes", "stale_snapshot"):
                        research_path.write_bytes(original_research + b"\n ")
                        if changed == "bytes":
                            snapshot = harness_store.get_runtime_snapshot(started["task_id"])
                    else:
                        dependency[changed] = (
                            "changed.json" if changed == "accepted_ref" else "f" * 64
                        )
                    try:
                        with (
                            patch.object(
                                harness_store, "get_runtime_snapshot", return_value=snapshot
                            ),
                            patch.object(
                                research_agent,
                                "require_reviewed_material",
                                wraps=research_agent.require_reviewed_material,
                            ) as review_material,
                            self.assertRaises(harness_runtime.RecoveryPlanError),
                        ):
                            harness_runtime.accept_reviewed_plan_candidate(
                                execution=plan_execution,
                                owner_token="plan-owner",
                                sections=sections,
                                review_audit_path=passed_audit_path,
                            )
                        review_material.assert_not_called()
                        unchanged = harness_store.get_runtime_snapshot(started["task_id"])
                        self.assertCountEqual(
                            [item["kind"] for item in unchanged["work_items"]],
                            ["research", "plan"],
                        )
                        unchanged_plan = harness_store.get_work_item(
                            work_by_kind["plan"]["work_item_id"]
                        )
                        self.assertEqual(unchanged_plan["status"], "running")
                    finally:
                        research_path.write_bytes(original_research)
            with self.assertRaisesRegex(
                harness_runtime.RecoveryPlanError, "reproducible passing H4 admission audit"
            ):
                harness_runtime.accept_reviewed_plan_candidate(
                    execution=plan_execution,
                    owner_token="plan-owner",
                    sections=sections,
                    review_audit_path=blocked_audit_path,
                )
            self.assertCountEqual(
                [item["kind"] for item in harness_store.get_runtime_snapshot(
                    started["task_id"]
                )["work_items"]],
                ["research", "plan"],
            )
            accepted = harness_runtime.accept_reviewed_plan_candidate(
                execution=plan_execution,
                owner_token="plan-owner",
                sections=sections,
                review_audit_path=passed_audit_path,
            )
            plan_execution.complete("succeeded")

        expanded: dict[str, list[dict[str, Any]]] = {
            str(item["kind"]): [] for item in accepted["work_items"]
        }
        for item in accepted["work_items"]:
            expanded.setdefault(item["kind"], []).append(item)
        self.assertEqual(len(expanded["section"]), len(sections))
        by_key = {item["work_key"]: item for item in accepted["work_items"]}
        self.assertCountEqual(
            by_key["review:final"]["dependencies"],
            [item["work_item_id"] for item in expanded["section"]],
        )
        self.assertEqual(
            by_key["publication:preview"]["dependencies"],
            [by_key["review:final"]["work_item_id"]],
        )
        latest = harness_runtime.preview_recovery_plan(
            started["task_id"], ledger_root=self.ledger_root
        )
        self.assertEqual(
            sum(item["decision"] == "revise" for item in latest["work_items"]), 3
        )

