from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from tools.trellis_workspace.harness_safety import (
    DOMAINS, E2E_KINDS, FIX_CATEGORIES, SEVERITIES, EvidenceAdapters,
    EvidenceSnapshot, SafetyError, SafetyFinding, SafetySample,
    WorkspaceSafetyPolicy, build_report, digest, evaluate_promotion,
)


NOW = datetime(2026, 7, 18, 12, tzinfo=timezone.utc)


class Adapter:
    def __init__(self, source, payload=None, *, status="ok", project="project", commit="head", error=None):
        self.source, self.payload, self.status = source, payload or {}, status
        self.project, self.commit, self.error = project, commit, error

    def read(self, snapshot_at):
        return EvidenceSnapshot(1, self.source, self.status, self.project, snapshot_at.isoformat(),
                                self.commit, self.payload if self.status == "ok" else {},
                                digest(self.payload) if self.status == "ok" else None,
                                self.error)


def policy(**changes):
    value = dict(schema_version=1, cadence_seconds=7200, single_days=7, single_samples=100,
                 multi_days=14, multi_samples=500, required_e2e=sorted(E2E_KINDS),
                 manual_only_checks=[])
    value.update(changes)
    return WorkspaceSafetyPolicy.from_mapping(value)


def adapters(**payloads):
    return EvidenceAdapters(*[
        Adapter(name, payloads.get(name, {})) for name in EvidenceAdapters.__dataclass_fields__
    ])


def sample(index, *, start=NOW - timedelta(days=15), mode="observe", valid=True,
           receipts=(), reviews=(), project="project", policy_hash=None):
    p = policy()
    at = start + timedelta(hours=index)
    normalized_receipts = tuple({**item, "observed_at": at.isoformat()} for item in receipts)
    records = ()
    result = SafetySample(1, f"s{index}", project, mode, policy_hash or p.policy_hash, "head",
                          at.isoformat(), digest(list(records)), records,
                          "valid" if valid else "error", "pending", valid, (),
                          normalized_receipts, ())
    result = replace(result, report_digest=result.expected_report_digest())
    normalized_reviews = tuple({**item,
                                "report_digest": result.report_digest if item.get("report_digest") == "self" else item.get("report_digest"),
                                "observed_at": at.isoformat()} for item in reviews)
    return replace(result, independent_reviews=normalized_reviews)


def test_report_is_order_independent_and_binds_policy_project_commit_and_evidence():
    p = policy()
    a = adapters(daemon_session={"sessions": []}, lease_dirty={"leases": []})
    one = build_report(p, a, mode="observe", source_commit="head", snapshot_at=NOW,
                       generated_at=NOW)
    two = build_report(p, a, mode="observe", source_commit="head", snapshot_at=NOW,
                       generated_at=NOW + timedelta(minutes=1))
    assert one.report_digest == two.report_digest
    assert one.generated_at != two.generated_at
    assert one.policy_hash == p.policy_hash and one.project_id == "project"
    assert [x["source"] for x in one.provenance] == sorted(EvidenceAdapters.__dataclass_fields__)


def test_workspace_domain_detects_orphan_session_lease_dirty_checkpoint_receipt_and_guard_redlines():
    a = adapters(
        daemon_session={"sessions": [{"session_id": "s", "binding": None, "state": "active"}]},
        lease_dirty={"leases": [{"path": "x", "owner_valid": False, "dirty_matches": False}]},
        commit_receipt_ref={"commit_requests": [
            {"request_id": "p", "status": "pending", "checkpoint_valid": False},
            {"request_id": "c", "status": "completed", "receipt_ref_match": False},
        ]},
        git_guard={"status": "recovery-required", "unauthorized_identity_change": True},
    )
    report = build_report(policy(), a, mode="observe", source_commit="head", snapshot_at=NOW)
    checks = {x.check_id for x in report.findings}
    assert {"session-binding-or-state", "lease-dirty-mismatch", "pending-commit-without-checkpoint",
            "receipt-ref-mismatch", "unauthorized-git-identity", "git-guard-recovery"} <= checks
    assert report.validity == "error"


