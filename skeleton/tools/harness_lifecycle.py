#!/usr/bin/env python3
"""Harness platform lifecycle checker and receipt-gated handoff consumer."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping

try:
    from tools.trellis_workspace.integration import IntegrationError, load_platform_lifecycle, load_update_contract
    from tools.trellis_workspace.lifecycle import (
        HARDENING_COMMIT,
        LifecycleError,
        apply_projection,
        build_consumption_plan,
        load_handoff,
        mark_handoff_consumed,
        public_consumption_plan,
        validate_consumption_plan_document,
        validate_sidecar_inventory_document,
    )
except ImportError:  # pragma: no cover - direct invocation from tools/
    from trellis_workspace.integration import IntegrationError, load_platform_lifecycle, load_update_contract
    from trellis_workspace.lifecycle import (
        HARDENING_COMMIT, LifecycleError, apply_projection, build_consumption_plan,
        load_handoff, mark_handoff_consumed, public_consumption_plan,
        validate_consumption_plan_document, validate_sidecar_inventory_document,
    )


REPO_ROOT = Path(__file__).resolve().parent.parent
TASK_ID = "07-22-harness-platform-lifecycle"
DEFAULT_REQUEST_ID = "lifecycle-07-22-hardening-v1"
HANDOFF_PATH = REPO_ROOT / ".trellis" / "tasks" / "07-22-claude-harness-hardening" / "research" / "update-handoff.json"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


def _plan_summary(plan: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "status": "ready",
        "plan_hash": plan["plan_hash"],
        "source_handoff_hash": plan["source_handoff_hash"],
        "work_commit": plan["work_commit"],
        "work_parent": plan["work_parent"],
        "current_ref": plan["current_ref"],
        "current_head_before_apply": plan["current_head_before_apply"],
        "registry_before_hash": plan["registry_before_hash"],
        "registry_after_hash": plan["registry_after_hash"],
        "publication_paths": plan["publication_paths"],
        "baseline_debt_paths": plan.get("_baseline_debt_paths", []),
        "public_fields": sorted(public_consumption_plan(plan)),
        "sidecar_count": plan.get("_sidecar_count"),
        "legacy_sidecar_digest": plan.get("_legacy_sidecar_digest"),
        "manifest_v1_digest": plan.get("_manifest_v1_digest"),
        "permission_digest": plan.get("_permission_digest"),
        "inventory_count": plan.get("_inventory_document", {}).get("count"),
    }


def _load_tracked_evidence(root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    task_research = root / ".trellis/tasks/07-22-harness-platform-lifecycle/research"
    tracked_inventory = json.loads((task_research / "claude-sidecar-inventory.json").read_text(encoding="utf-8"))
    tracked_plan = json.loads((task_research / "hardening-consumption-plan.json").read_text(encoding="utf-8"))
    validate_sidecar_inventory_document(tracked_inventory)
    validate_consumption_plan_document(tracked_plan)
    return tracked_inventory, tracked_plan


def _require_tracked_plan(root: Path, plan: Mapping[str, Any]) -> None:
    tracked_inventory, tracked_plan = _load_tracked_evidence(root)
    if tracked_inventory != plan.get("_inventory_document"):
        raise LifecycleError("tracked sidecar inventory is stale")
    if tracked_plan != public_consumption_plan(plan):
        raise LifecycleError("tracked consumption plan is stale")


def check(*, root: Path = REPO_ROOT, task_id: str = TASK_ID, handoff_path: Path = HANDOFF_PATH,
          work_commit: str = HARDENING_COMMIT, request_id: str = DEFAULT_REQUEST_ID) -> dict[str, Any]:
    """Read-only lifecycle validation.  No reports or registry files are written."""
    root = root.resolve()
    lifecycle_path = root / ".harness" / "shared" / "platform-lifecycle.json"
    contract_path = root / ".harness" / "shared" / "update-contract.json"
    try:
        lifecycle = load_platform_lifecycle(lifecycle_path)
        contract = load_update_contract(contract_path)
        handoff = load_handoff(handoff_path)
        plan = build_consumption_plan(
            root, handoff_path=handoff_path, task_id=task_id,
            work_commit=work_commit, request_id=request_id,
        )
        _require_tracked_plan(root, plan)
    except (IntegrationError, LifecycleError, OSError, ValueError) as exc:
        return {
            "schema_version": 1,
            "status": "error",
            "exit_code": 2,
            "error": str(exc),
        }
    return {
        "schema_version": 1,
        "status": "pending" if handoff.status == "pending" else handoff.status,
        "exit_code": 1 if plan.get("_baseline_debt_paths") else 0,
        "lifecycle": {
            "primary": lifecycle.primary,
            "fallbacks": list(lifecycle.fallbacks),
            "sync_platforms": list(lifecycle.sync_platforms()),
            "health_platforms": list(lifecycle.health_platforms()),
            "policy_sha256": lifecycle.policy_sha256,
        },
        "update_contract": {
            "managed_roots": list(contract.managed_roots),
            "preserved_legacy_roots": list(contract.preserved_legacy_roots),
            "contract_sha256": contract.contract_sha256,
        },
        "plan": _plan_summary(plan),
    }


def consume_handoff(*, root: Path = REPO_ROOT, task_id: str = TASK_ID, handoff_path: Path = HANDOFF_PATH,
                    work_commit: str = HARDENING_COMMIT, request_id: str,
                    preview: bool = True, publisher=None, receipt_store=None) -> tuple[int, dict[str, Any]]:
    try:
        plan = build_consumption_plan(
            root, handoff_path=handoff_path, task_id=task_id,
            work_commit=work_commit, request_id=request_id,
        )
        if preview:
            return 0, {"schema_version": 1, "status": "preview", "exit_code": 0, "plan": _plan_summary(plan)}
        _require_tracked_plan(Path(root).resolve(), plan)
        result = apply_projection(root, plan, publisher=publisher, receipt_store=receipt_store)
        if result.get("status") == "recovery-required":
            return 2, {"schema_version": 1, "status": "recovery-required", "exit_code": 2, "result": dict(result)}
        receipt_id = str(result.get("receipt_id", request_id))
        receipt_hash = str(result.get("receipt_hash", ""))
        new_head = str(result.get("new_head", ""))
        if not receipt_hash or not new_head:
            raise LifecycleError("publisher did not return canonical receipt hash/new_head")
        mark_handoff_consumed(handoff_path, receipt_id=receipt_id)
        return 0, {"schema_version": 1, "status": "consumed", "exit_code": 0,
                    "plan": _plan_summary(plan), "result": dict(result)}
    except (IntegrationError, LifecycleError, OSError, ValueError) as exc:
        return 2, {"schema_version": 1, "status": "error", "exit_code": 2, "error": str(exc)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check_parser = sub.add_parser("check")
    check_parser.add_argument("--json", action="store_true")
    check_parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    check_parser.add_argument("--handoff", type=Path, default=None)
    check_parser.add_argument("--work-commit", default=HARDENING_COMMIT)
    check_parser.add_argument("--request-id", default=DEFAULT_REQUEST_ID)

    consume = sub.add_parser("consume-handoff")
    mode = consume.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--apply", action="store_true")
    consume.add_argument("--json", action="store_true")
    consume.add_argument("--repo", type=Path, default=REPO_ROOT)
    consume.add_argument("--handoff", type=Path, default=None)
    consume.add_argument("--work-commit", default=HARDENING_COMMIT)
    consume.add_argument("--request-id", default=DEFAULT_REQUEST_ID)
    args = parser.parse_args(argv)
    handoff = args.handoff or (args.repo / ".trellis/tasks/07-22-claude-harness-hardening/research/update-handoff.json")
    if args.command == "check":
        result = check(root=args.repo, handoff_path=handoff, work_commit=args.work_commit, request_id=args.request_id)
        print(_json(result) if args.json else _json(result))
        return int(result.get("exit_code", 2))
    code, result = consume_handoff(
        root=args.repo, handoff_path=handoff, work_commit=args.work_commit,
        request_id=args.request_id, preview=args.preview,
    )
    print(_json(result) if args.json else _json(result))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
