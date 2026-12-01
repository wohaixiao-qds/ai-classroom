"""H0 case validation and read-only protected-path fingerprinting."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]
CASE_MANIFEST = API_ROOT / "evals" / "harness_cases.v1.json"
PROTECTED_MANIFEST = API_ROOT / "evals" / "protected_paths.v1.json"
HASH_LENGTH = 64
EXPECTED_SUITE_ID = "ai-classroom-agent-harness-v1"
EXPECTED_CASE_VERSION = "1.0.0"


class BaselineError(RuntimeError):
    """Raised when a fixed input or protected-path snapshot is invalid."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise BaselineError(f"expected a JSON object: {path}")
    return value


def _repo_path(path: Path) -> Path:
    """Interpret CLI paths consistently from the repository root."""
    return path if path.is_absolute() else REPO_ROOT / path


def _valid_hash(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == HASH_LENGTH
        and all(char in "0123456789abcdef" for char in value)
    )


def _case_seed_hash(value: object) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    return _sha256(canonical)


def check_cases(manifest_path: Path = CASE_MANIFEST) -> dict[str, Any]:
    manifest_path = _repo_path(manifest_path)
    manifest = _read_json(manifest_path)
    errors: list[str] = []
    if manifest.get("suite_id") != EXPECTED_SUITE_ID:
        errors.append("unexpected fixed Eval suite_id")
    if manifest.get("case_version") != EXPECTED_CASE_VERSION:
        errors.append("case_version is not the frozen version supported by this checker")
    seeds = manifest.get("positive_seeds")
    cases = manifest.get("cases")
    if manifest.get("schema_version") != 1:
        errors.append("unsupported case manifest schema_version")
    existing_eval_assets = manifest.get("existing_eval_assets")
    expected_eval_assets = {
        "apps/api/evals/README.md": "existing_eval_instructions",
        "apps/api/evals/cases.json": "existing_eval_cases",
    }
    if not isinstance(existing_eval_assets, list):
        errors.append("existing_eval_assets must inventory the prior Eval README and cases")
        existing_eval_assets = []
    seen_eval_assets: set[str] = set()
    for asset in existing_eval_assets:
        if not isinstance(asset, dict):
            errors.append("invalid existing Eval asset record")
            continue
        path_text = asset.get("path")
        if not isinstance(path_text, str):
            errors.append("existing Eval asset path missing")
            continue
        if path_text in seen_eval_assets:
            errors.append(f"duplicate existing Eval asset: {path_text}")
        seen_eval_assets.add(path_text)
        if expected_eval_assets.get(path_text) != asset.get("role"):
            errors.append(f"unexpected existing Eval asset: {path_text}")
        path = Path(path_text)
        if path.is_absolute() or ".." in path.parts:
            errors.append(f"existing Eval asset escapes repository: {path_text}")
            continue
        file_path = REPO_ROOT / path
        expected_hash = asset.get("sha256")
        if not file_path.is_file():
            errors.append(f"existing Eval asset missing: {path_text}")
        elif not _valid_hash(expected_hash):
            errors.append(f"existing Eval asset hash missing or invalid: {path_text}")
        elif _sha256(file_path.read_bytes()) != expected_hash:
            errors.append(f"existing Eval asset hash mismatch: {path_text}")
    if seen_eval_assets != set(expected_eval_assets):
        errors.append("existing Eval asset inventory must contain README.md and cases.json exactly")
    if not isinstance(seeds, list) or len(seeds) != 3:
        errors.append("expected exactly three positive seed cases")
        seeds = []
    if not isinstance(cases, list) or len(cases) != 8:
        errors.append("expected exactly eight fixed full-chain cases")
        cases = []

    seed_by_id: dict[str, dict[str, Any]] = {}
    for seed in seeds:
        if not isinstance(seed, dict) or not isinstance(seed.get("seed_id"), str):
            errors.append("positive seed has no seed_id")
            continue
        seed_id = seed["seed_id"]
        if seed_id in seed_by_id:
            errors.append(f"duplicate seed_id: {seed_id}")
            continue
        seed_by_id[seed_id] = seed
        contract = seed.get("contract_draft")
        if not isinstance(contract, dict):
            errors.append(f"missing contract draft: {seed_id}")
        elif seed.get("contract_draft_sha256") != _case_seed_hash(contract):
            errors.append(f"contract draft hash mismatch: {seed_id}")
        if not isinstance(seed.get("input_assets"), list) or not seed["input_assets"]:
            errors.append(f"missing frozen input assets: {seed_id}")
        for asset in [*seed.get("input_assets", []), *seed.get("reference_only_assets", [])]:
            if not isinstance(asset, dict):
                errors.append(f"invalid asset record: {seed_id}")
                continue
            path_text = asset.get("path")
            expected_hash = asset.get("sha256")
            if not isinstance(path_text, str) or not path_text:
                errors.append(f"asset path missing: {seed_id}")
                continue
            asset_path = Path(path_text)
            if asset_path.is_absolute() or ".." in asset_path.parts:
                errors.append(f"asset path escapes repository: {path_text}")
                continue
            resolved = REPO_ROOT / asset_path
            if not resolved.is_file():
                errors.append(f"frozen asset missing: {path_text}")
                continue
            if not _valid_hash(expected_hash):
                errors.append(f"asset hash missing or invalid: {path_text}")
                continue
            actual_hash = _sha256(resolved.read_bytes())
            if actual_hash != expected_hash:
                errors.append(f"asset hash mismatch: {path_text}")
            if asset.get("role") == "frozen_research_material":
                try:
                    material = _read_json(resolved)
                    count = len(material.get("source_snapshots", []))
                    if asset.get("source_snapshot_count") != count:
                        errors.append(f"source snapshot count mismatch: {path_text}")
                except (OSError, json.JSONDecodeError, BaselineError) as error:
                    errors.append(f"invalid research material {path_text}: {error}")

    case_ids: set[str] = set()
    pair_modes: dict[str, set[str]] = {}
    negatives: set[str] = set()
    negative_by_id: dict[str, dict[str, Any]] = {}
    for case in cases:
        if not isinstance(case, dict):
            errors.append("case entry is not an object")
            continue
        case_id = case.get("case_id")
        if not isinstance(case_id, str) or not case_id:
            errors.append("case entry has no case_id")
            continue
        if case_id in case_ids:
            errors.append(f"duplicate case_id: {case_id}")
        case_ids.add(case_id)
        kind = case.get("case_kind")
        seed_id = case.get("seed_id")
        if seed_id not in seed_by_id:
            errors.append(f"unknown seed for case {case_id}")
        if case.get("network") != "disabled" or case.get("writes") != "isolated_only":
            errors.append(f"case violates isolation policy: {case_id}")
        if kind == "positive":
            mode = case.get("run_mode")
            if mode not in ("normal", "controlled_recovery"):
                errors.append(f"invalid positive run mode: {case_id}")
            pair_modes.setdefault(str(seed_id), set()).add(str(mode))
            if mode == "controlled_recovery" and case.get("interrupt_after") != (
                "first_work_item_accepted_before_next_model_request"
            ):
                errors.append(f"recovery interruption point changed: {case_id}")
            if mode == "controlled_recovery" and case.get("recovery_invariant") != (
                "reuse_first_accepted_work_item_without_another_author_call"
            ):
                errors.append(f"recovery invariant missing: {case_id}")
        elif kind == "negative":
            negatives.add(str(case_id))
            negative_by_id[str(case_id)] = case
            if case.get("expected_state") not in ("blocked", "blocked_before_model_call"):
                errors.append(f"negative case does not block: {case_id}")
            if case.get("must_not_create_publish_candidate") is not True:
                errors.append(f"negative case could create a publish candidate: {case_id}")
            if not isinstance(case.get("mutation"), dict):
                errors.append(f"negative case mutation is not deterministic: {case_id}")
        else:
            errors.append(f"unknown case kind: {case_id}")

    for seed_id in seed_by_id:
        if pair_modes.get(seed_id) != {"normal", "controlled_recovery"}:
            errors.append(f"positive case pair incomplete: {seed_id}")
    expected_case_ids = {
        "harness-a-normal", "harness-a-recovery",
        "harness-b-normal", "harness-b-recovery",
        "harness-c-normal", "harness-c-recovery",
        "harness-negative-material-gap", "harness-negative-scope-conflict",
    }
    if case_ids != expected_case_ids:
        errors.append("fixed case IDs changed; create a new case_version for a new suite")
    if len(negatives) != 2:
        errors.append("expected two negative blocking cases")
    gap = negative_by_id.get("harness-negative-material-gap", {})
    if (gap.get("expected_blocker") != "required_evidence_missing"
            or gap.get("mutation") != {
                "remove_evidence_ids": ["g1p2"], "required_evidence_ids": ["g1p2"]
            }):
        errors.append("material-gap negative fixture mutation changed")
    scope = negative_by_id.get("harness-negative-scope-conflict", {})
    if (scope.get("expected_blocker") != "contract_scope_conflict"
            or scope.get("expected_state") != "blocked_before_model_call"
            or scope.get("mutation") != {
                "include_and_exclude_same_scope_item": "生产环境部署操作"
            }):
        errors.append("scope-conflict negative fixture mutation changed")
    budget_policy = manifest.get("budget_policy")
    if not isinstance(budget_policy, dict):
        errors.append("budget_policy must be an object")
        budget_policy = {}
    if budget_policy.get("active_time_limit_seconds") != 2700:
        errors.append("active-time budget is not the approved 2700 seconds")
    if any(
        budget_policy.get(field) is not None
        for field in ("logical_call_limit", "request_attempt_limit", "usage_limit")
    ):
        errors.append("un-calibrated call/attempt/usage ceilings must remain unset")
    if manifest.get("status") != "seed_frozen_not_authorized_for_real_eval":
        errors.append("fixed cases must not be presented as authorized or executed Eval")
    if errors:
        raise BaselineError("case manifest invalid:\n- " + "\n- ".join(errors))
    return {
        "suite_id": manifest.get("suite_id"),
        "case_version": manifest.get("case_version"),
        "seed_count": len(seed_by_id),
        "case_count": len(case_ids),
        "negative_case_count": len(negatives),
        "manifest_sha256": _sha256(manifest_path.read_bytes()),
        "status": manifest.get("status"),
        "quality_blockers": [
            {"seed_id": seed["seed_id"], "readiness": seed.get("quality_readiness")}
            for seed in seed_by_id.values()
            if str(seed.get("quality_readiness", "")).startswith("blocked_")
        ],
    }


