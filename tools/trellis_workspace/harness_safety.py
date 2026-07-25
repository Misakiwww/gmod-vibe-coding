from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Protocol, Sequence


SEVERITIES = frozenset({"OK", "INFO", "STALE", "DRIFT"})
FIX_CATEGORIES = frozenset({"safe-auto", "category-gated", "accept-and-update", "suppress"})
MODES = ("observe", "enforce-single-writer", "enforce-multi-writer")
EVIDENCE_STATUSES = frozenset({"ok", "unavailable", "corrupt"})
E2E_KINDS = frozenset({
    "concurrent-commit", "cas-race", "daemon-crash", "checkpoint-crash",
    "update-crash", "external-git-recovery",
})
DOMAINS = ("workspace-safety", "update-convergence", "transaction-convergence")


class SafetyError(ValueError):
    pass


def _utc(value: str | datetime) -> datetime:
    result = datetime.fromisoformat(value) if isinstance(value, str) else value
    if result.tzinfo is None:
        raise SafetyError("timestamps must be timezone-aware")
    return result.astimezone(timezone.utc)


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class WorkspaceSafetyPolicy:
    schema_version: int
    cadence_seconds: int
    single_days: int
    single_samples: int
    multi_days: int
    multi_samples: int
    required_e2e: tuple[str, ...] = tuple(sorted(E2E_KINDS))
    manual_only_checks: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise SafetyError("unsupported policy schema_version")
        if min(self.cadence_seconds, self.single_days, self.single_samples,
               self.multi_days, self.multi_samples) <= 0:
            raise SafetyError("policy thresholds must be positive")
        if tuple(sorted(set(self.required_e2e))) != tuple(sorted(E2E_KINDS)):
            raise SafetyError("required_e2e must be the exact stable E2E enum")

    def content(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "cadence_seconds": self.cadence_seconds,
            "single_days": self.single_days,
            "single_samples": self.single_samples,
            "multi_days": self.multi_days,
            "multi_samples": self.multi_samples,
            "required_e2e": list(self.required_e2e),
            "manual_only_checks": list(self.manual_only_checks),
        }

    @property
    def policy_hash(self) -> str:
        return digest(self.content())

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "WorkspaceSafetyPolicy":
        allowed = {"schema_version", "cadence_seconds", "single_days", "single_samples",
                   "multi_days", "multi_samples", "required_e2e", "manual_only_checks",
                   "policy_sha256"}
        if set(value) - allowed:
            raise SafetyError("unknown policy fields")
        required = allowed - {"policy_sha256", "manual_only_checks"}
        if not required <= set(value):
            raise SafetyError("policy fields are missing")
        policy = cls(
            int(value["schema_version"]), int(value["cadence_seconds"]),
            int(value["single_days"]), int(value["single_samples"]),
            int(value["multi_days"]), int(value["multi_samples"]),
            tuple(value["required_e2e"]), tuple(value.get("manual_only_checks", ())),
        )
        claimed = value.get("policy_sha256")
        if claimed is not None and claimed != policy.policy_hash:
            raise SafetyError("policy_sha256 does not match canonical policy")
        return policy


@dataclass(frozen=True)
class EvidenceSnapshot:
    schema_version: int
    source: str
    status: str
    project_id: str
    snapshot_at: str
    source_commit: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    payload_digest: str | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != 1 or self.status not in EVIDENCE_STATUSES:
            raise SafetyError("invalid evidence schema or status")
        if not self.source or not self.project_id or not self.source_commit:
            raise SafetyError("evidence provenance is required")
        _utc(self.snapshot_at)
        if self.status == "ok":
            if self.error is not None or self.payload_digest != digest(self.payload):
                raise SafetyError("ok evidence requires a valid payload digest")
        elif not self.error or self.payload:
            raise SafetyError("failed evidence requires error and empty payload")

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "EvidenceSnapshot":
        fields = set(cls.__dataclass_fields__)
        if set(value) != fields:
            raise SafetyError("evidence fields must match schema exactly")
        return cls(**dict(value))


class EvidenceAdapter(Protocol):
    def read(self, snapshot_at: datetime) -> EvidenceSnapshot: ...


