import copy
import hashlib
import json
from datetime import date
from typing import Any

from app.knowledge_fields import FACTUAL_FIELDS, FIELDS_VERSION, GROUPS
from app.schemas import EvidenceInput, Knowledge
from app.source_policy import host_for_url, source_eligible, tier_for_url


def normalize(value: str) -> str:
    return "".join(char.casefold() for char in value if not char.isspace())


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def locate_quote(source_text: str, quote: str) -> tuple[int, int] | None:
    chars: list[str] = []
    positions: list[int] = []
    for index, char in enumerate(source_text):
        if char.isspace():
            continue
        folded = char.casefold()
        chars.extend(folded)
        positions.extend([index] * len(folded))
    needle = normalize(quote)
    start = "".join(chars).find(needle) if needle else -1
    if start < 0:
        return None
    bounds = positions[start], positions[start + len(needle) - 1] + 1
    # A match inside a casefold expansion (e.g. one s in ß) is not a whole quote.
    return bounds if normalize(source_text[bounds[0] : bounds[1]]) == needle else None


def sufficient_sources(sources: list[dict[str, Any]], kind: str) -> bool:
    if not sources:
        return False
    if kind not in ("concept", "practice"):
        return True
    # Host-level approximation: subdomains count separately; no public suffix dependency.
    return (
        any(tier_for_url(source["url"]) == "A" for source in sources)
        or len({host_for_url(source["url"]) for source in sources} - {""}) >= 2
    )


def build_evidence_map(
    sources: list[dict[str, Any]],
    knowledge: Knowledge,
    dropped: dict[str, int],
    filter_feedback: list[str] | None = None,
) -> dict[str, Any]:
    records = {
        source["label"]: source
        for source in sources
        if source.get("label") and source_eligible(source)[0]
    }
    evidence_map: dict[str, Any] = {}
    keys: dict[tuple[str, int, int], str] = {}
    required = {
        "concept": ("title", "body"),
        "practice": ("title", "body"),
        "pitfall": ("title", "symptom", "cause", "fix"),
        "experience": ("title", "advice", "applies_when"),
    }
    for group, kind, prefix in GROUPS:
        dropped[group] = 0
        retained: list[Any] = []
        for index, entry in enumerate(getattr(knowledge, group), 1):
            inputs = entry.evidence
            if not inputs and kind in ("pitfall", "experience"):
                inputs = [EvidenceInput(source_ids=entry.source_ids, quote=entry.quote)]
            found: list[tuple[dict[str, Any], str, int, int]] = []
            missing_fields = [
                field for field in required[kind] if not getattr(entry, field).strip()
            ]
            if not missing_fields:
                for item in inputs:
                    if len(normalize(item.quote)) < (12 if kind in ("concept", "practice") else 8):
                        continue
                    for label in dict.fromkeys(item.source_ids):
                        source = records.get(label)
                        if source is None:
                            continue
                        bounds = locate_quote(source["text"], item.quote)
                        if bounds:
                            found.append((source, item.quote, *bounds))
            if not sufficient_sources([source for source, *_ in found], kind):
                dropped[group] += 1
                if filter_feedback is not None:
                    if missing_fields:
                        reason = "必填字段无内容：" + ",".join(missing_fields)
                    elif not found:
                        reason = "逐字引文未命中合格来源正文或引文长度不足"
                    else:
                        tiers = sorted({tier_for_url(source["url"]) for source, *_ in found})
                        hosts = sorted({host_for_url(source["url"]) for source, *_ in found})
                        reason = (
                            "概念/实践来源不足，需一个 A 级来源或两个不同 host；"
                            f"当前 tier={tiers}, host={hosts}"
                        )
                    filter_feedback.append(f"{group}候选{index}：{reason}")
                continue
            entry.evidence_ids = []
            entry.source_ids = []
            for source, quote, start, end in found:
                key = source["label"], start, end
                if key not in keys:
                    eid = f"EV{len(keys) + 1}"
                    keys[key] = eid
                    evidence_map[eid] = {
                        "source_id": source["id"],
                        "source_label": source["label"],
                        "quote": quote,
                        "quote_start": start,
                        "quote_end": end,
                        "source_hash": text_hash(source["text"]),
                        "site": host_for_url(source["url"]),
                        "tier": tier_for_url(source["url"]),
                        "published_at": source.get("published_at"),
                    }
                eid = keys[key]
                if eid not in entry.evidence_ids:
                    entry.evidence_ids.append(eid)
                if source["label"] not in entry.source_ids:
                    entry.source_ids.append(source["label"])
            entry.quote = found[0][1]
            entry.id = f"{prefix}{len(retained) + 1}"
            retained.append(entry)
        setattr(knowledge, group, retained)
    return evidence_map


