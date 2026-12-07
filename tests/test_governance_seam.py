import pytest

from gemini_kedb.governance import GovernanceService, InvalidStateTransitionError
from gemini_kedb.models import KnownErrorCreate, KnownErrorStatus
from gemini_kedb.store import InMemoryKnownErrorStore


def _make_draft_payload(title: str = "Redis Sentinel Failover Timeout") -> KnownErrorCreate:
    return KnownErrorCreate(
        title=title,
        service="auth-token-broker",
        severity="SEV-2",
        symptoms=["Timeout reading session cache during failover"],
        root_cause="Client did not refresh sentinel topology after primary election.",
        workaround_steps=["Restart auth-token-broker deployment to rebind new primary."],
        permanent_fix="Enable periodic sentinel topology discovery every 30s.",
        submitted_by="sre-oncall",
    )


def test_created_known_error_starts_as_draft_and_is_excluded_from_approved() -> None:
    service = GovernanceService(InMemoryKnownErrorStore())

    created = service.create_draft(_make_draft_payload())

    assert created.id == "KE-001"
    assert created.status == KnownErrorStatus.DRAFT
    assert created.approver is None
    assert service.list_approved() == []


def test_submit_for_review_moves_draft_to_in_review_and_records_audit_event() -> None:
    service = GovernanceService(InMemoryKnownErrorStore())
    created = service.create_draft(_make_draft_payload())

    submitted = service.submit_for_review(created.id, actor="sre-oncall", note="Ready for peer QA")

    assert submitted.status == KnownErrorStatus.IN_REVIEW
    assert len(submitted.audit_trail) == 2
    assert submitted.audit_trail[-1].action == "SUBMIT"
    assert submitted.audit_trail[-1].from_status == KnownErrorStatus.DRAFT
    assert submitted.audit_trail[-1].to_status == KnownErrorStatus.IN_REVIEW
    assert submitted.audit_trail[-1].actor == "sre-oncall"


def test_cannot_approve_draft_directly_without_review_stage() -> None:
    service = GovernanceService(InMemoryKnownErrorStore())
    created = service.create_draft(_make_draft_payload())

    with pytest.raises(InvalidStateTransitionError):
        service.approve(created.id, approver="problem-manager")


def test_approve_in_review_record_exposes_it_to_approved_queries() -> None:
    service = GovernanceService(InMemoryKnownErrorStore())
    created = service.create_draft(_make_draft_payload())
    service.submit_for_review(created.id, actor="sre-oncall")

    approved = service.approve(created.id, approver="problem-manager", note="Verified in staging")

    assert approved.status == KnownErrorStatus.APPROVED
    assert approved.approver == "problem-manager"
    assert [r.id for r in service.list_approved()] == [created.id]


def test_reject_excludes_record_and_allows_resubmission_for_review() -> None:
    service = GovernanceService(InMemoryKnownErrorStore())
    created = service.create_draft(_make_draft_payload())
    service.submit_for_review(created.id, actor="sre-oncall")

    with pytest.raises(ValueError):
        service.reject(created.id, reviewer="problem-manager", reason="   ")

    rejected = service.reject(
        created.id,
        reviewer="problem-manager",
        reason="Missing verification step before closing triage",
    )
    assert rejected.status == KnownErrorStatus.REJECTED
    assert rejected.rejection_reason == "Missing verification step before closing triage"
    assert service.list_approved() == []

    resubmitted = service.submit_for_review(
        created.id,
        actor="sre-oncall",
        note="Added verification command",
    )
    assert resubmitted.status == KnownErrorStatus.IN_REVIEW
