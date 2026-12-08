"""调研要点的增量保存、确定性组装与中断恢复。"""

from __future__ import annotations

import copy
import json
import re
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.core.call_budget import RESEARCH_FORMAT_POLICY as RESEARCH_FORMAT_POLICY
from app.core.trace import digest
from app.services import research_cost, research_material_cost
from app.services.evidence import (
    fetch_error,
    locate_material,
    normalized_body,
    snapshot_window,
    text_hash,
)

SEARCH_LIMIT = 8
FETCH_LIMIT = 15
GAP_SEARCH_RESERVE = 4
GAP_FETCH_RESERVE = 6
GAP_TURN_LIMIT = 8
GAP2_SEARCH_RESERVE = 1
GAP2_FETCH_RESERVE = 2
MAIN_SEARCH_LIMIT = SEARCH_LIMIT - GAP_SEARCH_RESERVE
MAIN_FETCH_LIMIT = FETCH_LIMIT - GAP_FETCH_RESERVE
GAP1_SEARCH_LIMIT = SEARCH_LIMIT - GAP2_SEARCH_RESERVE
GAP1_FETCH_LIMIT = FETCH_LIMIT - GAP2_FETCH_RESERVE
SNAPSHOT_READ_LIMIT = 24
QUOTE_REPAIR_READ_LIMIT = 6
_REVIEW_PROGRESS: ContextVar[MaterialProgress | None] = ContextVar(
    "research_review_progress", default=None)


def current_research_progress() -> MaterialProgress | None:
    return _REVIEW_PROGRESS.get()


@contextmanager
def research_review_context(progress: MaterialProgress) -> Iterator[None]:
    token = _REVIEW_PROGRESS.set(progress)
    try:
        yield
    finally:
        _REVIEW_PROGRESS.reset(token)


def research_format_admission(
    state: dict[str, Any], scope: str, input_hash: str, *, remaining_seconds: float,
) -> str | None:
    """Pure condition used by recovery inspection and the persistent claim."""
    budget = state["budget"]
    if budget.get("research_format_policy") != RESEARCH_FORMAT_POLICY:
        return "research_format_policy_not_authorized"
    if budget.get("research_format_repairs") != 0:
        return "research_format_retry_exhausted"
    failure = state.get("review_failure", {})
    if failure.get("category") != "format" or failure.get("complete") is not True:
        return "research_review_failure_not_format"
    if failure.get("scope") != scope or failure.get("input_hash") != input_hash:
        return "research_format_input_changed"
    if remaining_seconds <= 0:
        return "research_format_budget_exhausted"
    return None


class CheckpointCommitError(RuntimeError):
    """A checkpoint could not be saved or registered by its current Harness owner."""


class ResearchInterrupted(RuntimeError):
    def __init__(self, reason: str, *, gaps: list[str], draft_path: str | None,
                 failure_type: str, blockers: list[str] | None = None) -> None:
        self.gaps = list(gaps)
        self.blockers = list(blockers or gaps)
        self.draft_path = draft_path
        self.failure_type = failure_type
        details = ";未满足:" + ";".join(self.blockers[:3]) if self.blockers else ""
        suffix = f";恢复草稿: {draft_path}" if draft_path else ""
        super().__init__(reason + details + suffix)


def atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def target_diagnostic(progress: Any) -> dict[str, Any] | None:
    """Build one persisted diagnostic ticket bound to a concrete gap and source."""
    state = progress.state
    gaps = [*progress.gaps, *state.get("validation_errors", [])]
    if not gaps:
        return None
    target_gap = str(gaps[0])[:500]
    point_ids = re.findall(r"point-[0-9a-f]{20}", target_gap)
    point = next((item for item in state["points"] if item["id"] in point_ids), None)
    if point is not None:
        target_url = point["url"]
        target_point_id = point["id"]
        body = normalized_body(progress.pages.get(target_url, ""))
        excerpt_id = next((identifier for identifier, excerpt in state["excerpts"].items()
                           if excerpt["url"] == target_url
                           and point["quote"] in body[excerpt["start"]:excerpt["end"]]), None)
    else:
        target_url = next((url for url in progress.pages if url in target_gap), None)
        target_point_id = None
        excerpt_id = next((identifier for identifier, excerpt in state["excerpts"].items()
                           if excerpt["url"] == target_url), None)
    if target_url not in progress.pages:
        return None
    if excerpt_id is None:
        return None
    heading = point.get("heading") if point is not None else None
    return {
        "status": "available",
        "reason_code": "research_material_diagnostic_once",
        "target_gap": target_gap,
        "target_url": target_url,
        "target_point_id": target_point_id,
        "target_excerpt_id": excerpt_id,
        "target_heading": heading,
        "target_action": ("revise_bound_point_text" if target_point_id
                          else "add_one_point_from_bound_excerpt"),
        "calls": 0,
    }


