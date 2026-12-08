"""Necessary work projections; no provider calls, grants or file-ledger authority."""

from __future__ import annotations

import json
import math
from typing import Any

from app.core import cost_store, harness_store
from app.core.harness_policy import manifest_policy
from app.core.trace import digest
from app.schemas.cost import CostScopeView
from app.services.harness_plan_checkpoint import effective_prep_state


def review_key(work: str, scope: str, ids: list[str]) -> str:
    return f"{work}:review:{scope}:{digest(sorted(ids))[:24]}"


def _prep_reviews(snapshot: dict[str, Any], work: dict[str, Any]) -> list[dict[str, Any]] | None:
    """Use the reviewer's actual cache/batch/request projection when inputs exist."""
    from app.services import evidence_review, publication
    from app.services import harness_runtime as runtime

    def project(
        claims: list[dict[str, Any]], *, previous: dict[str, Any] | None, scope: str = "block"
    ) -> list[dict[str, Any]]:
        return [
            {**row, "review_scope": scope, "projection_hash": digest(row["request"])}
            for row in evidence_review.review_request_projection(
                claims,
                course_mode=True,
                review_scope=scope,
                previous=previous,
                work_item_id=work["work_item_id"],
                retry_policy=snapshot["revision"]["manifest"].get("prep_review_retry_policy"),
            )
        ]

    if work["kind"] == "plan" and work.get("checkpoint"):
        state = (
            effective_prep_state(
                harness_store.read_latest_checkpoint(work["work_item_id"]),
                work={**work, "task_id": snapshot["task"]["task_id"]},
                revision=snapshot["revision"],
            )
            or {}
        )
        if runtime._plan_loop_completed(state):
            material, contract, _research = runtime._plan_material(snapshot, work["work_item_id"])
            publication.verify_plan_review_audit(
                state["runtime"]["plan_review_path"],
                sections=state["sections"],
                material=material,
                learning_goal=contract.goal,
                baseline=state["runtime"].get("planning_draft", {}).get("baseline"),
            )
            return []
        prior = state.get("runtime", {}).get("plan_review", {})
        if state.get("runtime", {}).get("stop_code") == "review_unavailable" and prior.get(
            "claims"
        ):
            return project(prior["claims"], scope="plan", previous=prior)

    if work["kind"] == "final_review" and all(
        next(item for item in snapshot["work_items"] if item["work_item_id"] == dependency)[
            "status"
        ]
        == "accepted"
        for dependency in work["dependencies"]
    ):
        from app.services.evidence import material_evidence

        inputs = runtime._frozen_prep_inputs(snapshot, work["work_item_id"])
        course = inputs["course"]
        for planned in inputs["plan"]:
            key = f"prep:section:{digest({'section_id': planned['id']})[:24]}"
            _, section = inputs["accepted"](inputs["by_key"][key]["work_item_id"], "section")
            course["sections"].append(section)
        evidence = {item["id"]: item for item in material_evidence(inputs["material"])}
        claims = [
            claim
            for section in course["sections"]
            for claim in publication._section_claims(
                course,
                section,
                evidence,
                planned=next(part for part in inputs["plan"] if part["id"] == section["id"]),
            )
        ]
        path = runtime._course_report_path(inputs, course).with_suffix(".checkpoint.json")
        previous = runtime._final_review_previous(inputs, course, path)
        if (
            previous
            and previous.get("input_hash") == digest(claims)
            and any(
                item.get("verdict") in {"partial", "unsupported", "uncertain"}
                for item in previous.get("items", [])
            )
        ):
            return []  # Exact diagnosis handback requires no new model request.
        result = project(claims, previous=previous)
        if inputs["learning_goal"]:
            goals = [
                {
                    "id": "course:goals",
                    "learning_goal": inputs["learning_goal"],
                    "plan": {"sections": inputs["plan"], "learning_goal": inputs["learning_goal"]},
                    "text": json.dumps(
                        [
                            {
                                "id": part["id"],
                                "heading": part["heading"],
                                "blocks": [
                                    {"id": claim["id"], "text": claim["text"]}
                                    for claim in claims
                                    if claim["id"].rsplit(":", 1)[0] == part["id"]
                                ],
                            }
                            for part in course["sections"]
                        ],
                        ensure_ascii=False,
                    ),
                }
            ]
            prior, _ = publication._publication_receipt(
                path.with_name(path.name.removesuffix(".checkpoint.json") + ".goals.json"),
                goals,
                scope="goals",
            )
            result.extend(project(goals, scope="goals", previous=prior))
        return result
    if work["kind"] == "section" and work["status"] in {"candidate_saved", "awaiting_review"}:
        from app.services.harness_section_review import (
            _gate_inputs,
            _load_receipt,
            section_review_policy_binding,
            section_review_previous,
        )

        inputs = runtime._frozen_prep_inputs(snapshot, work["work_item_id"])
        raw = runtime._safe_artifact_path(
            harness_store._ARTIFACT_ROOT, work["candidate_ref"]
        ).read_bytes()
        import hashlib

        if hashlib.sha256(raw).hexdigest() != work["candidate_hash"]:
            raise ValueError("section candidate hash changed")
        section = json.loads(raw)
        _, errors, claims, _ = _gate_inputs(
            inputs["course"],
            section,
            inputs["material"],
            inputs["plan"],
            inputs["learning_goal"],
            work["candidate_hash"],
            digest(inputs["context"]),
            None,
        )
        if any(errors.values()):
            return []
        binding = {
            "candidate_hash": work["candidate_hash"],
            "context_hash": digest(inputs["context"]),
            "material_hash": inputs["context"]["material_hash"],
            "section_hash": digest(section),
            "course_meta_hash": digest(
                {
                    key: inputs["course"].get(key)
                    for key in ("id", "title", "version", "scenario", "meta")
                }
            ),
            "plan_hash": digest(inputs["plan"]),
            "learning_goal_hash": digest(inputs["learning_goal"]),
        }
        from app.services.harness_section_review import section_receipt_path

        path = section_receipt_path(
            {**work, "task_id": snapshot["task"]["task_id"]}, work["candidate_hash"], inputs["plan"]
        )
        previous, _, error = _load_receipt(path, binding, claims, section_review_policy_binding())
        if error == "section.review_receipt.integrity_failed":
            raise ValueError(error)
        previous = section_review_previous(
            receipt_path=path,
            binding=binding,
            claims=claims,
            policy=section_review_policy_binding(),
            previous=previous,
            course=inputs["course"],
            section=section,
            material=inputs["material"],
            plan=inputs["plan"],
            learning_goal=inputs["learning_goal"],
        )
        return project(claims, previous=previous)
    return None


