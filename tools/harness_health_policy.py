"""Pure policy and baseline helpers for the Harness health gate."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


SEVERITY_RANKS = {"OK": 0, "INFO": 1, "STALE": 2, "DRIFT": 3}
PROMOTION_DECISIONS = {"PASS", "DEFER-TO-SPEC/TOOL", "REJECT"}
CLASSIFICATIONS = (
    "baseline_debt",
    "new_regression",
    "resolved",
    "current_ok",
)
_ISO_TIMESTAMP_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
_INTEGER_RE = re.compile(r"\b\d+\b")


class PolicyError(ValueError):
    """Raised when policy or baseline input is missing or invalid."""


def _value(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _require_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise PolicyError(f"{label} must be an object")
    return value


def _require_keys(value: Mapping[str, Any], keys: Sequence[str], label: str) -> None:
    missing = [key for key in keys if key not in value]
    if missing:
        raise PolicyError(f"{label} missing required keys: {', '.join(missing)}")


def validate_policy(policy: Any) -> Mapping[str, Any]:
    policy = _require_mapping(policy, "policy")
    _require_keys(
        policy,
        ("schema_version", "skill_budget", "context_budget", "tool_boundaries", "promotions"),
        "policy",
    )
    if policy["schema_version"] != 1:
        raise PolicyError("unsupported policy schema_version")
    skill_budget = _require_mapping(policy["skill_budget"], "policy.skill_budget")
    _require_keys(
        skill_budget,
        (
            "canonical_max",
            "router_max_bytes",
            "adapter_max_bytes",
            "semantic_similarity_threshold",
            "live_roots",
            "required_surfaces",
        ),
        "policy.skill_budget",
    )
    for key in ("canonical_max", "router_max_bytes", "adapter_max_bytes"):
        if not isinstance(skill_budget[key], int) or skill_budget[key] <= 0:
            raise PolicyError(f"policy.skill_budget.{key} must be a positive integer")
    threshold = skill_budget["semantic_similarity_threshold"]
    if not isinstance(threshold, (int, float)) or not 0 < threshold <= 1:
        raise PolicyError("semantic_similarity_threshold must be in (0, 1]")
    live_roots = _require_mapping(skill_budget["live_roots"], "policy.skill_budget.live_roots")
    if "shared" not in live_roots or "agents" not in live_roots:
        raise PolicyError("skill live_roots requires shared and agents")
    if not isinstance(skill_budget["required_surfaces"], list):
        raise PolicyError("required_surfaces must be an array")

    context_budget = _require_mapping(policy["context_budget"], "policy.context_budget")
    _require_keys(
        context_budget,
        ("breadcrumb_max_chars", "always_loaded_default_growth", "surfaces"),
        "policy.context_budget",
    )
    if not isinstance(context_budget["breadcrumb_max_chars"], int):
        raise PolicyError("breadcrumb_max_chars must be an integer")
    _require_mapping(context_budget["surfaces"], "policy.context_budget.surfaces")

    _require_mapping(policy["tool_boundaries"], "policy.tool_boundaries")
    promotions = _require_mapping(policy["promotions"], "policy.promotions")
    required_promotion = (
        "semantic_id",
        "decision",
        "evidence",
        "unique_responsibility",
        "delegates",
        "platform_strategy",
        "health_rules",
        "decided_on",
    )
    for name, raw in promotions.items():
        record = _require_mapping(raw, f"policy.promotions.{name}")
        _require_keys(record, required_promotion, f"policy.promotions.{name}")
        if record["semantic_id"] != name:
            raise PolicyError(f"promotion semantic_id mismatch for {name}")
        if record["decision"] not in PROMOTION_DECISIONS:
            raise PolicyError(f"invalid promotion decision for {name}")
        for key in ("evidence", "delegates", "health_rules"):
            if not isinstance(record[key], list):
                raise PolicyError(f"promotion {name} {key} must be an array")
        if record["decision"] == "PASS" and not isinstance(record.get("canonical_owner"), str):
            raise PolicyError(f"PASS promotion {name} requires canonical_owner")
        if record["decision"] in {"DEFER-TO-SPEC/TOOL", "REJECT"}:
            if not isinstance(record.get("forbidden_live_paths"), list):
                raise PolicyError(f"{record['decision']} promotion {name} requires forbidden_live_paths")
        if record["decision"] == "DEFER-TO-SPEC/TOOL" and not isinstance(record.get("substitutes"), list):
            raise PolicyError(f"DEFER promotion {name} requires substitutes")
    always_gate = policy.get("always_gate_check_ids", [])
    if not isinstance(always_gate, list) or not all(isinstance(item, str) for item in always_gate):
        raise PolicyError("always_gate_check_ids must be an array of strings")
    return policy


def validate_baseline(baseline: Any) -> Mapping[str, Any]:
    baseline = _require_mapping(baseline, "baseline")
    _require_keys(
        baseline,
        (
            "schema_version",
            "captured_at",
            "source_commit",
            "policy_sha256",
            "generator",
            "inventory",
            "finding_instances",
        ),
        "baseline",
    )
    if baseline["schema_version"] != 1:
        raise PolicyError("unsupported baseline schema_version")
    _require_mapping(baseline["inventory"], "baseline.inventory")
    instances = baseline["finding_instances"]
    if not isinstance(instances, list):
        raise PolicyError("baseline.finding_instances must be an array")
    for index, instance in enumerate(instances):
        instance = _require_mapping(instance, f"baseline.finding_instances[{index}]")
        _require_keys(
            instance,
            ("key", "domain", "check_id", "severity", "severity_rank"),
            f"baseline.finding_instances[{index}]",
        )
        severity = instance["severity"]
        if severity not in SEVERITY_RANKS:
            raise PolicyError(f"unknown severity in baseline: {severity}")
        if instance["severity_rank"] != SEVERITY_RANKS[severity]:
            raise PolicyError(f"severity rank mismatch for baseline key {instance['key']}")
    return baseline


def load_json(path: Path, label: str) -> Mapping[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            value = json.load(handle)
    except FileNotFoundError as exc:
        raise PolicyError(f"missing {label}: {path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise PolicyError(f"invalid {label}: {path}: {exc}") from exc
    return _require_mapping(value, label)


def policy_sha256(policy: Mapping[str, Any]) -> str:
    payload = json.dumps(policy, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def normalize_repo_path(path: Any) -> str:
    normalized = str(path).replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.lstrip("/")


def normalize_detail_key(detail: Any) -> str:
    normalized = _ISO_TIMESTAMP_RE.sub("", str(detail or "").lower())
    normalized = _INTEGER_RE.sub("", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip(" |:-")
    return normalized or "finding"


def detail_fingerprint(detail: Any) -> str:
    normalized = normalize_detail_key(detail)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _severity(item: Any) -> str:
    severity = str(_value(item, "severity", "")).upper()
    if severity not in SEVERITY_RANKS:
        raise PolicyError(f"unknown severity: {severity or '<empty>'}")
    return severity


def expand_finding_instances(findings: Iterable[Any]) -> list[dict[str, Any]]:
    instances: list[dict[str, Any]] = []
    for finding in findings:
        domain = str(_value(finding, "domain", ""))
        check_id = str(_value(finding, "check_id", ""))
        fix_category = str(_value(finding, "fix_category", ""))
        if not domain or not check_id or not fix_category:
            raise PolicyError("finding requires domain, check_id, and fix_category")
        severity = _severity(finding)
        paths = sorted(
            {normalize_repo_path(path) for path in (_value(finding, "paths", ()) or ()) if str(path)}
        )
        detail_token = "d:" + detail_fingerprint(_value(finding, "detail", ""))
        identities = [path + "|" + detail_token for path in paths] if paths else [detail_token]
        for identity in identities:
            instances.append(
                {
                    "key": "|".join((domain, check_id, fix_category, identity)),
                    "domain": domain,
                    "check_id": check_id,
                    "severity": severity,
                    "severity_rank": SEVERITY_RANKS[severity],
                    "fix_category": fix_category,
                    "path": identity.rsplit("|d:", 1)[0] if paths else None,
                    "detail": str(_value(finding, "detail", "")),
                }
            )
    return instances


def classify_instances(
    current_instances: Iterable[Mapping[str, Any]],
    baseline_instances: Iterable[Mapping[str, Any]],
    always_gate_check_ids: Iterable[str] = (),
) -> list[dict[str, Any]]:
    always_gate = set(always_gate_check_ids)
    current = {str(item["key"]): dict(item) for item in current_instances}
    baseline = {str(item["key"]): dict(item) for item in baseline_instances}
    classified: list[dict[str, Any]] = []

    for key in sorted(current):
        item = current[key]
        severity = _severity(item)
        rank = SEVERITY_RANKS[severity]
        item["severity"] = severity
        item["severity_rank"] = rank
        previous = baseline.get(key)
        if item.get("check_id") in always_gate and rank >= SEVERITY_RANKS["STALE"]:
            classification = "new_regression"
        elif previous is None:
            classification = "new_regression" if rank >= SEVERITY_RANKS["STALE"] else "current_ok"
        elif rank > int(previous["severity_rank"]):
            classification = "new_regression"
        elif rank >= SEVERITY_RANKS["STALE"]:
            classification = "baseline_debt"
        else:
            classification = "current_ok"
        item["classification"] = classification
        item["baseline_severity"] = previous.get("severity") if previous else None
        classified.append(item)

    for key in sorted(set(baseline) - set(current)):
        item = dict(baseline[key])
        item["classification"] = "resolved"
        item["baseline_severity"] = item.get("severity")
        classified.append(item)
    return classified


def summarize_classification(classified: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    summary = {name: 0 for name in CLASSIFICATIONS}
    for item in classified:
        classification = item.get("classification")
        if classification not in summary:
            raise PolicyError(f"unknown classification: {classification}")
        summary[classification] += 1
    summary["exit_code"] = 1 if summary["new_regression"] else 0
    return summary
