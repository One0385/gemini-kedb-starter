"""Multi-stage approval workflow enforcing Draft -> In Review -> Approved/Rejected."""

from __future__ import annotations

from gemini_kedb.models import (
    AuditEntry,
    FieldDiff,
    KnownErrorCreate,
    KnownErrorRecord,
    KnownErrorStatus,
    KnownErrorUpdate,
    utc_now,
)
from gemini_kedb.store import ConcurrencyConflictError, KnownErrorStore

_EDITABLE_FIELDS = (
    "title",
    "service",
    "severity",
    "symptoms",
    "root_cause",
    "workaround_steps",
    "permanent_fix",
)


class KnownErrorNotFoundError(Exception):
    """Raised when a known-error ID does not exist in the store."""


class InvalidStateTransitionError(Exception):
    """Raised when an operation violates the KEDB approval state machine."""


class SelfApprovalNotAllowedError(Exception):
    """Raised when an author or recent editor attempts to approve their own entry."""


def _latest_review_cycle_editor(record: KnownErrorRecord) -> str | None:
    """Return the most recent EDIT actor since the last APPROVE event, if any."""
    for entry in reversed(record.audit_trail):
        if entry.action == "APPROVE":
            return None
        if entry.action == "EDIT":
            return entry.actor
    return None


