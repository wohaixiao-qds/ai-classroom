from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from app.core.trace import digest
from app.services.harness_reports import (
    build_gate_report,
    build_stage_admission_report,
    persist_stage_admission_report,
    required_gate_codes,
    verify_stage_admission_report,
)


class HarnessReportTests(unittest.TestCase):
    def stage_gates(self, *, blocked: str | None = None) -> list[dict[str, Any]]:
        return [
            {
                "id": code.split(".", 1)[-1],
                "code": code,
                "input_hash": digest({"gate": code}),
                "result": "blocked" if code == blocked else "passed",
                "blocking_reason": (
                    "raw source text must never persist" if code == blocked else None
                ),
            }
            for code in sorted(required_gate_codes("planning"))
        ]

    @staticmethod
    def reviewed(claims: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "reviewer": "model:offline-fixture",
            "input_hash": digest(claims),
            "prompt_hash": digest({"prompt": "frozen test policy"}),
            "items": [{"id": item["id"], "verdict": "supported", "reason": "fixture"}
                      for item in claims],
        }

    def report(self, *, blocked_gate: str | None = None) -> dict[str, Any]:
        claims = [{"id": "s1:plan", "text": "private claim"}]
        return build_stage_admission_report(
            stage="planning",
            candidate_hash=digest({"candidate": "a"}),
            context_hash=digest({"context": "b"}),
            material_hash=digest({"material": "c"}),
            gates=self.stage_gates(blocked=blocked_gate),
            review_status="passed",
            claims=claims,
            review=self.reviewed(claims),
        )

    def test_gate_failure_precedes_semantic_pass_and_uses_safe_reason_code(self) -> None:
        report = self.report(blocked_gate="planning.evidence_assignment")
        self.assertEqual(report["semantic_review"]["status"], "passed")
        self.assertEqual(report["admission_status"], "blocked")
        blocked = next(gate for gate in report["gates"] if gate["result"] == "blocked")
        self.assertEqual(blocked["blocking_reason"], "planning.evidence_assignment.blocked")
        self.assertNotIn("raw source text", str(report))

    def test_missing_review_fingerprint_cannot_be_called_passed(self) -> None:
        claims = [{"id": "s1:plan", "text": "claim"}]
        review = self.reviewed(claims)
        review.pop("prompt_hash")
        report = build_stage_admission_report(
            stage="planning",
            candidate_hash=digest("candidate"),
            context_hash=digest("context"),
            material_hash=digest("material"),
            gates=self.stage_gates(),
            review_status="passed",
            claims=claims,
            review=review,
        )
        self.assertEqual(report["semantic_review"]["status"], "blocked")
        self.assertEqual(report["admission_status"], "blocked")

    def test_report_integrity_and_content_addressed_persistence(self) -> None:
        report = self.report()
        with tempfile.TemporaryDirectory() as temporary:
            first = persist_stage_admission_report(Path(temporary), report)
            second = persist_stage_admission_report(Path(temporary), report)
            self.assertEqual(first, second)
            self.assertTrue(Path(first).is_file())
        self.assertTrue(verify_stage_admission_report(
            report, stage="planning", candidate_hash=report["candidate_hash"],
            context_hash=report["context_hash"], material_hash=report["material_hash"],
            require_passed=True,
        ))
        changed = {**report, "candidate_hash": digest("different")}
        self.assertFalse(verify_stage_admission_report(
            changed, stage="planning", candidate_hash=report["candidate_hash"],
            context_hash=report["context_hash"], material_hash=report["material_hash"],
        ))

    def test_publication_gate_report_redacts_dynamic_failure_text(self) -> None:
        codes = sorted(required_gate_codes("publication"))
        gates = [
            {
                "id": code,
                "code": code,
                "input_hash": digest(code),
                "result": "blocked" if index == 0 else "passed",
                "blocking_reason": "raw claim text" if index == 0 else None,
            }
            for index, code in enumerate(codes)
        ]
        report = build_gate_report(
            candidate_hash=digest("candidate"),
            contract_hash=digest("contract"),
            gates=gates,
        )
        self.assertNotIn("raw claim text", str(report))
        self.assertEqual(report["gates"][0]["blocking_reason"],
                         f"{report['gates'][0]['code']}.blocked")


if __name__ == "__main__":
    unittest.main()