def test_update_domain_detects_unfinished_update_sidecar_manual_resolution_and_receipt_ref_mismatch():
    a = adapters(update_local_fork={"updates": [
        {"update_id": "u1", "state": "materializing", "checkpoint_or_journal_valid": False,
         "classification": "both-changed", "manual_resolution": True, "sidecar_drift": True},
        {"update_id": "u2", "state": "committing", "checkpoint_or_journal_valid": True},
    ]})
    checks = {x.check_id for x in build_report(policy(), a, mode="observe", source_commit="head",
                                                snapshot_at=NOW).findings}
    assert {"multiple-active-updates", "update-recovery-evidence-missing",
            "update-manual-resolution", "update-convergence-mismatch"} <= checks


def test_transaction_domain_detects_stale_pending_event_gap_epoch_mismatch_and_recovery_without_rescue():
    a = adapters(transaction_history={
        "stale_pending": ["p"], "event_gaps": ["e"], "epoch_mismatches": ["m"],
        "orphan_entities": ["o"], "duplicate_request_ids": ["d"],
        "recovery_without_rescue": ["r"],
    })
    checks = {x.check_id for x in build_report(policy(), a, mode="observe", source_commit="head",
                                                snapshot_at=NOW).findings}
    assert {"stale-pending", "event-gap", "epoch-mismatch", "orphan-entity",
            "duplicate-request", "recovery-without-rescue"} <= checks


def test_missing_or_corrupt_adapter_evidence_is_blocking_not_empty():
    fields = []
    for name in EvidenceAdapters.__dataclass_fields__:
        fields.append(Adapter(name, status="corrupt", error="bad") if name == "git_guard" else Adapter(name))
    report = build_report(policy(), EvidenceAdapters(*fields), mode="observe", source_commit="head",
                          snapshot_at=NOW)
    assert report.validity == "error"
    assert any(x.check_id == "evidence-corrupt" for x in report.findings)


def test_single_writer_requires_continuous_seven_days_and_one_hundred_samples():
    p = policy(cadence_seconds=7200)
    start = NOW - timedelta(days=7)
    good = [sample(i, start=start, policy_hash=p.policy_hash) for i in range(0, 169)]
    decision = evaluate_promotion(p, good, current_mode="observe", now=NOW)
    assert decision.eligible and decision.recommended_mode == "enforce-single-writer"
    assert not evaluate_promotion(p, good[:-1], current_mode="observe", now=NOW).eligible
    gap = good[:50] + [replace(x, observed_at=(_dt(x.observed_at) + timedelta(hours=3)).isoformat()) for x in good[50:]]
    assert not evaluate_promotion(p, gap, current_mode="observe", now=NOW).eligible


def _dt(value): return datetime.fromisoformat(value)


def test_multi_writer_requires_fourteen_days_five_hundred_samples_all_e2e_and_independent_review():
    p = policy(cadence_seconds=3600, multi_samples=337)
    start = NOW - timedelta(days=14)
    receipts = tuple({"receipt_id": f"r-{kind}", "kind": kind, "result": "PASS",
                      "project_id": "project", "policy_hash": p.policy_hash} for kind in E2E_KINDS)
    reviews = ({"report_digest": "self", "policy_hash": p.policy_hash, "project_id": "project",
                "result": "APPROVE", "independent": True, "reviewer_id": "reviewer"},)
    history = [sample(i, start=start, mode="enforce-single-writer", policy_hash=p.policy_hash,
                      receipts=receipts if i == 336 else (), reviews=reviews if i == 336 else ())
               for i in range(337)]
    decision = evaluate_promotion(p, history, current_mode="enforce-single-writer", now=NOW)
    assert decision.eligible and decision.recommended_mode == "enforce-multi-writer"
    no_review = [replace(x, independent_reviews=()) for x in history]
    assert not evaluate_promotion(p, no_review, current_mode="enforce-single-writer", now=NOW).eligible