def _spec_path(spec: dict[str, Any]) -> Path:
    path = Path(str(spec["path"]))
    if spec.get("root") == "absolute":
        if not path.is_absolute():
            raise BaselineError(f"absolute protected path is not absolute: {path}")
        return path
    if spec.get("root") != "repo" or path.is_absolute() or ".." in path.parts:
        raise BaselineError(f"invalid protected path: {spec}")
    return REPO_ROOT / path


def _path_records(path: Path, label: str) -> list[dict[str, Any]]:
    if not path.exists() and not path.is_symlink():
        return [{"path": label, "kind": "missing"}]
    if path.is_symlink():
        return [{"path": label, "kind": "symlink", "target": os.readlink(path)}]
    if path.is_file():
        data = path.read_bytes()
        return [{"path": label, "kind": "file", "size_bytes": len(data), "sha256": _sha256(data)}]
    if not path.is_dir():
        raise BaselineError(f"protected path is not a regular file or directory: {label}")

    records: list[dict[str, Any]] = [{"path": label, "kind": "directory"}]
    for child in sorted(path.iterdir(), key=lambda item: item.name):
        child_label = f"{label}/{child.name}"
        if child.is_symlink():
            records.append({"path": child_label, "kind": "symlink", "target": os.readlink(child)})
        elif child.is_dir():
            records.extend(_path_records(child, child_label))
        elif child.is_file():
            data = child.read_bytes()
            records.append(
                {
                    "path": child_label,
                    "kind": "file",
                    "size_bytes": len(data),
                    "sha256": _sha256(data),
                }
            )
        else:
            raise BaselineError(f"unsupported protected filesystem entry: {child_label}")
    return records


