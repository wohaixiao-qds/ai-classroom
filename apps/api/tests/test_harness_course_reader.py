"""Confirmed candidate reads use exact bytes; unknown legacy files remain readable."""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from app.core import harness_store, progress
from app.core.config import settings
from app.routes import outline
from app.services import catalog, course_reader, cumulative, grader, mastery, note_writer


class HarnessCourseReaderTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ("data_dir", "courses_dir", "traces_dir", "kb_dir"):
            path = self.root / name
            path.mkdir()
            self.enterContext(patch.object(settings, name, path))
        self.db = settings.data_dir / "classroom.db"
        self.enterContext(patch.object(harness_store, "_DB", self.db))
        self.enterContext(patch.object(harness_store, "_ARTIFACT_ROOT",
                                      settings.data_dir / "harness-artifacts"))
        self.enterContext(patch.object(progress, "_DB", self.db))
        self.enterContext(patch.object(mastery, "_DB", self.db))
        self.course: dict[str, Any] = {
            "id": "revision-a", "version": 2, "title": "已确认课程", "scenario": "自学",
            "meta": {"harness_task_id": "task-a", "harness_revision_id": "revision-a",
                     "topic": "测试主题", "publication_required": True},
            "sections": [{"id": "s1", "heading": "版本隔离：确认后学习", "blocks": [
                {"type": "p", "text": "只读用户已确认的候选。", "exemplary": True},
                {"type": "quiz", "id": "q1", "question": "读取哪个版本？",
                 "pass_rule": "用户确认的活动版本"},
            ]}],
        }

    def selected(self, value: dict[str, Any] | None = None) -> tuple[dict[str, Any], bytes]:
        text = json.dumps(value or self.course, ensure_ascii=False, indent=3)
        raw = ("  " + text + "\n\n").encode()
        selection = {"task_id": "task-a", "revision_id": "revision-a",
                     "artifact_ref": "preview/confirmed.json",
                     "artifact_hash": hashlib.sha256(raw).hexdigest()}
        return selection, raw

    @contextmanager
    def active(self, value: dict[str, Any] | None = None) -> Iterator[tuple[dict[str, Any], bytes]]:
        selected = self.selected(value)
        with (patch.object(harness_store, "read_confirmed_course_by_revision",
                           return_value=selected),
              patch.object(harness_store, "list_active_preview_candidates",
                           return_value=[selected])):
            yield selected

    def legacy(self, course_id: str = "legacy", value: Any = None) -> Path:
        path = settings.courses_dir / f"{course_id}.csl.json"
        if value is None:
            value = {"id": course_id, "title": "旧课程", "version": 2, "scenario": "自学",
                     "meta": {}, "sections": self.course["sections"]}
        path.write_bytes(json.dumps(value, ensure_ascii=False).encode())
        return path

    def test_confirmed_candidate_uses_same_bytes_instead_of_legacy_shadow(self) -> None:
        shadow = self.legacy("revision-a")
        before = shadow.read_bytes()
        with self.active() as selected:
            self.assertEqual(course_reader.load_course("revision-a"), self.course)
            raw = course_reader.load_course_bytes("revision-a")
            self.assertIs(raw, selected[1])
            self.assertEqual(hashlib.sha256(raw).hexdigest(), selected[0]["artifact_hash"])
        self.assertEqual(shadow.read_bytes(), before)

    def test_known_inactive_or_corrupt_revision_never_falls_back_to_local_file(self) -> None:
        path = self.legacy("revision-a")
        for error in (harness_store.HarnessConflict("not active"),
                      harness_store.HarnessValidationError("changed bytes")):
            with self.subTest(error=type(error).__name__):
                before = path.read_bytes()
                with patch.object(harness_store, "read_confirmed_course_by_revision",
                                  side_effect=error):
                    with self.assertRaises(type(error)):
                        course_reader.load_course("revision-a")
                    with self.assertRaises(type(error)):
                        course_reader.load_course_bytes("revision-a")
                self.assertEqual(path.read_bytes(), before)

    def test_confirmed_json_and_identity_must_match_selection(self) -> None:
        invalid = [b"not json", b"[]"]
        for key, value in (("id", "task-a"), ("meta", {}),
                           ("meta", {**self.course["meta"], "harness_task_id": "task-b"}),
                           ("meta", {**self.course["meta"], "harness_revision_id": "other"})):
            invalid.append(json.dumps({**self.course, key: value}).encode())
        for raw in invalid:
            with self.subTest(raw=raw[:80]):
                with patch.object(harness_store, "read_confirmed_course_by_revision",
                                  return_value=({"task_id": "task-a",
                                                 "revision_id": "revision-a"}, raw)):
                    with self.assertRaises(harness_store.HarnessValidationError):
                        course_reader.load_course_bytes("revision-a")

    def test_orphan_harness_json_cannot_be_exposed_as_a_legacy_course(self) -> None:
        for value in (self.course, {"id": "revision-a", "harness_task_id": "task-a"},
                      {"id": "revision-a", "meta": {"harness_task_id": None}}):
            with self.subTest(value=value):
                self.legacy("revision-a", value)
                with self.assertRaises(harness_store.HarnessValidationError):
                    course_reader.load_course("revision-a")

    def test_unknown_legacy_preserves_original_bytes_and_does_not_create_database(self) -> None:
        path = self.legacy()
        raw = path.read_bytes()
        self.assertEqual(course_reader.load_course_bytes("legacy"), raw)
        self.assertEqual(course_reader.load_course("legacy"), json.loads(raw))
        self.assertFalse(self.db.exists())
        # Historic readers accept partial JSON; the loader does not impose a new CSL schema.
        self.legacy("partial", {"title": "historic partial", "pages": []})
        self.assertEqual(course_reader.load_course("partial")["title"], "historic partial")

    def test_legacy_database_without_harness_schema_is_only_opened_readonly(self) -> None:
        self.legacy()
        with sqlite3.connect(self.db) as connection:
            connection.execute("CREATE TABLE historical(value TEXT)")
            connection.execute("INSERT INTO historical VALUES('unchanged')")
        before = self.db.read_bytes()
        connect = sqlite3.connect
        connections: list[tuple[Any, dict[str, Any]]] = []

        def readonly(database: Any, **kwargs: Any) -> sqlite3.Connection:
            self.assertTrue(kwargs.get("uri"))
            self.assertTrue(str(database).endswith("?mode=ro"))
            connections.append((database, kwargs))
            return connect(database, **kwargs)

        with patch.object(sqlite3, "connect", side_effect=readonly):
            self.assertEqual(course_reader.load_course("legacy")["id"], "legacy")
            self.assertEqual([item["id"] for item in course_reader.list_courses()], ["legacy"])
        self.assertGreaterEqual(len(connections), 2)
        self.assertEqual(self.db.read_bytes(), before)
        with connect(self.db) as connection:
            self.assertEqual(connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
                             .fetchall(), [("historical",)])

    def test_legacy_path_traversal_and_escaping_symlink_are_rejected(self) -> None:
        outside = self.root / "outside.csl.json"
        outside.write_text('{"title":"outside"}')
        (settings.courses_dir / "linked.csl.json").symlink_to(outside)
        for course_id in ("../outside", "linked", "/outside"):
            with self.subTest(course_id=course_id):
                with self.assertRaises(ValueError):
                    course_reader.load_course(course_id)

    def test_list_contains_active_and_legacy_but_not_unconfirmed_or_orphan_copies(self) -> None:
        self.legacy()
        self.legacy("revision-a")
        self.legacy("unconfirmed")
        self.legacy("orphan", self.course)
        selected = self.selected()

        def lookup(course_id: str) -> tuple[dict[str, Any], bytes] | None:
            if course_id == "revision-a":
                return selected
            if course_id == "unconfirmed":
                raise harness_store.HarnessConflict("not active")
            return None

        with (patch.object(harness_store, "read_confirmed_course_by_revision", side_effect=lookup),
              patch.object(harness_store, "list_active_preview_candidates",
                           return_value=[selected])):
            courses = course_reader.list_courses()
        self.assertEqual([course["id"] for course in courses], ["revision-a", "legacy"])
        self.assertEqual(courses[0]["title"], "已确认课程")

    def test_list_does_not_hide_or_fall_back_when_an_active_candidate_is_corrupt(self) -> None:
        self.legacy("revision-a")
        with patch.object(harness_store, "list_active_preview_candidates",
                          side_effect=harness_store.HarnessValidationError("invalid active hash")):
            with self.assertRaises(harness_store.HarnessValidationError):
                course_reader.list_courses()

    def test_catalog_map_and_mastered_terms_include_confirmed_harness(self) -> None:
        with (self.active(),
              patch("app.core.job_store.incomplete_course_ids",
                    side_effect=AssertionError("Harness must not query legacy lifecycle")),
              patch.object(catalog, "_vault_map", return_value={}),
              patch.object(catalog, "completion", return_value=SimpleNamespace(ready=True)),
              patch.object(catalog, "passed_checkpoints", return_value={"revision-a": {"q1"}}),
              patch.object(catalog, "done_map", return_value={"revision-a": True})):
            items, _ = catalog._load_courses()
            self.assertEqual([item.id for item in items], ["revision-a"])
            self.assertEqual(catalog.course_topic("revision-a"), "测试主题")
            self.assertIn("已确认课程", catalog.student_course_map())
            self.assertIn("已学完", catalog.student_course_map())
            self.assertEqual(catalog.mastered_concepts(), ["版本隔离"])

    def test_outline_active_projection_does_not_query_legacy_lifecycle(self) -> None:
        course = copy.deepcopy(self.course)
        course["meta"]["outline_course_id"] = "outline-a"
        with (self.active(course),
              patch.object(outline, "incomplete_course_ids",
                           side_effect=AssertionError("legacy lifecycle queried")) as pending):
            by_title, id_title, all_ids = outline._existing_courses_index()
            self.assertEqual(by_title, {"已确认课程": ["revision-a"]})
            self.assertEqual(id_title, {"revision-a": "已确认课程"})
            self.assertEqual(all_ids, {"revision-a"})
            self.assertEqual(outline._outline_linked_ids(), {"outline-a": "revision-a"})
            pending.assert_not_called()

    def test_legacy_pending_does_not_hide_active_course_with_same_id(self) -> None:
        self.legacy()
        selected = self.selected()
        with (self.active(),
              patch.object(harness_store, "read_confirmed_course_by_revision",
                           side_effect=lambda cid: selected if cid == "revision-a" else None),
              patch("app.core.job_store.incomplete_course_ids",
                    return_value={"revision-a", "legacy"}),
              patch.object(outline, "incomplete_course_ids",
                           return_value={"revision-a", "legacy"}),
              patch.object(catalog, "_vault_map", return_value={}),
              patch.object(catalog, "completion", return_value=SimpleNamespace(ready=True))):
            self.assertEqual([item.id for item in catalog._load_courses()[0]], ["revision-a"])
            self.assertEqual(outline._existing_courses_index()[2], {"revision-a"})

    def test_learning_services_use_confirmed_candidate_without_a_legacy_file(self) -> None:
        with self.active():
            self.assertEqual(note_writer._course_of("revision-a")["title"], "已确认课程")
            course = mastery._load_course("revision-a")
            assert course is not None
            self.assertEqual(course.id, "revision-a")
            self.assertEqual(cumulative._course_checkpoints("revision-a", "已确认课程")[0]
                             ["question"], "读取哪个版本？")
            with patch.object(progress, "passed_checkpoints", return_value={"revision-a": {"q1"}}):
                progress.mark_done("revision-a")
                self.assertTrue(progress.completion("revision-a").ready)

    def test_inactive_course_is_not_ready_or_graded_or_distilled(self) -> None:
        self.legacy("revision-a")
        with (patch.object(harness_store, "read_confirmed_course_by_revision",
                           side_effect=harness_store.HarnessConflict("not active")),
              patch.object(grader, "get_llm_client") as client):
            self.assertFalse(progress.completion("revision-a").ready)
            self.assertIsNone(mastery._load_course("revision-a"))
            self.assertEqual(cumulative._course_checkpoints("revision-a", ""), [])
            with self.assertRaises(harness_store.HarnessConflict):
                note_writer._course_of("revision-a")
            with self.assertRaises(harness_store.HarnessConflict):
                grader.grade_recitation.__wrapped__("revision-a", "q1", "answer")
            client.assert_not_called()

    def test_legacy_review_draft_filter_still_applies_in_catalog(self) -> None:
        self.legacy("draft", {"id": "draft", "title": "旧路径待审", "version": 2,
                              "scenario": "自学", "meta": {"publication_required": True},
                              "sections": copy.deepcopy(self.course["sections"])})
        with (patch("app.core.job_store.incomplete_course_ids", return_value=set()),
              patch.object(catalog, "_vault_map", return_value={}),
              patch.object(catalog, "passed_checkpoints", return_value={}),
              patch.object(catalog, "done_map", return_value={})):
            self.assertEqual(catalog._load_courses()[0], [])
            self.assertEqual(catalog.student_course_map(), "(系统里还没有课程)")
            self.assertEqual(catalog.mastered_concepts(), [])


if __name__ == "__main__":
    unittest.main()
