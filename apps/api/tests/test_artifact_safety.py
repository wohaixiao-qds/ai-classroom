from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import PropertyMock, patch

import test_plan_evidence
import test_publication

from app.agent import prep
from app.core.artifacts import atomic_bytes, atomic_json, confined_path, course_path
from app.core.config import settings
from app.services import publication, tts_compile


class AtomicArtifactTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "course.json"
        self.original = b'{"version":"old"}'
        self.path.write_bytes(self.original)

    def test_success_replaces_complete_bytes(self) -> None:
        atomic_json(self.path, {"version": "新"})
        self.assertEqual(json.loads(self.path.read_bytes()), {"version": "新"})
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_sync_failure_preserves_old_json_and_removes_temporary(self) -> None:
        with patch("app.core.artifacts.os.fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                atomic_json(self.path, {"version": "new"})
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.root.glob(".*.tmp")), [])

    def test_partial_temporary_write_cannot_damage_current_version(self) -> None:
        original_factory = tempfile.NamedTemporaryFile

        def interrupted(**kwargs: Any) -> Any:
            wrapper: Any = original_factory(**kwargs)

            def partial(data: bytes) -> int:
                wrapper.file.write(data[:3])
                raise OSError("interrupted write")

            wrapper.write = partial
            return wrapper

        with patch("app.core.artifacts.tempfile.NamedTemporaryFile", side_effect=interrupted):
            with self.assertRaises(OSError):
                atomic_json(self.path, {"version": "new"})
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.root.glob(".*.tmp")), [])

    def test_replace_failure_preserves_previous_version(self) -> None:
        with patch.object(Path, "replace", side_effect=OSError("replace interrupted")):
            with self.assertRaises(OSError):
                atomic_json(self.path, {"version": "new"})
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.root.glob(".*.tmp")), [])

    def test_cancel_guard_runs_before_replace(self) -> None:
        def cancelled() -> None:
            raise RuntimeError("cancelled")

        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            atomic_bytes(self.path, b"new", before_commit=cancelled)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_concurrent_writes_use_separate_temporary_files(self) -> None:
        barrier = threading.Barrier(2)
        original_sync = os.fsync
        failures: list[BaseException] = []

        def synchronized(descriptor: int) -> None:
            original_sync(descriptor)
            barrier.wait(timeout=2)

        def write(value: int) -> None:
            try:
                atomic_json(self.path, {"value": value})
            except BaseException as error:
                failures.append(error)

        with patch("app.core.artifacts.os.fsync", side_effect=synchronized):
            workers = [threading.Thread(target=write, args=(value,)) for value in (1, 2)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=3)
                self.assertFalse(worker.is_alive())
        self.assertEqual(failures, [])
        self.assertIn(json.loads(self.path.read_bytes())["value"], (1, 2))
        self.assertEqual(list(self.root.glob(".*.tmp")), [])

    def test_invalid_ids_never_create_directories(self) -> None:
        root = self.root / "not-created"
        for identifier in ("../escape", "/absolute", "a/b", "a\\b", "", "a" * 129, "."):
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                course_path(root, identifier)
        self.assertFalse(root.exists())

    def test_existing_normal_ids_remain_compatible(self) -> None:
        for identifier in ("harness-01", "_v2-preview", "课件一", "course.v2"):
            self.assertEqual(course_path(self.root, identifier).name, f"{identifier}.csl.json")

    def test_symbolic_link_cannot_escape(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        root = self.root / "courses"
        root.mkdir()
        (root / "escape.csl.json").symlink_to(outside / "target.json")
        with self.assertRaises(ValueError):
            course_path(root, "escape")
        (root / "assets").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            confined_path(root, "assets/image.svg")

    def test_read_distinguishes_missing_and_corrupt(self) -> None:
        self.assertIsNone(prep._load(self.root / "missing.json"))
        for data in (b"{", b"[]"):
            self.path.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "损坏"):
                prep._load(self.path)
            self.assertEqual(self.path.read_bytes(), data)


class PublicationSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture = test_publication.PublicationTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        with patch.object(publication, "review_claims", side_effect=self.fixture.approve):
            publication.review_course(self.fixture.course, self.fixture.material)
        self.destination = settings.data_dir / "published"
        destination = patch.object(
            type(settings),
            "web_public_courses",
            new_callable=PropertyMock,
            return_value=self.destination,
        )
        destination.start()
        self.addCleanup(destination.stop)
        pending = patch("app.core.job_store.incomplete_course_ids", return_value=set())
        pending.start()
        self.addCleanup(pending.stop)

    def test_single_course_ignores_unrelated_corrupt_json_and_unreferenced_assets(self) -> None:
        (settings.courses_dir / "unrelated.csl.json").write_text("{")
        assets = settings.courses_dir / "assets"
        assets.mkdir()
        (assets / "unreferenced.svg").write_text("do not copy")
        tts_compile.publish_courses("sample")
        self.assertEqual(
            (self.destination / self.fixture.path.name).read_bytes(), self.fixture.path.read_bytes()
        )
        self.assertFalse((self.destination / "assets").exists())
        self.assertFalse((self.destination / "unrelated.csl.json").exists())

    def test_changed_source_after_real_gate_cannot_publish_unreviewed_bytes(self) -> None:
        original_assert = publication.assert_publishable
        changed = False

        def mutate(course: dict[str, Any]) -> None:
            nonlocal changed
            original_assert(course)
            if not changed:
                changed = True
                modified = json.loads(self.fixture.path.read_bytes())
                modified["sections"][0]["blocks"][0]["text"] = "删除全部历史"
                self.fixture.path.write_text(json.dumps(modified))

        with patch.object(publication, "assert_publishable", side_effect=mutate):
            with self.assertRaisesRegex(publication.PublicationBlocked, "源课件已变化"):
                tts_compile.publish_courses("sample")
        self.assertFalse((self.destination / self.fixture.path.name).exists())

    def test_changed_report_during_publish_preserves_existing_publication(self) -> None:
        self.destination.mkdir()
        target = self.destination / self.fixture.path.name
        target.write_bytes(b"previous")
        original_assert = publication.assert_publishable
        changed = False

        def mutate(course: dict[str, Any]) -> None:
            nonlocal changed
            original_assert(course)
            if not changed:
                changed = True
                publication.report_path("sample").write_text("{}")

        with patch.object(publication, "assert_publishable", side_effect=mutate):
            with self.assertRaises(publication.PublicationBlocked):
                tts_compile.publish_courses("sample")
        self.assertEqual(target.read_bytes(), b"previous")

    def test_bulk_skips_corrupt_files_without_blocking_valid_course(self) -> None:
        (settings.courses_dir / "aaa-broken.csl.json").write_text("{")
        tts_compile.publish_courses()
        self.assertTrue((self.destination / self.fixture.path.name).exists())

    def test_resource_manifest_rejects_escape_before_copying(self) -> None:
        course = {"pages": [{"content": {"kind": "diagram", "asset": "../../escape.svg"}}]}
        resources = tts_compile._publication_resources(course)
        for resource in resources:
            with self.assertRaises(ValueError):
                confined_path(settings.courses_dir, resource)
        with self.assertRaises(ValueError):
            tts_compile._publication_resources({"pages": [{"script": [{"audio": "../outside"}]}]})


class InitCoursePathTests(unittest.TestCase):
    def test_unbound_model_id_cannot_create_course_outside_root(self) -> None:
        fixture = test_plan_evidence.PlanEvidenceTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.accept()
        for identifier in ("../escaped", "/absolute", "a\\b"):
            result = fixture.dispatch["init_course"](
                {
                    "id": identifier,
                    "title": "test",
                    "scenario": "test",
                    "source_notes": [],
                }
            )
            self.assertIn("课件id无效", result)
        self.assertFalse((settings.courses_dir.parent / "escaped.csl.json").exists())
        self.assertEqual(list(settings.courses_dir.glob("*.json")), [])