def test_multi_writer_e2e_kind_enum_requires_unique_receipt_ids_and_dedupes_coverage_by_kind():
    p = policy(cadence_seconds=86400, multi_days=1, multi_samples=2)
    receipts = [{"receipt_id": kind, "kind": kind, "result": "PASS", "project_id": "project",
                 "policy_hash": p.policy_hash} for kind in E2E_KINDS]
    receipts.append(dict(receipts[0]))
    history = [sample(0, start=NOW-timedelta(days=1), mode="enforce-single-writer", policy_hash=p.policy_hash),
               sample(24, start=NOW-timedelta(days=1), mode="enforce-single-writer", policy_hash=p.policy_hash,
                      receipts=receipts, reviews=({"report_digest": "self", "policy_hash": p.policy_hash,
                                                  "project_id": "project", "result": "APPROVE",
                                                  "independent": True, "reviewer_id": "reviewer"},))]
    decision = evaluate_promotion(p, history, current_mode="enforce-single-writer", now=NOW)
    assert not decision.eligible and "duplicate-or-missing-e2e-receipt-id" in decision.blockers


def test_duplicate_out_of_order_future_policy_or_schema_drift_fail_closed():
    p = policy(cadence_seconds=86400)
    duplicate = [sample(0, policy_hash=p.policy_hash), sample(0, policy_hash=p.policy_hash)]
    assert evaluate_promotion(p, duplicate, current_mode="observe", now=NOW).action == "freeze-and-degrade"
    future = [replace(sample(1, policy_hash=p.policy_hash), observed_at=(NOW+timedelta(days=1)).isoformat())]
    assert evaluate_promotion(p, future, current_mode="observe", now=NOW).action == "freeze-and-degrade"
    with pytest.raises(SafetyError): WorkspaceSafetyPolicy.from_mapping({**p.content(), "policy_sha256": "fake"})
    with pytest.raises(SafetyError): EvidenceSnapshot(2, "x", "ok", "p", NOW.isoformat(), "h", {}, digest({}), None)


def test_invalid_middle_sample_truncates_continuous_suffix():
    p = policy(cadence_seconds=86400, single_days=2, single_samples=3)
    history = [sample(i, start=NOW-timedelta(days=4), policy_hash=p.policy_hash) for i in range(5)]
    history[2] = replace(history[2], valid=False)
    decision = evaluate_promotion(p, history, current_mode="observe", now=NOW)
    assert decision.window_samples == 2 and not decision.eligible


def test_redline_degrades_multi_to_single_single_to_observe_and_freezes_observe():
    p = policy()
    bad = [sample(1, valid=False, policy_hash=p.policy_hash)]
    assert evaluate_promotion(p, bad, current_mode="enforce-multi-writer", now=NOW).recommended_mode == "enforce-single-writer"
    assert evaluate_promotion(p, bad, current_mode="enforce-single-writer", now=NOW).recommended_mode == "observe"
    observe = evaluate_promotion(p, bad, current_mode="observe", now=NOW)
    assert observe.recommended_mode == "observe" and observe.action == "freeze-and-degrade"


def test_manual_only_and_break_glass_never_auto_repair_or_promote():
    report = build_report(policy(), adapters(git_guard={"break_glass_audit_pending": True}),
                          mode="observe", source_commit="head", snapshot_at=NOW)
    finding = next(x for x in report.findings if x.check_id == "git-guard-recovery")
    assert finding.manual_only and finding.fix_category == "category-gated"
    assert not report.sample.valid


def test_finding_enums_match_existing_harness_contract():
    assert SEVERITIES == {"OK", "INFO", "STALE", "DRIFT"}
    assert FIX_CATEGORIES == {"safe-auto", "category-gated", "accept-and-update", "suppress"}
    with pytest.raises(SafetyError):
        SafetyFinding("x", next(iter(DOMAINS)), "x", "ERROR", "manual-only", "x", ())


def test_report_digest_excludes_generated_at_and_rejects_forged_policy_hash():
    p = policy()
    one = build_report(p, adapters(), mode="observe", source_commit="head", snapshot_at=NOW, generated_at=NOW)
    two = build_report(p, adapters(), mode="observe", source_commit="head", snapshot_at=NOW,
                       generated_at=NOW+timedelta(hours=1))
    assert one.report_digest == two.report_digest
    with pytest.raises(SafetyError): WorkspaceSafetyPolicy.from_mapping({**p.content(), "policy_sha256": "0"*64})