class MaterialProgress:
    def __init__(self, path: Path | None, topic: str, subtopic: str,
                 context: dict[str, Any] | None, *,
                 on_checkpoint: Callable[[Path], None] | None = None,
                 restored_state: dict[str, Any] | None = None,
                 manifest: dict[str, Any] | None = None,
                 repair_authority: dict[str, Any] | None = None) -> None:
        from app.core.harness_policy import current_manifest
        from app.core.harness_resources import cost_control_enabled

        self._manifest = copy.deepcopy(
            manifest if manifest is not None else current_manifest() or {}
        )
        self.cost_control = cost_control_enabled(self._manifest)
        # Only the normal CAS repair service supplies this capability. Restoring
        # checkpoint data alone never reopens an author stopped by no-progress.
        self.repair_authority = copy.deepcopy(repair_authority)
        self.path = path
        self._on_checkpoint = on_checkpoint
        self.topic = topic
        self.subtopic = subtopic
        self.context = context
        self._review_lock = threading.RLock()
        self.state: dict[str, Any] = {
            "version": 3, "pages": {}, "points": [], "coverage_gaps": [], "excerpts": {},
            "validation_errors": [], "phase": "collect",
        }
        loaded: dict[str, Any] = {}
        strict_restore = restored_state is not None or on_checkpoint is not None
        if restored_state is not None or (path and path.exists()):
            if restored_state is not None:
                loaded = copy.deepcopy(restored_state)
            else:
                assert path is not None
                loaded = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(loaded, dict) or not isinstance(loaded.get("pages"), dict):
                raise ValueError("调研检查点格式损坏,保留原文件并停止恢复")
            if strict_restore:
                self._validate_restored_state(loaded, cost_control=self.cost_control)
            expected = loaded.get("research_context_hash")
            if expected is not None and expected != digest(context):
                raise ValueError("调研检查点的课程目标或范围已变化,请审阅旧材料后重新调研")
            if loaded.get("points") and expected is None:
                raise ValueError("调研要点未绑定课程上下文,拒绝静默恢复")
            for url, page in loaded["pages"].items():
                if (not isinstance(url, str) or not url.strip()
                        or not isinstance(page, dict) or not isinstance(page.get("body"), str)
                        or text_hash(page["body"]) != page.get("sha256")):
                    raise ValueError("调研快照哈希不匹配,保留原文件并停止恢复")
            self.state.update(loaded)
        ticket = self.state.get("diagnostic_action")
        if ticket is not None:
            unavailable = (isinstance(ticket, dict)
                           and ticket.get("status") == "failed"
                           and ticket.get("reason_code")
                           == "research_material_diagnostic_target_unavailable"
                           and ticket.get("calls") == 0)
            if (not isinstance(ticket, dict)
                    or ticket.get("status") not in {"available", "consumed", "completed", "failed"}
                    or not isinstance(ticket.get("target_gap"), str)
                    or type(ticket.get("calls")) is not int
                    or ticket["calls"] not in (0, 1)
                    or not unavailable and (
                        ticket.get("target_url") not in self.pages
                        or ticket.get("target_excerpt_id") not in self.state["excerpts"]
                        or self.state["excerpts"][ticket["target_excerpt_id"]]["url"]
                        != ticket["target_url"]
                        or ticket.get("target_action") not in {
                            "revise_bound_point_text", "add_one_point_from_bound_excerpt"}
                        or (ticket.get("target_point_id") is not None)
                        != (ticket.get("target_action") == "revise_bound_point_text")
                        or ticket.get("status") == "completed" and ticket["calls"] != 1
                        or ticket.get("target_point_id") is not None
                        and not any(point["id"] == ticket["target_point_id"]
                                    for point in self.state["points"]))):
                raise ValueError("一次性诊断票据与缺口/来源检查点不匹配")
        research_cost.bind(self.state, self._manifest, restored=bool(loaded))
        self.state.update(version=3, research_context_hash=digest(context))
        defaults: dict[str, Any] = {
            "web_search": 0, "fetch_page": 0, "read_snapshot": 0, "repair_reads": 0,
            "rounds": {}, "round_limits": {}, "snapshot_reads": {},
            "no_progress_turns": 0, "repair_urls": [],
            "historical_usage_unknown": bool(loaded and "budget" not in loaded),
        }
        from app.core.harness_resources import resource_policy

        resources = resource_policy()
        if self.cost_control and not loaded:
            defaults["research_author_round_limit"] = 20
        elif resources is not None and not loaded:
            defaults["research_author_round_limit"] = resources["research_author_turns"]
        stored = self.state.get("budget", {})
        if not isinstance(stored, dict):
            raise ValueError("调研预算检查点损坏")
        self.budget: dict[str, Any] = {**defaults, **stored}
        for key in ("web_search", "fetch_page", "read_snapshot", "repair_reads",
                    "no_progress_turns"):
            if type(self.budget[key]) is not int or self.budget[key] < 0:
                raise ValueError("调研预算计数损坏")
        for key in ("rounds", "round_limits", "snapshot_reads"):
            values = self.budget[key]
            if (not isinstance(values, dict) or not all(
                    isinstance(name, str) and type(count) is int and count >= 0
                    for name, count in values.items())):
                raise ValueError("调研预算轮次或回读记录损坏")
        if (not isinstance(self.budget["repair_urls"], list)
                or not all(isinstance(url, str) for url in self.budget["repair_urls"])):
            raise ValueError("调研引文纠错记录损坏")
        self.state["budget"] = self.budget
        marker = self.budget.get("research_format_policy")
        if (marker is not None or "research_format_repairs" in self.budget) and (
                marker != RESEARCH_FORMAT_POLICY
                or type(self.budget.get("research_format_repairs")) is not int
                or self.budget["research_format_repairs"] not in (0, 1)):
            raise ValueError("Research格式恢复政策或持久计数无效")
        if not isinstance(self.state.get("points"), list):
            raise ValueError("调研检查点的候选要点损坏")
        if not isinstance(self.state.get("excerpts"), dict):
            raise ValueError("调研原文片段记录损坏")
        candidates = self.state.get("source_candidates", {})
        if (not isinstance(candidates, dict) or len(candidates) > 48
                or any(not isinstance(url, str) or not url.startswith(("http://", "https://"))
                       or not isinstance(summary, str) or len(summary) > 240
                       for url, summary in candidates.items())):
            raise ValueError("调研来源候选摘要损坏或超过上限")
        # All excerpts refer to immutable source strings in this restore. Avoid
        # normalizing and hashing an entire page again for every 600-char slice.
        pages = self.pages
        source_facts = {url: (len(normalized_body(body)), text_hash(body))
                        for url, body in pages.items()}
        for identifier, reference in self.state["excerpts"].items():
            if not isinstance(reference, dict):
                raise ValueError("调研原文片段定位损坏,保留检查点并停止恢复")
            url, start, end = (reference.get("url"), reference.get("start"), reference.get("end"))
            if (not isinstance(url, str) or url not in source_facts
                    or type(start) is not int or type(end) is not int
                    or not 0 <= start < end <= source_facts[url][0]
                    or reference.get("sha256") != source_facts[url][1]
                    or identifier != "excerpt-" + digest(reference)[:24]):
                raise ValueError("调研原文片段与快照不匹配,保留检查点并停止恢复")
        if strict_restore:
            identifiers: set[str] = set()
            for point in self.state["points"]:
                prepared = self._prepare_point(point)
                identifier = point.get("id")
                if (not isinstance(identifier, str)
                        or re.fullmatch(r"point-[0-9a-f]{20}", identifier) is None
                        or identifier in identifiers):
                    raise ValueError("调研检查点的要点稳定id损坏或重复")
                identifiers.add(identifier)
                if any(prepared[key] != point.get(key) for key in prepared):
                    raise ValueError("调研检查点的要点字段未规范化")
            if (len(identifiers) > 96 or sum(len(point["text"]) + len(point["quote"])
                                           for point in self.state["points"]) > 80_000):
                raise ValueError("调研检查点的要点超过上限")
        self._cost_previous = copy.deepcopy(self.state)
        candidate = self.material()
        if self.state["points"]:
            _, errors = locate_material(candidate, self.pages)
            if errors:
                raise ValueError("恢复要点引文校验失败: " + ";".join(errors[:3]))

    @staticmethod
    def _validate_restored_state(state: dict[str, Any], *, cost_control: bool = False) -> None:
        required = {"version", "pages", "points", "coverage_gaps", "excerpts",
                    "validation_errors", "phase", "research_context_hash", "budget"}
        if (not required <= state.keys() or type(state["version"]) is not int
                or state["version"] != 3):
            raise ValueError("Harness调研检查点缺少版本或必需字段")
        if (not isinstance(state["phase"], str)
                or state["phase"] not in {"collect", "diagnose", "consolidate", "repair",
                                          "review", "completed"}):
            raise ValueError("Harness调研检查点阶段无效")
        if not isinstance(state["points"], list) or not isinstance(state["excerpts"], dict):
            raise ValueError("Harness调研检查点要点或片段无效")
        for key in ("coverage_gaps", "validation_errors", "blockers", "save_errors"):
            if key in state and (not isinstance(state[key], list)
                                 or not all(isinstance(item, str) for item in state[key])):
                raise ValueError("Harness调研检查点错误或缺口记录无效")
        budget = state["budget"]
        counters = {"web_search": SEARCH_LIMIT, "fetch_page": FETCH_LIMIT,
                    "read_snapshot": SNAPSHOT_READ_LIMIT, "repair_reads": QUOTE_REPAIR_READ_LIMIT}
        budget_keys = {*counters, "rounds", "round_limits", "snapshot_reads",
                       "no_progress_turns", "repair_urls", "historical_usage_unknown"}
        if not isinstance(budget, dict) or not budget_keys <= budget.keys():
            raise ValueError("Harness调研检查点预算字段缺失")
        for key, limit in counters.items():
            if (
                type(budget[key]) is not int
                or budget[key] < 0
                or (not cost_control and budget[key] > limit)
            ):
                raise ValueError("Harness调研检查点预算计数越界")
        if (budget["historical_usage_unknown"] is not False
                or type(budget["no_progress_turns"]) is not int
                or budget["no_progress_turns"] < 0):
            raise ValueError("Harness调研检查点历史预算不明确")
        for key in ("rounds", "round_limits"):
            values = budget[key]
            author_limit = budget.get("research_author_round_limit", 16)
            if type(author_limit) is not int or author_limit not in (16, 20):
                raise ValueError("Research显式作者轮次授权无效")
            limits = {"main": author_limit, "gap1": GAP_TURN_LIMIT, "gap2": GAP_TURN_LIMIT}
            if cost_control and isinstance(state.get("review_repair"), dict):
                limits["review_repair"] = author_limit
            if (not isinstance(values, dict) or not values.keys() <= limits.keys()
                    or any(type(count) is not int
                           or count < (1 if key == "round_limits" else 0)
                           or (not cost_control and count > limits[name])
                           for name, count in values.items())):
                raise ValueError("Harness调研检查点轮次越界")
        if any(name not in budget["round_limits"] or (
                not cost_control and count > budget["round_limits"][name])
               for name, count in budget["rounds"].items()):
            raise ValueError("Harness调研检查点轮次超过已保存阶段上限")
        reads = budget["snapshot_reads"]
        if (not isinstance(reads, dict) or any(
                not isinstance(key, str) or re.fullmatch(r"[0-9a-f]{64}", key) is None
                or type(count) is not int or not 0 <= count <= 2 for key, count in reads.items())
                or sum(reads.values()) != budget["read_snapshot"]):
            raise ValueError("Harness调研检查点回读计数不一致")
        if (not isinstance(budget["repair_urls"], list)
                or any(not isinstance(url, str) or url not in state["pages"]
                       for url in budget["repair_urls"])
                or budget["fetch_page"] < len(state["pages"])):
            raise ValueError("Harness调研检查点来源与抓取预算不一致")

    @property
    def pages(self) -> dict[str, str]:
        return {url: page["body"] for url, page in self.state["pages"].items()}

    def record_review_failure(
        self, *, scope: str, input_hash: str, category: str, complete: bool,
        diagnostic: dict[str, Any] | None = None,
    ) -> None:
        if self.budget.get("research_format_policy") != RESEARCH_FORMAT_POLICY:
            return
        with self._review_lock:
            self.state["review_failure"] = {
                "scope": scope, "input_hash": input_hash,
                "category": category, "complete": complete,
                "diagnostic": copy.deepcopy(diagnostic or {}),
            }
            self.persist()

    def claim_format_repair(self, scope: str, input_hash: str) -> bool:
        from app.core.call_budget import current_harness_context
        from app.core.deadline import remaining_seconds
        from app.core.job_progress import ensure_job_active

        with self._review_lock:
            harness = current_harness_context()
            remaining = min(remaining_seconds(None),
                            harness.ledger.remaining_seconds() if harness else float("inf"))
            if research_format_admission(self.state, scope, input_hash,
                                         remaining_seconds=remaining) is not None:
                return False
            ensure_job_active()
            self.budget["research_format_repairs"] = 1
            self.budget["research_format_claim_id"] = uuid4().hex
            # The registered checkpoint CAS must succeed before a provider request.
            self.persist()
            return True

    @property
    def gaps(self) -> list[str]:
        return list(self.state.get("coverage_gaps", []))

    @property
    def blockers(self) -> list[str]:
        errors = [*self.gaps, *self.state.get("validation_errors", []),
                  *self.state.get("save_errors", [])]
        if not self.state["points"]:
            errors.insert(0, "尚无已保存且可验证的材料要点")
        return list(dict.fromkeys(errors))

    @property
    def can_research(self) -> bool:
        return self.cost_control or bool(self.budget["web_search"] < SEARCH_LIMIT
                    or self.budget["fetch_page"] < FETCH_LIMIT)

    def persist(self) -> None:
        research_cost.validate(self.state, self._cost_previous)
        if self.cost_control:
            research_material_cost.validate_review_history(self.state, self._cost_previous)
        self.state.update(fetched_count=len(self.pages),
                          updated_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                          candidate=self.material())
        if self.path:
            try:
                atomic_json(self.path, self.state)
                if self._on_checkpoint is not None:
                    self._on_checkpoint(self.path)
            except CheckpointCommitError:
                raise
            except Exception as error:
                if self._on_checkpoint is None:
                    raise
                raise CheckpointCommitError("Harness调研检查点保存或登记失败") from error
        self._cost_previous = copy.deepcopy(self.state)

    def add_page(self, url: str, body: str, *, capture: dict[str, Any] | None = None) -> None:
        if fetch_error(body):
            raise ValueError("抓取未返回可用正文")
        if url not in self.state["pages"]:
            self.state["pages"][url] = {
                "body": body, "sha256": text_hash(body),
                "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "capture": dict(capture or {"status": "unknown", "reason": "not_reported"}),
            }
            self.persist()

    def stage_limit(self, stage: str, limit: int) -> int:
        limits: dict[str, int] = self.budget["round_limits"]
        if stage == "main" and self.budget.get("research_author_round_limit") == 20:
            limit = 20
        limits.setdefault(stage, limit)
        return limits[stage] if self.cost_control else min(limit, limits[stage])

    def begin_turn(self, stage: str, turn: int) -> None:
        diagnostic = self.state.get("diagnostic_action", {})
        if self.cost_control and diagnostic.get("status") == "available":
            diagnostic["status"] = "consumed"
            diagnostic["stage"] = stage
            diagnostic["turn"] = turn
            from app.core.call_budget import current_harness_context

            context = current_harness_context()
            identity = context.identity if context is not None else None
            diagnostic["attempt_id"] = identity.attempt_id if identity is not None else None
        if not self.cost_control and stage != "main" and turn == 1:
            self.budget["no_progress_turns"] = 0
        self.budget["rounds"][stage] = turn
        self.persist()

    def saving_only(self, stage: str, limit: int) -> bool:
        if self.cost_control:
            return False
        turn = self.budget["rounds"].get(stage, 0)
        return bool(turn >= max(1, limit - 2))

    @property
    def diagnosing(self) -> bool:
        # Prefer saving read pages, but an irrelevant page must not hide a known
        # unfetched candidate that could repair the source deficit within existing quotas.
        saved_urls = {source["url"] for source in self.material()["sources"]}
        unfetched = set(self.state.get("source_candidates", {})) - set(self.pages)
        needs_new_source = len(saved_urls) < 6 and (
            not (set(self.pages) - saved_urls) or bool(unfetched))
        # A source/evidence gap cannot be repaired by repeatedly rereading a
        # missing tail. Keep the existing search/fetch quotas available to switch source.
        needs_new_source = needs_new_source or bool(
            self.gaps and self.budget.get("last_snapshot_read", {}).get("needs_other_source"))
        ticket = self.state.get("diagnostic_action", {})
        if self.cost_control:
            return ticket.get("status") in {"available", "consumed"}
        return (bool(self.pages) and self.budget["no_progress_turns"] >= 2
                and not needs_new_source)

    def remember_search(self, result: str) -> None:
        candidates = dict(self.state.get("source_candidates", {}))
        for line in result.splitlines():
            for url in re.findall(r"https?://[^\s<>\]\"')]+", line):
                if url not in candidates and len(candidates) < 48:
                    candidates[url] = line[:240]
        self.state["source_candidates"] = candidates
        self.persist()

    def progress_fingerprint(self) -> str:
        if self.cost_control:
            return research_cost.fingerprint(self.state)
        targets = set(re.findall(r"point-[0-9a-f]{20}",
                                 " ".join(self.state.get("validation_errors", []))))
        if targets:
            return digest([{key: point[key] for key in ("id", "text", "url", "quote")}
                           for point in self.state["points"] if point["id"] in targets])
        return digest(self.material())

    def tool_names(self, stage: str, limit: int) -> set[str]:
        if self.repair_authority is not None:
            return {"read_snapshot", "save_material_points"}
        if self.cost_control:
            if self.state.get("diagnostic_action", {}).get("status") in {
                    "available", "consumed"}:
                return {"save_material_points"}
            return {"web_search", "fetch_page", "read_snapshot", "save_material_points"}
        names = {"save_material_points"}
        if not self.saving_only(stage, limit):
            search_limit = (MAIN_SEARCH_LIMIT if stage == "main" else
                            GAP1_SEARCH_LIMIT if stage == "gap1" else SEARCH_LIMIT)
            fetch_limit = (MAIN_FETCH_LIMIT if stage == "main" else
                           GAP1_FETCH_LIMIT if stage == "gap1" else FETCH_LIMIT)
            if (not self.diagnosing and self.budget["web_search"] < search_limit
                    and (stage != "main" or self.budget["rounds"].get(stage, 0) < 8)):
                names.add("web_search")
            if not self.diagnosing and self.budget["fetch_page"] < fetch_limit:
                names.add("fetch_page")
            if self.budget["read_snapshot"] < SNAPSHOT_READ_LIMIT:
                names.add("read_snapshot")
        if self.budget["repair_urls"] and self.budget["repair_reads"] < QUOTE_REPAIR_READ_LIMIT:
            names.add("read_snapshot")
        return names

    def claim_tool(self, name: str, args: dict[str, Any], *, saving_only: bool,
                   stage: str = "main") -> str | None:
        diagnostic = self.state.get("diagnostic_action", {})
        if self.cost_control and diagnostic.get("status") in {"available", "consumed"}:
            points = args.get("points")
            excerpt_id = points[0].get("excerpt_id") if (
                isinstance(points, list) and len(points) == 1
                and isinstance(points[0], dict)) else None
            excerpt = self.state.get("excerpts", {}).get(excerpt_id, {})
            bound_url = points[0].get("url") if (
                isinstance(points, list) and len(points) == 1
                and isinstance(points[0], dict)) else None
            existing_point: dict[str, Any] = next((point for point in self.state["points"]
                                   if isinstance(points, list) and len(points) == 1
                                   and isinstance(points[0], dict)
                                   and point["id"] == points[0].get("id")), {})
            point_url = bound_url or excerpt.get("url") or existing_point.get("url")
            if (diagnostic.get("status") != "consumed" or name != "save_material_points"
                    or diagnostic.get("calls", 0) >= 1
                    or not isinstance(points, list) or len(points) != 1
                    or args.get("remove_ids", [])
                    or not isinstance(points[0], dict)
                    or point_url != diagnostic.get("target_url")):
                return ("本次持久化诊断只允许一次 save_material_points 调用，"
                        "且只能提交授权原文中的一个要点")
            if (diagnostic.get("target_point_id")
                    and points[0].get("id") != diagnostic["target_point_id"]):
                return "本次诊断只可修正票据绑定的要点"
            if diagnostic.get("target_point_id") and set(points[0]) != {"id", "text"}:
                return "本次诊断只可修改绑定要点的文字，并沿用票据中核对过的原文证据"
            if (not diagnostic.get("target_point_id")
                    and (points[0].get("id") is not None
                         or excerpt_id != diagnostic.get("target_excerpt_id"))):
                return "本次诊断只可依据票据绑定的原文片段新增一个要点"
            diagnostic["calls"] = 1
            self.persist()
        if self.repair_authority is not None and (
                name not in {"read_snapshot", "save_material_points"}
                or name == "read_snapshot" and args.get("url") not in self.pages):
            return "本次修订仅可读取已保存快照并修正具名finding;没有外搜或新增抓取权限"
        if self.cost_control:
            if name in {"web_search", "fetch_page"}:
                if name == "fetch_page" and args.get("url") in self.pages:
                    return self.claim_tool("read_snapshot", {"url": args["url"], "length": 8000},
                                           saving_only=saving_only, stage=stage)
                self.budget[name] += 1
            elif name == "read_snapshot":
                url = str(args.get("url", ""))
                body = normalized_body(self.pages.get(url, ""))
                offset, end, _ = snapshot_window(
                    body,
                    int(args.get("offset") or 0),
                    int(args.get("length") or 4000),
                    args.get("query"),
                )
                key = digest([url, offset, end])
                repeated = self.budget["snapshot_reads"].get(key, 0)
                if repeated >= 2:
                    # A resumed author no longer has the original tool reply;
                    # the prompt's recent excerpts may also exclude this range.
                    # Return only already registered evidence, without a new
                    # read, counter change, or claim of progress.
                    saved = [
                        {"excerpt_id": identifier, "text": body[ref["start"]:ref["end"]]}
                        for identifier, ref in self.state["excerpts"].items()
                        if ref["url"] == url and offset <= ref["start"] < ref["end"] <= end
                    ]
                    return ("该快照范围已读取两次;以下仅回传该范围已保存摘录,不算新读取或进展。"
                            "可用其excerpt_id保存适用要点;无适用证据则换范围或来源。"
                            + json.dumps({"reusable_excerpts": saved}, ensure_ascii=False))
                self.budget["read_snapshot"] += 1
                self.budget["snapshot_reads"][key] = repeated + 1
            else:
                return None
            self.persist()
            return None
        if name in ("web_search", "fetch_page"):
            if name == "fetch_page" and args.get("url") in self.pages:
                return None
            if name == "web_search":
                limit = (MAIN_SEARCH_LIMIT if stage == "main" else
                         GAP1_SEARCH_LIMIT if stage == "gap1" else SEARCH_LIMIT)
            else:
                limit = (MAIN_FETCH_LIMIT if stage == "main" else
                         GAP1_FETCH_LIMIT if stage == "gap1" else FETCH_LIMIT)
            if self.budget[name] >= limit:
                if stage == "main" and limit < (SEARCH_LIMIT if name == "web_search"
                                                  else FETCH_LIMIT):
                    return ("主调研搜索额度已用完;保留额度仅供覆盖缺口补挖"
                            if name == "web_search" else
                            "主调研抓取额度已用完;保留额度仅供覆盖缺口补挖")
                if stage == "gap1" and limit < (SEARCH_LIMIT if name == "web_search"
                                                 else FETCH_LIMIT):
                    return ("本轮补挖额度已用完;保留额度供最后一轮补挖"
                            if name == "web_search" else
                            "本轮补挖额度已用完;保留额度供最后一轮补挖")
                return "搜索预算已用完" if name == "web_search" else "新抓取预算已用完"
            self.budget[name] += 1
        elif name == "read_snapshot":
            url = str(args.get("url", ""))
            try:
                offset, end, _ = snapshot_window(
                    normalized_body(self.pages.get(url, "")),
                    int(args.get("offset") or 0), int(args.get("length") or 4000),
                    args.get("query"))
                key = digest([url, offset, end])
            except (TypeError, ValueError, OverflowError):
                key = digest(args)
            repeated = self.budget["snapshot_reads"].get(key, 0)
            if (not saving_only and self.budget["read_snapshot"] < SNAPSHOT_READ_LIMIT
                    and repeated < 2):
                self.budget["read_snapshot"] += 1
                self.budget["snapshot_reads"][key] = repeated + 1
            elif (url in self.budget["repair_urls"]
                  and self.budget["repair_reads"] < QUOTE_REPAIR_READ_LIMIT):
                self.budget["repair_reads"] += 1
            else:
                return ("该范围已回读或回读额度用完;核对引文可用已返回excerpt_id,"
                        "补缺口请定位其他关键词/范围或换来源;纠错回读仅限程序标出的来源")
        else:
            return None
        self.persist()
        return None

    def read_excerpts(
        self, url: str, offset: int = 0, length: int = 4000, query: str | None = None,
    ) -> str:
        if url not in self.pages:
            raise ValueError("快照中没有该URL,只能读取已抓取来源")
        body = normalized_body(self.pages[url])
        offset, end, matches = snapshot_window(body, offset, length, query)
        found = query is None or bool(matches)
        eof = offset >= len(body) or (found and end >= len(body))
        capture = self.state["pages"][url].get("capture", {
            "status": "unknown", "reason": "legacy_snapshot_completeness_unknown"})
        key = digest([url, offset, end])
        previous = self.budget.get("last_snapshot_read", {})
        repeated = (self.budget["snapshot_reads"].get(key, 0) > 1
                    or previous.get("range_hash") == key)
        needs_other_source = not found or (eof and (repeated or capture["status"] != "complete"))
        instruction = ("选择支撑要点的excerpt_id保存;程序取原文,无需抄quote。"
                       "片段只证明原文存在,语义仍待审。")
        if not found:
            instruction += "该关键词在剩余快照中不存在;请换关键词或来源,重复读取不会补出缺失原文。"
        elif eof:
            instruction += "已到已保存快照末尾,不等于整篇原文已完整采集;缺证时换关键词或来源。"
        else:
            instruction += f"还有正文,可从offset={end}继续或用query定位关键词。"
        if repeated:
            instruction += "本范围已返回过,没有新增原文;核对可复用已有摘录,补缺口请换范围或来源。"
        self.budget["last_snapshot_read"] = {
            "url": url, "offset": offset, "end": end, "total": len(body),
            "query": query, "range_hash": key, "repeated": repeated,
            "needs_other_source": needs_other_source, "instruction": instruction,
        }
        excerpts = []
        cursor = offset
        while cursor < end:
            stop = min(cursor + 600, end)
            if stop < end:
                boundary = body.rfind(" ", cursor + 300, stop)
                if boundary >= 0:
                    stop = boundary
            start = cursor + len(body[cursor:stop]) - len(body[cursor:stop].lstrip())
            finish = stop - len(body[cursor:stop]) + len(body[cursor:stop].rstrip())
            if finish > start:
                reference = {"url": url, "sha256": text_hash(self.pages[url]),
                             "start": start, "end": finish}
                identifier = "excerpt-" + digest(reference)[:24]
                self.state["excerpts"][identifier] = reference
                excerpts.append({"excerpt_id": identifier, "text": body[start:finish]})
            cursor = stop
            while cursor < end and body[cursor].isspace():
                cursor += 1
        self.persist()
        return f"[快照 {url}]\n" + json.dumps({
            "url": url, "offset": offset, "end": end, "total": len(body),
            "next_offset": end if found and not eof else None, "snapshot_eof": eof,
            "capture": capture, "query": query, "match_offsets": matches,
            "query_found": bool(matches) if query is not None else None,
            "already_read": repeated, "excerpts": excerpts, "instruction": instruction,
        }, ensure_ascii=False)

    def _prepare_point(self, item: Any, *, reuse_existing: bool = False) -> dict[str, Any]:
        if not isinstance(item, dict):
            raise ValueError("要点必须是对象")
        if "id" in item and (not isinstance(item["id"], str) or not item["id"]):
            raise ValueError("id必须是进度points中的稳定字符串id;新增不传id")
        point = dict(item)
        if reuse_existing and item.get("id"):
            previous = next((entry for entry in self.state["points"]
                             if entry["id"] == item["id"]), None)
            if previous is None:
                raise ValueError("修改必须使用进度points里已保存的id;新增不传id")
            if "text" not in item:
                raise ValueError("修改请提交id/text;只改文字时不用重填heading/url/quote")
            # Revalidate the saved evidence before using it as defaults. Explicit
            # replacements below must still pass the normal quote/snapshot checks.
            point = {**self._prepare_point(previous), **item}
            if ("url" in item and item["url"] != previous["url"]
                    and "quote" not in item and "excerpt_id" not in item):
                raise ValueError("更换来源必须同时提交新quote,或使用新的已读excerpt_id")
        if "excerpt_id" in item and (not isinstance(item["excerpt_id"], str)
                                     or not item["excerpt_id"]):
            raise ValueError("excerpt_id必须是已读取片段的字符串编号")
        if item.get("excerpt_id"):
            reference = self.state["excerpts"].get(item["excerpt_id"])
            if not isinstance(reference, dict):
                raise ValueError("excerpt_id未实际读取,请使用回读结果里的编号")
            url = reference["url"]
            if (url not in self.pages or text_hash(self.pages[url]) != reference["sha256"]):
                raise ValueError("原文片段对应的快照已变化,请重新回读")
            quote = normalized_body(self.pages[url])[reference["start"]:reference["end"]]
            if item.get("url", url) != url or item.get("quote", quote) != quote:
                raise ValueError("excerpt_id与提交的url/quote冲突,只需提交片段编号")
            point.update(url=url, quote=quote)
        result: dict[str, Any] = {}
        for name, limit in (("heading", 200), ("text", 2000),
                            ("url", 2000), ("quote", 4000)):
            value = point.get(name)
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError(f"{name}必须是非空文本且不超过{limit}字符")
            result[name] = value.strip()
        if result["url"] not in self.pages:
            raise ValueError(f"来源尚未成功抓取:{result['url']}")
        quote = normalized_body(result["quote"])
        if len(quote) < 12 or quote not in normalized_body(self.pages[result["url"]]):
            raise ValueError("quote 不在实际抓取正文中或不足12字符;请回读并选择excerpt_id")
        return result

    def record_turn(self, before: str) -> None:
        if self.cost_control:
            research_material_cost.record_turn(self, before)
            return
        self.budget["no_progress_turns"] = (
            self.budget["no_progress_turns"] + 1 if before == self.progress_fingerprint() else 0
        )
        self.persist()

    def material(self, points: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        selected = self.state["points"] if points is None else points
        sources: list[dict[str, Any]] = []
        identifiers: dict[str, int] = {}
        groups: dict[str, list[dict[str, Any]]] = {}
        for point in selected:
            url = point["url"]
            if url not in identifiers:
                identifiers[url] = len(sources) + 1
                body = self.pages.get(url, "")
                heading = re.match(r"^\[([^|\]]+)\|", body)
                sources.append({"id": identifiers[url], "url": url,
                                "title": heading.group(1).strip() if heading else url})
            groups.setdefault(point["heading"], []).append({
                "text": point["text"], "quote": point["quote"],
                "source_id": identifiers[url],
            })
        material: dict[str, Any] = {
                    "topic": self.topic, "subtopic": self.subtopic, "sources": sources,
                    "groups": [{"heading": heading, "points": items}
                               for heading, items in groups.items()]}
        research_material_cost.decorate(self, material, selected)
        repair = self.state.get("coverage_format_repair")
        key = digest({"groups": material["groups"], "sources": sources,
                      "context_hash": digest(self.context)})
        if isinstance(repair, dict) and repair.get("input_hash") == key:
            material["research_coverage_format_repair"] = copy.deepcopy(repair)
        return material

    def save_points(self, args: dict[str, Any]) -> dict[str, Any]:
        incoming = args.get("points", [])
        removed = args.get("remove_ids", [])
        if (not isinstance(incoming, list) or len(incoming) > 12
                or not isinstance(removed, list) or len(removed) > 12
                or not all(isinstance(identifier, str) for identifier in removed)
                or not (incoming or removed)):
            raise ValueError("每批保存/删除最多12条要点,points/remove_ids 至少一项非空")
        if self.repair_authority is not None:
            allowed = set(self.repair_authority["editable_point_ids"])
            # Newly saved repair points remain part of this same repair Work.
            original = set(self.repair_authority["original_point_ids"])
            allowed.update(p["id"] for p in self.state["points"] if p["id"] not in original)
            if set(removed) - allowed or any(
                    not isinstance(item, dict) or item.get("id") is not None
                    and item["id"] not in allowed for item in incoming):
                raise ValueError("仅可局部修改本次独立finding绑定的稳定point ID")
            if any(not item.get("id") and item.get("heading") not in
                   self.repair_authority["editable_headings"] for item in incoming):
                raise ValueError("新增要点仅可补齐本次finding对应的材料组")
        current = copy.deepcopy(self.state["points"])
        known = {point["id"] for point in current}
        if set(removed) - known:
            raise ValueError("remove_ids含未知要点;只能使用points中的稳定id,不能用g1p1等位置编号")
        current = [point for point in current if point["id"] not in removed]
        saved = []
        accepted = []
        rejected: list[dict[str, Any]] = []
        transactional = bool(removed) or any(isinstance(item, dict) and item.get("id")
                                           for item in incoming)
        for position, item in enumerate(incoming, 1):
            try:
                point = self._prepare_point(item, reuse_existing=True)
                fingerprint = "point-" + digest({key: point[key] for key in (
                    "text", "url", "quote",
                )})[:20]
                identifier = item.get("id") or fingerprint
                if item.get("id") and identifier not in known:
                    raise ValueError("修改必须使用进度points里已保存的 id;新增不传id")
                if identifier in removed:
                    raise ValueError("同一要点不能同时修改和删除")
                duplicate = next((entry for entry in current if all(
                    entry[key] == point[key] for key in ("text", "url", "quote")
                ) and entry["id"] != identifier), None)
                if duplicate and item.get("id"):
                    raise ValueError("修改会与已有要点重复,请使用稳定id删除重复项")
                if duplicate:
                    identifier = duplicate["id"]
                else:
                    point["id"] = identifier
                    existing = next((index for index, entry in enumerate(current)
                                     if entry["id"] == identifier), None)
                    if existing is None:
                        current.append(point)
                    else:
                        current[existing] = point
                saved.append(identifier)
                accepted.append({"index": position, "id": identifier,
                                 "evidence_reused": bool(item.get("id") and not any(
                                     key in item for key in ("excerpt_id", "url", "quote")))})
            except (ValueError, TypeError, KeyError) as exc:
                submitted = item if isinstance(item, dict) else {}
                previous: dict[str, Any] = next((entry for entry in self.state["points"]
                                                if entry["id"] == submitted.get("id")), {})
                url = submitted.get("url")
                if not isinstance(url, str):
                    url = previous.get("url")
                rejected.append({"index": position,
                                 "id": submitted.get("id"), "url": url,
                                 "submitted_excerpt_id": submitted.get("excerpt_id"),
                                 "available_excerpt_ids": [identifier for identifier, ref in
                                     self.state["excerpts"].items() if ref["url"] == url][-3:],
                                 "reason": str(exc),
                                 "next_action": "仅修正本条;新增不传id,修改用points稳定id;"
                                 "仅改文字用id/text沿用原证据,换证据回读后选有效excerpt_id"})
        if transactional and rejected:
            current = copy.deepcopy(self.state["points"])
            saved, accepted, removed = [], [], []
            instruction = ("本批修改/删除已全部回滚,0条保存;未列入rejected的条目也未保存。"
                           "修正rejected中的错误后,必须重新提交本批全部points和remove_ids;"
                           "不要只重交错误项,不要将本批其他修改视为已生效。"
                           "仅改文字的条目用id/text沿用原证据;"
                           "确需换证据才定向回读原来源后选有效excerpt_id。")
            for failure in rejected:
                failure["next_action"] = instruction
        else:
            instruction = ("只有saved_ids/removed_ids列出的本次修改已生效;"
                           "仍须处理rejected和validation_errors,不能据要点总数宣称完成。")
        if len(current) > 96:
            raise ValueError("候选要点超过96条,请合并或删除重复内容")
        if sum(len(point["text"]) + len(point["quote"]) for point in current) > 80_000:
            raise ValueError("候选要点文本超过80000字符,请精简要点与引文后保存")
        self.state["points"] = current
        self._save_feedback(rejected)
        if transactional and rejected:
            self.state["save_errors"].insert(0, instruction)
        self.persist()
        return {"ok": not rejected, "batch_saved": bool(saved or removed),
                "transactional": transactional, "accepted": accepted, "rejected": rejected,
                "saved_ids": saved, "removed_ids": removed,
                "instruction": instruction,
                "points": len(current), "sources": len(self.material()["sources"]),
                "quote_status": "rejected" if rejected else "matched",
                "semantic_review": "unreviewed"}

    def _save_feedback(self, rejected: list[dict[str, Any]]) -> None:
        self.budget["repair_urls"] = list(dict.fromkeys(
            failure["url"] for failure in rejected if isinstance(failure["url"], str)
            and failure["url"] in self.pages
            and ("quote" in failure["reason"] or "excerpt" in failure["reason"])
        ))
        self.state["save_failures"] = rejected
        self.state["save_errors"] = [f"提交第{failure['index']}条"
                                     f"({failure['id'] or '新增'}):{failure['reason']}"
                                     for failure in rejected]

    def import_material(self, material: dict[str, Any]) -> None:
        sources = {source["id"]: source["url"] for source in material.get("sources", [])}
        incoming = []
        for group in material.get("groups", []):
            for point in group.get("points", []):
                incoming.append({"heading": group.get("heading", "材料"),
                                 "text": point.get("text"), "quote": point.get("quote"),
                                 "url": sources.get(point.get("source_id"))})
        rejected: list[dict[str, Any]] = []
        for start in range(0, len(incoming), 12):
            result = self.save_points({"points": incoming[start:start + 12]})
            rejected.extend({**failure, "index": start + failure["index"]}
                            for failure in result["rejected"])
        if rejected:
            self._save_feedback(rejected)
            self.persist()
            raise ValueError(";".join(self.state["save_errors"]))

    def feedback(self, errors: list[str], *, coverage: bool = False) -> None:
        self.state["validation_errors"] = list(errors)
        if coverage:
            self.state["coverage_gaps"] = [error for error in errors
                                           if error.startswith(("材料覆盖缺口:", "来源只有 ",
                                                                "要点只有 "))]
        self.persist()

    def next_action(self) -> str:
        if self.repair_authority is not None:
            return ("仅修订授权的独立findings;使用现有原文/摘录,明确教学推导和来源事实的边界;"
                    "不伪造学习者作答或先修验证;保存后完整覆盖审查和独立原文复审。"
                    + json.dumps(self.state.get("validation_errors", []), ensure_ascii=False))
        if self.state.get("save_failures"):
            return str(self.state["save_failures"][0]["next_action"])
        if any("材料证据不支持:" in error for error in self.state.get("validation_errors", [])):
            return ("按validation_errors中的稳定point ID和原因局部收窄/补证,"
                    "仅收窄文字用id/text沿用原证据,需要补证才回读并换摘录;"
                    "保留有效项及必需目标,重审后才能完成")
        sources = {source["url"] for source in self.material()["sources"]}
        reading = self.budget.get("last_snapshot_read", {})
        if self.gaps and reading.get("needs_other_source"):
            if self.cost_control:
                return (str(reading["instruction"])
                        + "先检查source_gap_excerpts里的已读excerpt_id,"
                        "为尚无要点的来源保存适用证据;"
                        "没有适用片段则换范围或实际检索新来源,所有消费仍须统一准入。")
            return (str(reading["instruction"])
                    + "在现有搜索/抓取额度内补证;额度不足则保留具体缺口停止。")
        if len(sources) < 6:
            return ("来源不足:优先回读尚无要点的已抓来源并保存;仍不足时从source_candidates选择"
                    "适用未抓来源或搜索。重复回读/保存同一URL不会增加来源;不要猜测URL。"
                    "冻结来源拒绝时使用当前提供的来源,预算不足则保留精确缺口停止")
        if self.cost_control and self.gaps:
            return ("修正具名coverage_gaps/validation_errors,保留不可删减目标;"
                    "复用已有有效证据,确需新证据时读取实际来源并保存,随后独立重审")
        if self.gaps:
            return "按coverage_gaps逐项补证,证据有但表述不符时局部修正;不得减去必需目标"
        return "将已读片段保存为有依据的要点;不足时读取相关未保存来源"

    def prompt_state(self, remaining: int) -> str:
        sources = {source["url"] for source in self.material()["sources"]}
        recent = []
        for identifier, reference in list(self.state["excerpts"].items())[-16:]:
            url = reference["url"]
            recent.append({"excerpt_id": identifier, "url": url,
                           "text": normalized_body(self.pages[url])[
                               reference["start"]:reference["end"]]})
        if self.cost_control:
            # Recovery must expose usable evidence before the next action. A
            # rejected repeat is still no progress, and cannot buy an extra turn
            # merely to recover IDs that fell out of recent_excerpts.
            source_gap_excerpts: list[dict[str, Any]] = []
            for url, page in self.pages.items():
                if url in sources:
                    continue
                body = normalized_body(page)
                references = [(identifier, ref) for identifier, ref in self.state[
                    "excerpts"].items() if ref["url"] == url][:8]
                source_gap_excerpts.extend(
                    {"excerpt_id": identifier, "url": url,
                     "text": body[ref["start"]:ref["end"]]}
                    for identifier, ref in references
                )
                if len(source_gap_excerpts) >= 16:
                    break
            ticket = self.state.get("diagnostic_action", {})
            diagnostic_evidence = None
            if ticket.get("status") in {"available", "consumed"}:
                ref = self.state["excerpts"][ticket["target_excerpt_id"]]
                body = normalized_body(self.pages[ticket["target_url"]])
                diagnostic_evidence = {
                    "gap": ticket["target_gap"],
                    "action": ticket["target_action"],
                    "point_id": ticket.get("target_point_id"),
                    "excerpt_id": ticket["target_excerpt_id"],
                    "url": ticket["target_url"],
                    "sha256": ref["sha256"],
                    "text": body[ref["start"]:ref["end"]],
                }
            return "程序保存的调研进度(统一成本账户准入,基础份额不是硬上限):\n" + json.dumps(
                {
                    "phase": self.state["phase"],
                    "used_author_turns": sum(self.budget["rounds"].values()),
                    "soft_base_author_turns": 20,
                    "counters": self.budget,
                    "continuation": research_material_cost.author_decision(self),
                    "review_repair": self.repair_authority,
                    "diagnostic_action": self.state.get("diagnostic_action"),
                    "diagnostic_evidence": diagnostic_evidence,
                    "diagnostic_instruction": (
                        "仅可针对诊断票据中的target_gap和target_url，"
                        "使用target_excerpt_id提交一个要点；这是唯一一次诊断工具调用。"
                        "若不能据该证据修复该缺口，停止并保留状态。"
                        if self.state.get("diagnostic_action", {}).get("status")
                        in {"available", "consumed"} else None),
                    "delivery_rule": "新增保存实际excerpt_id;修改沿用稳定point-id。"
                    "保持既定目标;完整独立反馈可首修,同反馈的修订和重审共享原工作;"
                    "跨软份额按证据进展续行,连续两次动作无有效产物/证据变化停止。"
                    "单次抓取/回读/保存边界与Gate继续有效,不得用材料数量代替独立审查。",
                    "next_action": self.next_action(),
                    "structure_deficits": {
                        "points_missing": max(0, 24 - len(self.state["points"])),
                        "sources_missing": max(0, 6 - len(sources)),
                        "warning": "数量只是结构下限,禁止重复拆句凑数;覆盖与语义仍须独立审查",
                    },
                    "constraints": self.context,
                    "points": self.state["points"],
                    "recent_excerpts": recent,
                    "source_gap_excerpts": source_gap_excerpts[:16],
                    "sources": [
                        {
                            "url": url,
                            "characters": len(normalized_body(body)),
                            "capture": self.state["pages"][url].get(
                                "capture", {"status": "unknown"}
                            ),
                            "has_saved_points": url in sources,
                        }
                        for url, body in self.pages.items()
                    ],
                    "source_candidates": self.state.get("source_candidates", {}),
                    "coverage_gaps": self.gaps,
                    "validation_errors": self.state.get("validation_errors", []),
                    "save_errors": self.state.get("save_errors", []),
                    "save_failures": self.state.get("save_failures", []),
                },
                ensure_ascii=False,
            )
        return "程序保存的调研进度(原文命中不等于语义审查通过):\n" + json.dumps({
            "phase": self.state["phase"], "remaining_turns": remaining,
            "budget": {key: value for key, value in self.budget.items()
                       if key != "snapshot_reads"},
            "limits": {"web_search": SEARCH_LIMIT, "new_fetch_attempts": FETCH_LIMIT,
                       "read_snapshot": SNAPSHOT_READ_LIMIT,
                       "quote_repair_reads": QUOTE_REPAIR_READ_LIMIT},
            "delivery_rule": "新增用recent_excerpts里的excerpt_id保存;不要重抄quote。"
            "已有要点仅改文字时只提交id/text,程序沿用原heading/url/quote并重新语义审查;"
            "显式换证据仍严格校验,错误摘录不会自动回退。"
            "连续两轮未保存时暂停外搜,先保存已读片段,来源不足可定向回读未保存来源。"
            "最后三轮仅保存与定向引文纠错;撤掉的工具不要重试。"
            "纠错回读只允许repair_urls内的来源,预算跨补挖和恢复共享。"
            "预算耗尽不是材料充分的证明,不得宣称通过;门禁不过会保存草稿和缺口后停止。",
            "next_action": self.next_action(),
            "structure_deficits": {"points_missing": max(0, 24 - len(self.state["points"])),
                                   "sources_missing": max(0, 6 - len(sources)),
                                   "warning": "数量只是结构下限,禁止重复拆句凑数;"
                                   "覆盖、语义与课件质量仍须独立审查"},
            "constraints": self.context, "points": self.state["points"],
            "recent_excerpts": recent,
            "sources": [{"url": url, "characters": len(normalized_body(body)),
                         "capture": self.state["pages"][url].get("capture", {
                             "status": "unknown",
                             "reason": "legacy_snapshot_completeness_unknown"}),
                         "has_saved_points": url in sources}
                        for url, body in self.pages.items()],
            "source_candidates": [{"url": url, "summary": summary,
                                   "fetched": url in self.pages}
                                  for url, summary in self.state.get(
                                      "source_candidates", {}).items()],
            "coverage_gaps": self.gaps,
            "validation_errors": self.state.get("validation_errors", []),
            "save_errors": self.state.get("save_errors", []),
            "save_failures": self.state.get("save_failures", []),
        }, ensure_ascii=False)

    def interrupt(self, reason: str, *, failure: dict[str, Any] | None = None
                  ) -> ResearchInterrupted:
        self.state["failure"] = failure or {"type": "budget_exhausted"}
        if not self.blockers:
            self.state["validation_errors"] = [f"材料门禁未取得通过结论:{reason}"]
        self.state.update(material_status="draft", blockers=self.blockers)
        self.persist()
        draft_path = None
        if self.path:
            draft = self.path.with_name(self.path.name.replace(".checkpoint.json", ".draft.json"))
            atomic_json(draft, {**self.state, "state": "draft"})
            draft_path = str(draft)
        return ResearchInterrupted(reason, gaps=self.gaps, draft_path=draft_path,
                                   failure_type=self.state["failure"]["type"],
                                   blockers=self.blockers)

    def insufficient(self, reason: str) -> ResearchInterrupted:
        return self.interrupt(reason, failure={"type": "material_insufficient",
                                               "cause": "budget_exhausted"})
