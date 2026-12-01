from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from app.agent import research
from app.core.config import settings
from app.core.trace import digest
from app.services.evidence import locate_material, text_hash
from app.services.evidence_review import material_review_claims, material_review_policy_binding
from app.services.harness_reports import verify_stage_admission_report


def passing_coverage_receipt(material: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Explicit synthetic receipt for domain fixtures; not a semantic quality oracle."""
    binding = research._coverage_review_binding(material, context)
    receipt = {"schema_version": 2 if binding["requirement_ids"] else 1, **binding,
               "status": "passed", "decision_count": 0, "decisions_hash": digest([]),
               "requirement_decisions": [{"id": identifier, "status": "covered",
                "reason": "fixture only", "point_ids": ["g1p1"]}
                for identifier in binding["requirement_ids"]]}
    if receipt["schema_version"] == 2:
        receipt["decisions_hash"] = digest({key: receipt[key] for key in (
            "status", "decision_count", "requirement_decisions")})
    return receipt


class ResearchAdmissionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.data_dir = Path(self.temporary.name)
        self.context: dict[str, Any] = {
            "outline_topic": "离线准入测试",
            "learning_goal": "能解释材料范围与证据关系",
            "scope": {"include": ["材料范围"], "exclude": ["其他主题"]},
            "prerequisites": [],
        }

    def material(self) -> dict[str, Any]:
        quote = "A sufficiently detailed source quotation supports this material point."
        body = " ".join([quote] * 30)
        sources = [
            {"id": index, "title": f"Source {index}",
             "url": f"https://example.test/source-{index}"}
            for index in range(1, 7)
        ]
        candidate: dict[str, Any] = {
            "topic": "离线准入测试",
            "sources": sources,
            "groups": [{
                "heading": "Scope and evidence",
                "points": [{"text": f"supported point {index}",
                            "source_id": (index % 6) + 1, "quote": quote}
                           for index in range(24)],
            }],
            "research_context": self.context,
            "research_context_hash": digest(self.context),
        }
        snapshots = {source["url"]: body for source in sources}
        located, errors = locate_material(candidate, snapshots)
        self.assertEqual(errors, [])
        material = located
        claims = material_review_claims(material)
        review_policy = material_review_policy_binding()
        items = []
        for evidence in material["evidence"]:
            evidence.update(support="supported", reviewer=review_policy["reviewer"],
                            reason="fixture supports the point")
            items.append({"id": evidence["id"], "verdict": "supported",
                          "reason": "fixture supports the point"})
        material["evidence_review"] = {
            "reviewer": review_policy["reviewer"],
            "input_hash": digest(claims),
            "prompt_hash": review_policy["prompt_hash"],
            "items": items,
        }
        binding = research._coverage_review_binding(material, self.context)
        material["research_coverage_review"] = {
            "schema_version": 1,
            **binding,
            "status": "passed",
            "decision_count": 0,
            "decisions_hash": digest([]),
        }
        return material

    def require_in_isolated_data_dir(self, material: dict[str, Any]) -> dict[str, Any]:
        with patch.object(settings, "data_dir", self.data_dir):
            return research.require_reviewed_material(material)

    def test_valid_material_persists_hash_bound_research_admission(self) -> None:
        material = self.material()
        result = self.require_in_isolated_data_dir(material)
        report = result["report"]
        self.assertEqual(report["admission_status"], "passed")
        self.assertTrue(Path(result["path"]).is_file())
        self.assertTrue(verify_stage_admission_report(
            report,
            stage="research",
            candidate_hash=report["candidate_hash"],
            context_hash=report["context_hash"],
            material_hash=report["material_hash"],
            require_passed=True,
        ))
        self.assertNotIn("supported point", Path(result["path"]).read_text(encoding="utf-8"))

    def test_missing_or_stale_coverage_receipt_blocks_prep_admission(self) -> None:
        cases = []
        missing = self.material()
        missing.pop("research_coverage_review")
        cases.append(("missing", missing, "research.coverage_receipt"))

        for status, decision_count in (("blocked", 1), ("failed", 0), ("partial", 0)):
            unpassed = self.material()
            unpassed["research_coverage_review"].update(
                status=status,
                decision_count=decision_count,
                decisions_hash=digest({"status": status}),
            )
            cases.append((status, unpassed, "research.coverage_receipt"))

        stale = self.material()
        stale["research_context"] = {**self.context, "learning_goal": "changed goal"}
        stale["research_context_hash"] = digest(stale["research_context"])
        cases.append(("stale", stale, "research.coverage_receipt"))

        tampered_request = self.material()
        tampered_request["research_coverage_review"]["request_hash"] = digest("other request")
        cases.append(("request", tampered_request, "research.coverage_receipt"))

        stale_review = self.material()
        stale_review["evidence_review"]["prompt_hash"] = digest("old review policy")
        cases.append(("review policy", stale_review, None))

        for name, material, expected_code in cases:
            with self.subTest(name=name):
                with self.assertRaisesRegex(RuntimeError, "research.admission.blocked"):
                    self.require_in_isolated_data_dir(material)
                reports = list((self.data_dir / "research" / "harness-reports").glob(
                    "research-*.json"
                ))
                self.assertTrue(reports)
                report = json.loads(reports[-1].read_text(encoding="utf-8"))
                blocked = {gate["code"] for gate in report["gates"]
                           if gate["result"] == "blocked"}
                if expected_code is not None:
                    self.assertIn(expected_code, blocked)
                else:
                    self.assertEqual(report["semantic_review"]["status"], "blocked")
                for path in reports:
                    path.unlink()

    def test_invalid_research_receipt_stops_pipeline_before_prep(self) -> None:
        from app import pipeline

        material = self.material()
        material.pop("research_coverage_review")
        framework = {"topic": "离线准入测试", "courses": [{
            "id": "course-1", "title": "course", "goal": self.context["learning_goal"],
            "scope": self.context["scope"], "prereqs": [],
        }]}
        with (
            patch.object(settings, "data_dir", self.data_dir),
            patch.object(research, "cached_framework", return_value=framework),
            patch.object(research, "cached_material", return_value=material),
            patch.object(research, "course_research_context", return_value=self.context),
            patch("app.agent.prep.run_prep") as run_prep,
            patch("app.services.tts_compile.publish_courses") as publish,
            self.assertRaisesRegex(RuntimeError, "research.coverage_receipt"),
        ):
            pipeline.run_pipeline("离线准入测试", subtopic="course", auto=True, reuse=True)
        run_prep.assert_not_called()
        publish.assert_not_called()

    def test_every_non_supported_evidence_verdict_blocks(self) -> None:
        for verdict in ("partial", "uncertain", "unreviewed", "unsupported"):
            with self.subTest(verdict=verdict):
                material = self.material()
                material["evidence"][0]["support"] = verdict
                material["evidence_review"]["items"][0]["verdict"] = verdict
                with self.assertRaisesRegex(RuntimeError, "research.semantic_review"):
                    self.require_in_isolated_data_dir(material)

    def test_missing_review_decision_and_snapshot_corruption_block(self) -> None:
        missing_decision = self.material()
        missing_decision["evidence_review"]["items"].pop()
        with self.assertRaisesRegex(RuntimeError, "research.semantic_review"):
            self.require_in_isolated_data_dir(missing_decision)

        bad_snapshot = self.material()
        first_url = bad_snapshot["sources"][0]["url"]
        bad_snapshot["source_snapshots"][first_url]["sha256"] = text_hash("wrong body")
        with self.assertRaisesRegex(RuntimeError, "research.snapshot_integrity"):
            self.require_in_isolated_data_dir(bad_snapshot)

    def test_changed_reviewer_model_policy_invalidates_both_receipts(self) -> None:
        material = self.material()
        with patch.object(settings, "llm_model", "another-coverage-reviewer"):
            with self.assertRaisesRegex(RuntimeError, "research.coverage_receipt"):
                self.require_in_isolated_data_dir(material)

        material = self.material()
        with patch.object(settings, "evidence_review_model", "another-point-reviewer"):
            with self.assertRaisesRegex(RuntimeError, "research.semantic_review"):
                self.require_in_isolated_data_dir(material)

    def test_not_required_coverage_is_explicit_and_validated(self) -> None:
        material = self.material()
        material["research_context"] = {}
        material["research_context_hash"] = digest({})
        material["research_coverage_review"] = {
            "schema_version": 1,
            **research._coverage_review_binding(material, {}),
            "status": "not_required",
            "decision_count": 0,
            "decisions_hash": digest({"status": "not_required"}),
        }
        report = self.require_in_isolated_data_dir(material)["report"]
        self.assertEqual(report["admission_status"], "passed")

    def test_coverage_receipt_hashes_exact_dispatched_request(self) -> None:
        material = self.material()
        response = type("Response", (), {
            "content": [type("TextBlock", (), {"type": "text", "text": '{"gaps": []}'})()],
        })()
        client = MagicMock()
        client.with_options.return_value = client
        client.messages.create.return_value = response
        with patch.object(research, "get_llm_client", return_value=client):
            self.assertEqual(research.review_material_coverage(material, self.context), [])
        request = client.messages.create.call_args.kwargs
        receipt = material["research_coverage_review"]
        self.assertEqual(receipt["request_hash"], digest(request))
        self.assertEqual(receipt["prompt_hash"], digest(request["messages"][0]["content"]))
        client.with_options.assert_called_once_with(timeout=240.0, max_retries=0)

    def test_coverage_sends_existing_quotes_and_source_identity_not_just_paraphrases(self) -> None:
        material = self.material()
        request = research._coverage_review_request(material, self.context)
        payload = request["messages"][0]["content"]
        self.assertIn(material["groups"][0]["points"][0]["quote"], payload)
        self.assertIn(material["sources"][0]["url"], payload)
        self.assertIn(material["sources"][0]["title"], payload)
        old = research._coverage_review_binding(material, self.context)
        material["groups"][0]["points"][0]["quote"] += " changed quotation"
        new = research._coverage_review_binding(material, self.context)
        self.assertNotEqual(old["input_hash"], new["input_hash"])
        self.assertNotEqual(old["request_hash"], new["request_hash"])


if __name__ == "__main__":
    unittest.main()