def fingerprint_protected_paths(manifest_path: Path = PROTECTED_MANIFEST) -> dict[str, Any]:
    manifest = _read_json(manifest_path)
    entries: list[dict[str, Any]] = []
    for spec in manifest.get("paths", []):
        if not isinstance(spec, dict) or spec.get("kind") not in ("tree", "file_or_missing"):
            raise BaselineError(f"invalid protected-path record: {spec}")
        target = _spec_path(spec)
        entries.extend(_path_records(target, str(spec["path"])))
    entries.sort(key=lambda item: item["path"])
    return {
        "schema_version": 1,
        "captured_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "repository_head": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
        ).strip(),
        "protected_manifest_sha256": _sha256(manifest_path.read_bytes()),
        "entry_count": len(entries),
        "file_count": sum(entry["kind"] == "file" for entry in entries),
        "entries": entries,
    }


def _debug_output_path(value: str) -> Path:
    requested = Path(value)
    if not requested.is_absolute():
        requested = REPO_ROOT / requested
    path = Path(os.path.abspath(requested))
    debug_root = Path(os.path.abspath(REPO_ROOT / ".debug"))
    if path == debug_root or debug_root not in path.parents:
        raise BaselineError("fingerprint outputs must be written under repository .debug/")
    if debug_root.is_symlink():
        raise BaselineError("repository .debug/ cannot be a symbolic link")

    relative_parts = path.relative_to(debug_root).parts
    current = debug_root
    for part in relative_parts:
        current = current / part
        if current.is_symlink():
            raise BaselineError("fingerprint output path cannot traverse symbolic links")
        if current.exists() and current != path and not current.is_dir():
            raise BaselineError("fingerprint output parent must be a directory")
    return path