def build_review_input(
    candidate: Knowledge, evidence_map: dict[str, Any], sources: list[dict[str, Any]]
) -> dict[str, Any]:
    records = {source["label"]: source for source in sources}
    items = []
    for group, kind, _ in GROUPS:
        for entry in getattr(candidate, group):
            quotes = []
            for eid in entry.evidence_ids:
                evidence = evidence_map[eid]
                source = records[evidence["source_label"]]
                start, end = evidence["quote_start"], evidence["quote_end"]
                quotes.append(
                    {
                        "source_label": source["label"],
                        "source_title": source["title"],
                        "source_url": source["url"],
                        "site": host_for_url(source["url"]),
                        "tier": tier_for_url(source["url"]),
                        "published_at": source.get("published_at"),
                        "quote": evidence["quote"],
                        "context_before": source["text"][max(0, start - 200) : start],
                        "context_after": source["text"][end : end + 200],
                    }
                )
            items.append(
                {
                    "id": entry.id,
                    "type": kind,
                    "fields": {field: getattr(entry, field) for field in FACTUAL_FIELDS[kind]},
                    "evidence": quotes,
                }
            )
    return {"fields_version": FIELDS_VERSION, "items": items}


def _evidence_reason(
    evidence: Any, records: dict[str, dict[str, Any]], as_of: date | None
) -> tuple[str, dict[str, Any] | None]:
    if not isinstance(evidence, dict):
        return "invalid", None
    if (
        type(evidence.get("source_id")) is not int
        or any(
            not isinstance(evidence.get(field), str)
            for field in ("source_label", "quote", "source_hash", "site", "tier")
        )
        or "published_at" not in evidence
        or not isinstance(evidence["published_at"], (str, type(None)))
    ):
        return "invalid", None
    label = evidence.get("source_label")
    source = records.get(label) if isinstance(label, str) else None
    if source is None:
        return "source_missing", None
    text = source.get("text")
    if source.get("status") != "ok":
        return "source_not_ok", source
    if not isinstance(text, str) or len(text.strip()) < 300:
        return "source_too_short", source
    if evidence.get("source_id") != source.get("id"):
        return "source_mismatch", source
    if text_hash(text) != evidence.get("source_hash"):
        return "hash_mismatch", source
    start, end, quote = (evidence.get(key) for key in ("quote_start", "quote_end", "quote"))
    if (
        type(start) is not int
        or type(end) is not int
        or not isinstance(quote, str)
        or not 0 <= start < end <= len(text)
        or normalize(text[start:end]) != normalize(quote)
    ):
        return "offset_mismatch", source
    if not host_for_url(str(source.get("url", ""))):
        return "source_ineligible", source
    eligible, _ = source_eligible(source, as_of)
    return ("" if eligible else "source_stale"), source


