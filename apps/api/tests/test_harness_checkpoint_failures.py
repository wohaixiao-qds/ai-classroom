from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from app.agent import research
from app.core import llm
from app.core.config import settings
from app.services import research_progress
from app.services.evidence import text_hash
from app.services.research_progress import CheckpointCommitError, MaterialProgress


class HarnessCheckpointFailureTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.context = {"learning_goal": "根据轨迹诊断停止条件", "scope": "停止条件与超时"}
        self.filename = "topic.course.material.json"
        for key in ("data_dir", "traces_dir"):
            self.enterContext(patch.object(settings, key, self.root / key))
        self.path = research._checkpoint_path(self.filename)
        self.boundaries: list[Mock] = []
        for name in ("get_llm_client", "_execute", "_require_search", "_review_material",
                     "review_material_coverage", "_save"):
            self.boundaries.append(self.enterContext(patch.object(
                research, name, side_effect=AssertionError("禁止真实模型、工具或材料写入"))))
        self.boundaries.append(self.enterContext(patch.object(
            llm, "Anthropic", side_effect=AssertionError("禁止构建供应商 SDK"))))
        for target in ("socket.create_connection", "socket.socket.connect",
                       "socket.socket.connect_ex", "sqlite3.connect"):
            self.boundaries.append(self.enterContext(patch(
                target, side_effect=AssertionError("禁止网络与正式数据库访问"))))
        for name in ("emit_call", "emit_progress", "run_context", "trace_research", "update_run",
                     "set_snapshot_checkpoint"):
            self.enterContext(patch.object(research, name))

    def tearDown(self) -> None:
        for boundary in self.boundaries:
            boundary.assert_not_called()

    def state(self, *, with_point: bool = False) -> dict[str, Any]:
        state = copy.deepcopy(MaterialProgress(None, "topic", "course", self.context).state)
        if with_point:
            url = "https://example.org/source"
            quote = "A harness executes tools and evaluates termination conditions."
            body = f"[Source | {url}]\n{quote}"
            state["pages"] = {url: {"body": body, "sha256": text_hash(body)}}
            state["budget"]["fetch_page"] = 1
            state["points"] = [{
                "id": "point-" + "a" * 20,
                "heading": "机制",
                "text": "一个有原文依据的机制要点",
                "url": url,
                "quote": quote,
            }]
        return state

    def assert_rejected(self, state: dict[str, Any]) -> None:
        callback = Mock()
        original = copy.deepcopy(state)
        with (patch.object(research_progress, "atomic_json") as write,
              self.assertRaises(ValueError)):
            MaterialProgress(self.path, "topic", "course", self.context,
                             on_checkpoint=callback, restored_state=state)
        self.assertEqual(state, original)
        callback.assert_not_called()
        write.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_strict_restore_preserves_valid_points_budget_and_phase(self) -> None:
        for phase in ("collect", "diagnose", "consolidate", "repair", "review", "completed"):
            with self.subTest(phase=phase):
                state = self.state(with_point=True)
                state["phase"] = phase
                state["budget"].update(
                    web_search=2, rounds={"main": 4}, round_limits={"main": 8},
                    no_progress_turns=1)
                original = copy.deepcopy(state)
                callback = Mock()
                progress = MaterialProgress(self.path, "topic", "course", self.context,
                                            on_checkpoint=callback, restored_state=state)
                self.assertEqual(progress.state, original)
                self.assertEqual(progress.budget["rounds"], {"main": 4})
                progress.state["points"][0]["text"] = "独立副本"
                self.assertEqual(state, original)
                callback.assert_not_called()
                self.assertFalse(self.path.exists())

    def test_strict_restore_rejects_unhashable_and_unknown_phases(self) -> None:
        phases: tuple[Any, ...] = ([], {}, ["collect"], True, 1, None, "unknown")
        for phase in phases:
            with self.subTest(phase=phase):
                state = self.state()
                state["phase"] = phase
                self.assert_rejected(state)

    def test_strict_restore_requires_version_context_and_complete_schema(self) -> None:
        for key in ("version", "points", "coverage_gaps", "excerpts", "validation_errors",
                    "phase", "research_context_hash", "budget"):
            with self.subTest(missing=key):
                state = self.state()
                del state[key]
                self.assert_rejected(state)
        for key, value in (("version", True), ("version", 2),
                           ("research_context_hash", "other-context"), ("points", {}),
                           ("excerpts", []), ("coverage_gaps", "gap"),
                           ("validation_errors", [None]), ("blockers", {}),
                           ("save_errors", [1])):
            with self.subTest(field=key, value=value):
                state = self.state()
                state[key] = value
                self.assert_rejected(state)

    def test_strict_restore_rejects_malformed_points_and_unstable_ids(self) -> None:
        malformed_points: tuple[Any, ...] = (None, [], "point", 1)
        for value in malformed_points:
            with self.subTest(point=value):
                state = self.state(with_point=True)
                state["points"] = [value]
                self.assert_rejected(state)
        for key in ("id", "heading", "text", "url", "quote"):
            with self.subTest(missing=key):
                state = self.state(with_point=True)
                del state["points"][0][key]
                self.assert_rejected(state)
        changes: tuple[tuple[str, Any], ...] = (
            ("id", ""), ("id", []), ("id", "point-" + "A" * 20), ("id", "g1p1"),
            ("heading", None), ("text", 5), ("url", []), ("quote", {}),
            ("url", "https://example.org/not-fetched"),
            ("quote", "This quote was never present in the fetched snapshot."),
            ("quote", "too short"), ("heading", " 机制"), ("text", "要点 "),
            ("excerpt_id", ["unhashable"]), ("excerpt_id", {"bad": "id"}),
            ("excerpt_id", "excerpt-not-read"),
        )
        for key, value in changes:
            with self.subTest(field=key, value=value):
                state = self.state(with_point=True)
                state["points"][0][key] = value
                self.assert_rejected(state)
        state = self.state(with_point=True)
        state["points"].append(copy.deepcopy(state["points"][0]))
        self.assert_rejected(state)

    def test_strict_restore_rejects_unknown_or_inconsistent_budget(self) -> None:
        for key in self.state()["budget"]:
            with self.subTest(missing=key):
                state = self.state()
                del state["budget"][key]
                self.assert_rejected(state)
        changes: tuple[tuple[str, Any], ...] = (
            ("web_search", True), ("web_search", -1), ("web_search", 9),
            ("fetch_page", 16), ("read_snapshot", 25), ("repair_reads", 7),
            ("no_progress_turns", False), ("no_progress_turns", -1),
            ("historical_usage_unknown", True), ("historical_usage_unknown", 0),
            ("rounds", {"unknown": 1}), ("rounds", {"main": True}),
            ("rounds", {"main": 17}), ("round_limits", {"gap1": 9}),
            ("round_limits", {"main": 0}), ("snapshot_reads", {"bad-hash": 1}),
            ("snapshot_reads", {"a" * 64: 3}), ("snapshot_reads", {"a" * 64: True}),
            ("snapshot_reads", {"a" * 64: 1}),
            ("repair_urls", ["https://example.org/not-fetched"]),
        )
        for key, value in changes:
            with self.subTest(field=key, value=value):
                state = self.state()
                state["budget"][key] = value
                self.assert_rejected(state)
        for rounds, limits in (({"main": 1}, {}), ({"main": 4}, {"main": 3}),
                               ({"gap1": 2}, {"gap1": 1})):
            with self.subTest(rounds=rounds, limits=limits):
                state = self.state()
                state["budget"].update(rounds=rounds, round_limits=limits)
                self.assert_rejected(state)
        state = self.state(with_point=True)
        state["budget"]["fetch_page"] = 0
        self.assert_rejected(state)

    def test_strict_restore_leaves_invalid_existing_checkpoint_untouched(self) -> None:
        state = self.state()
        state["phase"] = ["collect"]
        self.path.parent.mkdir(parents=True)
        original = json.dumps(state, ensure_ascii=False).encode()
        self.path.write_bytes(original)
        callback = Mock()
        with (patch.object(research_progress, "atomic_json") as write,
              self.assertRaises(ValueError)):
            MaterialProgress(self.path, "topic", "course", self.context,
                             on_checkpoint=callback)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        callback.assert_not_called()
        write.assert_not_called()

    def test_checkpoint_callback_wraps_failure_and_preserves_typed_identity(self) -> None:
        plain = RuntimeError("owner rejected checkpoint")
        typed = CheckpointCommitError("stale owner")
        for error in (plain, typed):
            with self.subTest(error=type(error).__name__):
                callback = Mock(side_effect=error)
                progress = MaterialProgress(self.path, "topic", "course", self.context,
                                            on_checkpoint=callback)
                with self.assertRaises(CheckpointCommitError) as caught:
                    progress.persist()
                if isinstance(error, CheckpointCommitError):
                    self.assertIs(caught.exception, error)
                else:
                    self.assertIs(caught.exception.__cause__, error)
                callback.assert_called_once_with(self.path)
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                self.assertNotIn("failure", saved)
                self.assertNotIn("material_status", saved)

    def run_material_loop(self, client: Any, callback: Any) -> None:
        with patch.object(research, "get_llm_client", return_value=client):
            research._material_loop(
                "prompt", research.validate_material, "topic", "material:course",
                research_context=self.context, material_filename=self.filename,
                max_turns=16, on_checkpoint=callback)

    def test_checkpoint_write_failure_is_fatal_only_with_harness_callback(self) -> None:
        for harness in (True, False):
            with self.subTest(harness=harness):
                error = OSError("fixture disk full")
                callback = Mock() if harness else None
                progress = MaterialProgress(self.path, "topic", "course", self.context,
                                            on_checkpoint=callback)
                expected = CheckpointCommitError if harness else OSError
                with (patch.object(research_progress, "atomic_json", side_effect=error) as write,
                      self.assertRaises(expected) as caught):
                    progress.persist()
                self.assertIs(caught.exception.__cause__ if harness else caught.exception, error)
                write.assert_called_once_with(self.path, progress.state)
                if callback is not None:
                    callback.assert_not_called()
                self.assertFalse(self.path.exists())

    def test_initial_write_failure_stops_without_callback_model_or_draft(self) -> None:
        create = Mock(side_effect=AssertionError("检查点失败后禁止调用模型"))
        client = SimpleNamespace(messages=SimpleNamespace(create=create))
        client.with_options = lambda **_: client
        callback = Mock()
        error = OSError("fixture disk full")
        with (patch.object(research_progress, "atomic_json", side_effect=error) as write,
              self.assertRaises(CheckpointCommitError) as caught):
            self.run_material_loop(client, callback)
        self.assertIs(caught.exception.__cause__, error)
        write.assert_called_once()
        callback.assert_not_called()
        create.assert_not_called()
        self.assertFalse(self.path.parent.exists())

    def test_tool_claim_write_failure_stops_before_execution_or_feedback(self) -> None:
        create = Mock(return_value=SimpleNamespace(
            content=[SimpleNamespace(type="tool_use", id="search-1", name="web_search",
                                     input={"query": "fixture"})],
            stop_reason="tool_use", usage=SimpleNamespace(input_tokens=1, output_tokens=1)))
        client = SimpleNamespace(messages=SimpleNamespace(create=create))
        client.with_options = lambda **_: client
        callback = Mock()
        error = OSError("fixture disk full during tool claim")
        original_write = research_progress.atomic_json

        def write_checkpoint(path: Path, state: dict[str, Any]) -> None:
            if state["budget"]["web_search"]:
                raise error
            original_write(path, state)

        with (patch.object(research_progress, "atomic_json", side_effect=write_checkpoint) as write,
              self.assertRaises(CheckpointCommitError) as caught):
            self.run_material_loop(client, callback)
        self.assertIs(caught.exception.__cause__, error)
        self.assertEqual(write.call_count, 4)
        self.assertEqual(callback.call_count, 3)
        create.assert_called_once()
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["budget"]["web_search"], 0)
        self.assertEqual(saved["budget"]["rounds"], {"main": 1})
        self.assertNotIn("failure", saved)
        self.assertNotIn("material_status", saved)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_initial_checkpoint_failure_stops_without_repersisting_or_model_call(self) -> None:
        create = Mock(side_effect=AssertionError("检查点失败后禁止调用模型"))
        client = SimpleNamespace(messages=SimpleNamespace(create=create))
        client.with_options = lambda **_: client
        callback = Mock(side_effect=RuntimeError("checkpoint registration rejected"))
        with (patch.object(research_progress, "atomic_json",
                           wraps=research_progress.atomic_json) as write,
              self.assertRaises(CheckpointCommitError) as caught):
            self.run_material_loop(client, callback)
        self.assertIsInstance(caught.exception.__cause__, RuntimeError)
        self.assertEqual(write.call_count, 1)
        callback.assert_called_once_with(self.path)
        create.assert_not_called()
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotIn("failure", saved)
        self.assertNotIn("material_status", saved)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_tool_checkpoint_failure_stops_without_tool_feedback_or_draft(self) -> None:
        seen: list[dict[str, Any]] = []

        def create(**request: Any) -> Any:
            seen.append(copy.deepcopy(request))
            if len(seen) > 1:
                raise AssertionError("检查点失败后禁止向模型回填或继续调用")
            return SimpleNamespace(
                content=[SimpleNamespace(type="tool_use", id="search-1", name="web_search",
                                         input={"query": "fixture"})],
                stop_reason="tool_use", usage=SimpleNamespace(input_tokens=1, output_tokens=1))

        client = SimpleNamespace(messages=SimpleNamespace(create=create))
        client.with_options = lambda **_: client
        snapshots: list[dict[str, Any]] = []
        error = CheckpointCommitError("owner epoch changed")

        def checkpoint(path: Path) -> None:
            snapshot = json.loads(path.read_text(encoding="utf-8"))
            snapshots.append(snapshot)
            if snapshot["budget"]["web_search"]:
                raise error

        callback = Mock(side_effect=checkpoint)
        with (patch.object(research_progress, "atomic_json",
                           wraps=research_progress.atomic_json) as write,
              self.assertRaises(CheckpointCommitError) as caught):
            self.run_material_loop(client, callback)
        self.assertIs(caught.exception, error)
        self.assertEqual(write.call_count, 4)
        self.assertEqual(callback.call_count, 4)
        self.assertEqual(len(seen), 1)
        self.assertEqual(len([state for state in snapshots if state["budget"]["web_search"]]), 1)
        self.assertTrue(any(tool["name"] == "web_search" for tool in seen[0]["tools"]))
        self.assertTrue(all("failure" not in state and "material_status" not in state
                            for state in snapshots))
        self.assertEqual(snapshots[-1]["budget"]["web_search"], 1)
        self.assertEqual(snapshots[-1]["budget"]["rounds"], {"main": 1})
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