def capture_snapshot(output: Path) -> dict[str, Any]:
    output = _debug_output_path(str(output))
    if output.exists() or output.is_symlink():
        raise BaselineError(f"refusing to overwrite existing snapshot: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    # Recheck after creating missing directories; do not follow a link introduced
    # between the initial validation and the write.
    output = _debug_output_path(str(output))
    snapshot = fingerprint_protected_paths()
    payload = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    try:
        with output.open("x", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError as error:
        raise BaselineError(f"refusing to overwrite existing snapshot: {output}") from error
    summary_fields = ("repository_head", "entry_count", "file_count", "captured_at")
    return {key: snapshot[key] for key in summary_fields}


def verify_snapshot(
    snapshot_path: Path,
    manifest_path: Path = PROTECTED_MANIFEST,
) -> dict[str, Any]:
    snapshot_path = _repo_path(snapshot_path)
    manifest_path = _repo_path(manifest_path)
    snapshot = _read_json(snapshot_path)
    current = fingerprint_protected_paths(manifest_path)
    before_by_path = {entry["path"]: entry for entry in snapshot.get("entries", [])}
    current_by_path = {entry["path"]: entry for entry in current.get("entries", [])}
    before_keys = set(before_by_path)
    current_keys = set(current_by_path)
    added = sorted(current_keys - before_keys)
    missing = sorted(before_keys - current_keys)
    changed = sorted(
        path for path in before_keys & current_keys if before_by_path[path] != current_by_path[path]
    )
    manifest_changed = snapshot.get("protected_manifest_sha256") != current.get(
        "protected_manifest_sha256"
    )
    result = {
        "snapshot": str(snapshot_path),
        "unchanged": not added and not missing and not changed and not manifest_changed,
        "added_paths": added,
        "missing_paths": missing,
        "changed_paths": changed,
        "protected_manifest_changed": manifest_changed,
    }
    if not result["unchanged"]:
        raise BaselineError(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    case_parser = commands.add_parser("case-check", help="validate frozen H0 cases and inputs")
    case_parser.add_argument("--manifest", type=Path, default=CASE_MANIFEST)
    capture_parser = commands.add_parser("protect-capture", help="capture protected fingerprints")
    capture_parser.add_argument("--output", type=Path, required=True)
    verify_parser = commands.add_parser("protect-verify", help="compare protected fingerprints")
    verify_parser.add_argument("--baseline", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "case-check":
            result = check_cases(args.manifest)
        elif args.command == "protect-capture":
            result = capture_snapshot(args.output)
        else:
            result = verify_snapshot(args.baseline)
    except (OSError, json.JSONDecodeError, BaselineError, subprocess.CalledProcessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
