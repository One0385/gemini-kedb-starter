import pytest

from gemini_kedb.governance import (
    GovernanceService,
    InvalidStateTransitionError,
    SelfApprovalNotAllowedError,
)
from gemini_kedb.models import KnownErrorCreate, KnownErrorStatus, KnownErrorUpdate
from gemini_kedb.store import ConcurrencyConflictError, InMemoryKnownErrorStore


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


def test_edit_draft_records_field_diffs_without_changing_status() -> None:
    service = GovernanceService(InMemoryKnownErrorStore())
    created = service.create_draft(_make_draft_payload())

    edited = service.edit_record(
        created.id,
        KnownErrorUpdate(
            severity="SEV-1",
            root_cause="Sentinel topology discovery was disabled in client config.",
            actor="sre-lead",
            note="Upgraded severity after burst reproduction",
        ),
    )

    assert edited.status == KnownErrorStatus.DRAFT
    assert edited.severity == "SEV-1"
    last_event = edited.audit_trail[-1]
    assert last_event.action == "EDIT"
    assert last_event.from_status == KnownErrorStatus.DRAFT
    assert last_event.to_status == KnownErrorStatus.DRAFT
    assert last_event.changes["severity"].before == "SEV-2"
    assert last_event.changes["severity"].after == "SEV-1"
    assert "root_cause" in last_event.changes


def test_edit_approved_record_demotes_it_to_in_review_and_clears_approver() -> None:
    service = GovernanceService(InMemoryKnownErrorStore())
    created = service.create_draft(_make_draft_payload())
    service.submit_for_review(created.id, actor="sre-oncall")
    service.approve(created.id, approver="problem-manager")
    assert [r.id for r in service.list_approved()] == [created.id]

    edited = service.edit_record(
        created.id,
        KnownErrorUpdate(
            workaround_steps=["Flush DNS cache and restart auth-token-broker pods."],
            actor="platform-engineer",
        ),
    )

    assert edited.status == KnownErrorStatus.IN_REVIEW
    assert edited.approver is None
    assert service.list_approved() == []
    assert edited.audit_trail[-1].from_status == KnownErrorStatus.APPROVED
    assert edited.audit_trail[-1].to_status == KnownErrorStatus.IN_REVIEW
    assert "workaround_steps" in edited.audit_trail[-1].changes


def test_noop_edit_raises_value_error() -> None:
    service = GovernanceService(InMemoryKnownErrorStore())
    created = service.create_draft(_make_draft_payload())

    with pytest.raises(ValueError):
        service.edit_record(
            created.id,
            KnownErrorUpdate(severity="SEV-2", actor="sre-oncall"),
        )


def test_four_eyes_blocks_author_and_recent_editor_from_self_approval() -> None:
    service = GovernanceService(InMemoryKnownErrorStore())
    created = service.create_draft(_make_draft_payload())
    service.submit_for_review(created.id, actor="sre-oncall")

    # Author cannot approve their own entry (case-insensitive check).
    with pytest.raises(SelfApprovalNotAllowedError):
        service.approve(created.id, approver="SRE-Oncall")

    # Another engineer edits the entry -> that editor also cannot approve their own edit.
    edited = service.edit_record(
        created.id,
        KnownErrorUpdate(severity="SEV-1", actor="peer-editor"),
    )
    with pytest.raises(SelfApprovalNotAllowedError):
        service.approve(edited.id, approver="peer-editor")

    # Independent reviewer succeeds.
    approved = service.approve(edited.id, approver="problem-manager")
    assert approved.status == KnownErrorStatus.APPROVED


def test_edit_record_increments_version_and_rejects_stale_expected_version() -> None:
    service = GovernanceService(InMemoryKnownErrorStore())
    created = service.create_draft(_make_draft_payload())
    assert created.version == 1

    edited = service.edit_record(
        created.id,
        KnownErrorUpdate(severity="SEV-1", actor="sre-lead", expected_version=1),
    )
    assert edited.version == 2

    with pytest.raises(ConcurrencyConflictError):
        service.edit_record(
            created.id,
            KnownErrorUpdate(severity="SEV-3", actor="other-sre", expected_version=1),
        )