@dataclass(frozen=True)
class EvidenceAdapters:
    daemon_session: EvidenceAdapter
    lease_dirty: EvidenceAdapter
    checkpoint_rescue: EvidenceAdapter
    commit_receipt_ref: EvidenceAdapter
    update_local_fork: EvidenceAdapter
    git_guard: EvidenceAdapter
    transaction_history: EvidenceAdapter

    def collect(self, snapshot_at: datetime) -> tuple[EvidenceSnapshot, ...]:
        when = _utc(snapshot_at)
        snapshots: list[EvidenceSnapshot] = []
        for name in self.__dataclass_fields__:
            adapter = getattr(self, name)
            try:
                snap = adapter.read(when)
            except Exception as exc:  # adapter failure becomes evidence, never an empty success
                snap = EvidenceSnapshot(1, name, "corrupt", "unknown", when.isoformat(),
                                        "unknown", {}, None, str(exc))
            snapshots.append(snap)
        return tuple(snapshots)


@dataclass(frozen=True)
class EvidenceRef:
    source: str
    entity_type: str
    entity_id: str
    digest: str
    observed_at: str
    commit: str | None = None

    def as_mapping(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass(frozen=True)
class SafetyFinding:
    finding_id: str
    domain: str
    check_id: str
    severity: str
    fix_category: str
    detail: str
    refs: tuple[EvidenceRef, ...]
    manual_only: bool = False

    def __post_init__(self) -> None:
        if self.domain not in DOMAINS or self.severity not in SEVERITIES:
            raise SafetyError("invalid finding domain or severity")
        if self.fix_category not in FIX_CATEGORIES:
            raise SafetyError("invalid finding fix category")

    def as_mapping(self) -> dict[str, Any]:
        return {"finding_id": self.finding_id, "domain": self.domain,
                "check_id": self.check_id, "severity": self.severity,
                "fix_category": self.fix_category, "detail": self.detail,
                "refs": [item.as_mapping() for item in self.refs],
                "manual_only": self.manual_only}


def _ref(snapshot: EvidenceSnapshot, entity_type: str, entity_id: str, value: Any) -> EvidenceRef:
    return EvidenceRef(snapshot.source, entity_type, entity_id, digest(value),
                       snapshot.snapshot_at, snapshot.source_commit)


def _finding(domain: str, check: str, severity: str, detail: str,
             snapshot: EvidenceSnapshot, entity_type: str = "snapshot",
             entity_id: str | None = None, *, manual: bool = False,
             fix: str = "category-gated") -> SafetyFinding:
    identity = entity_id or snapshot.source
    refs = (_ref(snapshot, entity_type, identity, snapshot.payload if snapshot.status == "ok" else snapshot.error),)
    finding_id = digest({"domain": domain, "check": check, "entity": identity,
                         "refs": [r.digest for r in refs]})[:24]
    return SafetyFinding(finding_id, domain, check, severity, fix, detail, refs, manual)


def _bad_status(domain: str, snapshot: EvidenceSnapshot) -> list[SafetyFinding]:
    if snapshot.status == "ok":
        return []
    return [_finding(domain, "evidence-" + snapshot.status, "DRIFT",
                     snapshot.error or "evidence unavailable", snapshot, manual=True)]


def scan_workspace(snapshots: Mapping[str, EvidenceSnapshot]) -> list[SafetyFinding]:
    result: list[SafetyFinding] = []
    names = ("daemon_session", "lease_dirty", "checkpoint_rescue", "commit_receipt_ref", "git_guard")
    for name in names:
        snap = snapshots[name]
        result.extend(_bad_status("workspace-safety", snap))
        if snap.status != "ok":
            continue
        p = snap.payload
        for item in p.get("sessions", ()):
            if not item.get("binding") or item.get("state") in {"frozen", "recovery-required"}:
                result.append(_finding("workspace-safety", "session-binding-or-state", "DRIFT",
                                       "session lacks binding or is recovery blocked", snap, "session", str(item.get("session_id"))))
        for item in p.get("leases", ()):
            if not item.get("owner_valid", False) or not item.get("dirty_matches", False):
                result.append(_finding("workspace-safety", "lease-dirty-mismatch", "DRIFT",
                                       "lease ownership or dirty evidence mismatched", snap, "lease", str(item.get("path"))))
        for item in p.get("commit_requests", ()):
            if item.get("status") == "pending" and not item.get("checkpoint_valid", False):
                result.append(_finding("workspace-safety", "pending-commit-without-checkpoint", "DRIFT",
                                       "pending commit lacks checkpoint", snap, "commit", str(item.get("request_id"))))
            if item.get("status") == "completed" and not item.get("receipt_ref_match", False):
                result.append(_finding("workspace-safety", "receipt-ref-mismatch", "DRIFT",
                                       "completed commit receipt/ref mismatch", snap, "commit", str(item.get("request_id")), manual=True))
        if p.get("unauthorized_identity_change"):
            result.append(_finding("workspace-safety", "unauthorized-git-identity", "DRIFT",
                                   "unauthorized HEAD/index/ref change", snap, manual=True))
        if p.get("status") in {"frozen", "recovery-required"} or p.get("break_glass_audit_pending"):
            result.append(_finding("workspace-safety", "git-guard-recovery", "DRIFT",
                                   "git guard requires recovery audit", snap, manual=True))
    return result


def scan_update(snapshots: Mapping[str, EvidenceSnapshot]) -> list[SafetyFinding]:
    snap = snapshots["update_local_fork"]
    result = _bad_status("update-convergence", snap)
    if snap.status != "ok": return result
    active = [x for x in snap.payload.get("updates", ()) if x.get("state") not in {"converged", "rolled-back"}]
    if len(active) > 1:
        result.append(_finding("update-convergence", "multiple-active-updates", "DRIFT",
                               "more than one update is active", snap))
    for item in active:
        state = item.get("state")
        ident = str(item.get("update_id"))
        if state in {"materializing", "committing", "recovery-required"} and not item.get("checkpoint_or_journal_valid"):
            result.append(_finding("update-convergence", "update-recovery-evidence-missing", "DRIFT",
                                   "unfinished update lacks recovery evidence", snap, "update", ident, manual=True))
        if item.get("manual_resolution") or item.get("classification") in {"both-changed", "tombstone"}:
            result.append(_finding("update-convergence", "update-manual-resolution", "STALE",
                                   "update requires manual resolution", snap, "update", ident, manual=True,
                                   fix="accept-and-update"))
        if item.get("sidecar_drift") or item.get("converged") and not item.get("receipt_ref_match"):
            result.append(_finding("update-convergence", "update-convergence-mismatch", "DRIFT",
                                   "sidecar or receipt/ref convergence mismatched", snap, "update", ident, manual=True))
    return result


def scan_transaction(snapshots: Mapping[str, EvidenceSnapshot]) -> list[SafetyFinding]:
    snap = snapshots["transaction_history"]
    result = _bad_status("transaction-convergence", snap)
    if snap.status != "ok": return result
    p = snap.payload
    checks = (
        ("stale_pending", "stale-pending", "stale pending request"),
        ("event_gaps", "event-gap", "event chain has a gap"),
        ("epoch_mismatches", "epoch-mismatch", "entity epoch/session mismatched"),
        ("orphan_entities", "orphan-entity", "runtime entity is orphaned"),
        ("duplicate_request_ids", "duplicate-request", "request identity is duplicated"),
        ("recovery_without_rescue", "recovery-without-rescue", "recovery-required entity lacks rescue/audit"),
    )
    for key, check, detail in checks:
        for ident in p.get(key, ()):
            result.append(_finding("transaction-convergence", check, "DRIFT", detail,
                                   snap, "runtime", str(ident), manual=key == "recovery_without_rescue"))
    return result


@dataclass(frozen=True)
class SafetySample:
    schema_version: int
    sample_id: str
    project_id: str
    mode: str
    policy_hash: str
    source_commit: str
    observed_at: str
    findings_digest: str
    finding_records: tuple[Mapping[str, Any], ...]
    report_validity: str
    report_digest: str
    valid: bool
    provenance: tuple[Mapping[str, Any], ...] = ()
    e2e_receipts: tuple[Mapping[str, Any], ...] = ()
    independent_reviews: tuple[Mapping[str, Any], ...] = ()

    def __post_init__(self) -> None:
        if self.schema_version != 1 or self.report_validity not in {"valid", "error"}:
            raise SafetyError("invalid sample schema/report validity")
        if self.mode not in MODES or not all((self.sample_id, self.project_id, self.policy_hash,
                                              self.source_commit, self.report_digest)):
            raise SafetyError("invalid sample identity")
        _utc(self.observed_at)

    def _stable_findings(self) -> list[dict[str, Any]]:
        return [{key: value for key, value in item.items() if key != "detail"}
                for item in self.finding_records]

    def expected_report_digest(self) -> str:
        body = {
            "schema_version": self.schema_version, "project_id": self.project_id,
            "source_commit": self.source_commit, "policy_hash": self.policy_hash,
            "validity": self.report_validity, "findings": self._stable_findings(),
            "sample": {"project_id": self.project_id, "mode": self.mode,
                       "policy_hash": self.policy_hash, "source_commit": self.source_commit,
                       "observed_at": self.observed_at, "findings_digest": self.findings_digest,
                       "valid": self.valid},
            "provenance": self.provenance,
        }
        return digest(body)

    def evidence_valid(self) -> bool:
        if self.findings_digest != digest(self._stable_findings()):
            return False
        if self.report_digest != self.expected_report_digest():
            return False
        blocking = any(
            item.get("severity") == "DRIFT" or item.get("manual_only") is True
            for item in self.finding_records
        )
        return self.valid and self.report_validity == "valid" and not blocking


@dataclass(frozen=True)
class SafetyReport:
    schema_version: int
    project_id: str
    source_commit: str
    policy_hash: str
    generated_at: str
    validity: str
    findings: tuple[SafetyFinding, ...]
    sample: SafetySample
    provenance: tuple[Mapping[str, Any], ...]
    report_digest: str


def build_report(policy: WorkspaceSafetyPolicy, adapters: EvidenceAdapters, *, mode: str,
                 source_commit: str, snapshot_at: datetime, generated_at: datetime | None = None,
                 e2e_receipts: Sequence[Mapping[str, Any]] = (),
                 independent_reviews: Sequence[Mapping[str, Any]] = ()) -> SafetyReport:
    if mode not in MODES: raise SafetyError("invalid mode")
    when = _utc(snapshot_at)
    snaps = adapters.collect(when)
    project_ids = {x.project_id for x in snaps}
    commits = {x.source_commit for x in snaps}
    aligned = (len(project_ids) == 1 and "unknown" not in project_ids and len(commits) == 1
               and commits == {source_commit} and all(_utc(x.snapshot_at) == when for x in snaps))
    by = {x.source: x for x in snaps}
    required = set(EvidenceAdapters.__dataclass_fields__)
    if set(by) != required:
        aligned = False
        for missing in sorted(required - set(by)):
            by[missing] = EvidenceSnapshot(1, missing, "unavailable", next(iter(project_ids), "unknown"),
                                           when.isoformat(), source_commit, {}, None, "missing adapter snapshot")
    findings = scan_workspace(by) + scan_update(by) + scan_transaction(by)
    if not aligned:
        anchor = next(iter(by.values()))
        findings.append(_finding("transaction-convergence", "snapshot-provenance-mismatch", "DRIFT",
                                 "adapter snapshots do not share project/time/source commit", anchor, manual=True))
    findings = sorted(findings, key=lambda x: (x.domain, x.check_id, x.finding_id))
    finding_records = tuple(x.as_mapping() for x in findings)
    stable_findings = [
        {key: value for key, value in item.items() if key != "detail"}
        for item in finding_records
    ]
    f_digest = digest(stable_findings)
    valid = (aligned and all(x.status == "ok" for x in snaps)
             and not any(x.severity == "DRIFT" or x.manual_only for x in findings))
    sample_body = {"project_id": next(iter(project_ids), "unknown"), "mode": mode,
                   "policy_hash": policy.policy_hash, "source_commit": source_commit,
                   "observed_at": when.isoformat(), "findings_digest": f_digest,
                   "valid": valid, "e2e_receipts": list(e2e_receipts),
                   "independent_reviews": list(independent_reviews)}
    provenance = tuple(sorted(({"source": x.source, "status": x.status,
                                "payload_digest": x.payload_digest, "source_commit": x.source_commit,
                                "snapshot_at": x.snapshot_at} for x in snaps), key=lambda x: x["source"]))
    stable = {"schema_version": 1, "project_id": sample_body["project_id"], "source_commit": source_commit,
              "policy_hash": policy.policy_hash, "validity": "valid" if valid else "error",
              "findings": stable_findings,
              "sample": {key: value for key, value in sample_body.items()
                         if key not in {"e2e_receipts", "independent_reviews"}},
              "provenance": provenance}
    report_hash = digest(stable)
    sample = SafetySample(1, digest(sample_body)[:24], sample_body["project_id"], mode,
                          policy.policy_hash, source_commit, when.isoformat(), f_digest,
                          finding_records, "valid" if valid else "error", report_hash, valid,
                          provenance, tuple(e2e_receipts), tuple(independent_reviews))
    return SafetyReport(1, sample.project_id, source_commit, policy.policy_hash,
                        _utc(generated_at or datetime.now(timezone.utc)).isoformat(),
                        stable["validity"], tuple(findings), sample, provenance, report_hash)


@dataclass(frozen=True)
class PromotionDecision:
    current_mode: str
    recommended_mode: str
    action: str
    eligible: bool
    blockers: tuple[str, ...]
    window_samples: int
    window_seconds: int


def _valid_suffix(samples: Sequence[SafetySample], policy: WorkspaceSafetyPolicy,
                  now: datetime, expected_mode: str) -> tuple[list[SafetySample], list[str]]:
    blockers: list[str] = []
    if not samples: return [], ["history-empty"]
    ids = [x.sample_id for x in samples]
    receipt_ids: set[str] = set()
    if len(ids) != len(set(ids)): blockers.append("duplicate-sample-id")
    ordered = list(samples)
    if ordered != sorted(ordered, key=lambda x: _utc(x.observed_at)): blockers.append("history-out-of-order")
    suffix: list[SafetySample] = []
    previous: SafetySample | None = None
    for sample in reversed(ordered):
        when = _utc(sample.observed_at)
        if when > now:
            blockers.append("future-sample")
            break
        if not sample.evidence_valid():
            blockers.append("invalid-sample")
            break
        if sample.mode != expected_mode:
            blockers.append("sample-mode-mismatch")
            break
        if sample.policy_hash != policy.policy_hash:
            blockers.append("policy-hash-drift")
            break
        if suffix and _utc(suffix[-1].observed_at) - when > timedelta(seconds=policy.cadence_seconds):
            break
        if previous and sample.project_id != previous.project_id:
            break
        suffix.append(sample); previous = sample
        for receipt in sample.e2e_receipts:
            rid = str(receipt.get("receipt_id", ""))
            if not rid or rid in receipt_ids: blockers.append("duplicate-or-missing-e2e-receipt-id")
            receipt_ids.add(rid)
    suffix.reverse()
    return suffix, blockers


def evaluate_promotion(policy: WorkspaceSafetyPolicy, samples: Sequence[SafetySample], *,
                       current_mode: str, now: datetime) -> PromotionDecision:
    if current_mode not in MODES: raise SafetyError("invalid current mode")
    suffix, blockers = _valid_suffix(samples, policy, _utc(now), current_mode)
    count = len(suffix)
    seconds = 0 if count < 2 else int((_utc(suffix[-1].observed_at) - _utc(suffix[0].observed_at)).total_seconds())
    latest_invalid = not samples or not samples[-1].evidence_valid()
    if latest_invalid or blockers:
        target = {"enforce-multi-writer": "enforce-single-writer",
                  "enforce-single-writer": "observe", "observe": "observe"}[current_mode]
        return PromotionDecision(current_mode, target, "freeze-and-degrade", False,
                                 tuple(sorted(set(blockers or ["latest-sample-invalid"]))), count, seconds)
    if current_mode == "observe":
        eligible = count >= policy.single_samples and seconds >= policy.single_days * 86400
        return PromotionDecision(current_mode, "enforce-single-writer" if eligible else current_mode,
                                 "recommend-promotion" if eligible else "hold", eligible,
                                 () if eligible else ("single-window-incomplete",), count, seconds)
    if current_mode == "enforce-single-writer":
        coverage: set[str] = set()
        reviews = False
        seen: set[str] = set()
        for sample in suffix:
            sample_time = _utc(sample.observed_at)
            for receipt in sample.e2e_receipts:
                rid, kind = str(receipt.get("receipt_id", "")), receipt.get("kind")
                try:
                    receipt_time = _utc(str(receipt.get("observed_at", "")))
                except (SafetyError, ValueError):
                    receipt_time = datetime.min.replace(tzinfo=timezone.utc)
                if (rid in seen or kind not in E2E_KINDS or receipt.get("result") != "PASS"
                    or receipt.get("project_id") != sample.project_id
                    or receipt.get("policy_hash") != policy.policy_hash
                    or receipt_time != sample_time):
                    blockers.append("invalid-e2e-receipt")
                seen.add(rid); coverage.add(str(kind))
            for review in sample.independent_reviews:
                try:
                    review_time = _utc(str(review.get("observed_at", "")))
                except (SafetyError, ValueError):
                    review_time = datetime.min.replace(tzinfo=timezone.utc)
                if (review.get("report_digest") == sample.report_digest
                    and review.get("policy_hash") == policy.policy_hash
                    and review.get("project_id") == sample.project_id
                    and review.get("result") == "APPROVE"
                    and review.get("independent") is True
                    and bool(review.get("reviewer_id"))
                    and review_time == sample_time):
                    reviews = True
        eligible = (count >= policy.multi_samples and seconds >= policy.multi_days * 86400
                    and coverage == E2E_KINDS and reviews and not blockers)
        missing = sorted(E2E_KINDS - coverage)
        reasons = blockers + (["missing-e2e:" + ",".join(missing)] if missing else []) + ([] if reviews else ["independent-review-missing"])
        if not eligible and not reasons: reasons = ["multi-window-incomplete"]
        return PromotionDecision(current_mode, "enforce-multi-writer" if eligible else current_mode,
                                 "recommend-promotion" if eligible else "hold", eligible,
                                 tuple(sorted(set(reasons))), count, seconds)
    return PromotionDecision(current_mode, current_mode, "hold", False,
                             ("already-highest-mode",), count, seconds)
