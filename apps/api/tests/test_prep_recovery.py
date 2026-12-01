"""真实工具与循环的恢复/交付回归;模型替身,产物仅写临时目录。"""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from app.agent import prep
from app.core.config import settings
from app.core.trace import digest
from app.services.evidence import locate_material


def supported_review(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
    """Protocol receipt for tests that isolate the reviewer boundary."""
    return {
        "reviewer": "model:isolated-test",
        "input_hash": digest(claims),
        "prompt_hash": digest({"scope": kwargs.get("review_scope", "section"),
                               "prompt": "isolated test policy"}),
        "items": [{"id": claim["id"], "verdict": "supported", "reason": "有据"}
                  for claim in claims],
    }


def located_material(count: int = 3) -> dict[str, Any]:
    quote = "The source describes the operation and its validation steps."
    material, errors = locate_material({
        "subtopic": "测试课",
        "sources": [{"id": 1, "title": "离线原文", "url": "https://fixture.test/source"}],
        "groups": [{"heading": f"材料{index}", "points": [
            {"text": f"操作与验证步骤{index}", "quote": quote, "source_id": 1},
        ]} for index in range(1, count + 1)],
    }, {"https://fixture.test/source": quote})
    if errors:
        raise AssertionError(errors)
    return material


def section(sid: str, quiz: bool = True) -> dict[str, Any]:
    blocks: list[dict[str, Any]] = [
        {"type": "p", "text": f"{sid} 的完整正文。", "exemplary": True}
    ]
    if quiz:
        blocks.append({"type": "quiz", "id": f"{sid}-cp", "question": "如何验证？",
                       "pass_rule": "说明验证步骤"})
    return {"id": sid, "heading": sid, "blocks": blocks}


def response(*calls: tuple[str, dict[str, Any]]) -> SimpleNamespace:
    blocks = []
    for i, (name, args) in enumerate(calls):
        block = MagicMock(type="tool_use", name=name)
        block.name, block.input, block.id = name, args, f"call-{i}"
        block.model_dump.return_value = {
            "type": "tool_use", "name": name, "input": args, "id": block.id,
        }
        blocks.append(block)
    return SimpleNamespace(content=blocks, stop_reason="tool_use" if calls else "end_turn",
                           usage=SimpleNamespace())


def plan_issue(claim: dict[str, Any], reason: str,
               kind: str = "evidence_unsupported",
               field: str = "goal_check.pass_rule") -> dict[str, Any]:
    content = json.loads(claim["text"])
    coverage = claim["id"] == "plan:coverage"
    original = (claim["learning_goal"] if coverage else
                content["goal_check"][field.split(".")[1]] if field.startswith("goal_check.")
                else content[field])
    return {"issue_type": kind, "target_field": "coverage" if coverage else field,
            "original_text": original, "reason": reason, "action": "保持目标操作并定点修正",
            "section_ids": [content[0]["id"] if coverage
                            else claim["id"].rsplit(":", 1)[0]]}


def reject_goal_check(dispatch: dict[str, Any], planned: dict[str, Any]) -> None:
    candidate = section(planned["id"])
    candidate["blocks"][-1].update(planned["goal_check"])

    def judge(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        items = [{"id": claim["id"], "verdict": "supported", "reason": "有据"}
                 for claim in claims]
        items[-1].update(verdict="unsupported", reason="考核约定所用协议字段无原文支持",
                         issue_type="evidence_unsupported", target_field="goal_check.pass_rule")
        return {**supported_review(claims, **kwargs), "items": items}

    with patch("app.services.publication.review_claims", side_effect=judge):
        dispatch["write_section"]({"section": candidate})


class PrepRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name in ("courses_dir", "data_dir", "traces_dir"):
            directory = Path(tmp.name) / name
            directory.mkdir()
            p = patch.object(settings, name, directory)
            p.start()
            self.addCleanup(p.stop)
        brief_patch = patch.object(prep, "_course_brief", return_value="")
        brief_patch.start()
        self.addCleanup(brief_patch.stop)
        tty_patch = patch.object(sys.stdin, "isatty", return_value=False)
        tty_patch.start()
        self.addCleanup(tty_patch.stop)
        self.plan: list[dict[str, Any]] = [
            {"id": f"s{i}", "heading": f"主题{i}", "has_quiz": True, "covers": f"材料{i}",
             "evidence_ids": [f"g{i}p1"], "complexity": "basic",
             "complexity_reason": "单概念操作与验证"}
            for i in range(1, 4)
        ]
        self.material = located_material()
        # 写节即审走 publication.review_claims:替身放行,不触真实端点。
        review_patch = patch("app.services.publication.review_claims",
                             side_effect=supported_review)
        review_patch.start()
        self.addCleanup(review_patch.stop)
        _, self.dispatch, self.state = prep._make_tools(
            self.material["sources"], material_groups=[f"材料{i}" for i in range(1, 4)],
            material=self.material,
        )

    def init(self) -> None:
        self.dispatch["submit_plan"]({"sections": self.plan})
        result = self.dispatch["init_course"]({
            "id": "test", "title": "测试课", "scenario": "自学", "source_notes": ["test.md"],
        })
        self.assertIn("骨架已建", result)

    def run_model(self, replies: list[SimpleNamespace],
                  **kwargs: Any) -> tuple[dict[str, Any], MagicMock]:
        client = MagicMock()
        client.with_options.return_value = client
        client.messages.create.side_effect = replies
        with patch.object(prep, "get_llm_client", return_value=client):
            result = prep.run_prep(self.material, resume_course_id="test", source="test",
                                   **kwargs)
        return result, client

    def test_plan_saved_with_coverage_and_locked_after_init(self) -> None:
        self.init()
        saved = json.loads(prep._plan_path("test").read_text())
        self.assertEqual(saved["sections"], self.plan)
        self.assertIn("锁定", self.dispatch["submit_plan"]({"sections": self.plan}))

    def test_duplicate_plan_ids_rejected_without_course(self) -> None:
        self.plan[1]["id"] = "s1"
        self.assertIn("重复", self.dispatch["submit_plan"]({"sections": self.plan}))
        self.assertIsNone(self.state["plan"])

    def test_missing_section_and_quiz_block_delivery(self) -> None:
        self.init()
        for sid in ("s1", "s2"):
            self.dispatch["write_section"]({"section": section(sid, quiz=False)})
        report = self.dispatch["validate_csl"]({})
        self.assertIn("s3", report)
        self.assertIn("尚未交付", report)
        self.assertIn("缺少带明确 pass_rule", report)
        self.assertTrue(report.startswith("❌"))

    def test_unplanned_id_rejected_and_missing_sections_insert_in_plan_order(self) -> None:
        self.init()
        self.assertIn("不在规划", self.dispatch["write_section"]({"section": section("other")}))
        for sid in ("s3", "s1", "s2"):
            self.dispatch["write_section"]({"section": section(sid)})
        course = prep._load(prep._course_path("test"))
        assert course is not None
        self.assertEqual([s["id"] for s in course["sections"]], ["s1", "s2", "s3"])
        self.assertTrue(self.dispatch["validate_csl"]({}).startswith("✅"))

    def test_resume_restores_plan_and_final_check_requires_missing_quiz_and_section(self) -> None:
        self.init()
        self.dispatch["write_section"]({"section": section("s1", quiz=False)})
        result, client = self.run_model([
            response(),  # 不能只凭已有的一节就交付
            response(("write_section", {"section": section("s2")})),
            response(("write_section", {"section": section("s3")})),
            response(),
            response(("write_section", {"section": section("s1")})),
        ])
        self.assertTrue(result["ok"])
        self.assertEqual([s["id"] for s in result["course"]["sections"]], ["s1", "s2", "s3"])
        first = client.messages.create.call_args_list[0].kwargs
        self.assertEqual({t["name"] for t in first["tools"]},
                         {"write_section"})
        prompt = first["messages"][0]["content"]
        self.assertIn("本节约定", prompt)
        self.assertIn("材料1", prompt)
        self.assertNotIn("## 材料3", prompt)

    def test_rejected_resumed_plan_is_not_reported_as_completed(self) -> None:
        self.init()
        checked = {"errors": ["s1:plan [partial] 协议字段需修正"], "review": {},
                   "failure_type": "plan_review"}
        with (patch("app.services.publication.review_plan", return_value=checked),
              patch.object(prep, "emit_progress") as progress):
            result, _client = self.run_model([response()] * prep.MAX_PLAN_REPAIR_TURNS)
        self.assertFalse(result["ok"])
        events = [call.args for call in progress.call_args_list if call.args[0] == "plan"]
        self.assertTrue(events)
        self.assertTrue(all(event[1] == "failed" for event in events))

    def test_missing_legacy_plan_does_not_receive_fresh_budget(self) -> None:
        self.init()
        self.dispatch["write_section"]({"section": section("s1")})
        prep._plan_path("test").unlink()
        original = prep._course_path("test").read_bytes()
        result, client = self.run_model([])
        self.assertFalse(result["ok"])
        self.assertEqual(result["stop_code"], "failed_integrity")
        client.messages.create.assert_not_called()
        self.assertEqual(prep._course_path("test").read_bytes(), original)
        self.assertFalse(prep._plan_path("test").exists())

    def test_corrupt_plan_fails_before_model_call(self) -> None:
        self.init()
        prep._plan_path("test").write_text("{")
        with patch.object(prep, "get_llm_client") as model:
            with self.assertRaisesRegex(ValueError, "规划损坏"):
                prep.run_prep(self.material, resume_course_id="test", source="test")
        model.assert_not_called()

    def test_revision_micro_task_per_section(self) -> None:
        # 修订单节微任务:prompt 只带待修节正文+意见,工具只留 write_section——
        # E2E 实证全课上下文让作者连写数轮分析不动手;微任务无处可分析。
        self.init()
        self.dispatch["write_section"]({"section": section("s1")})
        revised = section("s1")
        revised["blocks"][0]["text"] = "修订后只保留有据的表述。"
        result, client = self.run_model(
            [response(("write_section", {"section": revised}))],
            revision_feedback="s1:1 [partial] 末句引申无据",
            revision_section_id="s1",
        )
        self.assertTrue(result["ok"])
        prompt = client.messages.create.call_args.kwargs["messages"][0]["content"]
        self.assertIn("修订工", prompt)          # 微任务指令头
        self.assertIn("s1:1 [partial]", prompt)  # 打回意见
        self.assertIn('"id": "s1"', prompt)      # 待修节正文
        tools = client.messages.create.call_args.kwargs["tools"]
        self.assertEqual({t["name"] for t in tools}, {"write_section"})
        course = prep._load(prep._course_path("test"))
        assert course is not None
        self.assertEqual(len(course["sections"]), 1)  # 只动了待修节

    def test_revision_mode_rejects_text_only_natural_stop(self) -> None:
        # 修订收笔守卫:纯文本收笔(零工具调用)不能返回未修改课件——E2E 实测修订空转的根因。
        self.init()
        self.dispatch["write_section"]({"section": section("s1")})
        revised = section("s1")
        revised["blocks"][0]["text"] = "修订后的有据正文"
        result, client = self.run_model(
            [
                response(),  # 纯文本收笔,无任何工具调用——守卫必须打回
                response(("write_section", {"section": section("s2")})),
                response(("write_section", {"section": section("s3")})),
                response(("write_section", {"section": revised})),
            ],
            revision_feedback="s1:1 [partial] 补充断言缺证据",
        )
        turns = client.messages.create.call_count
        self.assertGreaterEqual(turns, 3)  # 打回后确实续跑了
        retried = client.messages.create.call_args_list[-1].kwargs["messages"]
        self.assertTrue(any("write_section" in str(m.get("content")) for m in retried))
        self.assertTrue(any("修订工" in str(m.get("content")) for m in retried))

    def test_goal_check_mismatch_is_reported_without_overwriting_submission(self) -> None:
        self.plan[0]["goal_check"] = {
            "question": "为什么修复库只能作为兜底而永远替代不了校验?",
            "pass_rule": "答出校验在前、修复在后的顺序与各自的失败信号",
        }
        drifted = section("s1")
        drifted["blocks"][-1] = {
            "type": "quiz", "id": "s1-cp",
            "question": "为什么修兑库只能作为兜底而永远替代不了校验?",  # 形近字抖动
            "pass_rule": "答出校验在前、修复在后的顺序与各自的失败信号",
        }
        self.dispatch["submit_plan"]({"sections": self.plan})
        self.dispatch["init_course"]({
            "id": "test", "title": "测试课", "scenario": "自学", "source_notes": ["test.md"],
        })
        original = copy.deepcopy(drifted)
        feedback = json.loads(self.dispatch["write_section"]({"section": drifted}))
        self.assertEqual(feedback["failure_type"], "plan_mismatch")
        self.assertEqual(drifted, original)
        course = prep._load(prep._course_path("test"))
        assert course is not None
        self.assertEqual(course["sections"], [])

    def test_plan_with_unsupported_protocol_rule_is_not_locked(self) -> None:
        self.plan[0]["goal_check"] = {"question": "回填参数？", "pass_rule": "tool_result用call_id"}
        with patch("app.services.publication.review_claims", side_effect=lambda claims, **kw: {
            **supported_review(claims, **kw), "items": [{
            "id": "s1:plan", "verdict": "unsupported", "reason": "tool_result应使用tool_use_id",
            "issues": [{"issue_type": "evidence_unsupported",
                        "target_field": "goal_check.pass_rule",
                        "original_text": "tool_result用call_id", "section_ids": ["s1"],
                        "reason": "tool_result应使用tool_use_id", "action": "修正回填字段"}],
        }, *[item for item in supported_review(claims, **kw)["items"]
             if item["id"] != "s1:plan"]]}):
            feedback = json.loads(self.dispatch["submit_plan"]({"sections": self.plan}))
        self.assertEqual(feedback["failure_type"], "plan_review")
        self.assertIn("tool_use_id", str(feedback))
        self.assertIsNone(self.state["plan"])

    def test_controlled_plan_revision_preserves_corrected_protocol_field(self) -> None:
        self.plan[0]["goal_check"] = {
            "question": "写出回填过程", "pass_rule": "tool_result用call_id回填",
        }
        self.init()
        corrected = copy.deepcopy(self.plan)
        corrected[0]["goal_check"]["pass_rule"] = "tool_result用tool_use_id回填"
        revised = section("s1")
        revised["blocks"][-1].update(corrected[0]["goal_check"])
        reject_goal_check(self.dispatch, self.plan[0])
        self.state["feedback"]["s3"] = {"failure_type": "plan_review", "errors": ["旧规划意见"]}
        result = self.dispatch["submit_plan"]({"sections": corrected,
                    "revision_reason": "协议字段被审查指出有误", "expected_revision": 1})
        self.assertIn("规划通过", result)
        self.assertEqual(self.state["plan_revision"], 2)
        self.assertNotIn("s3", self.state["feedback"])
        unrequested = copy.deepcopy(corrected)
        unrequested[2]["goal_check"] = {"question": "另一个问题", "pass_rule": "另一个标准"}
        self.assertIn("只能修正", self.dispatch["submit_plan"]({"sections": unrequested,
                      "revision_reason": "沿用已经解决的旧意见", "expected_revision": 2}))
        self.dispatch["write_section"]({"section": revised})
        saved = json.loads(prep._plan_path("test").read_text())
        self.assertEqual(saved["runtime"]["write_attempts"]["s1"], 2)
        self.assertEqual(saved["runtime"]["plan_history"][0]["sections"], self.plan)
        course = prep._load(prep._course_path("test"))
        assert course is not None
        self.assertEqual(course["sections"][0]["blocks"][-1]["pass_rule"],
                         "tool_result用tool_use_id回填")

    def test_controlled_revision_rejects_stale_version_structure_and_deleted_quiz(self) -> None:
        self.plan[0]["goal_check"] = {"question": "写代码", "pass_rule": "写出工具循环"}
        self.init()
        self.dispatch["write_section"]({"section": section("s1")})
        changed = copy.deepcopy(self.plan)
        changed[0]["goal_check"]["pass_rule"] = "写出正确工具循环"
        for revision, plans, needle in (
            (0, changed, "锁定"),
            (1, [{**item, "heading": "改标题"} for item in changed], "只能改变goal_check"),
            (1, [{key: value for key, value in item.items() if key != "goal_check"}
                 for item in changed], "不能删除"),
        ):
            result = self.dispatch["submit_plan"]({"sections": plans,
                       "revision_reason": "修正", "expected_revision": revision})
            self.assertIn(needle, result)
        self.assertEqual(self.state["plan_revision"], 1)

    def test_weaker_goal_revision_is_reviewed_against_original_operation(self) -> None:
        self.plan[0]["goal_check"] = {"question": "实现循环", "pass_rule": "实现执行和回填"}
        self.init()
        reject_goal_check(self.dispatch, self.plan[0])
        changed = copy.deepcopy(self.plan)
        changed[0]["goal_check"] = {"question": "循环是什么", "pass_rule": "能说出定义"}

        def reject_weakening(claims: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
            return {**supported_review(claims, **kwargs), "items": [{"id": item["id"],
                               "verdict": "partial" if item["id"] == "s1:revision"
                               else "supported", "reason": "从实现降成概念复述",
                               "issues": [plan_issue(item, "从实现降成概念复述", "goal_mismatch")]
                               if item["id"] == "s1:revision" else []}
                              for item in claims]}

        with patch("app.services.publication.review_claims", side_effect=reject_weakening) as judge:
            result = self.dispatch["submit_plan"]({"sections": changed,
                        "revision_reason": "修正判分", "expected_revision": 1})
        self.assertEqual(json.loads(result)["failure_type"], "plan_review")
        claim = json.loads(next(item["text"] for item in judge.call_args.args[0]
                                if item["id"] == "s1:revision"))
        self.assertEqual(claim["baseline_goal_check"], self.plan[0]["goal_check"])
        self.assertEqual(self.state["plan_revision"], 1)

    def test_section_budget_is_persisted_and_other_sections_keep_their_author_budget(self) -> None:
        self.init()
        for number in range(3):
            invalid = section("s1")
            invalid["blocks"][0].update(text=f"失败稿{number}", evidence_ids=["invented"])
            feedback = json.loads(self.dispatch["write_section"]({"section": invalid}))
        self.assertEqual(feedback["attempts_used"], 3)
        result, client = self.run_model([
            response(("write_section", {"section": section("s2")})),
            response(("write_section", {"section": section("s3")})),
        ])
        self.assertFalse(result["ok"])
        self.assertEqual(client.messages.create.call_count, 2)
        self.assertEqual([part["id"] for part in result["course"]["sections"]], ["s2", "s3"])
        saved = json.loads(prep._plan_path("test").read_text())
        self.assertEqual(saved["runtime"]["write_attempts"]["s1"], 3)
        self.assertEqual(result["draft_path"], str(prep._course_path("test")))

    def test_rejected_micro_revision_does_not_report_success(self) -> None:
        self.init()
        self.dispatch["write_section"]({"section": section("s1")})
        before = prep._course_path("test").read_bytes()
        revised = section("s1")
        revised["blocks"][0]["text"] = "没有依据的修订"
        with patch("app.services.publication.review_claims", side_effect=lambda claims, **kw: {
            **supported_review(claims, **kw),
            "items": [{"id": claim["id"],
                       "verdict": "supported" if kw.get("review_scope") == "plan" else "partial",
                       "reason": "缺原文支持"}
                      for claim in claims],
        }):
            result, client = self.run_model([
                response(("write_section", {"section": revised})),
                response(("write_section", {"section": revised})),
            ], revision_feedback="缺原文支持", revision_section_id="s1")
        self.assertFalse(result["ok"])
        self.assertEqual(client.messages.create.call_count, 2)
        self.assertEqual(prep._course_path("test").read_bytes(), before)

    def test_unchanged_micro_revision_cannot_finish_or_refill_budget(self) -> None:
        self.init()
        self.dispatch["write_section"]({"section": section("s1")})
        result, client = self.run_model([
            response(("write_section", {"section": section("s1")})),
            response(("write_section", {"section": section("s1")})),
        ], revision_feedback="修正末句", revision_section_id="s1")
        self.assertFalse(result["ok"])
        self.assertEqual(client.messages.create.call_count, 2)
        self.assertEqual(result["feedback"]["s1"]["failure_type"], "no_change")

    def test_full_feedback_is_kept_in_tool_result_and_checkpoint(self) -> None:
        self.init()
        reason = "具体缺失条件" * 180 + "反馈末尾"
        with patch("app.services.publication.review_claims", side_effect=lambda claims, **kw: {
            **supported_review(claims, **kw),
            "items": [{"id": claim["id"], "verdict": "partial", "reason": reason}
                      for claim in claims],
        }):
            feedback = json.loads(self.dispatch["write_section"]({"section": section("s1")}))
        self.assertEqual(len(feedback["issues"]), 2)
        self.assertEqual(feedback["issues"][-1]["reason"], reason)
        saved = json.loads(prep._plan_path("test").read_text())
        self.assertEqual(saved["runtime"]["feedback"]["s1"]["issues"][-1]["reason"], reason)

    def test_corrupt_revision_budget_refuses_resume_without_author_call(self) -> None:
        self.init()
        saved = json.loads(prep._plan_path("test").read_text())
        saved["runtime"]["write_attempts"] = {"s1": -1}
        prep._plan_path("test").write_text(json.dumps(saved))
        with patch.object(prep, "get_llm_client") as client:
            with self.assertRaisesRegex(ValueError, "预算损坏"):
                prep.run_prep(self.material, resume_course_id="test", source="test")
        client.assert_not_called()

    def test_plan_delivery_rejects_duplicate_sections_and_empty_quiz_rule(self) -> None:
        sections = [section("s1"), section("s1"), section("s3")]
        sections[-1]["blocks"][-1]["pass_rule"] = " "
        errors = prep._plan_delivery_errors({"sections": sections}, self.plan)
        self.assertTrue(any("重复" in e for e in errors))
        self.assertTrue(any("s2" in e and "尚未交付" in e for e in errors))
        self.assertTrue(any("s3" in e and "pass_rule" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