class GovernanceService:
    """Enforces human-in-the-loop review before known errors enter live triage."""

    def __init__(self, store: KnownErrorStore) -> None:
        self._store = store

    def create_draft(self, payload: KnownErrorCreate) -> KnownErrorRecord:
        """Create a new known-error record pinned to DRAFT status."""
        record_id = payload.id or self._store.next_id()
        now = utc_now()
        record = KnownErrorRecord(
            id=record_id,
            title=payload.title,
            service=payload.service,
            severity=payload.severity,
            symptoms=payload.symptoms,
            root_cause=payload.root_cause,
            workaround_steps=payload.workaround_steps,
            permanent_fix=payload.permanent_fix,
            status=KnownErrorStatus.DRAFT,
            submitted_by=payload.submitted_by,
            version=1,
            updated_at=now,
            audit_trail=[
                AuditEntry(
                    action="CREATE",
                    actor=payload.submitted_by,
                    from_status=None,
                    to_status=KnownErrorStatus.DRAFT,
                    note="Initial draft created",
                    timestamp=now,
                )
            ],
        )
        return self._store.add(record)

    def submit_for_review(
        self,
        record_id: str,
        actor: str,
        note: str | None = None,
        expected_version: int | None = None,
    ) -> KnownErrorRecord:
        """Move a DRAFT or REJECTED record into IN_REVIEW."""
        return self._transition(
            record_id=record_id,
            allowed_from={KnownErrorStatus.DRAFT, KnownErrorStatus.REJECTED},
            to_status=KnownErrorStatus.IN_REVIEW,
            action="SUBMIT",
            actor=actor,
            note=note,
            rejection_reason=None,
            expected_version=expected_version,
        )

    def approve(
        self,
        record_id: str,
        approver: str,
        note: str | None = None,
        expected_version: int | None = None,
    ) -> KnownErrorRecord:
        """Promote an IN_REVIEW record to APPROVED while enforcing four-eyes separation."""
        record = self._store.get(record_id)
        if record is None:
            raise KnownErrorNotFoundError(f"Known error '{record_id}' was not found.")
        if record.status != KnownErrorStatus.IN_REVIEW:
            raise InvalidStateTransitionError(
                f"Cannot APPROVE '{record_id}' from {record.status.value}; "
                f"expected one of: {KnownErrorStatus.IN_REVIEW.value}."
            )
        if expected_version is not None and expected_version != record.version:
            raise ConcurrencyConflictError(
                f"Stale approval on '{record_id}': expected version {expected_version}, "
                f"current version is {record.version}."
            )

        approver_norm = approver.strip().lower()
        if approver_norm == record.submitted_by.strip().lower():
            raise SelfApprovalNotAllowedError(
                f"Four-eyes rule: author '{record.submitted_by}' cannot approve "
                f"their own known error '{record.id}'."
            )
        last_editor = _latest_review_cycle_editor(record)
        if last_editor and approver_norm == last_editor.strip().lower():
            raise SelfApprovalNotAllowedError(
                f"Four-eyes rule: recent editor '{last_editor}' cannot approve "
                f"their own edit on '{record.id}'."
            )

        return self._transition(
            record_id=record_id,
            allowed_from={KnownErrorStatus.IN_REVIEW},
            to_status=KnownErrorStatus.APPROVED,
            action="APPROVE",
            actor=approver,
            note=note,
            approver=approver,
            rejection_reason=None,
            expected_version=expected_version,
        )

    def reject(
        self,
        record_id: str,
        reviewer: str,
        reason: str,
        expected_version: int | None = None,
    ) -> KnownErrorRecord:
        """Send an IN_REVIEW record back to REJECTED with a mandatory reason."""
        cleaned_reason = reason.strip()
        if not cleaned_reason:
            raise ValueError("Rejection reason is required.")
        return self._transition(
            record_id=record_id,
            allowed_from={KnownErrorStatus.IN_REVIEW},
            to_status=KnownErrorStatus.REJECTED,
            action="REJECT",
            actor=reviewer,
            note=cleaned_reason,
            approver=None,
            rejection_reason=cleaned_reason,
            expected_version=expected_version,
        )

    def list_all(self) -> list[KnownErrorRecord]:
        """List all known-error records across every lifecycle state."""
        return self._store.list_all()

    def list_approved(self) -> list[KnownErrorRecord]:
        """List only APPROVED records eligible for triage retrieval."""
        return self._store.list_approved()

    def edit_record(self, record_id: str, payload: KnownErrorUpdate) -> KnownErrorRecord:
        """Update record fields, log field diffs, and demote APPROVED records back to IN_REVIEW."""
        record = self._store.get(record_id)
        if record is None:
            raise KnownErrorNotFoundError(f"Known error '{record_id}' was not found.")
        if payload.expected_version is not None and payload.expected_version != record.version:
            raise ConcurrencyConflictError(
                f"Stale edit on '{record_id}': expected version {payload.expected_version}, "
                f"current version is {record.version}."
            )

        updates: dict[str, object] = {}
        changes: dict[str, FieldDiff] = {}
        for field in _EDITABLE_FIELDS:
            if field not in payload.model_fields_set:
                continue
            new_val = getattr(payload, field)
            # Optional non-nullable fields ignore explicit None values in partial patches.
            if new_val is None and field != "permanent_fix":
                continue
            if field == "permanent_fix" and isinstance(new_val, str):
                new_val = new_val.strip() or None
            old_val = getattr(record, field)
            if old_val != new_val:
                updates[field] = new_val
                changes[field] = FieldDiff(before=old_val, after=new_val)

        if not changes:
            raise ValueError("No changes detected.")

        next_status = (
            KnownErrorStatus.IN_REVIEW
            if record.status == KnownErrorStatus.APPROVED
            else record.status
        )
        default_note = (
            "Edited approved record; re-queued for review"
            if record.status == KnownErrorStatus.APPROVED
            else None
        )
        now = utc_now()
        updates.update(
            {
                "status": next_status,
                "approver": None if next_status != KnownErrorStatus.APPROVED else record.approver,
                "version": record.version + 1,
                "updated_at": now,
                "audit_trail": [
                    *record.audit_trail,
                    AuditEntry(
                        action="EDIT",
                        actor=payload.actor,
                        from_status=record.status,
                        to_status=next_status,
                        note=payload.note or default_note,
                        changes=changes,
                        timestamp=now,
                    ),
                ],
            }
        )
        return self._store.save(
            record.model_copy(update=updates),
            expected_version=record.version,
        )

    def _transition(
        self,
        *,
        record_id: str,
        allowed_from: set[KnownErrorStatus],
        to_status: KnownErrorStatus,
        action: str,
        actor: str,
        note: str | None,
        approver: str | None = None,
        rejection_reason: str | None = None,
        expected_version: int | None = None,
    ) -> KnownErrorRecord:
        record = self._store.get(record_id)
        if record is None:
            raise KnownErrorNotFoundError(f"Known error '{record_id}' was not found.")
        if record.status not in allowed_from:
            allowed_names = ", ".join(sorted(s.value for s in allowed_from))
            raise InvalidStateTransitionError(
                f"Cannot {action} '{record_id}' from {record.status.value}; "
                f"expected one of: {allowed_names}."
            )
        if expected_version is not None and expected_version != record.version:
            raise ConcurrencyConflictError(
                f"Stale state transition on '{record_id}': expected version {expected_version}, "
                f"current version is {record.version}."
            )

        now = utc_now()
        updated = record.model_copy(
            update={
                "status": to_status,
                "approver": approver if to_status == KnownErrorStatus.APPROVED else None,
                "rejection_reason": rejection_reason,
                "version": record.version + 1,
                "updated_at": now,
                "audit_trail": [
                    *record.audit_trail,
                    AuditEntry(
                        action=action,
                        actor=actor,
                        from_status=record.status,
                        to_status=to_status,
                        note=note,
                        timestamp=now,
                    ),
                ],
            }
        )
        return self._store.save(updated, expected_version=record.version)
