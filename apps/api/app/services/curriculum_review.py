"""System-research-only issue identity, dependency context and observed progress."""
from __future__ import annotations

from typing import Any

from app.core.harness_resources import review_progress
from app.core.trace import digest
from app.schemas.outline_harness import CurriculumReviewFinding

VERSION = "curriculum-concrete-issues-v2"


def findings_for(item: dict[str, Any]) -> list[dict[str, Any]]:
    if item["verdict"] == "supported":
        if item.get("findings"):
            raise ValueError("supported检查不得携带未解决问题")
        return []
    if not item.get("findings"):
        raise ValueError("非supported检查须给出具体断言/字段/缺陷/证据/修复动作")
    result = []
    for raw in item["findings"]:
        finding = CurriculumReviewFinding.model_validate(raw).model_dump(mode="json")
        # The assertion text and reviewer reason are audit data, not issue identities.
        anchor = {key: finding[key] for key in (
            "issue_key", "field", "defect", "evidence_target", "repair_action", "repair_target")}
        identifier = "issue-" + digest({"check_id": item["id"], **anchor})[:24]
        result.append({"issue_id": identifier, "check_id": item["id"], **finding,
                       "severity": 3 if item["verdict"] == "unsupported" else 1})
    if len({i["issue_id"] for i in result}) != len(result):
        raise ValueError("同检查出现重复具体问题")
    return result


def append_progress(history: list[dict[str, Any]], candidate_hash: str,
                    items: list[dict[str, Any]]) -> dict[str, Any]:
    findings = [finding for item in items for finding in findings_for(item)]
    issues = {f["issue_id"]: f["severity"] for f in findings}
    previous = history[-1] if history else None
    delta: dict[str, Any] = (
        review_progress(previous["issues"], issues, history=history) if previous else
             {"progress": False, "resolved": [], "persisted": [], "introduced": list(issues),
              "recurring": [], "regressed": [], "improved": [], "net_improvement": 0})
    changed = previous is None or previous["candidate_hash"] != candidate_hash
    progressing = bool(changed and delta["progress"])
    record = {"version": VERSION, "candidate_hash": candidate_hash, "issues": issues,
        "findings": findings, "resolved": delta["resolved"], "persisted": delta["persisted"],
        "newly_detected": sorted(set(delta["introduced"]) - set(delta["recurring"])),
        "recurred": delta["recurring"], "regressed": delta["regressed"],
        "net_improvement": delta["net_improvement"], "candidate_changed": changed,
        "progress": progressing,
        "no_progress": (0 if previous is None or progressing else previous["no_progress"] + 1),
        "attribution": "新发现不自动归因为作者新引入；以具体断言和证据核对"}
    history.append(record)
    return record


def no_progress_count(state: dict[str, Any]) -> int:
    history = state.get("issue_progress", [])
    return int(history[-1]["no_progress"] if history else state.get("no_progress", 0))


def entry_claims(state: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for entry in state["report"]["entries"]:
        evidence = []
        for eid in entry["excerpt_ids"]:
            source = state["excerpts"][eid]
            body = state["pages"][source["url"]]["body"]
            evidence.append({"excerpt_id": eid, **source,
                "quote": body[source["start"]:source["end"]],
                "text": body[max(0, source["start"] - 200):source["end"] + 200]})
        result.append({"id": "entry:" + entry["id"], "entry": entry, "evidence": evidence})
    return result


def compatible(cached: dict[str, Any], claim: dict[str, Any]) -> bool:
    return (cached.get("claim_hash") == digest(claim)
            and cached.get("response_valid") is True and cached.get("rules_version") == VERSION)


def review_claims(state: dict[str, Any], intent: dict[str, Any],
                  requirements: dict[str, str]) -> list[dict[str, Any]]:
    leaves = entry_claims(state)
    report = state["report"]

    def dependencies(selected: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{**c, "compatible_review": state["review_cache"][c["id"]]["result"]
                 if compatible(state["review_cache"].get(c["id"], {}), c) else None,
                 "claim_hash": digest(c)} for c in selected]

    aggregate: list[dict[str, Any]] = [{"id": key, "requirement": description,
        "entries": [e for e in report["entries"] if key in e["requirement_ids"]],
        "entry_evidence": dependencies([c for c in leaves
                                       if key in c["entry"]["requirement_ids"]])}
        for key, description in requirements.items()]
    aggregate.append({"id": "report:completeness", "intent": intent, "report": report,
                      "entry_evidence": dependencies(leaves)})
    return [*leaves, *aggregate]


def replay_legacy(reviews: list[dict[str, Any]],
                  annotations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Recalculate sealed observations, never invent new quality verdicts."""
    if len(reviews) != len(annotations):
        raise ValueError("历史审查标注数量不匹配")
    history: list[dict[str, Any]] = []
    for review, annotation in zip(reviews, annotations, strict=True):
        if annotation["candidate_hash"] != review["candidate_hash"]:
            raise ValueError("历史审查候选身份不匹配")
        items = annotation["items"]
        if (len({i["id"] for i in items}) != len(items)
                or {i["id"] for i in items} != set(review["issues"])):
            raise ValueError("历史标注不得漏掉或增加失败检查")
        if any((3 if i["verdict"] == "unsupported" else 1) != review["issues"][i["id"]]
               for i in items):
            raise ValueError("历史标注不得改变质量/严重程度")
        append_progress(history, review["candidate_hash"], items)
    return history