def test_manual_stale_forged_sample_and_mode_mismatch_cannot_promote():
    p = policy(cadence_seconds=86400, single_days=1, single_samples=2)
    manual_record = ({"severity": "STALE", "manual_only": True},)
    forged = replace(sample(0, start=NOW-timedelta(days=1), policy_hash=p.policy_hash),
                     finding_records=manual_record,
                     findings_digest=digest([{k: v for k, v in manual_record[0].items() if k != "detail"}]),
                     valid=True, report_validity="valid")
    forged = replace(forged, report_digest=forged.expected_report_digest())
    tail = sample(24, start=NOW-timedelta(days=1), policy_hash=p.policy_hash)
    assert evaluate_promotion(p, [forged, tail], current_mode="observe", now=NOW).action == "freeze-and-degrade"
    wrong_mode = [replace(sample(0, start=NOW-timedelta(days=1), policy_hash=p.policy_hash),
                          mode="enforce-single-writer"), tail]
    assert evaluate_promotion(p, wrong_mode, current_mode="observe", now=NOW).action == "freeze-and-degrade"
    bad_digest = replace(tail, findings_digest="forged")
    assert evaluate_promotion(p, [bad_digest], current_mode="observe", now=NOW).action == "freeze-and-degrade"


def test_e2e_and_review_must_bind_current_sample_time_project_policy_and_report():
    p = policy(cadence_seconds=86400, multi_days=1, multi_samples=2)
    receipts = tuple({"receipt_id": kind, "kind": kind, "result": "PASS", "project_id": "project",
                      "policy_hash": p.policy_hash, "observed_at": (NOW-timedelta(days=2)).isoformat()}
                     for kind in E2E_KINDS)
    review = ({"report_digest": "wrong", "policy_hash": p.policy_hash, "project_id": "project",
               "result": "APPROVE", "independent": True, "reviewer_id": "r",
               "observed_at": (NOW-timedelta(days=2)).isoformat()},)
    first = sample(0, start=NOW-timedelta(days=1), mode="enforce-single-writer", policy_hash=p.policy_hash)
    second = replace(sample(24, start=NOW-timedelta(days=1), mode="enforce-single-writer",
                            policy_hash=p.policy_hash), e2e_receipts=receipts, independent_reviews=review)
    decision = evaluate_promotion(p, [first, second], current_mode="enforce-single-writer", now=NOW)
    assert not decision.eligible
    assert "invalid-e2e-receipt" in decision.blockers and "independent-review-missing" in decision.blockers


def test_report_digest_excludes_finding_detail_but_finding_evidence_digest_remains_bound():
    p = policy()
    a = adapters(transaction_history={"stale_pending": ["p"]})
    report = build_report(p, a, mode="observe", source_commit="head", snapshot_at=NOW)
    stable = {"schema_version": report.schema_version, "project_id": report.project_id,
              "source_commit": report.source_commit, "policy_hash": report.policy_hash,
              "validity": report.validity,
              "findings": [{key: value for key, value in item.as_mapping().items() if key != "detail"}
                           for item in report.findings],
              "sample": {"project_id": report.sample.project_id, "mode": report.sample.mode,
                         "policy_hash": report.sample.policy_hash, "source_commit": report.sample.source_commit,
                         "observed_at": report.sample.observed_at,
                         "findings_digest": report.sample.findings_digest,
                         "valid": report.sample.valid},
              "provenance": report.provenance}
    assert digest(stable) == report.report_digest
    changed_records = tuple({**item, "detail": "different display text"}
                            for item in report.sample.finding_records)
    changed = replace(report.sample, finding_records=changed_records)
    assert changed.expected_report_digest() == report.sample.report_digest
    assert changed.evidence_valid() == report.sample.evidence_valid()


def test_forged_report_digest_cannot_satisfy_sample_or_independent_review():
    p = policy(cadence_seconds=86400, multi_days=1, multi_samples=2)
    first = sample(0, start=NOW-timedelta(days=1), mode="enforce-single-writer", policy_hash=p.policy_hash)
    second = sample(24, start=NOW-timedelta(days=1), mode="enforce-single-writer", policy_hash=p.policy_hash)
    forged = replace(second, report_digest="forged",
                     independent_reviews=({"report_digest": "forged", "policy_hash": p.policy_hash,
                                           "project_id": "project", "result": "APPROVE",
                                           "independent": True, "reviewer_id": "r",
                                           "observed_at": second.observed_at},))
    decision = evaluate_promotion(p, [first, forged], current_mode="enforce-single-writer", now=NOW)
    assert decision.action == "freeze-and-degrade" and "invalid-sample" in decision.blockers
