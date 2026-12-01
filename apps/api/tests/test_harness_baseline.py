"""H0 fixed cases and read-only protection inventory."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import harness_baseline


class HarnessBaselineTests(unittest.TestCase):
    def test_fixed_suite_has_eight_stable_isolated_cases(self) -> None:
        result = harness_baseline.check_cases()
        self.assertEqual(result["seed_count"], 3)
        self.assertEqual(result["case_count"], 8)
        self.assertEqual(result["negative_case_count"], 2)
        self.assertTrue(result["manifest_sha256"])
        self.assertEqual(len(result["quality_blockers"]), 1)
        self.assertEqual(result["quality_blockers"][0]["seed_id"], "positive-c-tool-interface")

    def test_case_changes_require_a_new_version(self) -> None:
        manifest = json.loads(harness_baseline.CASE_MANIFEST.read_text(encoding="utf-8"))
        manifest["case_version"] = "1.0.1"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(
                harness_baseline.BaselineError, "not the frozen version"
            ):
                harness_baseline.check_cases(path)

    def test_changed_contract_hash_is_rejected(self) -> None:
        manifest = json.loads(harness_baseline.CASE_MANIFEST.read_text(encoding="utf-8"))
        manifest["positive_seeds"][0]["contract_draft"]["goal"] += " changed"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(
                harness_baseline.BaselineError, "contract draft hash mismatch"
            ):
                harness_baseline.check_cases(path)

    def test_missing_local_asset_is_rejected(self) -> None:
        manifest = json.loads(harness_baseline.CASE_MANIFEST.read_text(encoding="utf-8"))
        manifest["positive_seeds"][0]["input_assets"][0]["sha256"] = "0" * 64
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(harness_baseline.BaselineError, "asset hash mismatch"):
                harness_baseline.check_cases(path)

    def test_existing_eval_files_are_included_in_frozen_hash_inventory(self) -> None:
        manifest = json.loads(harness_baseline.CASE_MANIFEST.read_text(encoding="utf-8"))
        manifest["existing_eval_assets"][1]["sha256"] = "0" * 64
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(
                harness_baseline.BaselineError, "existing Eval asset hash mismatch"
            ):
                harness_baseline.check_cases(path)

    def test_protected_tree_fingerprint_detects_changed_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            protected = root / "protected"
            protected.mkdir()
            asset = protected / "record.bin"
            asset.write_bytes(b"before")
            manifest = root / "paths.json"
            manifest.write_text(
                json.dumps(
                    {
                        "paths": [
                            {
                                "root": "absolute",
                                "path": str(protected),
                                "kind": "tree",
                                "purpose": "test fixture",
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            snapshot_path = root / "snapshot.json"
            with patch.object(harness_baseline, "PROTECTED_MANIFEST", manifest):
                snapshot = harness_baseline.fingerprint_protected_paths(manifest)
                snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")
                self.assertTrue(
                    harness_baseline.verify_snapshot(snapshot_path, manifest)["unchanged"]
                )
                asset.write_bytes(b"after")
                with self.assertRaisesRegex(harness_baseline.BaselineError, "changed_paths"):
                    harness_baseline.verify_snapshot(snapshot_path, manifest)

    def test_fingerprint_output_rejects_debug_root_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            external = root / "external"
            external.mkdir()
            (root / ".debug").symlink_to(external, target_is_directory=True)
            with patch.object(harness_baseline, "REPO_ROOT", root):
                with self.assertRaisesRegex(
                    harness_baseline.BaselineError, "cannot be a symbolic"
                ):
                    harness_baseline._debug_output_path(str(root / ".debug" / "snapshot.json"))
            self.assertEqual(list(external.iterdir()), [])

    def test_fingerprint_output_rejects_symlinked_child_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            debug = root / ".debug"
            debug.mkdir()
            external = root / "external"
            external.mkdir()
            (debug / "out").symlink_to(external, target_is_directory=True)
            with patch.object(harness_baseline, "REPO_ROOT", root):
                with self.assertRaisesRegex(harness_baseline.BaselineError, "traverse symbolic"):
                    harness_baseline._debug_output_path(str(debug / "out" / "snapshot.json"))
            self.assertEqual(list(external.iterdir()), [])

    def test_snapshot_capture_refuses_to_overwrite_regular_or_dangling_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            debug = root / ".debug"
            debug.mkdir()
            regular = debug / "existing.json"
            regular.write_text("keep", encoding="utf-8")
            dangling = debug / "dangling.json"
            dangling.symlink_to(root / "outside.json")
            with patch.object(harness_baseline, "REPO_ROOT", root), patch.object(
                harness_baseline,
                "fingerprint_protected_paths",
                return_value={"repository_head": "head", "entry_count": 0, "file_count": 0},
            ):
                with self.assertRaisesRegex(
                    harness_baseline.BaselineError, "refusing to overwrite"
                ):
                    harness_baseline.capture_snapshot(regular)
                with self.assertRaisesRegex(harness_baseline.BaselineError, "symbolic links"):
                    harness_baseline.capture_snapshot(dangling)
            self.assertEqual(regular.read_text(encoding="utf-8"), "keep")
            self.assertFalse((root / "outside.json").exists())

    def test_protect_verify_resolves_relative_snapshot_from_repository_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            debug = root / ".debug"
            debug.mkdir()
            manifest = root / "paths.json"
            manifest_bytes = b'{"paths": []}\n'
            manifest.write_bytes(manifest_bytes)
            manifest_hash = harness_baseline._sha256(manifest_bytes)
            (debug / "snapshot.json").write_text(
                json.dumps({
                    "entries": [],
                    "protected_manifest_sha256": manifest_hash,
                }),
                encoding="utf-8",
            )
            current = {
                "entries": [],
                "protected_manifest_sha256": manifest_hash,
            }
            with patch.object(harness_baseline, "REPO_ROOT", root), patch.object(
                harness_baseline, "fingerprint_protected_paths", return_value=current
            ):
                result = harness_baseline.verify_snapshot(Path(".debug/snapshot.json"), manifest)
            self.assertTrue(result["unchanged"])


if __name__ == "__main__":
    unittest.main()