def necessary_steps(scope_key: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    with harness_store._read_connection() as db:
        scope = dict(cost_store._scope(db, scope_key))
        operations = (
            [
                dict(row)
                for row in db.execute(
                    "SELECT * FROM cost_operations WHERE scope_key=? "
                    "AND status IN ('queued','running') ORDER BY created_at,operation_id",
                    (scope_key,),
                )
            ]
            if scope["kind"] != "task"
            else []
        )
    from app.core.cost_pricing import project_zero_routes

    if scope["kind"] != "task":
        steps, basis = _operation_steps(scope_key, operations)
    else:
        snapshot = harness_store.get_runtime_snapshot(scope["scope_id"])
        with manifest_policy(snapshot["revision"]["manifest"],
                         snapshot["revision"].get("resource_execution_policy")):
            steps, basis = _task_steps(snapshot)
    return project_zero_routes(scope_key, steps), basis


def _task_steps(snapshot: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if snapshot["task"]["status"] in {"cancelled", "delivered", "published"}:
        return [], {"source": "terminal_task"}
    steps: list[dict[str, Any]] = []
    estimates: list[str] = []
    sections = sum(item["kind"] == "section" for item in snapshot["work_items"])
    for work in snapshot["work_items"]:
        if work["status"] in {"accepted", "invalidated"} or work["kind"] == "preview":
            continue
        key = work["work_key"]
        if key == "outline_preview":
            continue
        reflection = None
        owner = next(
            (
                item
                for item in snapshot["attempts"]
                if item["attempt_id"] == snapshot["task"].get("owner_attempt_id")
                and item["work_item_id"] == work["work_item_id"]
            ),
            None,
        )
        if owner is not None:
            latest = harness_store.read_latest_checkpoint(work["work_item_id"])
            state = latest["envelope"]["state"] if latest else {}
            marker = state.get("cost_reflection")
            if (
                isinstance(marker, dict)
                and marker.get("status") == "pending"
                and marker.get("attempt_id") == owner["attempt_id"]
            ):
                reflection = marker
        model_steps: list[dict[str, Any]] = []
        author = work["kind"] not in {
            "final_review", "outline_review", "publication_preview",
        } and work["status"] not in {
            "candidate_saved",
            "awaiting_review",
        }
        rows = ([] if key == "outline_compose" or work["kind"] == "publication_preview"
                else _reviews(snapshot, work))
        if author and rows is not None and work["kind"] == "research":
            latest = harness_store.read_latest_checkpoint(work["work_item_id"])
            state = latest["envelope"]["state"] if latest else {}
            if state.get("review_repair") and state.get("phase") not in {"review", "completed"}:
                # A review-derived repair needs an author request before the
                # projected future review batches. Never substitute the latter
                # for the actual request's required completion step.
                model_steps.append({"step_key": key + ":author", "work_key": key,
                    "single_request": False, "amounts": {"model_requests": 1}})
        if key == "outline_compose" and author:
            model_steps.append(
                {
                    "step_key": key + ":author",
                    "work_key": key,
                    "single_request": False,
                    "amounts": {"model_requests": 1},
                }
            )
        elif rows is not None:
            for row in rows:
                if row.get("estimated"):
                    step = {
                        "step_key": key + ":estimated-review:" + row["review_scope"],
                        "work_key": key,
                        "single_request": False,
                        "estimated": True,
                        "depends_on": row.get("depends_on"),
                        "amounts": row["amounts"],
                    }
                    estimates.append(step["step_key"])
                else:
                    step = _review_step(snapshot, work, row)
                model_steps.append(step)
        else:
            if author:
                model_steps.append(
                    {
                        "step_key": key + ":author",
                        "work_key": key,
                        "single_request": False,
                        "amounts": {"model_requests": 1},
                    }
                )
            if key == "curriculum_research":
                count = 2  # One leaf batch, then one aggregate batch.
            elif key == "outline_review":
                count = 1  # All pending outline claims share one actual request.
            elif work["kind"] == "final_review":
                count = 2 * max(1, sections) + 1
            elif work["kind"] == "plan":
                count = max(1, math.ceil((sections + 1) / 4))
            elif work["kind"] == "section":
                count = 2
            elif work["kind"] == "research":
                # Before a valid candidate exists the actual source claims are not known.
                # Explicit estimate: one coverage + semantic max4 batches for baseline24 points.
                count = 1 + math.ceil(24 / 4)
            else:
                count = 1
            estimates.append(key)
            for index in range(count):
                model_steps.append(
                    {
                        "step_key": f"{key}:estimated-review:{index}",
                        "work_key": key,
                        "single_request": False,
                        "estimated": True,
                        "amounts": {"model_requests": 1},
                    }
                )
        # Deterministic delivery/recovery still consumes active time even when every
        # model review is already saved. Keep that obligation in the same work plan.
        activity_estimate = (60 * len(model_steps) + 30) * 1_000_000
        if reflection is not None:
            model_steps.append(
                {
                    "step_key": key + ":reflection",
                    "work_key": key,
                    "single_request": True,
                    "amounts": {"model_requests": 1},
                    "coverage": {
                        "binding": {
                            "task_id": snapshot["task"]["task_id"],
                            "revision_id": snapshot["revision"]["revision_id"],
                            "work_item_id": work["work_item_id"],
                        },
                        "evidence": {"episode_hash": reflection["episode_hash"]},
                    },
                }
            )
            activity_estimate += 45_000_000
        for step in model_steps:
            step.setdefault(
                "coverage",
                {
                    "binding": {
                        "task_id": snapshot["task"]["task_id"],
                        "revision_id": snapshot["revision"]["revision_id"],
                        "work_item_id": work["work_item_id"],
                    },
                    "evidence": {},
                },
            )
        steps.extend(model_steps)
        steps.append(
            {
                "step_key": key + ":activity",
                "work_key": key,
                "coverage": {
                    "binding": {
                        "task_id": snapshot["task"]["task_id"],
                        "revision_id": snapshot["revision"]["revision_id"],
                        "work_item_id": work["work_item_id"],
                    },
                    "evidence": {},
                },
                "amounts": {"active_microseconds": activity_estimate},
                "estimated": True,
            }
        )
    return steps, {
        "source": "current_work_graph_and_actual_review_batches",
        "unknown_candidate_estimates": estimates,
        "single_call_seconds_estimate": 60,
    }


def refresh_completion_plans(scope_key: str, *, force_current: bool = False) -> None:
    """One bounded CAS pass over all effective scopes sharing the upper accounts."""
    from app.core.cost_pricing import completion_prices_stale

    with harness_store._read_connection() as db:
        scope = cost_store._scope(db, scope_key)
        keys = [
            row["scope_key"]
            for row in db.execute(
                "SELECT scope_key,plan_valid FROM cost_scopes WHERE enabled=1 "
                "AND deployment=? AND actor=? ORDER BY scope_key",
                (scope["deployment"], scope["actor"]),
            ).fetchall()
            if not row["plan_valid"]
            or (force_current and row["scope_key"] == scope_key)
            or completion_prices_stale(db, row["scope_key"])
        ]
    for key in keys:
        with harness_store._read_connection() as db:
            db.execute("BEGIN")
            scope = cost_store._scope(db, key)
            if (scope["plan_valid"] and not (force_current and key == scope_key)
                    and not completion_prices_stale(db, key)):
                continue
            snapshot = cost_store.plan_snapshot(key, connection=db)
        steps, basis = necessary_steps(key)
        cost_store.install_completion_plan(
            key,
            steps=steps,
            basis=basis,
            expected_work_version=snapshot["work_version"],
            expected_plan_version=snapshot["plan_version"],
            expected_accounts=snapshot["accounts"],
        )


def refresh_protection(scope_key: str, *, expected_work_version: int, reason: str) -> CostScopeView:
    """Explicit non-consuming refresh, separate from read-only HTTP projections."""
    with harness_store._read_connection() as db:
        scope = cost_store._trusted_scope(db, scope_key)
        if not scope["enabled"] or scope["work_version"] != expected_work_version:
            raise harness_store.HarnessConflict("scope changed or is not enabled; refresh first")
    refresh_completion_plans(scope_key, force_current=True)
    cost_store.refresh_protection(
        scope_key, expected_work_version=expected_work_version, reason=reason)
    return cost_store.scope_view(scope_key)


def _operation_steps(
    scope_key: str,
    operations: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    versions: dict[str, int] = {}
    for operation in operations:
        op_id = str(operation["operation_id"])
        versions[op_id] = int(operation["version"])
        installed = json.loads(operation["completion_steps_json"])
        if not isinstance(installed, list):
            raise ValueError("operation completion facts must be a persisted list")
        names: set[str] = set()
        active_total = 0
        active_binding = {
            "scope_key": scope_key,
            "operation_id": op_id,
            "input_hash": operation["input_hash"],
            "operation": operation["operation"],
        }
        for item in installed:
            if not isinstance(item, dict):
                raise ValueError("operation completion fact is not an object")
            name = item.get("name")
            if not isinstance(name, str) or not name or name in names:
                raise ValueError("operation completion names must be unique")
            names.add(name)
            if item["status"] not in {"queued", "running"}:
                continue
            if item.get("input_hash") != operation["input_hash"]:
                raise ValueError("queued step does not bind its persisted operation input")
            key = f"operation:{op_id}:{name}"
            coverage = {
                "binding": {
                    "scope_key": scope_key,
                    "operation_id": op_id,
                    "input_hash": operation["input_hash"],
                    "operation": operation["operation"],
                },
                "evidence": dict(item.get("evidence", {})),
            }
            amounts = dict(item["amounts"])
            if amounts:
                steps.append(
                    {
                        "step_key": key,
                        "work_key": "operation:" + op_id,
                        "single_request": item.get("single_request") is True,
                        "coverage": coverage,
                        "amounts": amounts,
                        **({"cash_route": item["cash_route"]} if "cash_route" in item else {}),
                    }
                )
            active = int(item.get("active_microseconds", 0))
            if active < 0:
                raise ValueError("negative queued work activity estimate")
            active_total += active
        if active_total:
            steps.append(
                {
                    "step_key": f"operation:{op_id}:activity",
                    "work_key": "operation:" + op_id,
                    "coverage": {"binding": active_binding, "evidence": {}},
                    "amounts": {"active_microseconds": active_total},
                    "estimated": True,
                }
            )
    return steps, {
        "source": "persisted_current_and_queued_operation_steps",
        "operation_versions": versions,
        "unrequested_user_turns": 0,
    }


def _review_row(
    *,
    scope: str,
    claims: list[dict[str, Any]],
    request: dict[str, Any],
) -> dict[str, Any]:
    return {
        "review_scope": scope,
        "claim_ids": [claim["id"] for claim in claims],
        "claim_hashes": {claim["id"]: digest(claim) for claim in claims},
        "projection_hash": digest(request),
        "request": request,
    }


def _review_step(
    snapshot: dict[str, Any],
    work: dict[str, Any],
    row: dict[str, Any],
) -> dict[str, Any]:
    ids = row["claim_ids"]
    evidence = {
        key: row[key]
        for key in (
            "review_scope",
            "claim_ids",
            "claim_hashes",
            "projection_hash",
        )
    }
    return {
        "step_key": review_key(work["work_key"], row["review_scope"], ids),
        "work_key": work["work_key"],
        "single_request": True,
        "claim_ids": ids,
        "claim_hashes": row["claim_hashes"],
        "coverage": {
            "binding": {
                "task_id": snapshot["task"]["task_id"],
                "revision_id": snapshot["revision"]["revision_id"],
                "work_item_id": work["work_item_id"],
            },
            "evidence": evidence,
        },
        "amounts": {"model_requests": 1},
    }


def _material_reviews(
    snapshot: dict[str, Any],
    work: dict[str, Any],
) -> list[dict[str, Any]] | None:
    import copy

    from app.agent import research
    from app.services import evidence_review, research_material_cost
    from app.services.evidence import locate_material
    from app.services.harness_research_checkpoint import (
        _format_compatibility,
        _research_checkpoint_state,
        research_policy_hash,
    )
    from app.services.research_progress import MaterialProgress

    if work["status"] in {"candidate_saved", "awaiting_review"}:
        # Saved Research admission uses require_reviewed_material; it never buys a new review.
        harness_store._verify_artifact(work["candidate_ref"], work["candidate_hash"])
        return []
    latest = harness_store.read_latest_checkpoint(work["work_item_id"])
    if latest is None:
        return None
    envelope = latest["envelope"]
    binding, context = envelope["binding"], envelope["context"]
    expected = {
        "task_id": snapshot["task"]["task_id"],
        "revision_id": snapshot["revision"]["revision_id"],
        "work_item_id": work["work_item_id"],
        "input_fingerprint": work["input_fingerprint"],
        "contract_hash": snapshot["revision"]["contract_hash"],
        "context_hash": digest(context),
    }
    if any(binding.get(key) != value for key, value in expected.items()):
        raise ValueError("Research completion projection lost current input binding")
    policy = research_policy_hash(snapshot["revision"]["manifest"])
    if binding["policy_hash"] != policy:
        # Forecast the future review work from the verified saved candidate;
        # this does not authorize adopting its old policy or dispatching it.
        # Actual execution still requires the explicit policy/input handoff.
        from app.services.harness_research_checkpoint import _validated_state

        state = _validated_state(envelope, policy_hash=binding["policy_hash"])
    else:
        compatibility = _format_compatibility(
            {**work, "task_id": snapshot["task"]["task_id"]},
            snapshot["revision"], latest, policy)
        state = _research_checkpoint_state(latest, policy, compatibility)
    progress = MaterialProgress(
        None,
        binding["topic"],
        binding["subtopic"],
        context,
        restored_state=copy.deepcopy(state),
        manifest=snapshot["revision"]["manifest"],
    )
    candidate = progress.material()
    if research.validate_material(candidate, set(progress.pages)):
        return None  # Author changes first; retain explicit future-review estimate.
    material, errors = locate_material(candidate, progress.pages)
    if errors:
        return None
    rows: list[dict[str, Any]] = []
    coverage = research._coverage_review_binding(candidate, context)
    if coverage["required"]:
        # Recovery must project the same persisted decision as the Research loop;
        # a process-local cache miss cannot buy another review of rejected input.
        saved = (
            research_material_cost.completed_coverage(
                candidate, context, coverage, state.get("coverage_review_receipt")
            )
            if research_material_cost.marked(candidate)
            else None
        )
        if saved is not None and saved[1]:
            return None  # The exact completed rejection requires an author repair.
        memo_key = digest(
            {
                key: coverage[key]
                for key in (
                    "input_hash",
                    "material_hash",
                    "request_hash",
                )
            }
        )
        memo = research._COVERAGE_MEMO.get(memo_key)
        if saved is None and memo is None:
            request = research._coverage_review_request(candidate, context)
            # One actual request decides this complete coverage input, not max4 batches.
            rows.append(
                _review_row(
                    scope="material_coverage",
                    claims=[{"id": "material:coverage", "binding": coverage}],
                    request=request,
                )
            )
        elif saved is None and memo is not None and memo["errors"]:
            return None  # Same-input rejected cache cannot turn into fresh review.
    material["research_context"] = context
    material["research_context_hash"] = digest(context)
    cost_material = research_material_cost.marked(material)
    review_scope = "material_cost" if cost_material else "material"
    previous = state.get("material_review_receipt")
    claims = evidence_review.material_review_claims(material)
    from app.core.research_recovery_store import review_claim_id

    restricted = review_claim_id(work["work_item_id"], claims)
    # The approved point has its own exact request. Keep all other future
    # obligations, with this point removed from their batches to avoid double protection.
    groups = ([claims] if restricted is None else [
        [claim for claim in claims if claim["id"] != restricted],
        [claim for claim in claims if claim["id"] == restricted],
    ])
    rows.extend(
        {**row, "review_scope": review_scope, "projection_hash": digest(row["request"])}
        for group in groups
        for row in evidence_review.review_request_projection(
            group,
            course_mode=False,
            review_scope=review_scope,
            previous=previous,
        )
    )
    if not rows:
        # All decisions cached is zero requests only when they permit deterministic delivery.
        base = {
            "input_hash": digest(claims),
            "prompt_hash": digest(
                evidence_review._review_prompt(course_mode=False, review_scope=review_scope)
            ),
            "reviewer": evidence_review.material_review_policy_binding(cost_control=cost_material)[
                "reviewer"
            ],
        }
        cached = evidence_review._cached_review_items(
            claims,
            previous,
            base,
            course_mode=False,
            review_scope=review_scope,
        )
        if any(item.get("verdict") != "supported" for item in cached.values()):
            return None
    return rows


def _curriculum_reviews(
    snapshot: dict[str, Any],
    work: dict[str, Any],
) -> list[dict[str, Any]] | None:
    from app.agent import curriculum_research as agent
    from app.schemas.outline_harness import CurriculumReviewResponse
    from app.services import curriculum_review
    from app.services.harness_outline_research import _restore_state

    if work["status"] in {"candidate_saved", "awaiting_review"}:
        harness_store._verify_artifact(work["candidate_ref"], work["candidate_hash"])
        return []
    latest = harness_store.read_latest_checkpoint(work["work_item_id"])
    if latest is None:
        return None
    binding = latest["envelope"]["binding"]
    if any(
        binding.get(key) != value
        for key, value in {
            "task_id": snapshot["task"]["task_id"],
            "revision_id": snapshot["revision"]["revision_id"],
            "work_item_id": work["work_item_id"],
            "input_fingerprint": work["input_fingerprint"],
        }.items()
    ):
        raise ValueError("Curriculum completion projection lost input binding")
    state, _receipt = _restore_state(latest, snapshot["revision"])
    if not state.get("report") or state["phase"] not in {"reviewing", "completed"}:
        return None  # Existing rejected report still needs a new author candidate.
    context = latest["envelope"]["context"]
    intent = context["outline_intent"]
    provenance = context.get("effective_provenance")
    prompt = agent._REVIEW_PROMPT + json.dumps(
        CurriculumReviewResponse.model_json_schema(),
        ensure_ascii=False,
    )
    claims = agent.claims(state, intent)
    leaves = [
        c
        for c in claims
        if c["id"].startswith("entry:")
        and not curriculum_review.compatible(state["review_cache"].get(c["id"], {}), c)
    ]
    if leaves:
        _payload, request = agent.review_request(state, intent, leaves, prompt, provenance)
        # Aggregate claim hashes depend on *real future leaf decisions*. Do not fabricate them.
        return [
            _review_row(scope="curriculum_leaf", claims=leaves, request=request),
            {
                "estimated": True,
                "review_scope": "curriculum_aggregate",
                "depends_on": "current_leaf_decisions",
                "amounts": {"model_requests": 1},
            },
        ]
    aggregates = [
        c
        for c in claims
        if not c["id"].startswith("entry:")
        and not curriculum_review.compatible(state["review_cache"].get(c["id"], {}), c)
    ]
    if not aggregates:
        return []
    _payload, request = agent.review_request(state, intent, aggregates, prompt, provenance)
    return [_review_row(scope="curriculum_aggregate", claims=aggregates, request=request)]


def _outline_reviews(
    snapshot: dict[str, Any],
    work: dict[str, Any],
) -> list[dict[str, Any]] | None:
    from app.agent.system_outline import review_request
    from app.services import system_outline

    if work["status"] in {"candidate_saved", "awaiting_review"}:
        return []  # Review output immutable delivery only.
    producer = next(w for w in snapshot["work_items"] if w["work_key"] == "outline_compose")
    research = next(w for w in snapshot["work_items"] if w["work_key"] == "curriculum_research")
    if research["status"] != "accepted" or producer["status"] not in {
        "awaiting_review",
        "accepted",
    }:
        return None  # One explicit future reviewer request estimate remains installed.
    state = system_outline.stage_state(
        snapshot,
        work,
        harness_store.read_latest_checkpoint(work["work_item_id"]),
    )
    artifact = json.loads(
        harness_store._verify_artifact(
            producer["candidate_ref"],
            producer["candidate_hash"],
        )
    )
    pending, _context, request = review_request(
        state,
        artifact,
        producer["candidate_hash"],
        system_outline.policy_hash(),
    )
    return (
        []
        if not pending
        else [
            _review_row(scope="outline", claims=pending, request=request),
        ]
    )


def _reviews(snapshot: dict[str, Any], work: dict[str, Any]) -> list[dict[str, Any]] | None:
    if work["work_key"] == "curriculum_research":
        return _curriculum_reviews(snapshot, work)
    if work["work_key"] == "outline_review":
        return _outline_reviews(snapshot, work)
    if work["kind"] == "research":
        return _material_reviews(snapshot, work)
    return _prep_reviews(snapshot, work)
