"""H1 learning-contract validation, hashing and approval boundary."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from app.schemas.harness import (
    ContractApproval,
    ContractValidationError,
    LearningContract,
    approve_contract,
    contract_digest,
    require_approved_contract,
    requires_new_revision,
)


class HarnessContractTests(unittest.TestCase):
    def setUp(self) -> None:
        manifest_path = Path(__file__).resolve().parents[1] / "evals" / "harness_cases.v1.json"
        self.seeds = json.loads(manifest_path.read_text(encoding="utf-8"))["positive_seeds"]
        self.draft = LearningContract.model_validate(self.seeds[0]["contract_draft"])

    def test_case_manifest_contract_hashes_match_domain_schema(self) -> None:
        for seed in self.seeds:
            contract = LearningContract.model_validate(seed["contract_draft"])
            self.assertEqual(contract_digest(contract), seed["normalized_contract_sha256"])

    def test_hash_is_stable_across_json_key_order(self) -> None:
        first = self.draft.model_dump(mode="json")
        reversed_order = dict(reversed(list(first.items())))
        second = LearningContract.model_validate(reversed_order)
        self.assertEqual(contract_digest(self.draft), contract_digest(second))

    def test_draft_cannot_authorize_task_before_confirmation(self) -> None:
        with self.assertRaises(ContractValidationError) as raised:
            require_approved_contract(self.draft)
        self.assertEqual(raised.exception.code, "contract_unapproved")

    def test_confirmation_is_bound_to_contract_hash(self) -> None:
        approved = approve_contract(
            self.draft,
            confirmed_by="learner",
            confirmed_at=datetime(2026, 11, 27, tzinfo=UTC),
        )
        self.assertIs(require_approved_contract(approved), approved)
        changed = approved.model_copy(update={"goal": "changed goal"})
        with self.assertRaises(ContractValidationError) as raised:
            require_approved_contract(changed)
        self.assertEqual(raised.exception.code, "contract_hash_mismatch")

    def test_scope_overlap_is_rejected(self) -> None:
        data = self.draft.model_dump(mode="json")
        data["scope"]["excluded"].append(data["scope"]["included"][0])
        with self.assertRaisesRegex(ValidationError, "scope conflict"):
            LearningContract.model_validate(data)

    def test_required_operations_and_pass_criteria_cannot_be_empty(self) -> None:
        data = self.draft.model_dump(mode="json")
        data["operations"] = []
        with self.assertRaises(ValidationError):
            LearningContract.model_validate(data)
        data = self.draft.model_dump(mode="json")
        data["pass_criteria"] = []
        with self.assertRaises(ValidationError):
            LearningContract.model_validate(data)

    def test_any_confirmed_contract_change_requires_new_revision(self) -> None:
        changed = self.draft.model_copy(update={"goal": "different learning goal"})
        self.assertTrue(requires_new_revision(self.draft, changed))
        self.assertFalse(requires_new_revision(self.draft, self.draft))

    def test_approval_schema_requires_hash_and_confirmation_identity(self) -> None:
        with self.assertRaises(ValidationError):
            ContractApproval.model_validate(
                {
                    "confirmed_by": "",
                    "confirmed_at": "2026-11-27T00:00:00Z",
                    "contract_hash": "invalid",
                }
            )
        with self.assertRaisesRegex(ValidationError, "must include a timezone"):
            ContractApproval.model_validate(
                {
                    "confirmed_by": "learner",
                    "confirmed_at": "2026-11-27T00:00:00",
                    "contract_hash": "a" * 64,
                }
            )


if __name__ == "__main__":
    unittest.main()