def revalidate_knowledge(
    knowledge_blob: Any, sources: list[dict[str, Any]], as_of: date | None = None
) -> dict[str, Any]:
    blob = knowledge_blob if isinstance(knowledge_blob, dict) else {}
    knowledge = blob.get("knowledge")
    knowledge = knowledge if isinstance(knowledge, dict) else {}
    mapping = blob.get("evidence")
    mapping = mapping if isinstance(mapping, dict) else {}
    review = blob.get("review")
    legacy_reason = ""
    if not mapping:
        legacy_reason = "旧版内容，无证据链"
    elif not isinstance(review, dict) or review.get("status") not in ("ok", "unavailable"):
        legacy_reason = "复核记录缺失"
    saved_entries: list[dict[str, Any]] = []
    for group, _, _ in GROUPS:
        entries = knowledge.get(group)
        if isinstance(entries, list):
            saved_entries.extend(entry for entry in entries if isinstance(entry, dict))
    ids = [entry.get("id") for entry in saved_entries]
    verdicts: dict[str, Any] = {}
    if isinstance(review, dict) and review.get("status") == "ok":
        review_items = review.get("items", [])
        if isinstance(review_items, list):
            for item in review_items:
                if isinstance(item, dict) and isinstance(item.get("id"), str):
                    if item["id"] in verdicts:
                        legacy_reason = "复核记录缺失"
                    verdicts[item["id"]] = item
        if (
            not ids
            or any(not isinstance(eid, str) or not eid for eid in ids)
            or len(ids) != len(set(str(eid) for eid in ids))
            or any(
                eid not in verdicts
                or verdicts[eid].get("verdict") != "supported"
                or not isinstance(verdicts[eid].get("reason"), str)
                or not verdicts[eid]["reason"].strip()
                for eid in ids
            )
        ):
            legacy_reason = "复核记录缺失"
    records = {source["label"]: source for source in sources if source.get("label")}
    checked: dict[str, Any] = {}
    valid_sources: dict[str, dict[str, Any]] = {}
    for eid, value in mapping.items():
        reason, source = _evidence_reason(value, records, as_of)
        checked[eid] = {
            **(value if isinstance(value, dict) else {}),
            "valid": not reason,
            "reason": reason,
        }
        if not reason and source is not None:
            valid_sources[eid] = source
    items: dict[str, list[dict[str, Any]]] = {group: [] for group, _, _ in GROUPS}
    usable: list[dict[str, Any]] = []
    for group, kind, _ in GROUPS:
        entries = knowledge.get(group, [])
        if not isinstance(entries, list):
            continue
        for original in entries:
            if not isinstance(original, dict):
                continue
            entry = copy.deepcopy(original)
            refs = entry.get("evidence_ids", [])
            refs = refs if isinstance(refs, list) else []
            refs = [eid for eid in refs if isinstance(eid, str)]
            valid_refs = [eid for eid in refs if eid in valid_sources]
            invalid = [
                {
                    "evidence_id": eid,
                    "reason": checked.get(eid, {}).get("reason", "evidence_missing"),
                }
                for eid in refs
                if eid not in valid_sources
            ]
            enough = sufficient_sources([valid_sources[eid] for eid in valid_refs], kind)
            if not enough:
                invalid.append({"evidence_id": "", "reason": "insufficient_sources"})
            minimum = 12 if kind in ("concept", "practice") else 8
            quote_lengths = all(
                len(normalize(mapping[eid]["quote"])) >= minimum for eid in valid_refs
            )
            fields_valid = all(
                isinstance(entry.get(field, ""), str) for field in FACTUAL_FIELDS[kind]
            )
            required = {
                "concept": ("title", "body"),
                "practice": ("title", "body"),
                "pitfall": ("title", "symptom", "cause", "fix"),
                "experience": ("title", "advice", "applies_when"),
            }[kind]
            fields_valid = fields_valid and all(entry.get(field, "").strip() for field in required)
            entry["valid"] = bool(enough and quote_lengths and fields_valid and not legacy_reason)
            entry["invalid_evidence"] = invalid
            items[group].append(entry)
            if entry["valid"]:
                safe = copy.deepcopy(entry)
                safe["evidence_ids"] = list(dict.fromkeys(valid_refs))
                safe["source_ids"] = list(
                    dict.fromkeys(valid_sources[eid]["label"] for eid in valid_refs)
                )
                safe["type"] = kind
                usable.append(safe)
    return {
        "items": items,
        "usable": usable,
        "evidence": checked,
        "legacy": bool(legacy_reason),
        "legacy_reason": legacy_reason,
    }
